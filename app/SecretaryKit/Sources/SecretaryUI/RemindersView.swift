import SwiftUI
import SecretaryCore

/// 提醒：到点了的、将来的。列表从同步来。
/// 一次性的可以标完成、推迟、取消。重复的占一行，写规则和下一次：这次到了还没标的可以“完成这一次”，
/// 另有“跳过下一次”和“以后都不提醒”（先问一句）。
struct RemindersView: View {
    @Environment(AppModel.self) private var model
    @State private var failure: String?
    @State private var stopping: Reminder?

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
        .confirmationDialog(stopping.map { "以后都不提醒“\($0.text)”？" } ?? "", isPresented: Binding(
            get: { stopping != nil }, set: { if !$0 { stopping = nil } }), titleVisibility: .visible, presenting: stopping) { r in
            Button("以后都不提醒", role: .destructive) { act(.cancel, r) }
            Button("先不取消", role: .cancel) {}
        } message: { r in
            Text("这是重复的提醒（\(r.repeats?.text ?? "")），取消后以后都不再来。只想跳过一次，用“跳过下一次”。")
        }
        .errorAlert($failure)
    }

    @ViewBuilder
    private func row(_ r: Reminder, isDue: Bool, now: Date) -> some View {
        if r.isRepeating {
            RepeatingRow(reminder: r, now: now, act: act, stop: { stopping = $0 })
        } else {
            ReminderRow(reminder: r, isDue: isDue, now: now, act: act)
        }
    }

    private func act(_ action: ReminderRow.Action, _ reminder: Reminder) {
        Task {
            do {
                switch action {
                case .complete: try await model.complete(reminder)
                case .snooze(let until): try await model.snooze(reminder, untilMs: until)
                case .cancel: try await model.cancel(reminder)
                case .skipNext: try await model.skipNext(reminder)
                }
            } catch {
                failure = SecretaryError.message(error)
            }
        }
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
                if let memo = reminder.memo {
                    Text("\(Image(systemName: "waveform")) \(memo.label(now: now))")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Text("\(Fmt.due(reminder.dueMs, now: now)) · \(Fmt.relative(reminder.dueMs, now: now))"
                     + (reminder.firedMs == nil ? "" : " · 已提醒过"))
                    .font(.caption)
                    .foregroundStyle(isDue ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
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
        #if os(iOS)
        .swipeActions(edge: .leading) {
            Button("完成") { act(.complete, reminder) }.tint(.green)
        }
        .swipeActions(edge: .trailing) {
            Button("取消", role: .destructive) { act(.cancel, reminder) }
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

/// 重复的提醒：一行，写规则（入口写好的那句）和下一次。按钮上分清“只管这一次”和“以后都不提醒”。
struct RepeatingRow: View {
    let reminder: Reminder
    let now: Date
    let act: (ReminderRow.Action, Reminder) -> Void
    /// 点了“以后都不提醒”：先问一句。
    let stop: (Reminder) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "repeat")
                .font(.title3)
                .foregroundStyle(reminder.awaitingDone ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
                .accessibilityLabel("重复的提醒")
            VStack(alignment: .leading, spacing: 4) {
                Text(reminder.text)
                Text(reminder.repeats!.text).font(.caption).foregroundStyle(.secondary)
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
                }
                .controlSize(.small)
                .fixedSize()
                .padding(.top, 2)
            }
        }
        .padding(.vertical, 2)
        #if os(iOS)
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
