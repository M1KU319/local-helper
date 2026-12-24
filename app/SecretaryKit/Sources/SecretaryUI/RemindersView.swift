import SwiftUI
import SecretaryCore

/// 提醒：到点了的、将来的。列表从同步来。
/// 一次性的可以标完成、推迟、取消。重复的占一行，写规则和下一次：这次到了还没标的可以“完成这一次”，
/// 另有“跳过下一次”和“以后都不提醒”。取消都先问一句，可以写原因。
struct RemindersView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @State private var sending = Sending()
    /// 跳过下一次没跳成，说一句为什么。
    @State private var notSkipped: String?
    @State private var cancelling: Reminder?
    /// 正打开着的“为什么”。
    @State private var why: DecisionQuery?

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            let now = context.date
            let (due, upcoming) = model.reminders(now: Int(now.timeIntervalSince1970 * 1000))
            ScrollViewReader { proxy in
            List {
                Section("到点了") {
                    if due.isEmpty {
                        Text("没有").foregroundStyle(.secondary)
                    }
                    ForEach(due) { row($0, isDue: true, now: now) }
                }
                Section("将来") {
                    if upcoming.isEmpty {
                        Text("没有").foregroundStyle(.secondary)
                    }
                    ForEach(upcoming) { row($0, isDue: false, now: now).id($0.id) }
                }
            }
            .modifier(ScrollForScreenshot(proxy: proxy, id: upcoming.last?.id ?? ""))
            }
        }
        .navigationTitle("提醒")
        .cancelReason($cancelling, sending)
        .task(id: router.cancelling) {
            guard let id = router.cancelling else { return }
            router.cancelling = nil
            cancelling = model.cache.reminders[id]
        }
        .sheet(item: $why) { WhySheet(query: $0) }
        .errorAlert($sending.failure)
        .alert("没跳过", isPresented: Binding(get: { notSkipped != nil }, set: { if !$0 { notSkipped = nil } })) {
            Button("好") {}
        } message: {
            Text(notSkipped ?? "")
        }
    }

    private func row(_ r: Reminder, isDue: Bool, now: Date) -> some View {
        let why = { (r: Reminder) in self.why = DecisionQuery(reminderID: r.id) }
        return Group {
            if r.isRepeating {
                RepeatingRow(reminder: r, now: now, act: act, stop: { cancelling = $0 }, why: why)
            } else {
                ReminderRow(reminder: r, isDue: isDue, now: now, act: act, why: why)
            }
        }
        .disabled(sending.ids.contains(r.id))
    }

    private func act(_ action: ReminderRow.Action, _ reminder: Reminder) {
        switch action {
        case .complete: sending.run(reminder.id) { try await model.complete(reminder) }
        case .snooze(let until): sending.run(reminder.id) { try await model.snooze(reminder, untilMs: until) }
        case .cancel: cancelling = reminder
        case .skipNext: sending.run(reminder.id) { notSkipped = try await Self.skipNext(reminder, model) }
        }
    }

    /// 跳过下一次。Mac 只跳这一行上写着的那一次；它已经不是下一次了（响过了、挪过了），就什么都不变（`done_ms` 没动），
    /// 返回要说的一句。跳过了返回 nil。
    static func skipNext(_ reminder: Reminder, _ model: AppModel) async throws -> String? {
        try await model.skipNext(reminder)
        guard let now = model.cache.reminders[reminder.id], now.status == .active, now.doneMs == reminder.doneMs else { return nil }
        return (now.firedMs ?? 0) >= reminder.dueMs ? "这一次已经过了，没跳。" : "这一次改过时间了，没跳。"
    }
}

/// 一次性的提醒。
struct ReminderRow: View {
    enum Action {
        case complete
        case snooze(untilMs: Int)
        case cancel
        case skipNext
    }

    let reminder: Reminder
    let isDue: Bool
    let now: Date
    let act: (Action, Reminder) -> Void
    /// 点了“为什么”。
    let why: (Reminder) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Button { act(.complete, reminder) } label: {
                Image(systemName: "circle").font(.title3).foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help("标完成")
            .accessibilityLabel("标完成")
            VStack(alignment: .leading, spacing: 3) {
                Text(reminder.text)
                if reminder.isInferred {
                    Text("\(Image(systemName: "sparkles")) 秘书记下的，到时候回头问你")
                        .font(.caption2)
                        .foregroundStyle(.indigo)
                }
                OriginLines(reminder: reminder, now: now)
                Text("\(Fmt.due(reminder.dueMs, now: now)) · \(Fmt.relative(reminder.dueMs, now: now))"
                     + (reminder.firedMs == nil ? "" : " · 已提醒过"))
                    .font(.caption)
                    .foregroundStyle(isDue ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
                WhyButton { why(reminder) }
            }
            Spacer()
            Menu {
                Section("推迟") {
                    Button("10 分钟后") { act(.snooze(untilMs: ms(now.addingTimeInterval(600))), reminder) }
                    Button("1 小时后") { act(.snooze(untilMs: ms(now.addingTimeInterval(3600))), reminder) }
                    Button("明天上午 9 点") { act(.snooze(untilMs: ms(tomorrowNine)), reminder) }
                }
                Button("取消这条提醒", role: .destructive) { act(.cancel, reminder) }
            } label: {
                Image(systemName: "ellipsis.circle").font(.title3)
            }
            .menuIndicator(.hidden)
            .buttonStyle(.borderless)
            .fixedSize()
            .accessibilityLabel("推迟或取消")
        }
        .padding(.vertical, 2)
        #if os(macOS)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] }      // 不设的话，隔开两条的线从最后一行的“为什么”后面才开始
        #else
        .swipeActions(edge: .leading) {
            Button("完成") { act(.complete, reminder) }.tint(.green)
        }
        .swipeActions(edge: .trailing) {
            // 不带 `role: .destructive`：带了，系统先把这一行收起来，可是还要问一句，他可能不取消。
            Button("取消") { act(.cancel, reminder) }.tint(.red)
            Button("推迟 1 小时") { act(.snooze(untilMs: ms(now.addingTimeInterval(3600))), reminder) }.tint(.orange)
        }
        #endif
    }

    private var tomorrowNine: Date {
        let cal = Calendar.current
        let tomorrow = cal.date(byAdding: .day, value: 1, to: now)!
        return cal.date(bySettingHour: 9, minute: 0, second: 0, of: tomorrow)!
    }

    private func ms(_ d: Date) -> Int { Int(d.timeIntervalSince1970 * 1000) }
}

/// 提醒从哪来：口述备忘里听出来的标一句；说时间的原话（“你说‘下周三下午’”，跟进的是“我挑的‘明天上午’”）；
/// 出自哪条口述备忘。怎么换算成这个时间的，点“为什么”看。
struct OriginLines: View {
    let reminder: Reminder
    let now: Date

    var body: some View {
        if reminder.isHeard {
            Text("\(Image(systemName: "ear")) 我听出来的：你没说“提醒我”")
                .font(.caption2)
                .foregroundStyle(.indigo)
        }
        if let line = Self.said(reminder) {
            Text(line).font(.caption2).foregroundStyle(.secondary)
        }
        if let memo = reminder.memo {
            Text("\(Image(systemName: "waveform")) \(memo.label(now: now))")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }

    /// “你说‘下周三下午’”；秘书自己记下的跟进是“我挑的‘明天上午’”。命令行建的没有原话。
    static func said(_ r: Reminder) -> String? {
        guard let when = r.when else { return nil }
        return r.isInferred ? "我挑的“\(when)”" : "你说“\(when)”"
    }
}

/// 重复的提醒：一行，写规则（入口写好的那句）和下一次。按钮上分清“只管这一次”和“以后都不提醒”。
struct RepeatingRow: View {
    let reminder: Reminder
    let now: Date
    let act: (ReminderRow.Action, Reminder) -> Void
    /// 点了“以后都不提醒”：先问一句。
    let stop: (Reminder) -> Void
    /// 点了“为什么”。
    let why: (Reminder) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "repeat")
                .font(.title3)
                .foregroundStyle(reminder.awaitingDone ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
                .accessibilityLabel("重复的提醒")
            VStack(alignment: .leading, spacing: 4) {
                Text(reminder.text)
                Text(reminder.repeats!.text).font(.caption).foregroundStyle(.secondary)
                OriginLines(reminder: reminder, now: now)
                if let line = Self.thisTime(reminder, now: now) {
                    Text(line).font(.caption).foregroundStyle(.red)
                }
                Text(Self.next(reminder, now: now)).font(.caption).foregroundStyle(.secondary)
                // 上一行只管这一次（到了还没标的那次），下一行管以后。
                if reminder.awaitingDone {
                    Button("完成这一次") { act(.complete, reminder) }
                        .buttonStyle(.borderedProminent)
                        .tint(.green)
                        .controlSize(.small)
                        .padding(.top, 2)
                }
                HStack(spacing: 8) {
                    Button("跳过下一次") { act(.skipNext, reminder) }
                        .buttonStyle(.bordered)
                    Button("以后都不提醒", role: .destructive) { stop(reminder) }
                        .buttonStyle(.bordered)
                    WhyButton { why(reminder) }
                }
                .controlSize(.small)
                .fixedSize()
                .padding(.top, 2)
            }
        }
        .padding(.vertical, 2)
        #if os(macOS)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] }      // 不设的话，隔开两条的线从最后一行的“为什么”后面才开始
        #else
        .swipeActions(edge: .leading) {
            if reminder.awaitingDone {
                Button("完成这一次") { act(.complete, reminder) }.tint(.green)
            }
        }
        .swipeActions(edge: .trailing) {
            Button("以后都不提醒") { stop(reminder) }.tint(.red)
            Button("跳过下一次") { act(.skipNext, reminder) }.tint(.orange)
        }
        #endif
    }

    /// 这次到了、还没标完成：“今天 08:00 那次到了，还没标完成”。
    static func thisTime(_ r: Reminder, now: Date = .now) -> String? {
        guard r.awaitingDone, let fired = r.firedMs else { return nil }
        return "\(Fmt.due(fired, now: now)) 那次到了，还没标完成"
    }

    /// “下一次：明天 08:00（10 小时后）”。
    static func next(_ r: Reminder, now: Date = .now) -> String {
        "下一次：\(Fmt.due(r.dueMs, now: now))（\(Fmt.relative(r.dueMs, now: now))）"
    }
}
