import CryptoKit
import Foundation
import ObliviousX
import Testing
import SecretaryCore
@testable import SecretaryLive

/// 仓库根的 `tests/vectors/`。
let vectorsDirectory = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent().appending(path: "tests/vectors")
let pythonVectorsFile = vectorsDirectory.appending(path: "lh1-python.json")

/// 对拍（1.8）。
struct VectorTests {
    /// 推送：Mac 用 auth 模式加密给这台 iPhone，通知扩展解开。
    @Test func pushRoundTrip() throws {
        let device = P256.KeyAgreement.PrivateKey(), macKey = P256.KeyAgreement.PrivateKey()
        let json = #"{"v":1,"type":"proactive","conversation_id":"c1","message_id":"m1","title":"秘书","body":"该出发了","t_ms":5}"#
        let plaintext = Wire.pad(Data(json.utf8), to: 1024)
        var sender = try HPKE.Sender(recipientKey: device.publicKey, ciphersuite: Wire.suite, info: Wire.pushInfo,
                                     authenticatedBy: macKey)
        let ciphertext = try sender.seal(plaintext)
        #expect(sender.encapsulatedKey.count == 65 && ciphertext.count == 1040)
        let lh: [AnyHashable: Any] = ["v": 1, "k": 1, "e": sender.encapsulatedKey.base64EncodedString(),
                                      "c": ciphertext.base64EncodedString()]
        let keys = [PushKey(k: 1, pub: macKey.publicKey.x963Representation.base64EncodedString())]
        let message = try PushBox.open(lh, pushKey: device, macKeys: keys)
        #expect(message.title == "秘书" && message.body == "该出发了" && message.conversationID == "c1")

        // push_keys 里没有编号 k、或者不是这台 Mac 发的：解不开，显示占位字。
        #expect(throws: (any Error).self) { try PushBox.open(lh, pushKey: device, macKeys: [PushKey(k: 2, pub: keys[0].pub)]) }
        let stranger = [PushKey(k: 1, pub: P256.KeyAgreement.PrivateKey().publicKey.x963Representation.base64EncodedString())]
        #expect(throws: (any Error).self) { try PushBox.open(lh, pushKey: device, macKeys: stranger) }
    }

    /// 自己生成 lh1-swift.json 的内容，用库的服务端那一半解开、验签，和 pytest 要做的一样。
    @Test func swiftVectorsCheckOut() throws {
        let gateway = P256.KeyAgreement.PrivateKey()
        let config = KeyConfig(keyID: 1, publicKey: gateway.publicKey).encoded
        try check(SwiftVectors.make(gatewayKeys: config), gateway: gateway)
    }

    /// 仓库里的 lh1-swift.json 用 lh1-python.json 的网关私钥解得开、验得过。
    @Test(.enabled(if: FileManager.default.fileExists(atPath: pythonVectorsFile.path)
        && FileManager.default.fileExists(atPath: vectorsDirectory.appending(path: "lh1-swift.json").path)))
    func committedSwiftVectors() throws {
        let python = try JSONSerialization.jsonObject(with: Data(contentsOf: pythonVectorsFile)) as! [String: Any]
        let key = Data(hex: (python["gateway"] as! [String: Any])["private_key"] as! String)!
        try check(Data(contentsOf: vectorsDirectory.appending(path: "lh1-swift.json")),
                  gateway: try P256.KeyAgreement.PrivateKey(rawRepresentation: key))
    }

    func check(_ json: Data, gateway: P256.KeyAgreement.PrivateKey) throws {
        let file = try JSONSerialization.jsonObject(with: json) as! [String: Any]
        let device = file["device"] as! [String: String]
        let pub = try P256.Signing.PublicKey(x963Representation: Data(hex: device["sign_public_key"]!)!)
        let requests = file["requests"] as! [[String: Any]]
        #expect(requests.count == 3)
        for r in requests {
            let body = Data(hex: r["body"] as! String)!
            let headers = r["headers"] as! [String: String]
            let plaintext = Data(hex: r["plaintext"] as! String)!, envelope = Data((r["envelope"] as! String).utf8)
            #expect(plaintext.count % 1024 == 0 && plaintext.prefix(envelope.count) == envelope)
            #expect(body.count - 89 == plaintext.count && body[72] == 0x00)
            let (header, _) = try #require(OHTTPEncapsulation.parseRequestHeader(encapsulatedRequest: body))
            var decapsulator = try OHTTPEncapsulation.StreamingRequestDecapsulator(requestHeader: header,
                                                                                  mediaType: Wire.requestLabel, privateKey: gateway)
            #expect(try decapsulator.decapsulate(content: body[73...], final: true) == plaintext)
            let secret = try decapsulator.recipient.exportSecret(context: Data(Wire.responseLabel.utf8), outputByteCount: 32)
            #expect(secret.withUnsafeBytes { Data($0) }.hex == r["export_secret"] as! String)
            #expect(headers["content-digest"] == "sha-256=:\(Data(SHA256.hash(data: body)).base64EncodedString()):")
            #expect(headers["signature-input"]!.contains("created=\(SwiftVectors.created);keyid=\"\(SwiftVectors.deviceID)\""))
            let base = SignedHeaders.base(contentDigest: headers["content-digest"]!,
                                          signatureParams: String(headers["signature-input"]!.dropFirst(3)))
            #expect(base == r["signature_base"] as! String)
            let sig = Data(base64Encoded: String(headers["signature"]!.dropFirst(4).dropLast(1)))!
            #expect(pub.isValidSignature(try P256.Signing.ECDSASignature(rawRepresentation: sig), for: Data(base.utf8)))
        }
        // 第三条补齐前正好 1024 字节，不用补。
        #expect((requests[2]["envelope"] as! String).utf8.count == 1024)
        #expect(Data((requests[2]["envelope"] as! String).utf8).hex == requests[2]["plaintext"] as! String)
        #expect((requests[0]["envelope"] as! String).contains("林晓雨"))
    }

    /// Python 那边生成的向量：解请求、验签、解回答、解推送。文件还没有时不跑。
    @Test(.enabled(if: FileManager.default.fileExists(atPath: pythonVectorsFile.path)))
    func pythonVectors() async throws {
        let v = try JSONSerialization.jsonObject(with: Data(contentsOf: pythonVectorsFile)) as! [String: Any]
        func hex(_ o: Any?) -> Data { Data(hex: o as! String)! }
        let gw = v["gateway"] as! [String: Any], device = v["device"] as! [String: Any]
        let request = v["request"] as! [String: Any], response = v["response"] as! [String: Any]
        let push = v["push"] as! [String: Any], macPush = v["mac_push"] as! [String: Any]
        let gateway = try P256.KeyAgreement.PrivateKey(rawRepresentation: hex(gw["private_key"]))
        #expect(try KeyConfig.parseList(hex(gw["key_config"]))[0].publicKey.x963Representation
            == gateway.publicKey.x963Representation)

        // 请求：解开，比对明文；验签。
        let body = hex(request["body"])
        let (header, _) = try #require(OHTTPEncapsulation.parseRequestHeader(encapsulatedRequest: body))
        var decapsulator = try OHTTPEncapsulation.StreamingRequestDecapsulator(requestHeader: header, mediaType: Wire.requestLabel,
                                                                              privateKey: gateway)
        let plaintext = try decapsulator.decapsulate(content: body[73...], final: true)
        #expect(plaintext == hex(request["plaintext"]))
        #expect(plaintext.starts(with: Data((request["envelope"] as! String).utf8)))
        let headers = request["headers"] as! [String: String]
        let base = SignedHeaders.base(contentDigest: headers["content-digest"]!,
                                      signatureParams: String(headers["signature-input"]!.dropFirst(3)))
        #expect(base == request["signature_base"] as! String)
        let signPub = try P256.Signing.PublicKey(x963Representation: hex(device["sign_public_key"]))
        let sig = Data(base64Encoded: String(headers["signature"]!.dropFirst(4).dropLast(1)))!
        #expect(signPub.isValidSignature(try P256.Signing.ECDSASignature(rawRepresentation: sig), for: Data(base.utf8)))

        // 回答：同一个 export_secret，自己派生钥匙，一块块解开，比对每块明文和每行。
        let secret = try decapsulator.recipient.exportSecret(context: Data(Wire.responseLabel.utf8), outputByteCount: 32)
            .withUnsafeBytes { Data($0) }
        #expect(secret == hex(response["export_secret"]))
        var reader = ResponseReader(DataBytes(data: hex(response["body"])).makeAsyncIterator())
        let nonce = try await reader.nonce()
        #expect(nonce == hex(response["response_nonce"]))
        let keys = ResponseKeys(secret: secret, enc: header.encapsulatedKey, responseNonce: nonce)
        #expect(keys.key.withUnsafeBytes { Data($0) } == hex(response["aead_key"]) && keys.nonce == hex(response["aead_nonce"]))
        var chunks: [Data] = [], i: UInt64 = 0
        var splitter = LineSplitter(), lines: [String] = []
        while let (c, final) = try await reader.nextChunk() {
            let plain = try keys.open(c, index: i, final: final)
            chunks.append(plain)
            lines += splitter.feed(plain).map { String(decoding: $0, as: UTF8.self).trimmingCharacters(in: .whitespaces) }
            i += 1
        }
        #expect(chunks.map(\.hex) == response["chunks"] as! [String])
        #expect(lines == response["lines"] as! [String])

        // 推送：auth 模式解开，比对明文；再从 APNs 的 JSON 走通知扩展那条路。
        let pushKey = try P256.KeyAgreement.PrivateKey(rawRepresentation: hex(device["push_private_key"]))
        let sender = try P256.KeyAgreement.PublicKey(x963Representation: hex(macPush["public_key"]))
        #expect(try PushBox.open(enc: hex(push["enc"]), ciphertext: hex(push["ciphertext"]), pushKey: pushKey, sender: sender)
            == hex(push["plaintext"]))
        let apns = try JSONSerialization.jsonObject(with: Data((push["apns_payload"] as! String).utf8)) as! [String: Any]
        let message = try PushBox.open(apns["lh"] as! [AnyHashable: Any], pushKey: pushKey,
                                       macKeys: [PushKey(k: macPush["k"] as! Int, pub: sender.x963Representation.base64EncodedString())])
        #expect(!message.title.isEmpty)
    }
}
