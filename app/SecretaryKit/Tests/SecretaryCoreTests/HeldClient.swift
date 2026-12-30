import Foundation
import Synchronization
@testable import SecretaryCore

let me = DeviceInfo(name: "测试用 iPhone", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")

/// 等到成立，最多 5 秒（之后由调用的地方自己断言）。
@MainActor
func eventually(_ condition: () -> Bool) async {
    let deadline = ContinuousClock.now + .seconds(5)
    while !condition(), ContinuousClock.now < deadline {
        try? await Task.sleep(for: .milliseconds(10))
    }
}

/// 一道门：请求走到这里停住，等测试放行。
actor Gate {
    private var held: [CheckedContinuation<Void, Never>] = []
    private var watchers: [CheckedContinuation<Void, Never>] = []
    private var arrivals = 0
    private var isOpen = false

    func pass() async {
        arrivals += 1
        watchers.forEach { $0.resume() }
        watchers = []
        if !isOpen { await withCheckedContinuation { held.append($0) } }
    }

    /// 等到有请求停在门口。
    func arrived() async {
        if arrivals == 0 { await withCheckedContinuation { watchers.append($0) } }
    }

    func open() {
        isOpen = true
        held.forEach { $0.resume() }
        held = []
    }
}

/// 回答停在半路的后台：hello、再读一次钥匙都先在门口停住，测试放行以后才答。
final class HeldClient: SecretaryClient {
    /// 再读一次钥匙停在这里。
    let gate = Gate()
    /// hello 停在这里，放行以后回 `hello` 里的（没给就是连不上）。
    let helloGate = Gate()
    let hello = Mutex<Result<Hello, any Error>>(.failure(SecretaryError.macUnreachable))
    /// 说过几次 hello。
    let hellos = Mutex(0)
    /// 忘掉配对出这个错；`forgetting` 是忘的时候还要做的（等的时候又发生了别的事）。
    let forgetError = Mutex<(any Error)?>(nil)
    let forgetting = Mutex<(@Sendable () async -> Void)?>(nil)

    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing { .made }
    func localInvite() async throws -> String { fatalError() }
    func hello(_ device: DeviceInfo) async throws -> Hello {
        hellos.withLock { $0 += 1 }
        await helloGate.pass()
        return try hello.withLock { $0 }.get()
    }
    func forget() async throws {
        await forgetting.withLock { $0 }?()
        if let error = forgetError.withLock({ $0 }) { throw error }
    }
    /// 停在半路，放行以后还是读不出来。
    func reopenKeys() async throws -> Pairing? { await gate.pass(); throw SecretaryError.keysUnreadable(.broken) }
    func setKeysAside() async throws -> Pairing? { nil }
}

extension Pairing {
    /// 编的一份配对。
    static let made = Pairing(deviceID: "dev_0123456789abcdef", url: "https://s.example.org/lh", local: "http://mac.test/lh", pairedMs: 1)
}

extension Hello {
    static let ok = Hello(deviceID: "dev_0123456789abcdef", protocols: [1], serverVersion: "编的", serverTimeMs: 1)
}
