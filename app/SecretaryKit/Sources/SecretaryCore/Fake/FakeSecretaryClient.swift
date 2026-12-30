import Foundation

/// 假的 Mac：只会配对、hello、忘掉配对。测试用，不联网、不碰钥匙串。
public actor FakeSecretaryClient: SecretaryClient {
    public struct Options: Sendable {
        /// 连不上 Mac。
        public var offline: Bool
        /// 存着的钥匙读不出来的原因。
        public var keys: KeysProblem?

        public init(offline: Bool = false, keys: KeysProblem? = nil) {
            self.offline = offline
            self.keys = keys
        }
    }

    static let url = "https://mac.example.com/lh"
    static let local = "http://127.0.0.1:8091/lh"
    private var options: Options
    /// 现在配着的设备编号。
    private var current: String?
    private(set) var hellos = 0

    public init(deviceID: String?, options: Options = Options()) {
        current = deviceID
        self.options = options
    }

    /// 编的配对内容，15 分钟过期。
    public static func sampleInvite(nowMs: Int) -> String {
        """
        {"lh_pair":1,"url":"\(url)","local":"\(local)","code":"3fa1-09bc-77de",\
        "ohttp_keys":"AEoBABAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAABAAI=",\
        "exp_ms":\(nowMs + 900_000)}
        """
    }

    #if os(macOS)
    public func localInvite() async throws -> String {
        if options.offline { throw SecretaryError.backendDown }
        return Self.sampleInvite(nowMs: Clock.nowMs)
    }
    #endif

    public func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing {
        if let why = options.keys { throw SecretaryError.keysUnreadable(why) }
        if options.offline { throw SecretaryError.macUnreachable }
        guard invite.code.wholeMatch(of: /[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}/) != nil else {
            throw SecretaryError.api(status: 403, code: "bad_code", detail: "配对码不对、过期、用过或作废。")
        }
        let id = "dev_" + (0..<8).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
        current = id
        return pairing(id)
    }

    public func hello(_ device: DeviceInfo) async throws -> Hello {
        if let why = options.keys { throw SecretaryError.keysUnreadable(why) }
        if options.offline { throw SecretaryError.macUnreachable }
        guard let current else { throw SecretaryError.notPaired }
        hellos += 1
        return Hello(deviceID: current, protocols: [1], serverVersion: "0.1.0（假后台）", serverTimeMs: Clock.nowMs)
    }

    public func forget() async throws { current = nil }

    public func reopenKeys() async throws -> Pairing? {
        if let why = options.keys { throw SecretaryError.keysUnreadable(why) }
        return current.map(pairing)
    }

    public func setKeysAside() async throws -> Pairing? {
        if options.keys == nil { return current.map(pairing) }
        options.keys = nil
        current = nil
        return nil
    }

    private func pairing(_ id: String) -> Pairing {
        Pairing(deviceID: id, url: Self.url, local: Self.local, pairedMs: Clock.nowMs)
    }

    // MARK: - 测试拨的开关

    func set(keys: KeysProblem?) { options.keys = keys }
    func set(offline: Bool) { options.offline = offline }
}
