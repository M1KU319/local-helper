import Foundation
import Testing
@testable import SecretaryCore

/// 晚回来的回答（接口 3.2 的删除通知）：请求停在半路 → 同步来了删除 → 放行。删掉的在内存里、磁盘上、重开以后都没有。
/// 要删的东西里都带着「秘密」两个字：哪儿都不该再有它。数据是编的。
@MainActor
struct LateAnswerTests {
    let c = "0c000000-0000-4000-8000-000000000001"
    let q = "0a000000-0000-4000-8000-000000000001"
    var key: TurnKey { TurnKey(conversationID: c, turn: 1) }

    func page(_ items: [SyncItem], cursor: String = "50") -> SyncPage {
        SyncPage(items: items, cursor: cursor, more: false, freshness: [:])
    }

    var conversation: Conversation { Conversation(id: c, title: "秘密的对话", createdMs: 1) }
    var question: Message {
        Message(id: q, conversationID: c, seq: 2, role: .user, proactive: false, text: "秘密的问题", createdMs: 2, deviceID: nil, turn: 1)
    }
    var answer: Message {
        Message(id: key.id, conversationID: c, seq: 9, role: .assistant, proactive: false, text: "秘密的回答", createdMs: 3, deviceID: nil, turn: 1)
    }
    var turn: Turn {
        Turn(conversationID: c, turn: 1, questionMessageID: q, answerMessageID: key.id, status: .done, error: nil, startedMs: 2, endedMs: 3,
             model: "秘密的模型")
    }
    var reminder: Reminder {
        Reminder(id: "0b000000-0000-4000-8000-000000000001", conversationID: c, text: "秘密的提醒", dueMs: 10, tz: "Europe/London", status: .active,
                 createdMs: 2, turn: 1)
    }
    var entry: MemoryEntry { MemoryEntry(id: "f7", kind: .fact, line: "秘密的事", conversationID: c, turn: 1, createdMs: 4) }
    var correction: Correction {
        Correction(id: "0d000000-0000-4000-8000-000000000001", action: "cancel", line: "取消了秘密的提醒", conversationID: c, turn: 1, createdMs: 5)
    }
    var learn: Learn { Learn(id: "0e000000-0000-4000-8000-000000000001", line: "秘密的习惯", messageID: "0a000000-0000-4000-8000-000000000009", createdMs: 6) }
    var detail: TurnDetail {
        TurnDetail(turn: turn, seq: 9, record: TurnRecord(question: "秘密的问题", answer: "秘密的回答"), explain: [])
    }

    /// 删除通知的三种样子（后台 `ledger.erased_items`）：整个对话删了；只删了这一轮；这一轮还没记进总账就删了（通知里没有它的轮次）。
    enum Erasing: CaseIterable { case conversation, turn, unrecorded }

    func notice(_ how: Erasing) -> SyncPage {
        page([.erased(seq: 60, Erased(conversations: how == .conversation ? [c] : [], messages: [q, key.id], reminders: [reminder.id],
                                      turns: how == .unrecorded ? [] : [key], memory: ["f7"], corrections: [correction.id],
                                      learns: [learn.id]))], cursor: "60")
    }

    var everything: SyncPage {
        page([.conversation(seq: 1, conversation), .message(seq: 2, question), .turn(seq: 9, turn), .message(seq: 9, answer),
              .reminder(seq: 10, reminder), .memory(seq: 11, entry), .correction(seq: 12, correction), .learn(seq: 13, learn)])
    }

    /// 内存里、磁盘上的每个文件里、重开以后都没有「秘密」（对话还在时，它的标题不算）。
    func expectGone(_ m: AppModel, _ store: FileStore, _ how: Erasing, _ at: SourceLocation = #_sourceLocation) throws {
        func check(_ text: String, _ what: String) {
            let text = how == .conversation ? text : text.replacingOccurrences(of: conversation.title, with: "")
            #expect(!text.contains("秘密"), "\(what)里还有", sourceLocation: at)
        }
        check("\(m.cache) \(m.memory ?? []) \(m.live)", "内存")
        for url in try FileManager.default.contentsOfDirectory(at: store.directory, includingPropertiesForKeys: nil) {
            check(String(decoding: try Data(contentsOf: url), as: UTF8.self), url.lastPathComponent)
        }
        let again = AppModel(client: HeldClient(), device: me, store: store, pairing: .made)
        check("\(again.cache)", "重开以后")
    }

    /// 停住一个请求，来一条删除通知，再放行。
    func late(_ how: Erasing, _ answers: HeldClient.Answers,
              _ request: @escaping @MainActor (AppModel) async throws -> Void) async throws {
        let store = tempStore()
        let client = HeldClient([everything], answers)
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        #expect("\(m.cache)".contains("秘密"))
        let late = Task { try? await request(m) }
        await client.gate.arrived()
        client.add(notice(how))
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        await late.value
        try expectGone(m, store, how)
    }

    @Test(arguments: Erasing.allCases) func detail(_ how: Erasing) async throws {
        try await late(how, .init(detail: detail)) { m in
            await #expect(throws: SecretaryError.erased("这一轮")) { _ = try await m.detail(self.key) }
        }
    }

    @Test(arguments: Erasing.allCases) func reminder(_ how: Erasing) async throws {
        try await late(how, .init(reminder: reminder)) { try await $0.complete(self.reminder) }
    }

    @Test(arguments: Erasing.allCases) func memoryUndone(_ how: Erasing) async throws {
        try await late(how, .init(memory: entry)) { try await $0.undo(self.entry) }
    }

    @Test(arguments: Erasing.allCases) func memoryRewritten(_ how: Erasing) async throws {
        try await late(how, .init(memory: entry)) { try await $0.rewrite(self.entry, "秘密的另一句") }
    }

    /// 回答是“别处改过了，现在是……”，等的时候那一条删了：现在的那一句也不能露出来。
    @Test(arguments: Erasing.allCases) func memoryChanged(_ how: Erasing) async throws {
        var now = entry
        now.line = "秘密的现在的一句"
        try await late(how, .init(memory: now)) { m in
            await #expect(throws: SecretaryError.erased("这一条")) { try await m.rewrite(self.entry, "秘密的另一句") }
        }
    }

    @Test(arguments: Erasing.allCases) func correction(_ how: Erasing) async throws {
        try await late(how, .init(correction: correction)) { try await $0.undo(self.correction) }
    }

    @Test(arguments: Erasing.allCases) func learn(_ how: Erasing) async throws {
        try await late(how, .init(learn: learn)) { try await $0.answer(self.learn, .yes) }
    }

    /// “记住的事”那一页取的时候删的：晚到的那一页是删以前的，不能用。
    @Test func memoryPage() async throws {
        let store = tempStore()
        let client = HeldClient([everything], .init(pages: [MemoryPage(memory: [entry]), MemoryPage(memory: [])]))
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        let late = Task { try? await m.loadMemory() }
        await client.gate.arrived()
        client.add(notice(.unrecorded))
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        await late.value
        #expect(m.memory == [])
    }

    /// 替你定的事：取的时候删的那几处不给界面。
    @Test(arguments: Erasing.allCases) func decisions(_ how: Erasing) async throws {
        let kept = Decision(id: "d2", seq: 20, createdMs: 1, point: "told", chose: "留着的", why: "", basis: .own)
        let gone = Decision(id: "d1", seq: 19, createdMs: 1, point: "remind", chose: "秘密的提醒", why: "", basis: .said, conversationID: c, turn: 1,
                            reminderID: reminder.id)
        let page = DecisionPage(decisions: [kept, gone], more: false, week: WeekCount(fromMs: 0, mineTotal: 0, corrected: 0))
        try await late(how, .init(decisions: page)) { m in
            let got = try await m.decisions(DecisionQuery())
            #expect(got.decisions.map(\.id) == ["d2"])
        }
    }

    // MARK: 流

    /// 正在收的一轮：停在 `accepted` 或回答到一半时删了，后面的事件一个都不写。
    @Test(arguments: Erasing.allCases, [false, true]) func stream(_ how: Erasing, accepted: Bool) async throws {
        let store = tempStore()
        let client = HeldClient([page([])])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        var arrived: [String] = []
        m.onArrival = { message, _ in arrived.append(message.text) }
        try await m.syncOnce(wait: 0)
        m.send("秘密的问题", in: c)
        let mine = m.messages(in: c)[0]
        var q = question
        q.id = mine.id
        if accepted {
            client.push(.accepted(turn: 1, message: q, conversation: conversation), n: 0)
            client.push(.delta("秘密的半句"), n: 1)
            await eventually { m.live[c]?.text == "秘密的半句" }
        }
        // 这一轮还没记进总账：通知里没有它的轮次，只有提问（和整个对话）。
        let e = how == .conversation ? Erased(conversations: [c], messages: [mine.id])
            : how == .turn ? Erased(messages: [mine.id], turns: [key]) : Erased(messages: [mine.id])
        client.add(page([.erased(seq: 60, e)], cursor: "60"))
        try await m.syncOnce(wait: 0)
        #expect(m.live[c] == nil)
        if !accepted { client.push(.accepted(turn: 1, message: q, conversation: conversation), n: 0) }
        var t = turn
        t.questionMessageID = mine.id
        client.push(.done(TurnDone(turn: t, message: answer, outgoing: nil, tookMs: [:])), n: 5)
        await settle()
        #expect(arrived == [])
        try expectGone(m, store, how)
    }

    /// 流断了、出错了的那几支也一样：不能把删掉的写成“没发出去”“失败了”。
    @Test(arguments: [true, false]) func streamFailsAfterErase(accepted: Bool) async throws {
        let store = tempStore()
        let client = HeldClient([page([])])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        m.send("秘密的问题", in: c)
        let id = m.messages(in: c)[0].id
        var q = question
        q.id = id
        if accepted {
            client.push(.accepted(turn: 1, message: q, conversation: conversation), n: 0)
            await eventually { m.live[c]?.turn == 1 }
        }
        client.add(page([.erased(seq: 60, Erased(conversations: [c], messages: [id]))], cursor: "60"))
        try await m.syncOnce(wait: 0)
        client.fail(SecretaryError.incomplete)
        await settle()
        #expect(m.cache.unsent.isEmpty && m.cache.turns.isEmpty)
        try expectGone(m, store, .conversation)
    }

    /// 同步也会晚：删以前取的那一页（两个同步前后脚），删了以后才合并进来。
    @Test func oldSyncPage() async throws {
        let store = tempStore()
        let client = HeldClient([everything, notice(.conversation), everything])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        for _ in 0..<3 { try await m.syncOnce(wait: 0) }
        try expectGone(m, store, .conversation)
    }

    /// 删了以后重开，再来一页旧的：还是没有（删过什么存在本机）。
    @Test func oldSyncPageAfterReopening() async throws {
        let store = tempStore()
        let first = AppModel(client: HeldClient([everything, notice(.unrecorded)]), device: me, store: store, pairing: .made)
        for _ in 0..<2 { try await first.syncOnce(wait: 0) }
        let again = AppModel(client: HeldClient([everything]), device: me, store: store, pairing: .made)
        try await again.syncOnce(wait: 0)
        try expectGone(again, store, .unrecorded)
    }

    /// 游标重置（换了一本总账）以后从头同步：删过的还是不回来。
    @Test func oldItemsAfterCursorReset() async throws {
        let store = tempStore()
        let client = HeldClient([everything, notice(.conversation)])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        for _ in 0..<2 { try await m.syncOnce(wait: 0) }
        client.add(error: SecretaryError.api(status: 409, code: "cursor_reset", detail: "", turn: nil))
        client.add(everything)
        try await m.syncOnce(wait: 0)
        try expectGone(m, store, .conversation)
    }

    /// 「秘书」这个固定的对话只清空：清空以前的回不来，对话还在，之后新的照常。
    @Test func clearedInboxTakesNewOnes() async throws {
        let store = tempStore()
        let inbox = FakeDemo.inbox
        func say(_ id: String, _ text: String, seq: Int) -> SyncItem {
            .message(seq: seq, Message(id: id, conversationID: inbox, seq: seq, role: .assistant, proactive: true, text: text, createdMs: seq,
                                       deviceID: nil, turn: nil))
        }
        let before = page([.conversation(seq: 1, Conversation(id: inbox, title: "秘书", createdMs: 1)), say("m1", "秘密的一条", seq: 2)])
        let clear = page([.erased(seq: 60, Erased(messages: ["m1"]))], cursor: "60")
        let client = HeldClient([before, clear, before, page([say("m2", "清空以后的", seq: 61)], cursor: "61")])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        for _ in 0..<4 { try await m.syncOnce(wait: 0) }
        #expect(m.messages(in: inbox).map(\.id) == ["m2"])
        #expect(m.cache.conversations[inbox]?.title == "秘书")
        try expectGone(m, store, .unrecorded)
    }

    /// 发消息回 410 只说得出这一句送不到了：对话要是还在，之后的照常。
    @Test func oneRefusedSentenceKeepsTheConversation() async throws {
        let client = HeldClient([everything])
        let m = AppModel(client: client, device: me, store: tempStore(), pairing: .made)
        try await m.syncOnce(wait: 0)
        m.send("再问一句", in: c)
        client.fail(SecretaryError.api(status: 410, code: "erased", detail: "", turn: nil))
        await eventually { m.live[c] == nil }
        #expect(m.messages(in: c).count == 2 && m.cache.unsent.isEmpty && m.erasure != nil)
        client.add(page([.message(seq: 70, Message(id: "m70", conversationID: c, seq: 70, role: .user, proactive: false, text: "别的设备上问的",
                                                   createdMs: 70, deviceID: nil, turn: 2))], cursor: "70"))
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: c).last?.id == "m70")
    }

    /// 回答到一半，这一轮用到的一样资料在 Mac 上彻底删了：对话、你那句都还在 Mac 上，本机也留着，写明没答完、可以再问；答了一半的不留。
    /// 别的设备从同步知道这一轮完了，不会一直转。
    @Test func materialErasedMidwayKeepsWhatYouSaid() async throws {
        let store = tempStore()
        let client = HeldClient([page([], cursor: "1")])
        let m = AppModel(client: client, device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        m.send("帮我想想周末怎么安排", in: c)
        var q = m.messages(in: c)[0]
        (q.seq, q.turn) = (5, 1)
        let started = Conversation(id: c, title: "周末", createdMs: 1), key = TurnKey(conversationID: c, turn: 1)
        client.push(.accepted(turn: 1, message: q, conversation: started), n: 0)
        client.push(.delta("照着删掉的说了一半"), n: 1)
        let said = "用到的一样资料刚彻底删了，这一轮没答完。可以再问一遍"
        client.push(.error(code: "material_erased", detail: said), n: 2)
        await eventually { m.live[c] == nil }
        #expect(m.messages(in: c).map(\.text) == [q.text] && m.erasure == nil && !m.cache.isErased(turn: key))
        #expect(m.cache.turn(key).map(TurnErrorText.turnError) == said && m.cache.runningTurn(in: c) == nil)

        let failed = Turn(conversationID: c, turn: 1, questionMessageID: q.id, answerMessageID: nil, status: .failed, error: said,
                          errorCode: "material_erased", cloudCalled: true, startedMs: 1, endedMs: 2, model: "m")
        let after = page([.conversation(seq: 4, started), .message(seq: 5, q), .erased(seq: 6, Erased(memory: ["f1"])), .turn(seq: 8, failed)], cursor: "8")
        client.add(after)
        try await m.syncOnce(wait: 0)
        let elsewhere = AppModel(client: HeldClient([after]), device: me, store: nil, pairing: nil)
        try await elsewhere.syncOnce(wait: 0)
        for one in [m, elsewhere] {
            #expect(one.messages(in: c).map(\.text) == [q.text] && one.cache.turn(key).map(TurnErrorText.turnError) == said)
            #expect(one.cache.runningTurn(in: c) == nil)
        }
        #expect(!String(decoding: try Data(contentsOf: store.cacheURL), as: UTF8.self).contains("照着删掉的"))
    }

    /// 等回答的时候同步带来了更新的一版：不拿晚到的回答盖回去。
    @Test func newerVersionWins() async throws {
        let client = HeldClient([everything], .init(reminder: reminder))
        let m = AppModel(client: client, device: me, store: tempStore(), pairing: .made)
        try await m.syncOnce(wait: 0)
        let late = Task { try? await m.snooze(self.reminder, untilMs: 10) }
        await client.gate.arrived()
        var newer = reminder
        newer.dueMs = 999
        client.add(page([.reminder(seq: 60, newer)], cursor: "60"))
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        await late.value
        #expect(m.cache.reminders[reminder.id]?.dueMs == 999)
    }

    /// 忘掉配对以后才回来的：这台设备上什么都不留。
    @Test func afterForgetting() async throws {
        let store = tempStore()
        let client = HeldClient([everything], .init(reminder: reminder))
        let m = AppModel(client: client, device: me, store: store, pairing: Pairing(deviceID: "d", url: "u", local: "l", pairedMs: 1))
        try await m.syncOnce(wait: 0)
        m.send("秘密的问题", in: c)
        let late = Task { try? await m.complete(self.reminder) }
        await client.gate.arrived()
        try await m.forgetPairing()
        await client.gate.open()
        await late.value
        client.push(.done(TurnDone(turn: turn, message: answer, outgoing: nil, tookMs: [:])), n: 5)
        await settle()
        try expectGone(m, store, .conversation)
    }

    /// 让已经排上的事都跑完。
    func settle() async {
        for _ in 0..<20 { await Task.yield() }
        try? await Task.sleep(for: .milliseconds(20))
    }
}
