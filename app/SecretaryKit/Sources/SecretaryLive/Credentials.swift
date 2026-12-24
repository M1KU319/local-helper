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

/// 存配对信息和钥匙的地方：iPhone 用钥匙串，Mac 版和命令行用文件，测试用文件或内存。
public protocol CredentialStore: Sendable {
    /// 没配对是 nil。存着、却读不出来（系统不让读，内容坏了）抛错：不能当成没配对。
    func load() throws -> Identity?
    /// 换掉：断在哪一步，配对都还在，设备编号和签它的钥匙总是配套的。
    func save(_ identity: Identity) throws
    func delete() throws
    /// 读不出来的那份改名放到一边，不删。之后就是没配对。
    func setAside() throws
}

extension KeysProblem {
    /// `CredentialStore.load` 抛的错是哪一种。
    init(_ error: any Error) {
        switch error {
        case let e as KeychainError where e.status == errSecInteractionNotAllowed: self = .locked
        case is KeychainError, is CocoaError: self = .refused(error.localizedDescription)       // CocoaError：文件在，读不了
        default: self = .broken         // 读到了：JSON、签名钥匙、推送私钥有一样解不开
        }
    }
}

// MARK: - 钥匙串（iPhone）

/// iPhone 版用的钥匙串（2.3），一共三条。一律 `AfterFirstUnlockThisDeviceOnly`、不同步到 iCloud。
/// - `identity`，在主 App 自己的组：配对信息和签名钥匙。两样一条：设备编号和签它的钥匙总是配套的。
/// - `push`，在共享组（通知扩展要读）：推送私钥和 `push_keys`。共享组要签名的 Team 才有；模拟器上不用组。
/// - `erased`，也在共享组：彻底删了的消息、对话的编号，只有编号。通知扩展照它不写出删了以后才到的推送。
public struct KeychainCredentialStore: CredentialStore {
    let service = "secretary"
    let sharedGroup: String?
    let keychain: any Keychain

    public init(sharedGroup: String?) {
        self.init(sharedGroup: sharedGroup, keychain: SystemKeychain())
    }

    init(sharedGroup: String?, keychain: any Keychain) {
        self.sharedGroup = sharedGroup
        self.keychain = keychain
    }

    /// 这个 App（或它的通知扩展）的：共享组从 Info.plist 的 `LHSharedKeychainGroup` 来，模拟器上不用组。
    public static func forThisApp() -> KeychainCredentialStore {
        #if targetEnvironment(simulator)
        KeychainCredentialStore(sharedGroup: nil)
        #else
        KeychainCredentialStore(sharedGroup: Bundle.main.object(forInfoDictionaryKey: "LHSharedKeychainGroup") as? String)
        #endif
    }

    /// 主 App 自己的那一条。
    struct Own: Codable {
        var credentials: Credentials
        var signingKey: SigningKey.Stored
    }

    /// 共享组里的那一条。
    struct Shared: Codable {
        var pushKey: Data
        var macKeys: [PushKey]
    }

    static let own = "identity", shared = "push", erased = "erased"

    public func load() throws -> Identity? {
        guard let own = try get(Own.self, Self.own, group: nil) else { return nil }
        return Identity(credentials: own.credentials, signingKey: try SigningKey(own.signingKey),
                        pushKey: try pushSecrets()?.key)
    }

    /// 先写推送的那一条，最后写自己的：自己的那一条写成了才算配好对。断在中间，就还是没配对，再配一次。
    public func save(_ identity: Identity) throws {
        if let push = identity.pushKey {
            try put(Shared(pushKey: push.rawRepresentation, macKeys: identity.credentials.pushKeys), Self.shared, group: sharedGroup)
        }
        try put(Own(credentials: identity.credentials, signingKey: identity.signingKey.stored), Self.own, group: nil)
    }

    /// 坏了放到一边的也删。先删自己的那一条：断在中间就是没配对，剩下的推送那一条下次配对时换掉。
    public func delete() throws {
        for (account, group) in [(Self.own, nil), (Self.shared, sharedGroup), (Self.aside(Self.own), nil), (Self.aside(Self.shared), sharedGroup),
                                 (Self.erased, sharedGroup)] {
            try check(keychain.delete(query(account, group: group)), orMissing: true)
        }
    }

    public func setAside() throws {
        for (account, group) in [(Self.own, nil), (Self.shared, sharedGroup)] {
            try check(keychain.delete(query(Self.aside(account), group: group)), orMissing: true)
            try check(keychain.update(query(account, group: group), [kSecAttrAccount as String: Self.aside(account)]), orMissing: true)
        }
    }

    private static func aside(_ account: String) -> String { account + ".broken" }

    /// 通知扩展读的：推送私钥和 Mac 的推送发件公钥。
    public func pushSecrets() throws -> (key: P256.KeyAgreement.PrivateKey, macKeys: [PushKey])? {
        guard let shared = try get(Shared.self, Self.shared, group: sharedGroup) else { return nil }
        return (try P256.KeyAgreement.PrivateKey(rawRepresentation: shared.pushKey), shared.macKeys)
    }

    /// 彻底删了的消息、对话的编号：整个换成这些。
    public func share(erased ids: Set<String>) throws { try put(ids, Self.erased, group: sharedGroup) }

    /// 通知扩展读的。
    public func erasedIDs() throws -> Set<String> { try get(Set<String>.self, Self.erased, group: sharedGroup) ?? [] }

    private func query(_ account: String, group: String?) -> [String: Any] {
        var q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrSynchronizable as String: false,
        ]
        if let group { q[kSecAttrAccessGroup as String] = group }
        return q
    }

    /// 有就原地换掉，没有才新加：没有哪一刻是删了还没写上的。
    private func put(_ value: some Encodable, _ account: String, group: String?) throws {
        let q = query(account, group: group), data = try JSONEncoder().encode(value)
        let status = keychain.update(q, [kSecValueData as String: data])
        guard status == errSecItemNotFound else { return try check(status) }
        try check(keychain.add(q.merging([kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
                                          kSecValueData as String: data]) { $1 }))
    }

    private func get<T: Decodable>(_ type: T.Type, _ account: String, group: String?) throws -> T? {
        let (status, data) = keychain.read(query(account, group: group).merging([kSecReturnData as String: true,
                                                                                kSecMatchLimit as String: kSecMatchLimitOne]) { $1 })
        if status == errSecItemNotFound { return nil }
        try check(status)
        return try JSONDecoder().decode(type, from: data ?? Data())
    }

    private func check(_ status: OSStatus, orMissing: Bool = false) throws {
        guard status == errSecSuccess || (orMissing && status == errSecItemNotFound) else { throw KeychainError(status: status) }
    }
}

public struct KeychainError: LocalizedError {
    public let status: OSStatus
    public var errorDescription: String? { "钥匙串出错 \(status)" }
}

/// 钥匙串的四个调用。真的是 `SystemKeychain`；测试用内存里的，能停在任何一步、能读不出来。
protocol Keychain: Sendable {
    func read(_ query: [String: Any]) -> (OSStatus, Data?)
    func add(_ item: [String: Any]) -> OSStatus
    func update(_ query: [String: Any], _ changes: [String: Any]) -> OSStatus
    func delete(_ query: [String: Any]) -> OSStatus
}

struct SystemKeychain: Keychain {
    func read(_ query: [String: Any]) -> (OSStatus, Data?) {
        var out: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &out)
        return (status, out as? Data)
    }

    func add(_ item: [String: Any]) -> OSStatus { SecItemAdd(item as CFDictionary, nil) }
    func update(_ query: [String: Any], _ changes: [String: Any]) -> OSStatus { SecItemUpdate(query as CFDictionary, changes as CFDictionary) }
    func delete(_ query: [String: Any]) -> OSStatus { SecItemDelete(query as CFDictionary) }
}

// MARK: - 文件（Mac 版、命令行、测试）

/// 存在一个 JSON 文件里，文件权限 600。Mac 版和命令行用：Mac 的钥匙串要么要 Team，要么认的是这一次编出来的签名，重新编一版就读不到。
/// 签名钥匙照样在 Secure Enclave 里，文件里只有它的 `dataRepresentation`：只有这台 Mac 解得开，拷走没用。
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
        guard let data = try JSONFile.read(url) else { return nil }
        let s = try JSONDecoder().decode(Stored.self, from: data)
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

    public func delete() throws { try JSONFile.remove([url, JSONFile.broken(url)]) }

    public func setAside() throws { try JSONFile.setAside(url) }
}

/// 只在内存里（测试用）。
public final class MemoryCredentialStore: CredentialStore, @unchecked Sendable {
    private let lock = NSLock()
    private var identity: Identity?

    public init() {}

    public func load() throws -> Identity? { lock.withLock { identity } }
    public func save(_ identity: Identity) throws { lock.withLock { self.identity = identity } }
    public func delete() throws { lock.withLock { identity = nil } }
    public func setAside() throws { try delete() }
}
