import CryptoKit
import Foundation
import SecretaryCore

/// 接口第 1 节写死的字符串和数字。
public enum Wire {
    /// 外层请求的 `Content-Type`。
    public static let requestContentType = "application/x-lh-1-req"
    /// 外层回答的 `Content-Type`。
    public static let responseContentType = "application/x-lh-1-res"
    /// 请求 HPKE `info` 的标签。
    public static let requestLabel = "application/x-lh-1 chunked request"
    /// 回答 `Export` 的标签。
    public static let responseLabel = "application/x-lh-1 chunked response"
    /// 推送 HPKE `info`。
    public static let pushInfo = Data("lh push 1".utf8)
    /// KEM P-256、HKDF-SHA256、AES-256-GCM。
    public static let suite = HPKE.Ciphersuite.P256_SHA256_AES_GCM_256
    /// 请求明文补到这个数的整数倍。
    public static let requestBlock = 1024
    /// 回答每行（连 `\n`）补到这个数的整数倍。
    public static let lineBlock = 256
    /// 外层正文的上限。
    public static let maxBody = 1_048_576
    /// 回答里一块密文的上限：明文最多 16384 字节，加 16 字节的 GCM 标签。
    public static let maxChunk = 16_384 + 16
    /// `response_nonce` 的长度。
    public static let responseNonceLength = 32
}

/// 请求信封（1.5）：`{"method":…,"path":…,"body":{…}}`，补空格到 1024 的整数倍。
public struct Envelope: Sendable, Hashable {
    public var method: String
    public var path: String
    /// `body` 的 JSON 原文。
    public var body: Data

    public init(method: String, path: String, body: some Encodable) throws {
        self.method = method
        self.path = path
        self.body = try Wire.json(body)
    }

    /// `body` 已经是 JSON 原文（采集的记录在发件箱里就是 JSON，原样拼进来，不再解开重编）。
    public init(method: String, path: String, json body: Data) {
        self.method = method
        self.path = path
        self.body = body
    }

    /// 补齐前的 JSON 原文。
    public var json: Data {
        var d = Data("{\"method\":".utf8)
        d += try! Wire.json(method)
        d += Data(",\"path\":".utf8)
        d += try! Wire.json(path)
        d += Data(",\"body\":".utf8)
        d += body
        d += Data("}".utf8)
        return d
    }

    /// 补齐后的明文。
    public var plaintext: Data { Wire.pad(json, to: Wire.requestBlock) }
}

extension Wire {
    /// JSON 编码：键排好序、不转义斜杠、中文不转义。
    static func json(_ value: some Encodable) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return try encoder.encode(value)
    }

    /// 后面补空格到 `block` 的整数倍（正好是整数倍就不补）。
    static func pad(_ data: Data, to block: Int) -> Data {
        let rest = data.count % block
        guard rest != 0 else { return data }
        return data + Data(repeating: 0x20, count: block - rest)
    }

    /// 一行回答：JSON 加空格加 `\n`，连 `\n` 是 256 的整数倍。
    static func line(_ json: Data) -> Data {
        pad(json + Data([0x20]), to: lineBlock).dropLast() + Data([0x0A])
    }
}

/// 把解开的明文按 `\n` 切行（行和块不对齐）。
struct LineSplitter {
    private var buffer = Data()

    mutating func feed(_ bytes: Data) -> [Data] {
        buffer += bytes
        var lines: [Data] = []
        while let i = buffer.firstIndex(of: 0x0A) {
            lines.append(Data(buffer[buffer.startIndex..<i]))
            buffer = Data(buffer[(i + 1)...])
        }
        return lines
    }

    /// 最后剩下没有 `\n` 的半行。
    var rest: Data { buffer }
}

/// RFC 9000 第 16 节的变长整数。
enum VarInt {
    /// 首字节高两位说总长 1/2/4/8 字节。
    static func length(firstByte: UInt8) -> Int { 1 << Int(firstByte >> 6) }

    /// 解码一个完整的变长整数（所有合法写法都认，不要求最短）。
    static func decode(_ bytes: Data) -> UInt64 {
        var value = UInt64(bytes[bytes.startIndex] & 0x3F)
        for b in bytes.dropFirst() {
            value = (value << 8) | UInt64(b)
        }
        return value
    }

    /// 编码成最短的写法。
    static func encode(_ value: UInt64) -> Data {
        let (count, bits): (Int, UInt8) = switch value {
        case ..<(1 << 6): (1, 0x00)
        case ..<(1 << 14): (2, 0x40)
        case ..<(1 << 30): (4, 0x80)
        default: (8, 0xC0)
        }
        var d = Data((0..<count).map { UInt8((value >> (8 * UInt64(count - 1 - $0))) & 0xFF) })
        d[0] |= bits
        return d
    }
}

/// 从字节流里读回答正文（1.4）：32 字节 `response_nonce`，然后一块块密文；`00` 开头的是最后一块，到正文结尾。
/// 块长没有加密，谁都能写：超过上限就当解不开，先看再用，不照它要内存。
struct ResponseReader<Bytes: AsyncIteratorProtocol> where Bytes.Element == UInt8 {
    private var bytes: Bytes
    private var ended = false

    init(_ bytes: Bytes) {
        self.bytes = bytes
    }

    mutating func nonce() async throws -> Data {
        try await read(Wire.responseNonceLength)
    }

    /// 下一块密文和它是不是最后一块；最后一块读完后返回 nil。正文提前断了抛 `incomplete`，太长的抛 `badResponse`。
    mutating func nextChunk() async throws -> (ciphertext: Data, final: Bool)? {
        guard !ended else { return nil }
        let first = try await read(1)
        let prefix = first + (try await read(VarInt.length(firstByte: first[0]) - 1))
        let length = VarInt.decode(prefix)
        if length == 0 {
            ended = true
            var rest = Data()
            while let b = try await bytes.next() {
                guard rest.count < Wire.maxChunk else { throw SecretaryError.badResponse }
                rest.append(b)
            }
            return (rest, true)
        }
        guard length <= Wire.maxChunk else { throw SecretaryError.badResponse }
        return (try await read(Int(length)), false)
    }

    private mutating func read(_ n: Int) async throws -> Data {
        var d = Data(capacity: n)
        while d.count < n {
            guard let b = try await bytes.next() else { throw SecretaryError.incomplete }
            d.append(b)
        }
        return d
    }
}

/// `Data` 当成字节流（解整条已经收齐的回答时用）。
struct DataBytes: AsyncSequence {
    typealias Element = UInt8
    let data: Data

    struct AsyncIterator: AsyncIteratorProtocol {
        var inner: Data.Iterator
        mutating func next() async -> UInt8? { inner.next() }
    }

    func makeAsyncIterator() -> AsyncIterator { AsyncIterator(inner: data.makeIterator()) }
}

/// Mac 的一把网关公钥配置（RFC 9458 第 3 节）。
public struct KeyConfig: Sendable {
    public var keyID: UInt8
    public var publicKey: P256.KeyAgreement.PublicKey

    /// 解 `application/ohttp-keys`（几把接在一起，最新的在前），返回全部。
    /// 长度对不上、不是 P-256、算法里没有 HKDF-SHA256 + AES-256-GCM：整张不要（2.1）。
    public static func parseList(_ data: Data) throws -> [KeyConfig] {
        var rest = data[...]
        var configs: [KeyConfig] = []
        while !rest.isEmpty {
            guard rest.count >= 2 else { throw KeyConfigError.malformed }
            let length = Int(rest[rest.startIndex]) << 8 | Int(rest[rest.startIndex + 1])
            rest = rest.dropFirst(2)
            guard rest.count >= length else { throw KeyConfigError.malformed }
            configs.append(try parse(Data(rest.prefix(length))))
            rest = rest.dropFirst(length)
        }
        guard !configs.isEmpty else { throw KeyConfigError.malformed }
        return configs
    }

    static func parse(_ c: Data) throws -> KeyConfig {
        // key_id(1) kem(2) 公钥(65) 算法列表长度(2) [kdf(2) aead(2)]…
        guard c.count >= 1 + 2 + 65 + 2,
              c[c.startIndex + 1] == 0x00, c[c.startIndex + 2] == 0x10,
              c[c.startIndex + 3] == 0x04
        else { throw KeyConfigError.malformed }
        let b = c.startIndex
        let suitesLength = Int(c[b + 68]) << 8 | Int(c[b + 69])
        guard suitesLength % 4 == 0, c.count == 70 + suitesLength else { throw KeyConfigError.malformed }
        let suites = stride(from: b + 70, to: c.endIndex, by: 4).map { Array(c[$0..<$0 + 4]) }
        guard suites.contains([0x00, 0x01, 0x00, 0x02]) else { throw KeyConfigError.malformed }
        return KeyConfig(keyID: c[b], publicKey: try P256.KeyAgreement.PublicKey(x963Representation: c[(b + 3)..<(b + 68)]))
    }

    /// 编成一把钥匙的 76 字节（带 2 字节长度前缀）。
    public var encoded: Data {
        var d = Data([0x00, 0x4A, keyID, 0x00, 0x10])
        d += publicKey.x963Representation
        d += Data([0x00, 0x04, 0x00, 0x01, 0x00, 0x02])
        return d
    }
}

enum KeyConfigError: Error {
    case malformed
}
