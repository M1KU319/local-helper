import CryptoKit
import Foundation
import ObliviousX
import SecretaryCore

// MARK: - 设备签名钥匙

/// 设备签名钥匙。真机和 Mac 一律在 Secure Enclave 里；模拟器没有 Secure Enclave，只有模拟器用软件钥匙。
public enum SigningKey: Sendable {
    case secureEnclave(SecureEnclave.P256.Signing.PrivateKey)
    case software(P256.Signing.PrivateKey)

    /// 新生成一把。Secure Enclave 钥匙不要求 Face ID（2.3）。
    public static func generate() throws -> SigningKey {
        #if targetEnvironment(simulator)
        return .software(P256.Signing.PrivateKey())
        #else
        var error: Unmanaged<CFError>?
        guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
                                                           .privateKeyUsage, &error)
        else { throw error!.takeRetainedValue() as Error }
        return .secureEnclave(try SecureEnclave.P256.Signing.PrivateKey(accessControl: access))
        #endif
    }

    public var publicKey: P256.Signing.PublicKey {
        switch self {
        case .secureEnclave(let k): k.publicKey
        case .software(let k): k.publicKey
        }
    }

    /// ECDSA P-256 + SHA-256，r‖s 各 32 字节（不是 DER）。
    public func sign(_ message: Data) throws -> Data {
        switch self {
        case .secureEnclave(let k): try k.signature(for: message).rawRepresentation
        case .software(let k): try k.signature(for: message).rawRepresentation
        }
    }

    /// 存起来的样子：Secure Enclave 钥匙只存它的 `dataRepresentation`（只有这台设备的 Secure Enclave 能用）。
    public struct Stored: Codable, Sendable, Hashable {
        public var kind: String
        public var data: Data
    }

    public var stored: Stored {
        switch self {
        case .secureEnclave(let k): Stored(kind: "secure_enclave", data: k.dataRepresentation)
        case .software(let k): Stored(kind: "software", data: k.rawRepresentation)
        }
    }

    public init(_ stored: Stored) throws {
        switch stored.kind {
        case "secure_enclave": self = .secureEnclave(try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: stored.data))
        case "software": self = .software(try P256.Signing.PrivateKey(rawRepresentation: stored.data))
        default: throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "不认识的签名钥匙：\(stored.kind)"))
        }
    }
}

// MARK: - 签名头（1.2）

/// 外层的三个签名头和被签的底稿。
public struct SignedHeaders: Sendable, Hashable {
    public var contentDigest: String
    public var signatureInput: String
    public var signature: String
    public var base: String

    /// `keyID`：设备编号，配对请求写 `pair`。`created`：Unix 秒（本机时间加时差，向下取整）。
    public static func make(body: Data, keyID: String, created: Int, key: SigningKey) throws -> SignedHeaders {
        let digest = "sha-256=:\(Data(SHA256.hash(data: body)).base64EncodedString()):"
        let params = #"("@method" "@path" "content-digest");created=\#(created);keyid="\#(keyID)";alg="ecdsa-p256-sha256";tag="lh-1""#
        let base = self.base(contentDigest: digest, signatureParams: params)
        let signature = try key.sign(Data(base.utf8))
        return SignedHeaders(contentDigest: digest, signatureInput: "lh=" + params,
                             signature: "lh=:\(signature.base64EncodedString()):", base: base)
    }

    /// 四行底稿：每行后面 `\n`，第四行后面没有。
    public static func base(contentDigest: String, signatureParams: String) -> String {
        """
        "@method": POST
        "@path": /lh
        "content-digest": \(contentDigest)
        "@signature-params": \(signatureParams)
        """
    }
}

// MARK: - 请求（1.3）和回答（1.4）

/// 封好的一个请求：外层正文，和留着解回答的 HPKE 上下文。
public struct SealedRequest: Sendable {
    public var body: Data
    public var sender: HPKE.Sender

    /// 明文加密给 Mac 的网关公钥，只发一块：`前 72 字节 ‖ 00 ‖ Seal(aad = "final", 明文)`。
    public static func seal(_ plaintext: Data, to gateway: KeyConfig) throws -> SealedRequest {
        var request = try OHTTPEncapsulation.StreamingRequest(keyID: gateway.keyID, publicKey: gateway.publicKey,
                                                             ciphersuite: Wire.suite, mediaType: Wire.requestLabel)
        let sealed = try request.encapsulate(content: plaintext, final: true)
        return SealedRequest(body: request.header + Data([0x00]) + sealed, sender: request.sender)
    }

    /// 回答方向的 `Export` 结果（对拍用）。
    public var exportSecret: Data {
        get throws {
            try sender.exportSecret(context: Data(Wire.responseLabel.utf8), outputByteCount: 32)
                .withUnsafeBytes { Data($0) }
        }
    }
}

/// 一块块解回答（用库的 `StreamingResponseDecapsulator`）。第一块要把 `response_nonce` 接在前面。
struct ResponseOpener {
    private var decapsulator: OHTTPEncapsulation.StreamingResponseDecapsulator
    private var nonce: Data?

    init(sender: HPKE.Sender, nonce: Data) {
        decapsulator = .init(mediaType: Wire.responseLabel, context: sender, ciphersuite: Wire.suite)
        self.nonce = nonce
    }

    /// 解不开（块被换了顺序、拼进了别的回答、被改过）就抛 `badResponse`：整条作废。
    mutating func open(_ ciphertext: Data, final: Bool) throws -> Data {
        let input = (nonce ?? Data()) + ciphertext
        nonce = nil
        do {
            return try decapsulator.decapsulate(input, final: final) ?? Data()
        } catch {
            throw SecretaryError.badResponse
        }
    }
}

/// 按 1.4 从导出的 secret 自己派生回答的钥匙（对拍 Python 的向量用：CryptoKit 不能指定临时钥匙）。
public struct ResponseKeys: Sendable {
    public let key: SymmetricKey
    public let nonce: Data

    public init(secret: Data, enc: Data, responseNonce: Data) {
        let prk = HKDF<SHA256>.extract(inputKeyMaterial: SymmetricKey(data: secret), salt: enc + responseNonce)
        key = HKDF<SHA256>.expand(pseudoRandomKey: prk, info: Data("key".utf8), outputByteCount: 32)
        nonce = HKDF<SHA256>.expand(pseudoRandomKey: prk, info: Data("nonce".utf8), outputByteCount: 12)
            .withUnsafeBytes { Data($0) }
    }

    /// 第 `index` 块（从 0 数）：nonce = aead_nonce XOR index（12 字节大端）；最后一块 aad = "final"。
    public func open(_ ciphertext: Data, index: UInt64, final: Bool) throws -> Data {
        var n = nonce
        for i in 0..<8 {
            n[n.startIndex + 4 + i] ^= UInt8((index >> (8 * UInt64(7 - i))) & 0xFF)
        }
        let box = try AES.GCM.SealedBox(combined: n + ciphertext)
        return try AES.GCM.open(box, using: key, authenticating: final ? Data("final".utf8) : Data())
    }
}

// MARK: - 推送（4.2、4.3）

/// 推送解开后的明文。
public struct PushMessage: Codable, Sendable, Hashable {
    public var v: Int
    public var type: String
    public var conversationID: String
    public var messageID: String
    public var title: String
    public var body: String
    public var tMs: Int

    enum CodingKeys: String, CodingKey {
        case v, type, title, body
        case conversationID = "conversation_id"
        case messageID = "message_id"
        case tMs = "t_ms"
    }
}

public enum PushBox {
    /// HPKE auth 模式解开一条推送：收件人是这台 iPhone 的推送私钥，发件人是 Mac 编号 `k` 的推送发件公钥。
    public static func open(enc: Data, ciphertext: Data, pushKey: P256.KeyAgreement.PrivateKey,
                            sender: P256.KeyAgreement.PublicKey) throws -> Data {
        var recipient = try HPKE.Recipient(privateKey: pushKey, ciphersuite: Wire.suite, info: Wire.pushInfo,
                                           encapsulatedKey: enc, authenticatedBy: sender)
        return try recipient.open(ciphertext)
    }

    /// 通知里的 `userInfo["lh"]`：`{"v":1,"k":1,"e":"<enc>","c":"<密文>"}`。`macKeys` 里没有编号 `k` 就解不开。
    public static func open(_ lh: [AnyHashable: Any], pushKey: P256.KeyAgreement.PrivateKey,
                            macKeys: [PushKey]) throws -> PushMessage {
        guard let k = lh["k"] as? Int, let e = (lh["e"] as? String).flatMap({ Data(base64Encoded: $0) }),
              let c = (lh["c"] as? String).flatMap({ Data(base64Encoded: $0) }),
              let pub = macKeys.first(where: { $0.k == k }).flatMap({ Data(base64Encoded: $0.pub) })
        else { throw SecretaryError.badResponse }
        let plaintext = try open(enc: e, ciphertext: c, pushKey: pushKey,
                                 sender: try P256.KeyAgreement.PublicKey(x963Representation: pub))
        return try JSONDecoder().decode(PushMessage.self, from: plaintext)
    }
}

extension PushMessage {
    /// 通知上写的。说的那条消息、那个对话已经彻底删了（删了以后才到的）：不写原来的字。
    public func shown(erased: Set<String>) -> (title: String, body: String) {
        erased.contains(messageID) || erased.contains(conversationID) ? ("秘书", "这条已经删了") : (title, body)
    }
}
