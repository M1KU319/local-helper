import SwiftUI
import SecretaryCore

/// 这一轮让秘书改的（接口 3.11）：“改了：取消了提醒「交房租」（明天 09:00）”和“撤销”（改回原来的）。
struct TurnCorrections: View {
    @Environment(AppModel.self) private var model
    let key: TurnKey
    @State private var sending = Sending()

    var body: some View {
        let corrections = model.cache.corrections(of: key)
        if !corrections.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(corrections) { c in
                    CorrectionNote(correction: c) { c in sending.run(c.id) { try await model.undo(c) } }
                        .disabled(sending.ids.contains(c.id))
                }
            }
            .errorAlert($sending.failure)
        }
    }
}

struct CorrectionNote: View {
    let correction: Correction
    let undo: (Correction) -> Void

    var body: some View {
        let done = correction.status == .done
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "pencil.line")
            VStack(alignment: .leading, spacing: 3) {
                Text(done ? "改了：" : "改了：（已撤销，改回原来的了）").font(.footnote.weight(.semibold))
                Text(correction.line)
                    .font(.callout)
                    .foregroundStyle(done ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
                    .strikethrough(!done)
                if let reason = correction.reason {
                    Text("原因：\(reason)").font(.caption2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if done {
                Button("撤销") { undo(correction) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
        }
        .font(.footnote)
        .foregroundStyle(done ? AnyShapeStyle(Color.orange) : AnyShapeStyle(.secondary))
        .padding(10)
        .background(Color.orange.opacity(0.07), in: RoundedRectangle(cornerRadius: 12))
    }
}

/// “以后都这样吗”下面的三个答法：是、只这一次（`Learn.noTitle`）、改一下再记（改一行再记）。问发不发云端的：这次发、这类以后都发、这类不发。
/// 发不发云端的，按钮上面写着这次问的是哪几类：点的只管这几类，Mac 上已经换成问别的了就不算，换上现在的那张。
/// 答过的写答了什么。点了一个、还在路上时，几个按钮都点不了：先点“这次发”又点“这类不发”，不会两个都送出去。
struct LearnAnswerView: View {
    @Environment(AppModel.self) private var model
    let learn: Learn
    @State private var editing = false
    @State private var line = ""
    @State private var sending = Sending()

    var body: some View {
        Group {
            if let text = learn.answerText {
                Label(text, systemImage: [.no, .never].contains(learn.status) ? "xmark.circle" : "checkmark.circle")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if let asks = learn.asks {
                VStack(alignment: .leading, spacing: 6) {
                    Text(asks).font(.footnote.weight(.semibold))
                    ViewThatFits(in: .horizontal) {
                        HStack { cloudButtons }
                        VStack(alignment: .leading, spacing: 6) { cloudButtons }
                    }
                    .controlSize(.small)
                }
            } else if editing {
                VStack(alignment: .leading, spacing: 6) {
                    TextField("以后都这样：…", text: $line)
                        .textFieldStyle(.roundedBorder)
                    HStack {
                        Button("记下") { send(.edit(line.trimmingCharacters(in: .whitespacesAndNewlines))) }
                            .buttonStyle(.borderedProminent)
                            .disabled(line.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || line.count > 60)
                        Button("算了") { editing = false }
                            .buttonStyle(.bordered)
                    }
                    .controlSize(.small)
                }
            } else {
                HStack {
                    Button("是") { send(.yes) }.buttonStyle(.borderedProminent)
                    Button(learn.noTitle) { send(.no) }.buttonStyle(.bordered)
                    Button("改一下再记") {
                        line = learn.line
                        editing = true
                    }
                    .buttonStyle(.bordered)
                }
                .controlSize(.small)
            }
        }
        .disabled(!sending.ids.isEmpty)
        .errorAlert($sending.failure)
    }

    @ViewBuilder private var cloudButtons: some View {
        Button("这次发") { send(.once(seen: learn.line)) }.buttonStyle(.borderedProminent)
        Button("这类以后都发") { send(.always(seen: learn.line)) }.buttonStyle(.bordered)
        Button("这类不发") { send(.never(seen: learn.line)) }.buttonStyle(.bordered)
    }

    private func send(_ answer: LearnAnswer) {
        sending.run(learn.id) {
            try await model.answer(learn, answer)
            editing = false
        }
    }
}

/// 取消一条提醒前问一句，可以写原因（不写也行）。重复的提醒说清是以后都不来。没取消成的，写的原因留着，再点取消还在。
struct CancelReason: ViewModifier {
    @Environment(AppModel.self) private var model
    @Binding var reminder: Reminder?
    let sending: Sending
    /// 写了、还没用上的原因，按提醒分。
    @State private var reasons: [String: String] = [:]

    func body(content: Content) -> some View {
        content.alert(title, isPresented: Binding(get: { reminder != nil }, set: { if !$0 { reminder = nil } }),
                      presenting: reminder) { r in
            TextField("原因（可以不写）", text: Binding(get: { reasons[r.id] ?? "" }, set: { reasons[r.id] = $0 }))
            Button(r.isRepeating ? "以后都不提醒" : "取消提醒", role: .destructive) {
                sending.run(r.id) {
                    try await model.cancel(r, reason: reasons[r.id])
                    reasons[r.id] = nil
                }
            }
            Button("先不取消", role: .cancel) { reasons[r.id] = nil }
        } message: { r in
            Text(r.isRepeating ? "这是重复的提醒（\(Fmt.rule(r))），取消后以后都不再来。只想跳过一次，用“跳过下一次”。"
                 : "写了原因，秘书会记着，下次少这样定。")
        }
        .onChange(of: model.erasures) {
            if let r = reminder, model.cache.isErased(r) { reminder = nil }      // 问到一半，它在 Mac 上彻底删了
            reasons = reasons.filter { model.cache.reminders[$0.key] != nil }
        }
    }

    private var title: String {
        guard let r = reminder else { return "" }
        return r.isRepeating ? "以后都不提醒“\(r.text)”？" : "取消“\(r.text)”？"
    }
}

extension View {
    /// 取消提醒前问一句（可以写原因），点了就取消。没取消成的原因写在 `sending.failure`。
    func cancelReason(_ reminder: Binding<Reminder?>, _ sending: Sending) -> some View {
        modifier(CancelReason(reminder: reminder, sending: sending))
    }
}

/// “它替你定的”最上面：这一周到现在它自己定了几处、你改了几处。
struct WeekHeader: View {
    let week: WeekCount

    var body: some View {
        HStack(spacing: 24) {
            number(week.mineTotal, "它自己定的")
            number(week.corrected, "你改了")
            Spacer()
        }
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }

    private func number(_ n: Int, _ label: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("\(n)").font(.title2.weight(.semibold)).monospacedDigit()
            Text(label).font(.caption).foregroundStyle(.secondary)
        }
    }
}
