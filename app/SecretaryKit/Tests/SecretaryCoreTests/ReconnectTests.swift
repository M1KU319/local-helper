import Foundation
import Testing
@testable import SecretaryCore

/// 断开、停下、忘掉配对、重发：晚到的结果不盖掉新的样子，没送成的留着。数据是编的。
@MainActor
struct ReconnectTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func paired(_ client: HeldClient) -> AppModel {
        AppModel(client: client, device: me, store: nil, pairing: .made)
    }

    // MARK: 送没送到

    /// 断在“收下了”之前：送没送到说不准，这样说；Mac 说不收的才是没发出去。
    @Test(arguments: [
        (SecretaryError.incomplete, "连接断了。不知道送到没有，点重发不会发两遍。"),
        (.macUnreachable, "连不上家里的 Mac，稍后再试。不知道送到没有，点重发不会发两遍。"),
        (.rejected, "被 Mac 拒了，这台设备可能已被吊销。不知道送到没有，点重发不会发两遍。"),
        (.badResponse, "Mac 的回答解不开。不知道送到没有，点重发不会发两遍。"),
        (.api(status: 500, code: "internal", detail: "编的", turn: nil), "Mac 那边出错了。不知道送到没有，点重发不会发两遍。"),
        (.api(status: 429, code: "busy", detail: "编的", turn: nil), "没发出去：同时在跑的回答太多，等一轮结束再发。"),
        (.offline, "没发出去：没有网络。"),
        (.notPaired, "没发出去：还没和 Mac 配对。"),
    ]) func whetherItArrivedIsSaidPlainly(error: SecretaryError, says: String) async throws {
        let client = HeldClient(), m = paired(client)
        m.send("带两盒牛奶", in: c)
        client.fail(error)
        await eventually { m.live[c] == nil }
        #expect(m.cache.unsent[m.messages(in: c)[0].id]?.text == says)
    }

    /// 发到一半 App 关掉了：也说不准。
    @Test func afterARestartItIsUnknown() throws {
        let store = tempStore()
        AppModel(client: HeldClient(), device: me, store: store, pairing: .made).send("带两盒牛奶", in: c)
        let m = AppModel(client: HeldClient(), device: me, store: store, pairing: .made)
        #expect(m.cache.unsent[m.messages(in: c)[0].id]?.text == "App 关掉以前没等到 Mac 收下。不知道送到没有，点重发不会发两遍。")
    }

    /// 重发带的是第一次按下发送的时刻，关掉 App 再开也一样：昨晚说的“明天”，今天送到说的还是今天。
    @Test func resendCarriesWhenItWasWritten() async throws {
        let store = tempStore(), first = HeldClient()
        let before = Clock.nowMs
        AppModel(client: first, device: me, store: store, pairing: .made).send("明天早上 8 点叫我", in: c)
        let written = first.sent.withLock { $0[0].writtenMs }
        #expect((before...Clock.nowMs).contains(written))

        while Clock.nowMs == written { await Task.yield() }
        let client = HeldClient(), m = AppModel(client: client, device: me, store: store, pairing: .made)
        m.resend(m.messages(in: c)[0].id, in: c)
        #expect(client.sent.withLock { $0.map(\.writtenMs) } == [written])
    }

    /// 时区也是写下那句话时的：在纽约写的“明天早上 9 点”，落地伦敦才重发，说的还是纽约那边的明天。
    @Test func resendCarriesTheZoneItWasWrittenIn() async throws {
        let store = tempStore(), first = HeldClient()
        AppModel(client: first, device: me, store: store, pairing: .made).send("明天早上 9 点叫我", in: c)
        #expect(first.sent.withLock { $0.map(\.tz) } == [TimeZone.current.identifier])

        // 存着的那句改成在别的时区写的（这台设备不在那儿），就是换了时区以后再打开的样子。
        let there = "Pacific/Chatham"
        var stored = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: store.unsentURL)) as? [[String: Any]])
        #expect(stored[0]["tz"] as? String == TimeZone.current.identifier)
        stored[0]["tz"] = there
        try JSONSerialization.data(withJSONObject: stored).write(to: store.unsentURL)
        let client = HeldClient(), m = AppModel(client: client, device: me, store: store, pairing: .made)
        m.resend(m.messages(in: c)[0].id, in: c)
        #expect(client.sent.withLock { $0.map(\.tz) } == [there])
    }

    // MARK: 卡在“正在回答”

    /// 同步先带来了这一轮的结局，`accepted` 才到，流又断了（或者退到后台）：不再占着，这个对话还能接着发。
    @Test(arguments: [true, false]) func aFinishedTurnDoesNotBlockTheConversation(background: Bool) async throws {
        let client = HeldClient(), m = paired(client)
        try await m.syncOnce(wait: 0)
        m.open(c)
        m.send("周五几点", in: c)
        var q = m.messages(in: c)[0]
        (q.seq, q.place, q.turn) = (2, 2, 1)
        let turn = Turn(conversationID: c, turn: 1, questionMessageID: q.id, answerMessageID: "\(c)/1", status: .done, error: nil,
                        startedMs: 1, endedMs: 2, model: "m")
        let answer = Message(id: "\(c)/1", conversationID: c, seq: 3, role: .assistant, proactive: false, text: "十点", createdMs: 2,
                             deviceID: nil, turn: 1, place: 3)
        client.add(SyncPage(items: [.message(seq: 2, q), .turn(seq: 3, turn), .message(seq: 3, answer)], cursor: "3", more: false, freshness: [:]))
        try await m.syncOnce(wait: 0)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        await eventually { m.live[c]?.turn == 1 }
        if background {
            await m.enterBackground()
            m.setActive(false)
        } else {
            client.fail(SecretaryError.incomplete)
            await eventually { m.live[c] == nil }
        }
        #expect(m.live[c] == nil && m.messages(in: c).map(\.text) == ["周五几点", "十点"])
        #expect(m.send("那周六呢", in: c))
    }

    // MARK: 一直连着

    /// 同步一直没断过（Mac 版开着就不关）：隔一阵也再说一次 hello，新换的网关钥匙从那里来，不然旧的删了就只能重新配对。
    @Test func aLoopThatNeverBreaksStillSaysHello() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(.ok) }
        await client.helloGate.open()
        await client.longPoll.open()
        m.helloEvery = .milliseconds(1)
        m.setActive(true)
        await eventually { client.hellos.withLock { $0 } >= 3 }
        #expect(client.hellos.withLock { $0 } >= 3)
        m.setActive(false)
    }

    // MARK: 停下以后才到的

    /// 停下同步以后，在路上的 hello 才出错：不把状态写成断线。
    @Test func aStoppedLoopWritesNothing() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .failure(SecretaryError.incomplete) }
        m.setActive(true)
        await client.helloGate.arrived()
        try await m.forgetPairing()
        #expect(m.connection == .idle)
        await client.helloGate.open()
        for _ in 0..<50 { await Task.yield() }
        #expect(m.connection == .idle)
    }

    /// 停下以后 hello 才答：也不写。
    @Test func aStoppedLoopIsNotOnline() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(.ok) }
        m.setActive(true)
        await client.helloGate.arrived()
        try await m.forgetPairing()
        await client.helloGate.open()
        for _ in 0..<50 { await Task.yield() }
        #expect(m.connection == .idle)
    }

    /// 忘掉配对：先停同步，再删钥匙。没删成：接着同步。删的时候又回到前台过，忘掉以后同步也停着。
    @Test func forgettingStopsTheSyncFirst() async throws {
        let client = HeldClient(), m = paired(client)
        client.hello.withLock { $0 = .success(.ok) }
        await client.helloGate.open()
        m.setActive(true)
        await client.longPoll.arrived()
        var running: Bool?
        client.forgetting.withLock { $0 = { @MainActor in running = m.isSyncing } }
        client.forgetError.withLock { $0 = SecretaryError.backendDown }
        await #expect(throws: SecretaryError.backendDown) { try await m.forgetPairing() }
        #expect(running == false && m.isPaired && m.isSyncing)

        client.forgetError.withLock { $0 = nil }
        client.forgetting.withLock { $0 = { @MainActor in m.setActive(true) } }
        try await m.forgetPairing()
        #expect(!m.isPaired && !m.isSyncing && m.connection == .idle)
    }

    // MARK: 推送令牌

    /// 没登记成的留着：hello 通了再送，送成了才丢。
    @Test func aTokenThatDidNotArriveIsSentAgain() async throws {
        let client = HeldClient(), m = paired(client)
        await client.pushGate.open()
        client.pushErrors.withLock { $0 = [SecretaryError.offline] }
        await m.registerPush(token: Data([0xab]), env: "sandbox")
        #expect(m.unsentPush?.token == "ab" && client.pushed.withLock { $0 } == [])

        client.hello.withLock { $0 = .success(.ok) }
        await client.helloGate.open()
        m.setActive(true)
        await eventually { m.unsentPush == nil }
        #expect(m.unsentPush == nil && client.pushed.withLock { $0 } == ["ab"])
        m.setActive(false)
    }

    /// 送的时候又拿到新的：先送完手上的，再送新的，最后到的是新的。
    @Test func theNewestTokenArrivesLast() async throws {
        let client = HeldClient(), m = paired(client)
        let first = Task { await m.registerPush(token: Data([0x01]), env: "sandbox") }
        await client.pushGate.arrived()
        await m.registerPush(token: Data([0x02]), env: "sandbox")
        #expect(client.pushed.withLock { $0 } == [])
        await client.pushGate.open()
        await first.value
        #expect(client.pushed.withLock { $0 } == ["01", "02"] && m.unsentPush == nil)
    }

    /// 送的时候换了一次配对：收下的是以前那一台，再送给现在这一台。
    @Test func aTokenTakenByTheOldMacIsSentToTheNewOne() async throws {
        let client = HeldClient(), m = paired(client)
        let first = Task { await m.registerPush(token: Data([0x01]), env: "sandbox") }
        await client.pushGate.arrived()
        try await m.forgetPairing()
        try await m.pair(line: FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs))
        m.setActive(false)
        await client.pushGate.open()
        await first.value
        #expect(client.pushed.withLock { $0 } == ["01", "01"] && m.unsentPush == nil)
    }
}
