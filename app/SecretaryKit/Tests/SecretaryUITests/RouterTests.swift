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

    /// 发不发云端：三样的字，和进得去的那一页。
    @Test func consentPage() {
        #expect(Consent.Choice.allCases.map(ConsentView.label) == ["先问我", "可以发", "不发"])
        let router = Router()
        router.openConsent()
        #expect(router.tab == .decisions && router.selection == .consent)
    }

    /// “记住的事”：关于你按节分，“其他”放最后（加的一条记在那里），再是你的习惯；空的那一块只有一节。
    @Test func memoryPageBlocks() {
        func e(_ id: String, _ section: String?, _ kind: MemoryEntry.Kind = .fact) -> MemoryEntry {
            MemoryEntry(id: id, kind: kind, line: id, section: section, conversationID: nil, turn: nil, createdMs: 0)
        }
        let blocks = MemoryView.groups([e("f1", "健康"), e("f2", "其他"), e("f3", "宠物"), e("f4", "健康")])
        #expect(blocks.map(\.title) == ["关于你 · 健康", "关于你 · 宠物", "关于你 · 其他", "你的习惯"])
        #expect(blocks.map { $0.entries.map(\.id) } == [["f1", "f4"], ["f3"], ["f2"], []] && blocks.map(\.adds) == [false, false, true, true])
        #expect(MemoryView.groups([e("h1", nil, .habit), e("f1", nil)]).map(\.title) == ["关于你", "关于你 · 其他", "你的习惯"])
        #expect(MemoryView.groups([]).map(\.title) == ["关于你", "你的习惯"] && MemoryView.groups([]).allSatisfy(\.adds))
        var old = e("f5", "健康")
        (old.status, old.was) = (.replaced, "以前的：2026 年 3 月 2 日记下，2026 年 12 月 25 日改掉")
        let two = MemoryView.groups([e("f1", "健康"), old])
        #expect(two.map(\.title) == ["关于你 · 健康", "关于你 · 其他", "你的习惯", "以前的"] && two.last!.entries.map(\.id) == ["f5"] && !two.last!.adds)
        #expect(MemoryRow.caption(old) == "以前的：2026 年 3 月 2 日记下，2026 年 12 月 25 日改掉 · 你说的")
        (old.status, old.removedBy) = (.removed, "app")
        #expect(MemoryRow.caption(old) == "已去掉" && MemoryView.groups([old]).last!.title == "以前的")
    }

    /// 一条下面的小字；写一句只收一行。
    @Test func memoryRowTexts() {
        let now = Calendar.current.date(bySettingHour: 15, minute: 0, second: 0, of: .now)!
        let at = Int(now.timeIntervalSince1970 * 1000) - 3_600_000
        var e = MemoryEntry(id: "f1", kind: .fact, line: "x", conversationID: "c", turn: 1, createdMs: at - 86_400_000, changedMs: at)
        #expect(MemoryRow.caption(e, now: now) == "昨天 14:00 · 你说的" && MemoryRow.hasWhy(e))
        e.origin = "edited"
        #expect(MemoryRow.caption(e, now: now) == "14:00 · 你改的" && MemoryRow.hasWhy(e))
        (e.status, e.removedBy, e.origin) = (.removed, "app", "written")
        #expect(MemoryRow.caption(e, now: now) == "已去掉" && !MemoryRow.hasWhy(e))
        #expect(MemoryEditor.oneLine(" 对花生\n过敏\r\n") == "对花生 过敏")
        #expect(MemoryEditor.fits("好") && !MemoryEditor.fits(" \n ") && MemoryEditor.fits(String(repeating: "字", count: 200))
                && !MemoryEditor.fits(String(repeating: "字", count: 201)))
    }

    /// 打开“记住的事”：Mac 在侧栏里选中它。
    @Test func openMemory() {
        let router = Router()
        router.openMemory()
        #expect(router.selection == .memory && router.tab == .decisions && router.decisionsPath.isEmpty)
    }

    /// 一轮下面的提醒：第一行谁记的、什么时候，第二行事情本身；两种排法一样。
    @Test func reminderNoteHeaders() {
        let cal = Calendar.current
        let nine = cal.date(bySettingHour: 9, minute: 0, second: 0, of: cal.date(byAdding: .day, value: 1, to: .now)!)!
        var r = Reminder(id: "r", conversationID: "c", text: "面试怎么样了", dueMs: Int(nine.timeIntervalSince1970 * 1000),
                         tz: "Europe/London", status: .active, createdMs: 0, origin: "inferred", turn: 2)
        #expect(ReminderNote(reminder: r, cancel: { _ in }, why: { _ in }).header == "秘书记下了，明天 09:00 来问你：")
        r.origin = "asked"
        r.status = .done
        #expect(ReminderNote(reminder: r, cancel: { _ in }, why: { _ in }).header == "已建提醒，明天 09:00 提醒你：（已完成）")
    }

    /// 重复的提醒：一轮下面写规则；提醒页写“这次到了”和下一次；“提醒到点了”的卡片写这一次怎么样、它还会再来。
    @Test func repeatingReminderTexts() {
        let cal = Calendar.current
        let now = cal.date(bySettingHour: 12, minute: 0, second: 0, of: .now)!
        func ms(_ d: Date) -> Int { Int(d.timeIntervalSince1970 * 1000) }
        let eight = cal.date(bySettingHour: 8, minute: 0, second: 0, of: now)!
        let tomorrow = cal.date(byAdding: .day, value: 1, to: eight)!
        var r = Reminder(id: "r", conversationID: "c", text: "吃药", dueMs: ms(tomorrow), tz: TimeZone.current.identifier, status: .active,
                         createdMs: 0, firedMs: ms(eight), origin: "asked", turn: 1,
                         repeats: Reminder.Repeat(text: "每天 08:00", rule: "DTSTART:20261209T080000\nRRULE:FREQ=DAILY"))
        #expect(ReminderNote(reminder: r, cancel: { _ in }, why: { _ in }).header == "已建重复提醒，每天 08:00：")
        #expect(RepeatingRow.thisTime(r, now: now) == "今天 08:00 那次到了，还没标完成")
        #expect(RepeatingRow.next(r, now: now) == "下一次：明天 08:00（20小时后）")
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "每天 08:00，下一次：明天 08:00")
        r.doneMs = ms(eight) + 600_000
        #expect(RepeatingRow.thisTime(r, now: now) == nil)
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "这次已完成 · 每天 08:00，下一次：明天 08:00")
        r.status = .cancelled
        #expect(ReminderNote(reminder: r, cancel: { _ in }, why: { _ in }).header == "已建重复提醒，每天 08:00：（已取消）")
        #expect(ProactiveCard.repeatLine(r, r.occurrence(firedAtMs: ms(eight)), now: now) == "已取消，以后都不提醒")
    }

    /// 在别的时区建的重复提醒：规则照那边的钟点，写明是哪儿的时间；“下一次”照这台设备的。两边钟点一样的不写。
    @Test func repeatingReminderFromAnotherZone() {
        let here = TimeZone.current.secondsFromGMT()
        let (zone, name) = [("Asia/Tokyo", "日本时间"), ("Europe/London", "英国时间")]
            .first { TimeZone(identifier: $0.0)!.secondsFromGMT() != here }!
        var r = Reminder(id: "r", conversationID: "c", text: "吃药", dueMs: Int(Date.now.timeIntervalSince1970 * 1000), tz: zone,
                         status: .active, createdMs: 0, origin: "asked", turn: 1, repeats: Reminder.Repeat(text: "每天 08:00", rule: ""))
        #expect(Fmt.rule(r) == "\(name)每天 08:00")
        #expect(ReminderNote(reminder: r, cancel: { _ in }, why: { _ in }).header == "已建重复提醒，\(name)每天 08:00：")
        #expect(ProactiveCard.repeatLine(r, .waiting) == "\(name)每天 08:00，下一次：\(Fmt.due(r))")
        r.tz = TimeZone.current.identifier
        #expect(Fmt.rule(r) == "每天 08:00")
        r.tz = "Mars/Olympus"       // 认不出的：时间旁边已经写着原来的时区名
        #expect(Fmt.rule(r) == "每天 08:00")
    }

    /// “它替你定的”里点一条：提醒还在就去提醒页；提醒已经办完、或者是跟进问的、看清单说的，去它所在的对话。
    @Test func openADecision() {
        var cache = Cache()
        var r = Reminder(id: "r", conversationID: "c", text: "交报告", dueMs: 10, tz: "UTC", status: .active, createdMs: 0,
                         origin: "asked", turn: 1)
        cache.apply(.reminder(seq: 1, r))
        let router = Router()
        router.open(Decision(id: "d", seq: 1, createdMs: 0, point: "time", chose: "", why: "", basis: .said,
                             conversationID: "c", turn: 1, reminderID: "r"), cache: cache)
        #expect(router.tab == .reminders && router.selection == .reminders)
        router.open(Decision(id: "d", seq: 2, createdMs: 0, point: "held", chose: "", why: "", basis: .own,
                             conversationID: "c", turn: 1, reminderID: "r"), cache: cache)
        #expect(router.tab == .chats && router.path == ["c"])
        r.status = .done
        cache.apply(.reminder(seq: 2, r))
        router.openDecisions()
        #expect(router.tab == .decisions && router.selection == .decisions)
        router.open(Decision(id: "d", seq: 3, createdMs: 0, point: "followup", chose: "", why: "", basis: .own,
                             conversationID: "c", turn: 1, reminderID: "r"), cache: cache)
        #expect(router.selection == .conversation("c"))
    }

    /// 提醒下面那句原话：你说的写“你说”，秘书自己记下的跟进写“我挑的”；命令行建的没有。
    @Test func originLines() {
        var r = Reminder(id: "r", conversationID: "c", text: "去看牙", dueMs: 10, tz: "UTC", status: .active, createdMs: 0,
                         origin: "heard", turn: nil)
        #expect(OriginLines.said(r) == nil)
        r.when = "明天下午三点"
        #expect(OriginLines.said(r) == "你说“明天下午三点”" && r.isHeard && !r.isInferred)
        r.origin = "inferred"
        r.when = "明天上午"
        #expect(OriginLines.said(r) == "我挑的“明天上午”")
    }

    /// 对话在 Mac 上彻底删了：正开着就退回列表，“发给云端的原文”也关掉；开着别的对话不动。
    @Test func closesAnErasedConversation() {
        let router = Router()
        router.openConversation("gone")
        router.detail = TurnKey(conversationID: "gone", turn: 1)
        router.why = DecisionQuery(reminderID: "r")
        var cache = Cache()
        cache.erase(Erased(conversations: ["other"], reminders: ["other"], turns: [TurnKey(conversationID: "gone", turn: 2)]))
        router.closeErased(cache)
        #expect(router.path == ["gone"] && router.detail != nil && router.why != nil)
        // 只删了开着的这一轮、这条提醒：对话还在。
        cache.erase(Erased(reminders: ["r"], turns: [TurnKey(conversationID: "gone", turn: 1)]))
        router.closeErased(cache)
        #expect(router.path == ["gone"] && router.detail == nil && router.why == nil)
        router.detail = TurnKey(conversationID: "gone", turn: 3)
        cache.erase(Erased(conversations: ["gone"]))
        router.closeErased(cache)
        #expect(router.path.isEmpty && router.selection == nil && router.detail == nil)
    }
}
