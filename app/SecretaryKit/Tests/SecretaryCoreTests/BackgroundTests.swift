import Foundation
import Testing
@testable import SecretaryCore

/// iPhone 退到后台：正在收的流主动断开（不断的话 Mac 以为你还在看，答完了不推送），回来接着收。数据是编的。
@MainActor
struct BackgroundTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func asking(_ client: HeldClient) async throws -> (AppModel, Message) {
        let m = AppModel(client: client, device: me, store: tempStore(), pairing: .made)
        try await m.syncOnce(wait: 0)
        m.open(c)
        m.send("下周三有空吗", in: c)
        var q = m.messages(in: c)[0]
        (q.seq, q.place, q.turn) = (3, 3, 1)
        return (m, q)
    }

    func done(_ q: Message) -> TurnEvent.Kind {
        .done(TurnDone(turn: Turn(conversationID: c, turn: 1, questionMessageID: q.id, answerMessageID: "\(c)/1", status: .done, error: nil,
                                  startedMs: 1, endedMs: 2, model: "m"),
                       message: Message(id: "\(c)/1", conversationID: c, seq: 5, role: .assistant, proactive: false, text: "有空", createdMs: 2,
                                        deviceID: nil, turn: 1, place: 5), outgoing: nil, tookMs: [:]))
    }

    @Test func streamIsCutAndResumed() async throws {
        let client = HeldClient()
        let (m, q) = try await asking(client)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        client.push(.delta("有"), n: 1)
        await eventually { m.live[c]?.text == "有" }
        #expect(client.openStreams.withLock { $0 } == 1)

        await m.enterBackground()
        await eventually { client.openStreams.withLock { $0 } == 0 }
        #expect(client.openStreams.withLock { $0 } == 0)
        #expect(m.live[c]?.detached != nil && m.live[c]?.text == "有" && m.cache.unsent.isEmpty)

        // 回到前台：同步一遍，从断的地方接着收，不重复。
        m.setActive(true)
        try await m.syncOnce(wait: 0)
        #expect(client.openStreams.withLock { $0 } == 1 && m.live[c]?.detached == nil)
        client.push(.delta("有"), n: 1)
        client.push(.delta("空"), n: 2)
        await eventually { m.live[c]?.text == "有空" }
        client.push(done(q), n: 3)
        await eventually { m.live[c] == nil }
        #expect(m.messages(in: c).map(\.text) == ["下周三有空吗", "有空"])
    }

    /// 退到后台以后才到的那一页同步，不再把流接起来。
    @Test func syncInTheBackgroundDoesNotReconnect() async throws {
        let client = HeldClient()
        let (m, q) = try await asking(client)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        await eventually { m.live[c]?.turn == 1 }
        await m.enterBackground()
        try await m.syncOnce(wait: 0)
        await eventually { client.openStreams.withLock { $0 } == 0 }
        #expect(client.openStreams.withLock { $0 } == 0 && m.live[c]?.detached != nil)
    }

    /// 刚点发送就退到后台：等 Mac 收下再断，这句不白发。
    @Test func waitsUntilAccepted() async throws {
        let client = HeldClient()
        let (m, q) = try await asking(client)
        var left = false
        let leaving = Task { await m.enterBackground(); left = true }
        for _ in 0..<20 { await Task.yield() }
        #expect(!left && client.openStreams.withLock { $0 } == 1)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        await leaving.value
        await eventually { client.openStreams.withLock { $0 } == 0 }
        #expect(client.openStreams.withLock { $0 } == 0)
        #expect(m.messages(in: c).map(\.seq) == [3] && m.cache.unsent.isEmpty && m.live[c]?.detached != nil)
    }

    /// 后台时间用完了还没等到：断开，这句标成没送到，还在。
    @Test func timeRunsOut() async throws {
        let client = HeldClient()
        let (m, _) = try await asking(client)
        let leaving = Task { await m.enterBackground() }
        for _ in 0..<20 { await Task.yield() }
        m.backgroundTimeEnded()
        await leaving.value
        let id = m.messages(in: c)[0].id
        #expect(m.cache.unsent[id] != nil && m.live[c] == nil)
    }

    /// 推送到了：正看着那个对话、已经有这条回答的不弹；没看着的、还没有的照弹；彻底删了的不弹。
    @Test func whichNotificationsShow() async throws {
        let client = HeldClient()
        let (m, q) = try await asking(client)
        m.setInView(true)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        #expect(m.shows(notificationFor: "\(c)/1", in: c))
        client.push(done(q), n: 1)
        await eventually { m.live[c] == nil }
        #expect(!m.shows(notificationFor: "\(c)/1", in: c))
        #expect(m.shows(notificationFor: "\(c)/2", in: c) && m.shows(notificationFor: "x", in: "别的对话") && m.shows(notificationFor: nil, in: nil))
        m.setInView(false)
        #expect(m.shows(notificationFor: "\(c)/1", in: c))
        m.setInView(true)
        m.close(c)
        #expect(m.shows(notificationFor: "\(c)/1", in: c))
        client.add(SyncPage(items: [.erased(seq: 9, Erased(turns: [TurnKey(conversationID: c, turn: 1)]))], cursor: "9", more: false, freshness: [:]))
        try await m.syncOnce(wait: 0)
        #expect(!m.shows(notificationFor: "\(c)/1", in: c) && m.shows(notificationFor: "\(c)/2", in: c))
    }
}
