import Foundation
import Testing
@testable import SecretaryCore

/// 配对、连着、断开、停下、忘掉配对：晚到的结果不盖掉新的样子。数据是编的。
@MainActor
struct ReconnectTests {
    func paired(_ client: HeldClient) -> AppModel {
        AppModel(client: client, device: me, pairing: .made)
    }

    /// 配对内容不对、过期、码不对：配不上，说原因。配好了马上连，连上了叫发件箱送一轮。
    @Test func pairing() async throws {
        let fake = FakeSecretaryClient(deviceID: nil)
        let m = AppModel(client: fake, device: me, pairing: nil)
        var sends = 0
        m.onOnline = { sends += 1 }
        m.setActive(true)
        #expect(!m.isPaired && !m.isRunning)
        let now = Clock.nowMs
        await #expect(throws: SecretaryError.badInvite("这不是 local-helper 的配对内容。")) { try await m.pair(line: "https://example.com") }
        await #expect(throws: SecretaryError.badInvite("配对码过期了。在 Mac 上重新生成二维码再扫。")) {
            try await m.pair(line: FakeSecretaryClient.sampleInvite(nowMs: now - 16 * 60_000))
        }
        let line = FakeSecretaryClient.sampleInvite(nowMs: now)
        await #expect(throws: SecretaryError.self) { try await m.pair(line: line.replacingOccurrences(of: "3fa1-09bc-77de", with: "wrong")) }
        #expect(!m.isPaired)

        try await m.pair(line: line)
        #expect(m.isPaired && m.pairing?.deviceID.hasPrefix("dev_") == true)
        await eventually { sends == 1 }
        #expect(m.connection == .online && sends == 1)
        m.setActive(false)
    }

    #if os(macOS)
    /// Mac 版点一下就配好；后台没在跑，说没在跑。
    @Test func pairingHere() async throws {
        let fake = FakeSecretaryClient(deviceID: nil, options: .init(offline: true))
        let m = AppModel(client: fake, device: me, pairing: nil)
        await #expect(throws: SecretaryError.backendDown) { try await m.pairHere() }
        #expect(!m.isPaired)
        await fake.set(offline: false)
        try await m.pairHere()
        #expect(m.isPaired)
        m.setActive(false)
    }
    #endif

    /// 一直没断过（Mac 版开着就不关）：隔一阵也再说一次 hello、再送一轮。新换的网关钥匙从 hello 来，不然旧的删了就只能重新配对。
    @Test func aLoopThatNeverBreaksStillSaysHello() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(.ok) }
        await client.helloGate.open()
        var sends = 0
        m.onOnline = { sends += 1 }
        m.helloEvery = .milliseconds(1)
        m.setActive(true)
        await eventually { sends >= 3 }
        #expect(client.hellos.withLock { $0 } >= 3 && sends >= 3)
        m.setActive(false)
    }

    /// 连不上：说原因，自己再连；连上了接着送。
    @Test func comesBackByItself() async throws {
        let fake = FakeSecretaryClient(deviceID: "dev_test0000000000", options: .init(offline: true))
        let m = AppModel(client: fake, device: me, pairing: .made)
        var sends = 0
        m.onOnline = { sends += 1 }
        m.retryAfter = .milliseconds(5)
        m.setActive(true)
        await eventually { m.connection == .offline("连不上家里的 Mac，稍后再试。") }
        #expect(m.connection == .offline("连不上家里的 Mac，稍后再试。") && sends == 0)
        await fake.set(offline: false)
        await eventually { sends == 1 }
        #expect(m.connection == .online && sends == 1)
        m.setActive(false)
    }

    /// 点“现在连一次”：不等下一次了。没在用着的时候点了没用。
    @Test func reconnectDoesNotWait() async throws {
        let fake = FakeSecretaryClient(deviceID: "dev_test0000000000", options: .init(offline: true))
        let m = AppModel(client: fake, device: me, pairing: .made)
        m.reconnect()
        #expect(!m.isRunning)
        m.retryAfter = .seconds(600)
        m.setActive(true)
        await eventually { m.connection != .idle && m.connection != .connecting }
        await fake.set(offline: false)
        m.reconnect()
        await eventually { m.connection == .online }
        #expect(m.connection == .online)
        m.setActive(false)
    }

    /// Mac 只会别的版本的协议：说版本对不上，不送。
    @Test func anotherProtocolIsNotUsed() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(Hello(deviceID: "dev_0123456789abcdef", protocols: [2], serverVersion: "编的", serverTimeMs: 1)) }
        await client.helloGate.open()
        var sends = 0
        m.onOnline = { sends += 1 }
        m.setActive(true)
        let outdated = AppModel.Connection.offline(SecretaryError.outdated.message)
        await eventually { m.connection == outdated }
        #expect(m.connection == outdated && sends == 0)
        m.setActive(false)
    }

    // MARK: 停下以后才到的

    /// 停下以后，在路上的 hello 才答（出错也好、通了也好）：不写状态，也不送。
    @Test(arguments: [true, false]) func aStoppedLoopWritesNothing(ok: Bool) async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = ok ? .success(.ok) : .failure(SecretaryError.incomplete) }
        var sends = 0
        m.onOnline = { sends += 1 }
        m.setActive(true)
        await client.helloGate.arrived()
        try await m.forgetPairing()
        #expect(m.connection == .idle)
        await client.helloGate.open()
        for _ in 0..<50 { await Task.yield() }
        #expect(m.connection == .idle && sends == 0)
    }

    /// 忘掉配对：先停下，再删钥匙。没删成：接着连。删的时候又回到前台过，忘掉以后也停着。
    @Test func forgettingStopsTheLoopFirst() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(.ok) }
        await client.helloGate.open()
        m.setActive(true)
        await eventually { m.connection == .online }
        var running: Bool?
        client.forgetting.withLock { $0 = { @MainActor in running = m.isRunning } }
        client.forgetError.withLock { $0 = SecretaryError.backendDown }
        await #expect(throws: SecretaryError.backendDown) { try await m.forgetPairing() }
        #expect(running == false && m.isPaired && m.isRunning)

        client.forgetError.withLock { $0 = nil }
        client.forgetting.withLock { $0 = { @MainActor in m.setActive(true) } }
        try await m.forgetPairing()
        #expect(!m.isPaired && !m.isRunning && m.connection == .idle)
    }
}
