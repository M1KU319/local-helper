import SwiftUI
import SecretaryCore

/// 对话页：消息流、正在收的一轮、输入框。
struct ChatView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    let conversationID: String
    @State private var draft = ""
    @State private var failure: String?

    var body: some View {
        let messages = model.messages(in: conversationID)
        let live = model.live[conversationID]
        ScrollView {
            // 不用 LazyVStack：Markdown 的高度要排完版才知道，懒加载时“一打开就在最底下”会停在半路。
            VStack(alignment: .leading, spacing: 16) {
                if messages.isEmpty, live == nil {
                    ContentUnavailableView("问秘书一件事", systemImage: "text.bubble",
                                           description: Text("先在本机查你的记录、把名字换成代号，再交给云端回答。"))
                        .padding(.top, 60)
                }
                ForEach(messages) { row($0) }
                if let live {
                    LiveTurnView(live: live)
                }
            }
            .padding(.horizontal)
            .padding(.vertical, 12)
        }
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .defaultScrollAnchor(.bottom, for: .sizeChanges)
        .safeAreaInset(edge: .bottom) {
            Composer(draft: $draft, running: model.isRunning(conversationID),
                     canStop: live?.turn != nil && live?.stopping == false,
                     send: send, stop: stop)
        }
        .navigationTitle(model.title(of: conversationID))
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .onAppear { model.open(conversationID) }
        .onDisappear { model.close(conversationID) }
        .errorAlert($failure)
    }

    @ViewBuilder
    private func row(_ m: Message) -> some View {
        switch m.role {
        case .user:
            UserMessageView(message: m, conversationID: conversationID)
        case .assistant where m.proactive:
            ProactiveCard(message: m)
        case .assistant:
            AnswerCard(message: m) {
                if let turn = m.turn { router.detail = TurnKey(conversationID: conversationID, turn: turn) }
            }
        }
    }

    private func send() {
        model.send(draft, in: conversationID)
        draft = ""
    }

    private func stop() {
        Task {
            do {
                try await model.stop(conversationID)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

/// 你说的一句：右边的气泡。没发出去、这一轮失败了，都写在它下面。
struct UserMessageView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    let message: Message
    let conversationID: String

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            HStack {
                Spacer(minLength: 48)
                Text(message.text)
                    .textSelection(.enabled)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .foregroundStyle(.white)
                    .background(Color.accentColor, in: RoundedRectangle(cornerRadius: 18))
            }
            if let reason = model.cache.unsent[message.id] {
                HStack(spacing: 8) {
                    Label("没发出去：\(reason)", systemImage: "exclamationmark.circle.fill")
                        .foregroundStyle(.red)
                    Button("重发") { model.resend(message.id, in: conversationID) }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(model.live[conversationID] != nil)
                }
                .font(.footnote)
            }
            if let t = message.turn, let turn = model.cache.turn(TurnKey(conversationID: conversationID, turn: t)),
               turn.status == .failed {
                FailureRow(turn: turn) { router.detail = turn.key }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

/// 这一轮没答出来：原因，和看这一轮的入口。
struct FailureRow: View {
    let turn: Turn
    let showDetail: () -> Void

    var body: some View {
        let stopped = turn.error == "cancelled"
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: stopped ? "stop.circle" : "exclamationmark.triangle.fill")
            VStack(alignment: .leading, spacing: 2) {
                Text(stopped ? "已停止" : "没答出来").fontWeight(.semibold)
                if !stopped { Text(TurnErrorText.turnError(turn)) }
            }
            Spacer()
            Button("看这一轮", action: showDetail)
                .buttonStyle(.bordered)
                .controlSize(.small)
        }
        .font(.footnote)
        .foregroundStyle(stopped ? AnyShapeStyle(.secondary) : AnyShapeStyle(.red))
        .padding(10)
        .background((stopped ? Color.secondary : Color.red).opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
    }
}

/// 秘书的回答：Markdown，下面是“发给云端的原文”的入口。
struct AnswerCard: View {
    let message: Message
    let showDetail: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            MarkdownText(text: message.text)
            HStack {
                Button(action: showDetail) {
                    Label("发给云端的原文", systemImage: "doc.text.magnifyingglass")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                Spacer()
                Text(Fmt.short(message.createdMs)).font(.caption2).foregroundStyle(.tertiary)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.fill.quaternary, in: RoundedRectangle(cornerRadius: 18))
    }
}

/// 秘书主动发来的：橙色的边，标着“秘书主动发来”。提醒到点发的那条连着提醒，可以直接标完成。
struct ProactiveCard: View {
    @Environment(AppModel.self) private var model
    let message: Message
    @State private var failure: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(message.reason == "reminder" ? "提醒到点了" : "秘书主动发来", systemImage: "bell.badge.fill")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.orange)
            MarkdownText(text: message.text)
            HStack {
                if let id = message.reminderID, let reminder = model.cache.reminders[id] {
                    if reminder.status == .active {
                        Button("标完成") { complete(reminder) }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                    } else {
                        Label(reminder.status == .done ? "已完成" : "已取消", systemImage: "checkmark.circle")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer()
                Text(Fmt.short(message.createdMs)).font(.caption2).foregroundStyle(.tertiary)
            }
        }
        .errorAlert($failure)
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.08), in: RoundedRectangle(cornerRadius: 18))
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(Color.orange.opacity(0.45)))
    }

    private func complete(_ reminder: Reminder) {
        Task {
            do {
                try await model.complete(reminder)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

/// 正在收的一轮：先是走到哪一步，回答来了就边到边显示。
struct LiveTurnView: View {
    let live: LiveTurn

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            StageSteps(stage: live.stage)
            if !live.text.isEmpty {
                MarkdownText(text: live.text)
            }
            if live.stopping {
                Text("正在停止…").font(.footnote).foregroundStyle(.secondary)
            }
            if let why = live.detached {
                Label(why, systemImage: "wifi.exclamationmark").font(.footnote).foregroundStyle(.orange)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.fill.quaternary, in: RoundedRectangle(cornerRadius: 18))
    }
}

/// 查资料 → 换代号 → 云端回答：做完的打勾，正在做的转圈。
struct StageSteps: View {
    let stage: Stage?

    var body: some View {
        if let stage {
            HStack(spacing: 6) {
                ForEach(Stage.allCases, id: \.self) { s in
                    step(s, current: stage)
                    if s != Stage.allCases.last {
                        Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary)
                    }
                }
            }
            .font(.footnote)
        } else {
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text("已发出，等 Mac 接手…")
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private func step(_ s: Stage, current: Stage) -> some View {
        let order = Stage.allCases
        let i = order.firstIndex(of: s)!, now = order.firstIndex(of: current)!
        HStack(spacing: 4) {
            if i < now {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Text(s.label).foregroundStyle(.secondary)
            } else if i == now {
                ProgressView().controlSize(.small)
                Text(s.label + "…").fontWeight(.semibold)
            } else {
                Image(systemName: "circle").foregroundStyle(.tertiary)
                Text(s.label).foregroundStyle(.tertiary)
            }
        }
    }
}

/// 输入框；正在回答时发送键换成停止键。
struct Composer: View {
    @Binding var draft: String
    let running: Bool
    let canStop: Bool
    let send: () -> Void
    let stop: () -> Void

    var body: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("问秘书…", text: $draft, axis: .vertical)
                .lineLimit(1...6)
                .textFieldStyle(.plain)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(RoundedRectangle(cornerRadius: 20).fill(.background))
                .overlay(RoundedRectangle(cornerRadius: 20).strokeBorder(.separator))
                #if os(macOS)
                .onSubmit { if !running { send() } }
                #endif
            if running {
                Button(action: stop) {
                    Image(systemName: "stop.circle.fill").font(.system(size: 30))
                }
                .buttonStyle(.plain)
                .foregroundStyle(canStop ? AnyShapeStyle(.tint) : AnyShapeStyle(.tertiary))
                .disabled(!canStop)
                .help("停止回答")
                .accessibilityLabel("停止回答")
            } else {
                Button(action: send) {
                    Image(systemName: "arrow.up.circle.fill").font(.system(size: 30))
                }
                .buttonStyle(.plain)
                .foregroundStyle(.tint)
                .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .help("发送")
                .accessibilityLabel("发送")
            }
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(.bar)
    }
}
