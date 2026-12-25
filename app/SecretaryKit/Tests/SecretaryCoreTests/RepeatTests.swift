import Foundation
import Testing
@testable import SecretaryCore

/// 重复的提醒（接口 3.1、3.4）：编的数据。
struct RepeatTests {
    static let json = #"""
        {"id":"r1","conversation_id":"c1","text":"吃药","due_ms":2000,"tz":"Europe/London","status":"active","created_ms":1,
         "fired_ms":1000,"origin":"asked","turn":3,"repeat":{"text":"每天 08:00","rule":"DTSTART:20261209T080000\nRRULE:FREQ=DAILY","until_ms":null},
         "done_ms":null}
        """#

    @Test func decodesRepeatAndDone() throws {
        let r = try JSONDecoder().decode(Reminder.self, from: Data(Self.json.utf8))
        #expect(r.repeats == Reminder.Repeat(text: "每天 08:00", rule: "DTSTART:20261209T080000\nRRULE:FREQ=DAILY"))
        #expect(r.isRepeating && r.awaitingDone && r.doneMs == nil)
        let once = try JSONDecoder().decode(Reminder.self, from: Data(#"{"id":"r2","conversation_id":null,"text":"t","due_ms":1,"tz":"Europe/London","status":"active","created_ms":0,"fired_ms":null,"repeat":null,"done_ms":null}"#.utf8))
        #expect(!once.isRepeating && !once.awaitingDone)
    }

    @Test func skipNextIsItsOwnPatch() throws {
        let e = JSONEncoder()
        e.outputFormatting = .sortedKeys
        #expect(String(decoding: try e.encode(ReminderPatch.skipNext(dueMs: 2000)), as: UTF8.self) == #"{"due_ms":2000,"skip":"next"}"#)
        #expect(String(decoding: try e.encode(ReminderPatch.done), as: UTF8.self) == #"{"status":"done"}"#)
    }

    /// 最近一次到了还没标：到点了；标过了（done_ms 不早于 fired_ms）：将来。下一次永远在 due_ms。
    @Test func dueOrUpcoming() throws {
        var r = try JSONDecoder().decode(Reminder.self, from: Data(Self.json.utf8))
        var c = Cache()
        c.apply(.reminder(seq: 1, r))
        #expect(c.activeReminders(now: 1500).due.map(\.id) == ["r1"])
        r.doneMs = 1200
        c.apply(.reminder(seq: 2, r))
        #expect(c.activeReminders(now: 1500).due.isEmpty && c.activeReminders(now: 1500).upcoming.map(\.id) == ["r1"])
        // 一次性的照旧看 due_ms。
        c.apply(.reminder(seq: 3, Reminder(id: "once", conversationID: nil, text: "t", dueMs: 1400, tz: "Europe/London",
                                            status: .active, createdMs: 0)))
        #expect(c.activeReminders(now: 1500).due.map(\.id) == ["once"])
    }

    /// 一条“提醒到点了”的消息是哪一次：最近这一次（不早于 fired_ms）还是以前的。
    @Test func occurrenceOfAMessage() throws {
        var r = try JSONDecoder().decode(Reminder.self, from: Data(Self.json.utf8))
        #expect(r.occurrence(firedAtMs: 1000) == .waiting)
        #expect(r.occurrence(firedAtMs: 1003) == .waiting)
        #expect(r.occurrence(firedAtMs: 400) == .past)
        r.doneMs = 1100
        #expect(r.occurrence(firedAtMs: 1000) == .done)
        r.status = .done
        r.doneMs = nil
        #expect(r.occurrence(firedAtMs: 1000) == .ended && r.occurrence(firedAtMs: 400) == .ended)
        r.status = .cancelled
        #expect(r.occurrence(firedAtMs: 1000) == .cancelled)
    }

    /// 假后台照接口 3.4：标完成只管到点的那一次（连点两下不跳过下一次）；跳过下一次推到再下一次；
    /// 带截止的跳过最后一次就结束；一次性的不能跳过；取消是整条。
    @Test func fakeBackendFollowsTheRules() async throws {
        let device = DeviceInfo(name: "测试", platform: .ios, appVersion: "1", osVersion: "1")
        let fake = FakeSecretaryClient.demo(device: device, deviceID: "dev_3fa109bc77de0a1b")
        var pill = try #require(await fake.world.reminders["rem-pill"])
        #expect(pill.awaitingDone)
        let due = pill.dueMs
        // 这一次还没标完成就跳过下一次：这一次还是没标。
        pill = try await fake.update(reminder: "rem-pill", .skipNext(dueMs: due))
        #expect(pill.awaitingDone && pill.skippedMs == due && pill.dueMs == due + 86_400_000)
        pill = try await fake.update(reminder: "rem-pill", .done)
        #expect(!pill.awaitingDone && pill.status == .active && pill.dueMs == due + 86_400_000 && pill.doneMs != nil)
        let again = try await fake.update(reminder: "rem-pill", .done)
        #expect(again == pill)
        let skipped = try await fake.update(reminder: "rem-pill", .skipNext(dueMs: due + 86_400_000))
        #expect(skipped.dueMs == due + 2 * 86_400_000 && skipped.status == .active && skipped.doneMs == pill.doneMs)
        // 同一下又送了一遍（回答丢了）：说的那一次已经跳过了，不再跳。
        #expect(try await fake.update(reminder: "rem-pill", .skipNext(dueMs: due + 86_400_000)) == skipped)

        var words = try #require(await fake.world.reminders["rem-words"])
        while words.status == .active { words = try await fake.update(reminder: "rem-words", .skipNext(dueMs: words.dueMs)) }
        #expect(words.status == .done && words.dueMs <= words.repeats!.untilMs!)

        await #expect(throws: SecretaryError.api(status: 400, code: "bad_request", detail: "只有还在提醒的重复提醒能跳过下一次", turn: nil)) {
            try await fake.update(reminder: "rem-pdf", .skipNext(dueMs: 0))
        }
        #expect(try await fake.update(reminder: "rem-bp-am", .cancelled(reason: nil)).status == .cancelled)
    }

    /// 一句话里说了两个时刻：两条，同一轮；说“这周”的带截止。
    @Test func fakeBackendBuildsRepeatsFromWhatYouSay() async throws {
        let device = DeviceInfo(name: "测试", platform: .ios, appVersion: "1", osVersion: "1")
        let fake = FakeSecretaryClient.demo(device: device, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .zero, deltaPace: .zero))
        for try await _ in fake.send(SendRequest(conversationID: "c-new", messageID: "m1", text: "每天早晚 8 点提醒我量血压")) {}
        let made = await fake.world.reminders.values.filter { $0.conversationID == "c-new" }.sorted { $0.repeats!.text < $1.repeats!.text }
        #expect(made.map { $0.repeats!.text } == ["每天 08:00", "每天 20:00"])
        #expect(Set(made.map(\.turn)) == [1] && made.allSatisfy { $0.text == "量血压" && $0.repeats!.untilMs == nil })
        for try await _ in fake.send(SendRequest(conversationID: "c-new", messageID: "m2", text: "这周每天晚上 10 点提醒我背单词")) {}
        let words = try #require(await fake.world.reminders.values.first { $0.text == "背单词" && $0.conversationID == "c-new" })
        #expect(words.repeats!.text.hasPrefix("每天 22:00，到 ") && words.repeats!.text.hasSuffix("日为止") && words.repeats!.untilMs != nil)
    }

    /// 一句话里建的几条重复提醒，按一天里的钟点排：08:00 在 20:00 前面（虽然今晚 20:00 比明早 08:00 先到）。
    @Test func sameTurnRepeatsInClockOrder() {
        var c = Cache()
        let cal = Calendar.current
        let now = Date()
        let tonight = cal.date(bySettingHour: 20, minute: 0, second: 0, of: now)!
        let morning = cal.date(byAdding: .day, value: 1, to: cal.date(bySettingHour: 8, minute: 0, second: 0, of: now)!)!
        for (id, d, text) in [("pm", tonight, "每天 20:00"), ("am", morning, "每天 08:00")] {
            c.apply(.reminder(seq: 1, Reminder(id: id, conversationID: "c", text: "量血压", dueMs: Int(d.timeIntervalSince1970 * 1000),
                                                tz: TimeZone.current.identifier, status: .active, createdMs: 5, origin: "asked",
                                                turn: 3, repeats: Reminder.Repeat(text: text, rule: ""))))
        }
        #expect(c.reminders(of: TurnKey(conversationID: "c", turn: 3)).map(\.id) == ["am", "pm"])
    }
}
