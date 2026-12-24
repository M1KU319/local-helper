import Foundation
import Testing
@testable import SecretaryCore

/// 配对的钥匙读不出来是第三种状态：不是没配对，能读了自己接着用，他点了才重新配。数据是编的。
@MainActor
struct KeysStateTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func fake(_ problem: KeysProblem) -> FakeSecretaryClient {
        var options = FakeSecretaryClient.Options.instant
        options.keys = problem
        return .demo(device: me, deviceID: "dev_test0000000000", options: options)
    }

    /// 重启后第一次解锁以前在后台启动：解锁以后（还在后台）读出来，不开始同步；回到前台才同步。中间拿到的推送令牌补送。
    @Test func unlockedInTheBackgroundThenOpened() async throws {
        let mac = fake(.locked)
        let m = AppModel(client: mac, device: me, store: nil, pairing: nil, keysProblem: .locked)
        try await m.registerPush(token: Data([0xAB]), env: "sandbox")
        await m.reopen()
        #expect(!m.isPaired && m.keysProblem == .locked && !m.keysStuck)

        await mac.set(keys: nil)
        await m.reopen()
        #expect(m.pairing?.deviceID == "dev_test0000000000" && m.keysProblem == nil)
        #expect(m.connection == .idle)
        #expect(await mac.pushToken == "ab")
        m.setActive(true)
        await eventually { m.connection == .online }
        #expect(m.connection == .online)
        m.setActive(false)
    }

    /// 一直到回到前台才读得出来：自己接着用，不用他点。
    @Test func readableOnReturningToTheFront() async throws {
        let mac = fake(.locked)
        let m = AppModel(client: mac, device: me, store: nil, pairing: nil, keysProblem: .locked)
        await mac.set(keys: nil)
        m.setActive(true)
        await eventually { m.connection == .online }
        #expect(m.isPaired && m.connection == .online)
        m.setActive(false)
    }

    /// 在他眼前还是读不出来：才给“重新配对”。没点以前配不了；点了、配好了，没送到的话还在。
    @Test func brokenInFrontOfHim() async throws {
        let store = tempStore()
        let writing = AppModel(client: HeldClient(), device: me, store: store, pairing: nil)
        writing.send("带两盒牛奶", in: c)

        let m = AppModel(client: fake(.broken), device: me, store: store, pairing: nil, keysProblem: .broken)
        #expect(!m.keysStuck)
        m.setActive(true)
        await eventually { m.keysStuck }
        #expect(m.keysStuck && m.keysProblem == .broken && !m.isPaired && m.connection == .idle)
        let invite = FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs)
        await #expect(throws: SecretaryError.keysUnreadable(.broken)) { try await m.pair(line: invite) }
        #expect(m.keysProblem == .broken)

        try await m.setKeysAside()
        #expect(m.keysProblem == nil && !m.keysStuck && !m.isPaired)
        #expect(m.cache.undelivered.map(\.text) == ["带两盒牛奶"])
        try await m.pair(line: invite)
        #expect(m.isPaired && m.cache.undelivered.map(\.text) == ["带两盒牛奶"])
        m.setActive(false)
    }

    /// 再读一次的结果晚到：他已经点了“重新配对”，晚到的“读不出来”不算。
    @Test func lateFailureDoesNotComeBack() async throws {
        let client = HeldClient()
        let m = AppModel(client: client, device: me, store: nil, pairing: nil, keysProblem: .broken)
        let late = Task { await m.reopen() }
        await client.gate.arrived()
        try await m.setKeysAside()
        await client.gate.open()
        await late.value
        #expect(m.keysProblem == nil && !m.keysStuck)
    }
}
