import Foundation
import Testing
@testable import SecretaryCore

/// 配对的钥匙读不出来是第三种状态：不是没配对，能读了自己接着用，你点了才重新配。数据是编的。
@MainActor
struct KeysStateTests {
    func fake(_ problem: KeysProblem) -> FakeSecretaryClient {
        FakeSecretaryClient(deviceID: "dev_test0000000000", options: .init(keys: problem))
    }

    /// 重启后第一次解锁以前在后台启动：解锁以后（还在后台）读出来，不开始连；回到前台才连。
    @Test func unlockedInTheBackgroundThenOpened() async throws {
        let mac = fake(.locked)
        let m = AppModel(client: mac, device: me, pairing: nil, keysProblem: .locked)
        await m.reopen()
        #expect(!m.isPaired && m.keysProblem == .locked && !m.keysStuck)

        await mac.set(keys: nil)
        await m.reopen()
        #expect(m.pairing?.deviceID == "dev_test0000000000" && m.keysProblem == nil)
        #expect(m.connection == .idle && !m.isRunning)
        m.setActive(true)
        await eventually { m.connection == .online }
        #expect(m.connection == .online)
        m.setActive(false)
    }

    /// 一直到回到前台才读得出来：自己接着用，不用你点。
    @Test func readableOnReturningToTheFront() async throws {
        let mac = fake(.locked)
        let m = AppModel(client: mac, device: me, pairing: nil, keysProblem: .locked)
        await mac.set(keys: nil)
        m.setActive(true)
        await eventually { m.connection == .online }
        #expect(m.isPaired && m.connection == .online)
        m.setActive(false)
    }

    /// 在你眼前还是读不出来：才给“重新配对”。没点以前配不了；点了才配得上。
    @Test func brokenInFrontOfYou() async throws {
        let m = AppModel(client: fake(.broken), device: me, pairing: nil, keysProblem: .broken)
        #expect(!m.keysStuck)
        m.setActive(true)
        await eventually { m.keysStuck }
        #expect(m.keysStuck && m.keysProblem == .broken && !m.isPaired && m.connection == .idle)
        let invite = FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs)
        await #expect(throws: SecretaryError.keysUnreadable(.broken)) { try await m.pair(line: invite) }
        #expect(m.keysProblem == .broken)

        try await m.setKeysAside()
        #expect(m.keysProblem == nil && !m.keysStuck && !m.isPaired)
        try await m.pair(line: invite)
        #expect(m.isPaired)
        m.setActive(false)
    }

    /// 再读一次的结果晚到：你已经点了“重新配对”，晚到的“读不出来”不算。
    @Test func lateFailureDoesNotComeBack() async throws {
        let client = HeldClient()
        let m = AppModel(client: client, device: me, pairing: nil, keysProblem: .broken)
        let late = Task { await m.reopen() }
        await client.gate.arrived()
        try await m.setKeysAside()
        await client.gate.open()
        await late.value
        #expect(m.keysProblem == nil && !m.keysStuck)
    }
}
