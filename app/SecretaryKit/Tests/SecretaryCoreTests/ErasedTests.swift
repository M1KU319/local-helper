import Foundation
import Testing
@testable import SecretaryCore

/// 彻底删除（接口 3.2 的删除通知、410 erased）：编的数据。
@MainActor
struct ErasedTests {
    @Test func decodesAndErases() throws {
        let json = #"""
            {"seq":1300,"type":"erased","erased":{"conversations":["c1"],"messages":["m9","c2/2"],"reminders":["r1"],
             "turns":[{"conversation_id":"c2","turn":2}],"memos":[],"memory":["f3"],"corrections":["k1"],"learns":["l1"]}}
            """#
        let item = try JSONDecoder().decode(SyncItem.self, from: Data(json.utf8))
        guard case .erased(1300, let e) = item else { Issue.record("\(item)"); return }
        #expect(e.conversations == ["c1"] && e.turns == [TurnKey(conversationID: "c2", turn: 2)])
        #expect(e.corrections == ["k1"] && e.learns == ["l1"])

        var c = Cache()
        func msg(_ id: String, _ conv: String, turn: Int?, role: Message.Role = .user, seq: Int) -> Message {
            Message(id: id, conversationID: conv, seq: seq, role: role, proactive: false, text: id, createdMs: seq,
                    deviceID: nil, turn: turn)
        }
        c.apply(.conversation(seq: 1, Conversation(id: "c1", title: "删的", createdMs: 1)))
        c.apply(.conversation(seq: 2, Conversation(id: "c2", title: "留的", createdMs: 2)))
        c.apply(.message(seq: 3, msg("m1", "c1", turn: 1, seq: 3)))
        c.apply(.message(seq: 4, msg("m8", "c2", turn: 1, seq: 4)))
        c.apply(.message(seq: 5, msg("m9", "c2", turn: 2, seq: 5)))
        c.apply(.message(seq: 6, msg("c2/2", "c2", turn: 2, role: .assistant, seq: 6)))
        c.apply(.reminder(seq: 7, Reminder(id: "r1", conversationID: "c1", text: "t", dueMs: 1, tz: "Europe/London",
                                            status: .active, createdMs: 0)))
        c.apply(.correction(seq: 8, Correction(id: "k1", action: "cancel", line: "取消了提醒「t」", conversationID: "c9", turn: 1,
                                               createdMs: 8)))
        c.apply(.learn(seq: 9, Learn(id: "l1", line: "邮件都用英文回", messageID: "m7", createdMs: 9)))
        c.apply(item)
        #expect(c.corrections.isEmpty && c.learns.isEmpty)
        #expect(c.conversations.keys.sorted() == ["c2"] && c.messages["c1"] == nil)
        #expect(c.messages["c2"]?.map(\.id) == ["m8"] && c.reminders.isEmpty)
        // 本机没有的编号跳过；再来一次也没事。
        c.apply(item)
        #expect(c.conversations.keys.sorted() == ["c2"])
    }

    /// `holdAfter`：回答出了这么多个事件就停在那里，等取消、等删除。
    func model(holdAfter: Int? = nil) throws -> (AppModel, FakeSecretaryClient) {
        let fake = FakeSecretaryClient.demo(device: me, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .milliseconds(50), deltaPace: .zero, holdAfter: holdAfter))
        return (AppModel(client: fake, device: me, store: nil, pairing: nil), fake)
    }

    /// 同步带来删除通知：本机那一份没了；正开着这个对话的说一句（界面退回列表），没开着的不说。
    @Test func syncNoticeRemovesTheConversation() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        m.open(FakeDemo.trip)
        await fake.erase(conversation: FakeDemo.trip)
        await fake.erase(conversation: FakeDemo.vaccine)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.conversations[FakeDemo.trip] == nil && m.cache.messages[FakeDemo.trip] == nil)
        #expect(m.cache.conversations[FakeDemo.vaccine] == nil)
        #expect(!m.cache.reminders.values.contains { $0.conversationID == FakeDemo.trip })
        #expect(m.erasure?.conversationID == FakeDemo.trip)
        #expect(m.erasure?.text == "这个对话已经在 Mac 上彻底删了，这台设备上的也删了。")
        m.dismissErasure()
        #expect(m.erasure == nil)
    }

    /// 往已删的对话里发消息：410 erased。这一句删掉、说一句，不当成“没发出去、可以重发”；
    /// 是整个对话删了还是只删了这一句，回答里分不出，对话等随后的删除通知来删。
    @Test func sendingIntoAnErasedConversation() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        await fake.erase(conversation: FakeDemo.review)
        m.open(FakeDemo.review)
        m.send("还在吗", in: FakeDemo.review)
        while m.isRunning(FakeDemo.review) { try await Task.sleep(for: .milliseconds(20)) }
        #expect(m.messages(in: FakeDemo.review).allSatisfy { $0.text != "还在吗" } && m.cache.unsent.isEmpty)
        #expect(m.erasure?.text == "这个对话（或这一句）已经在 Mac 上彻底删了，这台设备上的也删了。")
        #expect(m.cache.conversations[FakeDemo.review] != nil)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.conversations[FakeDemo.review] == nil && m.cache.messages[FakeDemo.review] == nil)
        #expect(m.erasure?.conversationID == FakeDemo.review)
    }

    /// 回答到一半对话被删：流里出 erased，这一轮在本机删掉；随后的删除通知删掉整个对话。
    @Test func erasedWhileAnswering() async throws {
        let (m, fake) = try model(holdAfter: 1)
        try await m.syncOnce(wait: 0)
        m.open(FakeDemo.vaccine)
        m.send("慢慢说", in: FakeDemo.vaccine)
        while m.live[FakeDemo.vaccine]?.turn == nil { try await Task.sleep(for: .milliseconds(10)) }
        await fake.erase(conversation: FakeDemo.vaccine)
        while m.isRunning(FakeDemo.vaccine) { try await Task.sleep(for: .milliseconds(20)) }
        #expect(m.cache.turns[TurnKey(conversationID: FakeDemo.vaccine, turn: 2).id] == nil)
        #expect(m.cache.messages[FakeDemo.vaccine]?.contains { $0.text == "慢慢说" } != true)
        #expect(m.erasure != nil)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.conversations[FakeDemo.vaccine] == nil && m.erasure?.conversationID == FakeDemo.vaccine)
    }

    /// 改已删的提醒、看已删的那一轮：本机删掉，说“已经彻底删了”。
    @Test func reminderAndTurnOfAnErasedConversation() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        await fake.erase(conversation: FakeDemo.trip)
        let train = try #require(m.cache.reminders["rem-train"])
        await #expect(throws: SecretaryError.erased("这条提醒")) { try await m.complete(train) }
        #expect(m.cache.reminders["rem-train"] == nil)
        await #expect(throws: SecretaryError.erased("这一轮")) {
            try await m.detail(TurnKey(conversationID: FakeDemo.trip, turn: 1))
        }
        #expect(m.cache.turns[TurnKey(conversationID: FakeDemo.trip, turn: 1).id] == nil)
        #expect(SecretaryError.erased("这条提醒").message == "这条提醒已经在 Mac 上彻底删了，这台设备上的也删了。")
    }
}
