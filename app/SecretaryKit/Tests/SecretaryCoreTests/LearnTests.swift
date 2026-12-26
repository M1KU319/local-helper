import Foundation
import Testing
@testable import SecretaryCore

/// 秘书学你的改法（接口 3.11、3.12）：同步里的 `correction`、`learn` 条目，“改了”的撤销，“以后都这样吗”的三个答法，
/// 取消带原因，“它替你定的”上面这一周的两个数。编的数据。
@MainActor
struct LearnTests {
    @Test func decodesMergesAndErases() throws {
        let k = try JSONDecoder().decode(SyncItem.self, from: Data(#"""
            {"seq":50,"type":"correction","correction":{"id":"k1","action":"retime","line":"提醒「交房租」改到 12 月 21 日（星期一）10:00",
             "status":"done","reason":"9 点在开会","conversation_id":"c1","turn":3,"created_ms":7,"changed_ms":7}}
            """#.utf8))
        guard case .correction(50, let correction) = k else { Issue.record("\(k)"); return }
        #expect(correction.action == "retime" && correction.reason == "9 点在开会" && correction.turn == 3)
        let l = try JSONDecoder().decode(SyncItem.self, from: Data(#"""
            {"seq":51,"type":"learn","learn":{"id":"l1","about":"habit","line":"没说几点的提醒都定在上午 10 点","status":"asked","habit_id":null,
             "message_id":"p1","created_ms":8,"changed_ms":8}}
            """#.utf8))
        guard case .learn(51, let learn) = l else { Issue.record("\(l)"); return }
        #expect(learn.status == .asked && learn.answerText == nil && learn.messageID == "p1")
        let m = try JSONDecoder().decode(Message.self, from: Data(#"""
            {"id":"p1","conversation_id":"inbox","seq":51,"role":"assistant","proactive":true,"text":"你取消了“…”的跟进，说“…”。以后都这样吗：…",
             "created_ms":8,"device_id":null,"turn":null,"reason":"learn","reminder_id":null,"memo":null,"learn_id":"l1"}
            """#.utf8))
        let e = try JSONDecoder().decode(MemoryEntry.self, from: Data(#"""
            {"id":"h2","kind":"habit","line":"没说几点的提醒都定在早上 8 点","status":"active","replaced_by":null,"removed_by":null,
             "origin":"learned","conversation_id":null,"turn":null,"created_ms":9,"changed_ms":9,"rule":"以后没说几点的提醒定在 8:00"}
            """#.utf8))
        #expect(e.rule == "以后没说几点的提醒定在 8:00" && e.origin == "learned")

        // 一句话又改内容又改时间：同一轮下面两条，撤销一条，另一条照旧
        let w = try JSONDecoder().decode(SyncItem.self, from: Data(#"""
            {"seq":48,"type":"correction","correction":{"id":"k0","action":"reword","line":"提醒「给房东打电话」改成「给中介打电话」",
             "status":"done","reason":null,"conversation_id":"c1","turn":5,"created_ms":6,"changed_ms":6}}
            """#.utf8))
        guard case .correction(48, let reworded) = w else { Issue.record("\(w)"); return }
        var both = Cache()
        both.apply(w)
        both.apply(.correction(seq: 48, Correction(id: "k9", action: "retime", line: "提醒「给中介打电话」改到 12 月 23 日（星期三）15:00",
                                                   conversationID: "c1", turn: 5, createdMs: 7)))
        let fifth = TurnKey(conversationID: "c1", turn: 5)
        #expect(both.corrections(of: fifth).map(\.action) == ["reword", "retime"])
        var back = reworded
        back.status = .undone
        both.apply(.correction(seq: 49, back))
        #expect(both.corrections(of: fifth).map(\.status) == [.undone, .done])

        var c = Cache()
        c.apply(k)
        c.apply(l)
        c.apply(.message(seq: 51, m))
        var undone = correction
        undone.status = .undone
        c.apply(.correction(seq: 49, undone))                 // 旧的不覆盖新的
        #expect(c.corrections["k1"]?.status == .done)
        c.apply(.correction(seq: 52, undone))
        #expect(c.corrections(of: TurnKey(conversationID: "c1", turn: 3)).map(\.status) == [.undone])
        #expect(c.corrections(of: TurnKey(conversationID: "c1", turn: 2)).isEmpty)
        #expect(c.learn(of: m)?.id == "l1")

        c.eraseTurn(TurnKey(conversationID: "c1", turn: 3))   // 那一轮删了：在那一轮改的跟着删
        #expect(c.corrections.isEmpty)
        c.eraseConversation("inbox")                          // 问它的那条消息删了：问的跟着删
        #expect(c.learns.isEmpty)
        c.apply(.learn(seq: 53, learn))
        c.erase(Erased(learns: ["l1"]))
        #expect(c.learns.isEmpty && c.versions["learn:l1"] == nil)

        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        func body(_ x: some Encodable) throws -> String { String(decoding: try encoder.encode(x), as: UTF8.self) }
        #expect(try body(LearnAnswer.edit("工作邮件都用英文回")) == #"{"answer":"edit","line":"工作邮件都用英文回"}"#)
        #expect(try body(LearnAnswer.no) == #"{"answer":"no"}"#)
        #expect(try body(ReminderPatch.cancelled(reason: "已经交了")) == #"{"reason":"已经交了","status":"cancelled"}"#)
        #expect(try body(ReminderPatch.cancelled(reason: nil)) == #"{"status":"cancelled"}"#)
    }

    func model() throws -> (AppModel, FakeSecretaryClient) {
        let fake = FakeSecretaryClient.demo(device: me, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .milliseconds(5), deltaPace: .zero))
        return (AppModel(client: fake, device: me, store: nil, pairing: nil), fake)
    }

    /// App 里取消它记下的跟进、写了原因：挂在那条决定下面，这一周“你改了”加一；空的原因不发。
    @Test func cancelWithReasonShowsUnderTheDecision() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        let before = try await m.decisions(DecisionQuery()).week
        let call = try #require(m.cache.reminders["rem-call"])
        try await m.cancel(call, reason: "  已经打过了 ")
        #expect(m.cache.reminders["rem-call"]?.status == .cancelled)
        let page = try await m.decisions(DecisionQuery(reminderID: "rem-call"))
        let followup = try #require(page.decisions.first { $0.point == "followup" })
        #expect(followup.corrections.map(\.line) == ["你改了：取消了这条提醒（原因：已经打过了），在 App 里"])
        #expect(page.week.corrected == before.corrected + 1 && page.week.mineTotal == before.mineTotal)

        let vaccine = try #require(m.cache.reminders["rem-vaccine"])
        try await m.cancel(vaccine, reason: "   ")
        let remind = try await fake.decisions(DecisionQuery(reminderID: "rem-vaccine")).decisions.first { $0.point == "remind" }
        #expect(remind?.corrections.map(\.line) == ["你改了：取消了这条提醒，在 App 里"] && remind?.corrections[0].counts == false)
    }

    /// 对话里让它取消的：那一轮下面有“改了”，撤销改回原来的；再点一次原样。
    @Test func undoAChatCorrection() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        let k = await fake.cancelInChat(reminder: "rem-vaccine", turn: 1, reason: "那天不在家")
        try await m.syncOnce(wait: 0)
        let key = TurnKey(conversationID: FakeDemo.vaccine, turn: 1)
        #expect(m.cache.corrections(of: key).map(\.line) == ["取消了提醒「带团子去宠物医院打第二针疫苗」"])
        #expect(m.cache.reminders["rem-vaccine"]?.status == .cancelled)
        try await m.undo(m.cache.corrections[k.id]!)
        #expect(m.cache.corrections[k.id]?.status == .undone)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.reminders["rem-vaccine"]?.status == .active)
        try await m.undo(m.cache.corrections[k.id]!)
        #expect(m.cache.corrections[k.id]?.status == .undone)
    }

    /// “以后都这样吗”：演示里有一条；答“改一下再记”，记下改过的一句（学来的习惯不进同步）；再答不一样的说已经答过了。
    @Test func answerALearn() async throws {
        let (m, _) = try model()
        try await m.syncOnce(wait: 0)
        let message = try #require(m.messages(in: FakeDemo.inbox).first { $0.reason == "learn" })
        let learn = try #require(m.cache.learn(of: message))
        #expect(learn.status == .asked && message.text.contains("。以后都这样吗：\(learn.line)（是：") && learn.noTitle == "只这一次")
        #expect(message.text.hasPrefix("你取消了“周报写完了没有”的跟进，说“工作上的事我自己记着”。"))
        try await m.answer(learn, .edit("没说几点的提醒都定在上午 10 点半"))
        let answered = try #require(m.cache.learns[learn.id])
        #expect(answered.status == .edited && answered.answerText == "记下了（你的习惯）：没说几点的提醒都定在上午 10 点半")
        try await m.syncOnce(wait: 0)
        #expect(answered.habitID == "h5" && m.cache.memory["h5"] == nil)
        try await m.answer(answered, .edit("没说几点的提醒都定在上午 10 点半"))         // 一样的：原样
        await #expect(throws: SecretaryError.api(status: 409, code: "answered", detail: "这一次已经答过了，答的不一样", turn: nil)) {
            try await m.answer(answered, .no)
        }
    }

    /// 答完说一句以后有什么不一样（`effect`）；以前答的没有这一句，照旧。
    @Test func whatIsDifferentFromNowOn() throws {
        func card(_ status: String, _ effect: String, about: String = "habit", habit: String = "null") throws -> Learn {
            try JSONDecoder().decode(Learn.self, from: Data("""
            {"id":"l1","about":"\(about)","line":"没说几点的提醒都定在上午 10 点","status":"\(status)","habit_id":\(habit),"effect":\(effect),"message_id":"p1","created_ms":1,"changed_ms":2}
            """.utf8))
        }
        #expect(try card("yes", "\"记下了，以后没说几点的提醒定在 10:00\"").answerText == "没说几点的提醒都定在上午 10 点：记下了，以后没说几点的提醒定在 10:00")
        #expect(try card("no", "\"只这一次，没记。以后还照上午 9 点，不再问这个\"").answerText == "只这一次，没记。以后还照上午 9 点，不再问这个")
        #expect(try card("no", "\"去掉了，以后不照它办\"").answerText == "去掉了，以后不照它办")
        #expect(try card("no", "null").answerText == "好，不记" && card("asked", "null").answerText == nil)
        // 中间那个按钮：问在用的一条还照不照着办的、问名字的，「不是」不能写成「只这一次」
        #expect(try card("asked", "null").noTitle == "只这一次" && card("asked", "null", habit: "\"h3\"").noTitle == "不是" && card("asked", "null", about: "name").noTitle == "不是")
    }

    /// 问一个名字是不是隐私的也用这一套：答过写“记下了：…”，不说是习惯，也不记成习惯。
    @Test func answerAName() async throws {
        let (m, _) = try model()
        try await m.syncOnce(wait: 0)
        let learn = try #require(m.cache.learns["learn-name"])
        #expect(learn.about == .name && learn.answerText == nil)
        try await m.answer(learn, .no)
        let no = try #require(m.cache.learns[learn.id])
        #expect(no.answerText == "记下了：「白鹭」不是你的隐私，以后不换成代号" && no.habitID == nil)
    }
}
