import SwiftUI
import SecretaryCore

/// 提醒：到点了的、将来的。可以标完成、推迟、取消。列表从同步来。
struct RemindersView: View {
    @Environment(AppModel.self) private var model
    @State private var failure: String?

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            let now = context.date
            let (due, upcoming) = model.reminders(now: Int(now.timeIntervalSince1970 * 1000))
            List {
                Section("到点了") {
                    if due.isEmpty {
                        Text("没有").foregroundStyle(.secondary)
                    }
                    ForEach(due) { ReminderRow(reminder: $0, isDue: true, now: now, act: act) }
                }
                Section("将来") {
                    if upcoming.isEmpty {
                        Text("没有").foregroundStyle(.secondary)
                    }
                    ForEach(upcoming) { ReminderRow(reminder: $0, isDue: false, now: now, act: act) }
                }
            }
        }
        .navigationTitle("提醒")
        .errorAlert($failure)
    }

    private func act(_ action: ReminderRow.Action, _ reminder: Reminder) {
        Task {
            do {
                switch action {
                case .complete: try await model.complete(reminder)
                case .snooze(let until): try await model.snooze(reminder, untilMs: until)
                case .cancel: try await model.cancel(reminder)
                }
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

struct ReminderRow: View {
    enum Action {
        case complete
        case snooze(untilMs: Int)
        case cancel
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
