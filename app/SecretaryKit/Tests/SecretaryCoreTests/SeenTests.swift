import Foundation
import Testing
@testable import SecretaryCore

/// “看见了”：停在那个对话，而且 App 在他眼前（最前、窗口看得见）。弹不弹、算不算未读都照它。数据是编的。
@MainActor
struct SeenTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func page(_ items: [SyncItem], _ cursor: String, more: Bool = false) -> SyncPage {
        SyncPage(items: items, cursor: cursor, more: more, freshness: [:])
    }

    func proactive(_ id: String, _ seq: Int, _ text: String) -> SyncItem {
        .message(seq: seq, Message(id: id, conversationID: c, seq: seq, role: .assistant, proactive: true, text: text, createdMs: seq,
                                   deviceID: nil, turn: nil, reason: "reminder"))
    }

    /// 第一次同步过了、停在这个对话的 App；弹了哪些。
    func opened(_ client: HeldClient, store: FileStore? = nil) async throws -> (AppModel, @MainActor () -> [String]) {
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        let arrived = arrivals(m)
        try await m.syncOnce(wait: 0)
        m.open(c)
        return (m, arrived)
    }

    /// 窗口停在这个对话，人在用别的程序：到点的提醒照弹、算未读。回到最前、对话还开着：算看过，存下来。
    @Test func aReminderInTheOpenConversationIsAnnounced() async throws {
        let client = HeldClient([page([], "1")]), store = tempStore()
        let (m, arrived) = try await opened(client, store: store)
        m.setInView(true)
        m.setInView(false)
        client.add(page([proactive("p1", 2, "提醒：吃药")], "2"))
        try await m.syncOnce(wait: 0)
        #expect(arrived() == ["提醒：吃药"] && m.cache.unread(in: c) == 1)
        #expect(m.shows(notificationFor: "p1", in: c))
        m.setInView(true)
        #expect(m.cache.unread(in: c) == 0 && !m.shows(notificationFor: "p1", in: c))
        #expect(try store.load().cache.unread(in: c) == 0)
    }

    /// 不在眼前时点开的对话（点了通知，App 还没到最前）：到了最前才算看过。
    @Test func openedBeforeItIsInView() async throws {
        let client = HeldClient([page([], "1"), page([proactive("p1", 2, "提醒：吃药")], "2")])
        let m = AppModel(client: client, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        m.open(c)
        #expect(m.cache.unread(in: c) == 1)
        m.setInView(true)
        #expect(m.cache.unread(in: c) == 0)
    }

    /// 正看着的不弹，直接算看过。
    @Test func seenAtOnce() async throws {
        let client = HeldClient([page([], "1")])
        let (m, arrived) = try await opened(client)
        m.setInView(true)
        client.add(page([proactive("p1", 2, "提醒：吃药")], "2"))
        try await m.syncOnce(wait: 0)
        #expect(arrived() == [] && m.cache.unread(in: c) == 0)
    }

    /// 几页还没取完他就回来看了：前面那一页里的已经看过，不再弹；还没到眼前的照弹。
    @Test func cameBackHalfwayThroughTheSync() async throws {
        let client = HeldClient([page([], "1")])
        let (m, arrived) = try await opened(client)
        client.add(page([proactive("p1", 2, "提醒：吃药"), .erased(seq: 3, Erased(memos: ["memo-1"]))], "3", more: true))
        client.add(page([.message(seq: 4, Message(id: "p2", conversationID: "别的", seq: 4, role: .assistant, proactive: true, text: "快递到了",
                                                  createdMs: 4, deviceID: nil, turn: nil))], "4"))
        m.onErasedMemos = { _ in m.setInView(true) }        // 两页中间
        try await m.syncOnce(wait: 0)
        #expect(arrived() == ["快递到了"] && m.cache.unread(in: c) == 0 && m.cache.unread(in: "别的") == 1)
    }

    /// 问完就切走：答完了弹一条、算未读。没切走的不弹。
    @Test(arguments: [true, false]) func answerWhileAway(looking: Bool) async throws {
        let client = HeldClient([page([], "1")])
        let (m, arrived) = try await opened(client)
        m.setInView(true)
        m.send("下周三有空吗", in: c)
        var q = m.messages(in: c)[0]
        (q.seq, q.turn) = (3, 1)
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        m.setInView(looking)
        client.push(.done(TurnDone(turn: Turn(conversationID: c, turn: 1, questionMessageID: q.id, answerMessageID: "\(c)/1", status: .done,
                                              error: nil, startedMs: 1, endedMs: 2, model: "m"),
                                   message: Message(id: "\(c)/1", conversationID: c, seq: 5, role: .assistant, proactive: false, text: "有空",
                                                    createdMs: 2, deviceID: nil, turn: 1), outgoing: nil, tookMs: [:])), n: 1)
        await eventually { m.live[c] == nil }
        #expect(arrived() == (looking ? [] : ["有空"]) && m.cache.unread(in: c) == (looking ? 0 : 1))
    }

    /// 一次同步分两页，第二页没取到：第一页里新来的，接着取完以后弹，只弹一次。
    @Test func announcesWhatCameBeforeTheBreak() async throws {
        let client = HeldClient([page([], "1")])
        let (m, arrived) = try await opened(client)
        client.add(page([proactive("p1", 2, "提醒：吃药")], "2", more: true))
        client.add(error: SecretaryError.macUnreachable)
        await #expect(throws: SecretaryError.macUnreachable) { try await m.syncOnce(wait: 0) }
        #expect(arrived() == [])
        client.add(page([], "3"))
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        #expect(arrived() == ["提醒：吃药"])
    }

    /// 中断以后换了一本总账：没弹的不再弹（那条已经不在了；新的总账第一次同步什么都不弹）。
    @Test func aNewLibraryForgetsWhatWasNotAnnounced() async throws {
        let client = HeldClient([page([], "1")])
        let (m, arrived) = try await opened(client)
        client.add(page([proactive("p1", 2, "提醒：吃药")], "2", more: true))
        client.add(error: SecretaryError.api(status: 409, code: "cursor_reset", detail: "编的", turn: nil))
        client.add(page([proactive("p1", 1, "提醒：吃药")], "1"))
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        #expect(arrived() == [] && m.cache.unread(in: c) == 0)
    }
}
