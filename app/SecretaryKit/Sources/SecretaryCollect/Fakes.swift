import Foundation
import SecretaryCore

// 假的数据源：测试用，数据全是编的。

/// 假的到访：测试往里推。
public actor FakeLocation: LocationSource {
    public nonisolated let events: AsyncStream<Visit>
    nonisolated let continuation: AsyncStream<Visit>.Continuation
    var auth: CollectAuth
    /// 系统正盯着到访。
    public private(set) var started = false
    /// 弹过几次权限框、停过几次。
    public private(set) var requests = 0, stops = 0

    public init(auth: CollectAuth = .allowed) {
        (events, continuation) = AsyncStream.makeStream()
        self.auth = auth
    }

    public func authorization() -> CollectAuth { auth }

    public func requestAuthorization() {
        requests += 1
        if auth == .notAsked { auth = .allowed }
    }

    public func start() { started = auth == .allowed || auth == .whileUsing }

    public func stop() {
        started = false
        stops += 1
    }

    public nonisolated func send(_ visit: Visit) {
        continuation.yield(visit)
    }
}

/// 假的麦克风权限。
public actor FakeMicrophone: MicrophoneSource {
    var auth: CollectAuth

    public init(auth: CollectAuth = .allowed) { self.auth = auth }

    public func authorization() -> CollectAuth { auth }

    public func requestAuthorization() -> Bool {
        if auth == .notAsked { auth = .allowed }
        return auth == .allowed
    }
}
