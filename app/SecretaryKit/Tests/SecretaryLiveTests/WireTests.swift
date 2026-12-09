import CryptoKit
import Foundation
import Testing
import SecretaryCore
@testable import SecretaryLive

/// 接口第 1 节的格式：信封补齐、行补齐、变长整数、钥匙配置、签名底稿、回答分块。
struct WireTests {
    struct Body: Encodable { var text: String }

    @Test func envelopeIsPaddedTo1024() throws {
        let e = try Envelope(method: "POST", path: "/v1/messages", body: Body(text: "林晓雨/预算表"))
        #expect(String(decoding: e.json, as: UTF8.self) == #"{"method":"POST","path":"/v1/messages","body":{"text":"林晓雨/预算表"}}"#)
        #expect(e.plaintext.count == 1024)
        #expect(e.plaintext.prefix(e.json.count) == e.json)
        #expect(e.plaintext.dropFirst(e.json.count).allSatisfy { $0 == 0x20 })
        // 正好 1024 不补；多一个字节补到 2048。
        #expect(Wire.pad(Data(repeating: 0x41, count: 1024), to: 1024).count == 1024)
        #expect(Wire.pad(Data(repeating: 0x41, count: 1025), to: 1024).count == 2048)
        #expect(try JSONSerialization.jsonObject(with: e.plaintext) as? [String: Any] != nil)
    }

    @Test func linesArePaddedTo256() throws {
        for json in [Data(#"{"status":200}"#.utf8), Data(repeating: 0x20, count: 254), Data(repeating: 0x20, count: 255)] {
            let line = Wire.line(json)
            #expect(line.count % 256 == 0 && line.last == 0x0A && line.prefix(json.count) == json)
        }
        var splitter = LineSplitter()
        #expect(splitter.feed(Data("{\"a\":1}   \n{\"b\"".utf8)).count == 1)
        #expect(splitter.feed(Data(":2}\n".utf8)) == [Data("{\"b\":2}".utf8)])
        #expect(try JSONDecoder().decode([String: Int].self, from: Data("{\"a\":1}     ".utf8)) == ["a": 1])
    }

    @Test func varints() {
        #expect(VarInt.decode(Data([0x25])) == 37)
        #expect(VarInt.decode(Data([0x7B, 0xBD])) == 15293)
        #expect(VarInt.decode(Data([0x9D, 0x7F, 0x3E, 0x7D])) == 494_878_333)
        #expect(VarInt.decode(Data([0xC2, 0x19, 0x7C, 0x5E, 0xFF, 0x14, 0xE8, 0x8C])) == 151_288_809_941_952_652)
        // 不是最短的写法也认（RFC 9000 第 16 节的例子）。
        #expect(VarInt.decode(Data([0x40, 0x25])) == 37)
        for v: UInt64 in [0, 63, 64, 16383, 16384, 1 << 30 - 1, 1 << 30] {
            let e = VarInt.encode(v)
            #expect(VarInt.length(firstByte: e[0]) == e.count && VarInt.decode(e) == v)
        }
    }

    @Test func keyConfigs() throws {
        let a = KeyConfig(keyID: 1, publicKey: P256.KeyAgreement.PrivateKey().publicKey)
        let b = KeyConfig(keyID: 2, publicKey: P256.KeyAgreement.PrivateKey().publicKey)
        #expect(a.encoded.count == 76)
        let both = try KeyConfig.parseList(b.encoded + a.encoded)
        #expect(both.map(\.keyID) == [2, 1])
        #expect(both[1].publicKey.x963Representation == a.publicKey.x963Representation)

        var wrongKEM = a.encoded
        wrongKEM[4] = 0x20
        var wrongAEAD = a.encoded
        wrongAEAD[75] = 0x01
        for bad in [Data(), a.encoded.dropLast(), wrongKEM, wrongAEAD, a.encoded + Data([0x00])] {
            #expect(throws: KeyConfigError.self) { try KeyConfig.parseList(Data(bad)) }
        }
    }

    /// 1.2 的例子，逐字节。
    @Test func signatureBaseMatchesTheDoc() {
        let base = SignedHeaders.base(
            contentDigest: "sha-256=:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=:",
            signatureParams: #"("@method" "@path" "content-digest");created=1796817600;keyid="dev_9c41e07d2b5a3f86";alg="ecdsa-p256-sha256";tag="lh-1""#)
        #expect(base == "\"@method\": POST\n\"@path\": /lh\n\"content-digest\": sha-256=:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=:\n"
            + #""@signature-params": ("@method" "@path" "content-digest");created=1796817600;keyid="dev_9c41e07d2b5a3f86";alg="ecdsa-p256-sha256";tag="lh-1""#)
        #expect(Data(SHA256.hash(data: Data())).base64EncodedString() == "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=")
    }

    @Test func headersMatchTheRegexesAndVerify() throws {
        let key = P256.Signing.PrivateKey()
        let h = try SignedHeaders.make(body: Data("x".utf8), keyID: "dev_0123456789abcdef", created: 1_796_817_600,
                                       key: .software(key))
        #expect(h.contentDigest.wholeMatch(of: /sha-256=:([A-Za-z0-9+\/]{43}=):/) != nil)
        #expect(h.signatureInput.wholeMatch(of: /lh=\("@method" "@path" "content-digest"\);created=([1-9][0-9]{9});keyid="(dev_[0-9a-f]{16}|pair)";alg="ecdsa-p256-sha256";tag="lh-1"/) != nil)
        let sig = try #require(h.signature.wholeMatch(of: /lh=:([A-Za-z0-9+\/]{86}==):/))
        let raw = try P256.Signing.ECDSASignature(rawRepresentation: Data(base64Encoded: String(sig.1))!)
        #expect(key.publicKey.isValidSignature(raw, for: Data(h.base.utf8)))
        #expect(h.base.hasSuffix(String(h.signatureInput.dropFirst(3))))
    }

    @Test func responseReaderTakesAnyVarintForm() async throws {
        // nonce，一块用 2 字节写的长度 3，一块用 4 字节写的长度 1，最后一块（00）到结尾。
        let body = Data(repeating: 7, count: 32) + Data([0x40, 0x03, 1, 2, 3]) + Data([0x80, 0, 0, 1, 4]) + Data([0x00, 5, 6])
        var reader = ResponseReader(DataBytes(data: body).makeAsyncIterator())
        #expect(try await reader.nonce() == Data(repeating: 7, count: 32))
        var chunks: [Data] = []
        var finals: [Bool] = []
        while let (c, f) = try await reader.nextChunk() {
            chunks.append(c)
            finals.append(f)
        }
        #expect(chunks == [Data([1, 2, 3]), Data([4]), Data([5, 6])] && finals == [false, false, true])

        var cut = ResponseReader(DataBytes(data: body.prefix(36)).makeAsyncIterator())
        _ = try await cut.nonce()
        await #expect(throws: SecretaryError.incomplete) { try await cut.nextChunk() }
    }

    @Test func fileStoreKeeps600() throws {
        let url = FileManager.default.temporaryDirectory.appending(path: "lh-cli-\(UUID().uuidString)/state.json")
        defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
        let store = FileCredentialStore(url: url)
        #expect(try store.load() == nil)
        let key = P256.Signing.PrivateKey()
        try store.save(Identity(credentials: Credentials(deviceID: "dev_0123456789abcdef", url: "u", local: "l",
                                                         ohttpKeys: Data([1]), pushKeys: [], clockOffsetMs: 5, pairedMs: 1),
                                signingKey: .software(key), pushKey: nil))
        #expect(try FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as? Int == 0o600)
        let loaded = try #require(try store.load())
        #expect(loaded.credentials.clockOffsetMs == 5)
        #expect(loaded.signingKey.publicKey.x963Representation == key.publicKey.x963Representation)
        try store.delete()
        #expect(try store.load() == nil)
    }
}
