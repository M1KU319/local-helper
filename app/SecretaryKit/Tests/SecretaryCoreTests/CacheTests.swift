import Foundation
import Testing
@testable import SecretaryCore

struct CacheTests {
    func msg(_ id: String, seq: Int?, role: Message.Role = .user, turn: Int? = nil, text: String = "x",
             conversation: String = "c1", created: Int = 0) -> Message {
        Message(id: id, conversationID: conversation, seq: seq, role: role, proactive: false, text: text,
                createdMs: created, deviceID: nil, turn: turn, place: seq)
    }

    func turn(_ n: Int, _ status: Turn.Status, conversation: String = "c1") -> Turn {
        Turn(conversationID: conversation, turn: n, questionMessageID: "q\(n)", answerMessageID: nil, status: status,
             error: nil, startedMs: 0, endedMs: nil, model: nil)
    }

    @Test func mergeBySeq() {
        var c = Cache()
        c.merge(msg("a", seq: 10))
        c.merge(msg("pending", seq: nil, created: 5))
        c.merge(msg("b", seq: 12))
        #expect(c.messages["c1"]!.map(\.id) == ["a", "b", "pending"])

        // 后台收下了本机刚发的那条：带上 seq，挪到该在的位置。
        #expect(c.merge(msg("pending", seq: 11, turn: 1)) == false)
        #expect(c.messages["c1"]!.map(\.id) == ["a", "pending", "b"])

        // seq 小的不覆盖大的；没有 seq 的不覆盖有 seq 的。
        c.merge(msg("b", seq: 9, text: "旧"))
        c.merge(msg("b", seq: nil, text: "本机"))
        #expect(c.messages["c1"]!.last!.text == "x")
        c.merge(msg("b", seq: 15, text: "新"))
        #expect(c.messages["c1"]!.last!.text == "新")
    }

    /// “为什么”一条都没有：从你的话、备忘、跟进来的提醒，说没有留下（没记，或者删了）；命令行建的，本来就没有。
    @Test func whyThereIsNoReason() {
        var c = Cache()
        func reminder(_ id: String, origin: String, turn: Int?) -> Reminder {
            Reminder(id: id, conversationID: "c1", text: "交报告", dueMs: 1, tz: "Europe/London", status: .active, createdMs: 1, origin: origin, turn: turn)
        }
        c.put(reminder("said", origin: "asked", turn: 2), asOf: nil)
        c.put(reminder("typed", origin: "asked", turn: nil), asOf: nil)
        c.put(reminder("mine", origin: "inferred", turn: nil), asOf: nil)
        #expect(["said", "mine", "typed"].map { c.unexplained(DecisionQuery(reminderID: $0)).title } == ["没有留下为什么的记录", "没有留下为什么的记录", "没有记下替你定的事"])
        #expect(c.unexplained(DecisionQuery(memoryID: "f1")).text == "这条是你自己写的，不是秘书定的。")
    }

    @Test func derivedFromSync() {
        var c = Cache()
        let page = SyncPage(items: [
            .conversation(seq: 1, Conversation(id: "c1", title: "周五", createdMs: 1)),
            .message(seq: 2, msg("q1", seq: 2, turn: 1, created: 2)),
        ], cursor: "2", more: false, freshness: ["secretary": SourceFreshness(lastReceived: "r", lastEvent: "e")])
        #expect(c.apply(page).isEmpty)
        #expect(c.cursor == "2")
        #expect(c.freshness["secretary"]??.lastEvent == "e")

        // 有提问、没有轮次记录：在跑。sent 也在跑；done 就不跑了。
        #expect(c.runningTurn(in: "c1") == 1)
        c.apply(.turn(seq: 3, turn(1, .sent)))
        #expect(c.runningTurn(in: "c1") == 1)
        c.apply(.turn(seq: 4, turn(1, .done)))
        let answer = c.apply(.message(seq: 4, msg("c1/1", seq: 4, role: .assistant, turn: 1, text: "答", created: 4)))
        #expect(answer?.id == "c1/1")
        #expect(c.runningTurn(in: "c1") == nil)

        #expect(c.lastMessage(in: "c1")?.text == "答")
        #expect(c.unread(in: "c1") == 1)
        c.markRead("c1")
        #expect(c.unread(in: "c1") == 0)

        // 同一条再来一遍不算新的。
        #expect(c.apply(.message(seq: 4, msg("c1/1", seq: 4, role: .assistant, turn: 1, text: "答", created: 4))) == nil)
    }

    @Test func olderVersionsDoNotOverwrite() {
        var c = Cache()
        // 流里的 done 先到（seq 5），同步晚一步才带来 sent 版（seq 3）：仍是 done。
        c.set(turn(1, .done), seq: 5)
        c.apply(.turn(seq: 3, turn(1, .sent)))
        #expect(c.turn(TurnKey(conversationID: "c1", turn: 1))?.status == .done)
        // 本机先记的失败（不知道 seq）：同步来的哪一版都覆盖它。
        c.set(turn(2, .failed), seq: nil)
        c.apply(.turn(seq: 7, turn(2, .sent)))
        #expect(c.turn(TurnKey(conversationID: "c1", turn: 2))?.status == .sent)

        let r = Reminder(id: "r", conversationID: nil, text: "t", dueMs: 1, tz: "Europe/London", status: .active, createdMs: 0)
        var done = r
        done.status = .done
        c.apply(.reminder(seq: 9, done))
        c.apply(.reminder(seq: 8, r))
        #expect(c.reminders["r"]?.status == .done)
        c.apply(.conversation(seq: 4, Conversation(id: "c1", title: "新标题", createdMs: 1)))
        c.apply(.conversation(seq: 2, Conversation(id: "c1", title: "旧标题", createdMs: 1)))
        #expect(c.conversations["c1"]?.title == "新标题")
    }

    /// 后台跳过不给 App 的记录时，没有条目游标也往前走：照样存下来。
    @Test func cursorMovesWithoutItems() {
        var c = Cache()
        #expect(c.apply(SyncPage(items: [], cursor: "37", more: true, freshness: [:])).isEmpty)
        #expect(c.cursor == "37")
    }

    @Test func conversationOrderAndReminders() {
        var c = Cache()
        c.apply(.conversation(seq: 1, Conversation(id: "old", title: "旧", createdMs: 1)))
        c.apply(.conversation(seq: 2, Conversation(id: "new", title: "新", createdMs: 2)))
        #expect(c.conversationList.map(\.id) == ["new", "old"])
        c.apply(.message(seq: 3, msg("m", seq: 3, conversation: "old", created: 10)))
        #expect(c.conversationList.map(\.id) == ["old", "new"])

        func reminder(_ id: String, due: Int, _ status: Reminder.Status = .active) -> SyncItem {
            .reminder(seq: 9, Reminder(id: id, conversationID: nil, text: id, dueMs: due, tz: "Europe/London",
                                       status: status, createdMs: 0))
        }
        c.apply(reminder("later", due: 300))
        c.apply(reminder("past", due: 50))
        c.apply(reminder("soon", due: 200))
        c.apply(reminder("finished", due: 10, .done))
        let (due, upcoming) = c.activeReminders(now: 100)
        #expect(due.map(\.id) == ["past"])
        #expect(upcoming.map(\.id) == ["soon", "later"])
    }

    @Test func fileStoreRoundTrip() throws {
        let store = tempStore()
        defer { try? FileManager.default.removeItem(at: store.directory) }
        #expect(try store.directory.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
        #expect(try store.load().cache == Cache())

        var c = Cache()
        c.apply(.conversation(seq: 1, Conversation(id: "c1", title: "周五", createdMs: 1)))
        c.merge(msg("m", seq: 2))
        try store.save(c)
        #expect(try store.load().cache == c)

        #expect(try store.load().device.notifications == false)
        let state = DeviceState(notifications: true)
        try store.save(state)
        #expect(try store.load().device == state)
    }
}
