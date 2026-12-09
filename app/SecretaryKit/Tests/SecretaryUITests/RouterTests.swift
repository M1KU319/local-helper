import Foundation
import Testing
@testable import SecretaryCore
@testable import SecretaryUI

/// 点开通知时去哪。
@MainActor
struct RouterTests {
    @Test func notificationForAConversationThatIsHere() {
        var cache = Cache()
        cache.merge(Message(id: "m1", conversationID: "c1", seq: 3, role: .assistant, proactive: true, text: "该出发了",
                            createdMs: 1, deviceID: nil, turn: nil))
        let router = Router()
        router.openFromNotification("c1", cache: cache)
        #expect(router.tab == .chats && router.path == ["c1"] && router.selection == .conversation("c1"))
    }

    /// `push-test` 的测试推送：后台不为它写消息，“秘书”对话可能还没建过。打开对话列表，不打开空白的对话页。
    @Test func notificationForSomethingNotHereOpensTheList() {
        let router = Router()
        router.openReminders()
        router.path = ["old"]
        router.openFromNotification("00000000-0000-4000-8000-000000000000", cache: Cache())
        #expect(router.tab == .chats && router.path.isEmpty && router.selection == nil)
        router.openFromNotification(nil, cache: Cache())
        #expect(router.tab == .chats && router.path.isEmpty)
    }

    /// 录音停了的本机通知带着页名：点开跳到录音页。
    @Test func notificationNamingATabOpensThatTab() {
        let router = Router()
        router.openFromNotification(nil, tab: Router.Tab.voice.rawValue, cache: Cache())
        #expect(router.tab == .voice && Router.tabKey == "tab")
    }

    /// 一轮下面的提醒：第一行谁记的、什么时候，第二行事情本身；两种排法一样。
    @Test func reminderNoteHeaders() {
        let cal = Calendar.current
        let nine = cal.date(bySettingHour: 9, minute: 0, second: 0, of: cal.date(byAdding: .day, value: 1, to: .now)!)!
        var r = Reminder(id: "r", conversationID: "c", text: "面试怎么样了", dueMs: Int(nine.timeIntervalSince1970 * 1000),
                         tz: "Europe/London", status: .active, createdMs: 0, origin: "inferred", turn: 2)
        #expect(ReminderNote(reminder: r, cancel: { _ in }).header == "秘书记下了，明天 09:00 来问你：")
        r.origin = "asked"
        r.status = .done
        #expect(ReminderNote(reminder: r, cancel: { _ in }).header == "已建提醒，明天 09:00 提醒你：（已完成）")
    }

    /// 重复的提醒：一轮下面写规则；提醒页写“这次到了”和下一次；“提醒到点了”的卡片写这一次怎么样、它还会再来。
    @Test func repeatingReminderTexts() {
        let cal = Calendar.current
        let now = cal.date(bySettingHour: 12, minute: 0, second: 0, of: .now)!
        func ms(_ d: Date) -> Int { Int(d.timeIntervalSince1970 * 1000) }
        let eight = cal.date(bySettingHour: 8, minute: 0, second: 0, of: now)!
        let tomorrow = cal.date(byAdding: .day, value: 1, to: eight)!
        var r = Reminder(id: "r", conversationID: "c", text: "吃药", dueMs: ms(tomorrow), tz: "Europe/London", status: .active,
                         createdMs: 0, firedMs: ms(eight), origin: "asked", turn: 1,
                         repeats: Reminder.Repeat(text: "每天 08:00", rule: "DTSTART:20261209T080000\nRRULE:FREQ=DAILY"))
        #expect(ReminderNote(reminder: r, cancel: { _ in }).header == "已建重复提醒，每天 08:00：")
        #expect(RepeatingRow.thisTime(r, now: now) == "今天 08:00 那次到了，还没标完成")
        #expect(RepeatingRow.next(r, now: now) == "下一次：明天 08:00（20小时后）")
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "每天 08:00，下一次：明天 08:00")
        r.doneMs = ms(eight) + 600_000
        #expect(RepeatingRow.thisTime(r, now: now) == nil)
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "这次已完成 · 每天 08:00，下一次：明天 08:00")
        r.status = .cancelled
        #expect(ReminderNote(reminder: r, cancel: { _ in }).header == "已建重复提醒，每天 08:00：（已取消）")
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "已取消，以后都不提醒")
    }

    /// 对话在 Mac 上彻底删了：正开着就退回列表，“发给云端的原文”也关掉；开着别的对话不动。
    @Test func closesAnErasedConversation() {
        let router = Router()
        router.openConversation("gone")
        router.detail = TurnKey(conversationID: "gone", turn: 1)
        router.closeErased("other")
        #expect(router.path == ["gone"] && router.detail != nil)
        router.closeErased("gone")
        #expect(router.path.isEmpty && router.selection == nil && router.detail == nil)
    }
}
