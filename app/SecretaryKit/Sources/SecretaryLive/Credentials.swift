import CryptoKit
import Foundation
import SecretaryCore
import Security

/// 配对后本机要记住的（2.3）。
public struct Credentials: Codable, Sendable, Hashable {
    public var deviceID: String
    /// 从外面连的地址（iPhone 真机用）。
    public var url: String
    /// 连本机的地址（Mac 版、命令行、模拟器用）。
    public var local: String
    /// Mac 所有在用的网关公钥，`application/ohttp-keys` 的字节；用第一把。
    public var ohttpKeys: Data
    /// Mac 所有在用的推送发件公钥，最新的在前。
    public var pushKeys: [PushKey]
    /// 时差：Mac 的时间减本机的时间（毫秒）。只从 hello 和配对的回答里算。
    public var clockOffsetMs: Int
    public var pairedMs: Int

    public var pairing: Pairing { Pairing(deviceID: deviceID, url: url, local: local, pairedMs: pairedMs) }
}

/// 一台设备的全部：配对信息、签名钥匙、推送私钥（只有 iPhone 有）。
public struct Identity: Sendable {
    public var credentials: Credentials
    public var signingKey: SigningKey
    public var pushKey: P256.KeyAgreement.PrivateKey?
}

/// 存配对信息和钥匙的地方：App 用钥匙串，命令行和测试用文件或内存。
public protocol CredentialStore: Sendable {
    func load() throws -> Identity?
    func save(_ identity: Identity) throws
    func delete() throws
}

// MARK: - 钥匙串（App）

/// App 用的钥匙串（2.3）。项一律 `AfterFirstUnlockThisDeviceOnly`、不同步到 iCloud。
/// - 主 App 自己的组：配对信息、签名钥匙。
/// - 共享组（通知扩展要读）：推送私钥、`push_keys`。共享组要签名的 Team 才有；模拟器上不用组。
/// - Mac 加 `kSecUseDataProtectionKeychain`（也要 Team 才能用）。
public struct KeychainCredentialStore: CredentialStore {
    let service = "secretary"
    let sharedGroup: String?

    public init(sharedGroup: String?) {
        self.sharedGroup = sharedGroup
    }

    /// 这个 App（或它的通知扩展）的：共享组从 Info.plist 的 `LHSharedKeychainGroup` 来，模拟器上不用组。
    public static func forThisApp() -> KeychainCredentialStore {
        #if targetEnvironment(simulator) || os(macOS)
        KeychainCredentialStore(sharedGroup: nil)
        #else
        KeychainCredentialStore(sharedGroup: Bundle.main.object(forInfoDictionaryKey: "LHSharedKeychainGroup") as? String)
        #endif
    }

    public func load() throws -> Identity? {
        guard let credentials = try get("credentials", group: nil), let signing = try get("signing-key", group: nil)
        else { return nil }
        let decoder = JSONDecoder()
        return Identity(credentials: try decoder.decode(Credentials.self, from: credentials),
                        signingKey: try SigningKey(decoder.decode(SigningKey.Stored.self, from: signing)),
                        pushKey: try get("push-key", group: sharedGroup).map { try .init(rawRepresentation: $0) })
    }

    public func save(_ identity: Identity) throws {
        let encoder = JSONEncoder()
        try put("credentials", try encoder.encode(identity.credentials), group: nil)
        try put("signing-key", try encoder.encode(identity.signingKey.stored), group: nil)
        if let push = identity.pushKey {
            try put("push-key", push.rawRepresentation, group: sharedGroup)
            try put("push-keys", try encoder.encode(identity.credentials.pushKeys), group: sharedGroup)
        }
    }

    public func delete() throws {
        for (account, group) in [("credentials", nil), ("signing-key", nil), ("push-key", sharedGroup),
                                 ("push-keys", sharedGroup)] {
            let status = SecItemDelete(query(account, group: group) as CFDictionary)
            guard status == errSecSuccess || status == errSecItemNotFound else { throw KeychainError(status: status) }
        }
    }

    /// 通知扩展读的：推送私钥和 Mac 的推送发件公钥。
    public func pushSecrets() throws -> (key: P256.KeyAgreement.PrivateKey, macKeys: [PushKey])? {
        guard let key = try get("push-key", group: sharedGroup), let keys = try get("push-keys", group: sharedGroup)
        else { return nil }
        return (try P256.KeyAgreement.PrivateKey(rawRepresentation: key), try JSONDecoder().decode([PushKey].self, from: keys))
    }

    private func query(_ account: String, group: String?) -> [String: Any] {
        var q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrSynchronizable as String: false,
        ]
        #if os(macOS)
        q[kSecUseDataProtectionKeychain as String] = true
        #endif
        if let group { q[kSecAttrAccessGroup as String] = group }
        return q
    }

    private func put(_ account: String, _ data: Data, group: String?) throws {
        SecItemDelete(query(account, group: group) as CFDictionary)
        var q = query(account, group: group)
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        q[kSecValueData as String] = data
        let status = SecItemAdd(q as CFDictionary, nil)
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    private func get(_ account: String, group: String?) throws -> Data? {
        var q = query(account, group: group)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &out)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
        return out as? Data
    }
}

public struct KeychainError: Error, CustomStringConvertible {
    public let status: OSStatus
    public var description: String { "钥匙串出错（\(status)）" }
}

// MARK: - 文件（命令行、测试）

/// 存在一个 JSON 文件里，文件权限 600。命令行工具用：它没有钥匙串的权限。签名钥匙照样在 Secure Enclave 里，文件里只有它的 `dataRepresentation`。
public struct FileCredentialStore: CredentialStore {
    public let url: URL

    public init(url: URL) {
        self.url = url
    }

    struct Stored: Codable {
        var credentials: Credentials
        var signingKey: SigningKey.Stored
        var pushKey: Data?
    }

    public func load() throws -> Identity? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        let s = try JSONDecoder().decode(Stored.self, from: Data(contentsOf: url))
        return Identity(credentials: s.credentials, signingKey: try SigningKey(s.signingKey),
                        pushKey: try s.pushKey.map { try .init(rawRepresentation: $0) })
    }

    public func save(_ identity: Identity) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let data = try JSONEncoder().encode(Stored(credentials: identity.credentials,
                                                   signingKey: identity.signingKey.stored,
                                                   pushKey: identity.pushKey?.rawRepresentation))
        try data.write(to: url, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }

    public func delete() throws {
        if FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }
}

/// 只在内存里（测试用）。
public final class MemoryCredentialStore: CredentialStore, @unchecked Sendable {
    private let lock = NSLock()
    private var identity: Identity?

    public init() {}

    public func load() throws -> Identity? { lock.withLock { identity } }
    public func save(_ identity: Identity) throws { lock.withLock { self.identity = identity } }
    public func delete() throws { lock.withLock { identity = nil } }
}
