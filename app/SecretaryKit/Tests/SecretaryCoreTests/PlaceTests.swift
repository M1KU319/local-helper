import Foundation
import Testing
@testable import SecretaryCore

/// 一条消息改写了（重新答了、擦掉了几个字、卡片改了字）：还在它第一次写下的位置（接口 3.1 的 `place`）；字没变的，看没看过照旧。数据是编的。
@MainActor
struct PlaceTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func page(_ items: [SyncItem], _ cursor: Int) -> SyncPage { SyncPage(items: items, cursor: String(cursor), more: false, freshness: [:]) }

    func question(_ n: Int) -> SyncItem {
        .message(seq: n * 10, Message(id: "q\(n)", conversationID: c, seq: n * 10, role: .user, proactive: false, text: "问\(n)", createdMs: n * 10,
                                      deviceID: nil, turn: n, place: n * 10))
    }

    /// 第 n 轮答完的一版。头一版（发出去的那一刻）写在问的后面一位。
    func answered(_ n: Int, seq: Int, _ text: String, by: String = "local", createdMs: Int? = nil) -> [SyncItem] {
        [.turn(seq: seq, Turn(conversationID: c, turn: n, questionMessageID: "q\(n)", answerMessageID: "\(c)/\(n)", status: .done, error: nil,
                              cloudCalled: by == "cloud", startedMs: 1, endedMs: 2, model: "m", answeredBy: by)),
         .message(seq: seq, Message(id: "\(c)/\(n)", conversationID: c, seq: seq, role: .assistant, proactive: false, text: text,
                                    createdMs: createdMs ?? n * 10 + 2, deviceID: nil, turn: n, place: n * 10 + 1))]
    }

    func card(seq: Int, _ text: String) -> SyncItem {
        .message(seq: seq, Message(id: "card", conversationID: c, seq: seq, role: .assistant, proactive: true, text: text, createdMs: 14, deviceID: nil,
                                   turn: nil, reason: "cloud", learnID: "l1", place: 14))
    }

    var three: SyncPage {
        page([.conversation(seq: 1, Conversation(id: c, title: "对话", createdMs: 1)), question(1)] + answered(1, seq: 12, "答1") + [card(seq: 14, "发吗")]
             + [question(2)] + answered(2, seq: 22, "答2") + [question(3)] + answered(3, seq: 32, "答3"), 32)
    }
    let order = ["问1", "答1", "发吗", "问2", "答2", "问3", "答3"]

    /// 三轮都看过了。
    func seen(_ client: HeldClient, _ store: FileStore? = nil) async throws -> AppModel {
        client.add(three)
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == order && m.cache.unread(in: c) == 0)
        return m
    }

    /// 重答第 1 轮：换成云端的回答，还在第 1 轮的位置。字变了，算 1 条新的，打开看过就没有了。
    @Test func answeredAgain() async throws {
        let client = HeldClient([])
        let m = try await seen(client)
        client.add(page(answered(1, seq: 40, "答1（云端的）", by: "cloud", createdMs: 999), 40))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == ["问1", "答1（云端的）", "发吗", "问2", "答2", "问3", "答3"])
        #expect(m.cache.unread(in: c) == 1 && m.cache.lastMessage(in: c)?.text == "答3")
        m.setInView(true); m.open(c); m.close(c)
        #expect(m.cache.unread(in: c) == 0)
    }

    /// 三轮都带着的一条习惯彻底删了：三轮各来一个新的版本，回答的字没变。都在原来的位置，不算未读；存下来、重开也一样。
    @Test func everyTurnRewritten() async throws {
        let client = HeldClient([]), store = tempStore()
        let m = try await seen(client, store)
        client.add(page(answered(1, seq: 51, "答1") + answered(2, seq: 52, "答2") + answered(3, seq: 53, "答3"), 53))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == order && m.messages(in: c).compactMap(\.seq).max() == 53 && m.cache.unread(in: c) == 0)
        let kept = try #require(try store.load().cache)
        #expect(kept.messages[c] == m.cache.messages[c] && kept.unread(in: c) == 0)
    }

    /// 还没看过的，改写以后字没变：还是没看过的那一条，不多不少。
    @Test func unseenStaysUnseen() async throws {
        let client = HeldClient([])
        let m = try await seen(client)
        client.add(page([question(4)] + answered(4, seq: 42, "答4"), 42))
        try await m.syncOnce(wait: 0)
        #expect(m.cache.unread(in: c) == 1)
        client.add(page(answered(3, seq: 61, "答3") + answered(4, seq: 62, "答4"), 62))
        try await m.syncOnce(wait: 0)
        #expect(m.cache.unread(in: c) == 1 && m.messages(in: c).map(\.text) == order + ["问4", "答4"])
    }

    /// 改了两次、字又回到原来的：第二次也是改了字，算新的。
    @Test func changedBackIsNew() async throws {
        let client = HeldClient([])
        let m = try await seen(client)
        client.add(page([card(seq: 40, "发吗\n上次没做成")], 40))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text)[2] == "发吗\n上次没做成" && m.cache.unread(in: c) == 1)
        m.setInView(true); m.open(c); m.close(c); m.setInView(false)
        client.add(page([card(seq: 41, "发吗")], 41))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == order && m.cache.unread(in: c) == 1)
    }

    /// 换了设备、清了缓存，从头同步：来的只有现在的那几版（旧的擦掉了），`seq` 的先后和问答的先后不一样。照样一问一答挨着，都算看过。
    @Test func fromTheStart() async throws {
        let now = page([.conversation(seq: 1, Conversation(id: c, title: "对话", createdMs: 1)), question(1), question(2), question(3)]
                       + answered(1, seq: 51, "答1", by: "cloud", createdMs: 999) + answered(2, seq: 52, "答2") + answered(3, seq: 53, "答3")
                       + [card(seq: 60, "发吗")], 60)
        let m = AppModel(client: HeldClient([now]), device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == order && m.cache.unread(in: c) == 0)
    }

    /// 刚发的、Mac 还没收下的一句在最后；收下以后在它自己的位置，再来的主动消息在它后面。
    @Test func justSentIsLast() async throws {
        let client = HeldClient([])
        let m = try await seen(client)
        m.send("问4", in: c)
        client.add(page(answered(1, seq: 40, "答1") + [card(seq: 41, "发吗\n上次没做成")], 41))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).last?.text == "问4")
        var q = m.messages(in: c).last!
        (q.seq, q.place, q.turn) = (45, 45, 4)
        client.push(.accepted(turn: 4, message: q, conversation: nil), n: 0)
        await eventually { m.live[c]?.turn == 4 }
        client.add(page([card(seq: 47, "发吗")], 47))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).map(\.text) == order + ["问4"])
    }
}
