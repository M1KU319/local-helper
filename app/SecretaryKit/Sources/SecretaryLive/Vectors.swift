import CryptoKit
import Foundation
import SecretaryCore

/// `tests/vectors/lh1-swift.json`（1.8）：Swift 这边封好、签好的几条请求，给 pytest 走入口的全部检查、解密、比对。
public enum SwiftVectors {
    /// 向量里这台设备的编号。
    public static let deviceID = "dev_5a1f0c0de0000001"
    /// 向量里所有请求的 `created`（pytest 把入口的时钟固定在这里）。
    public static let created = 1_796_817_600

    struct File: Encodable {
        struct Device: Encodable {
            var deviceID: String
            var signPublicKey: String
            enum CodingKeys: String, CodingKey {
                case deviceID = "device_id"
                case signPublicKey = "sign_public_key"
            }
        }

        struct Request: Encodable {
            var envelope, plaintext, body: String
            var headers: [String: String]
            var signatureBase, exportSecret: String
            enum CodingKeys: String, CodingKey {
                case envelope, plaintext, body, headers
                case signatureBase = "signature_base"
                case exportSecret = "export_secret"
            }
        }

        var device: Device
        var requests: [Request]
    }

    /// 一条手写的记录，照 docs/protocol.md 第 3 节。
    static func note(_ text: String) -> Data {
        let id = "0b8d2f4a-6c1e-4a3b-9d5f-7e2a4c6b8d0f"
        return Data(#"{"ext_id":"\#(id)","kind":"owner.note","payload":{"text":"\#(text)"},"source":"iphone:manual","t_captured_ms":1796817600000,"t_event_ms":1796817600000,"tz_offset_min":0}"#.utf8)
    }

    /// 三条：`POST /v1/batches`（中文）、`POST /v1/hello`、补齐前正好 1024 字节的一条。
    /// `gatewayKeys` 是 `lh1-python.json` 里网关的 `key_config`。签名用软件钥匙（Secure Enclave 的私钥导不出来）。
    public static func make(gatewayKeys: Data, signing: P256.Signing.PrivateKey = .init()) throws -> Data {
        let gateway = try KeyConfig.parseList(gatewayKeys)[0]
        func batch(_ text: String) -> Envelope { Envelope(method: "POST", path: "/v1/batches", json: BatchBody.json([note(text)])) }
        // 第三条：字数凑到信封正好 1024 字节。
        let exact = batch(String(repeating: "a", count: Wire.requestBlock - batch("").json.count))
        precondition(exact.json.count == Wire.requestBlock)
        let envelopes = [
            batch("林晓雨要的预算表，周三下午改到第三页"),
            try Envelope(method: "POST", path: "/v1/hello", body: HelloBody(appVersion: "0.1.0", osVersion: "26.0")),
            exact,
        ]

        let key = SigningKey.software(signing)
        let requests = try envelopes.map { envelope in
            let sealed = try SealedRequest.seal(envelope.plaintext, to: gateway)
            let headers = try SignedHeaders.make(body: sealed.body, keyID: deviceID, created: created, key: key)
            return File.Request(envelope: String(decoding: envelope.json, as: UTF8.self),
                                plaintext: envelope.plaintext.hex,
                                body: sealed.body.hex,
                                headers: ["content-type": Wire.requestContentType,
                                          "content-digest": headers.contentDigest,
                                          "signature-input": headers.signatureInput,
                                          "signature": headers.signature],
                                signatureBase: headers.base, exportSecret: try sealed.exportSecret.hex)
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return try encoder.encode(File(device: .init(deviceID: deviceID, signPublicKey: signing.publicKey.x963Representation.hex),
                                       requests: requests)) + Data("\n".utf8)
    }
}

extension Data {
    /// 小写十六进制。
    public var hex: String { map { String(format: "%02x", $0) }.joined() }

    /// 从十六进制读回来。
    public init?(hex: String) {
        guard hex.count % 2 == 0 else { return nil }
        var d = Data(capacity: hex.count / 2)
        var i = hex.startIndex
        while i < hex.endIndex {
            let j = hex.index(i, offsetBy: 2)
            guard let b = UInt8(hex[i..<j], radix: 16) else { return nil }
            d.append(b)
            i = j
        }
        self = d
    }
}
