import SwiftUI
import SecretaryCore

/// 对话页：消息流、正在收的一轮、输入框。
struct ChatView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    let conversationID: String
    @State private var draft = ""
    @State private var failure: String?
    private static let bottom = "bottom"

    var body: some View {
        let messages = model.messages(in: conversationID)
        let live = model.live[conversationID]
        ScrollViewReader { proxy in
            ScrollView {
                // 不用 LazyVStack：Markdown 的高度要排完版才知道，懒加载时“一打开就在最底下”会停在半路。
                VStack(alignment: .leading, spacing: 16) {
                    if messages.isEmpty, live == nil {
                        ContentUnavailableView("问秘书一件事", systemImage: "text.bubble",
                                               description: Text(model.cloud ? "先在本机查你的记录、把名字换成代号，再交给云端回答。"
                                                                 : "查你的记录、回答都在你的 Mac 上，什么都不发出去。"))
                            .padding(.top, 60)
                            .frame(maxWidth: .infinity)
                    }
                    ForEach(ChatRow.rows(messages)) { r in
                        switch r {
                        case .fixed(let list):
                            FixedGroup(messages: list)
                        case .message(let m):
                            row(m)
                            // 这一轮建的提醒、记下的事、改的，放在这一轮下面（回答还没来时放在问题下面）。
                            if let turn = m.turn, !m.proactive,
                               m.role == .assistant || !messages.contains(where: { $0.role == .assistant && $0.turn == turn }) {
                                TurnReminders(key: TurnKey(conversationID: conversationID, turn: turn))
                                TurnCorrections(key: TurnKey(conversationID: conversationID, turn: turn))
                                TurnMemory(key: TurnKey(conversationID: conversationID, turn: turn))
                            }
                        }
                    }
                    if let live {
                        LiveTurnView(live: live)
                    }
                    Color.clear.frame(height: 1).id(Self.bottom)
                }
                .padding(.horizontal)
                .padding(.vertical, 12)
                .chatWidth()
            }
            // 打开时在最底下，排版长高时也贴着最底下（Markdown 排完版才知道高度）。
            .defaultScrollAnchor(.bottom, for: .initialOffset)
            .defaultScrollAnchor(.bottom, for: .sizeChanges)
            // 点进一个已经在本机的对话时，推入的动画里还在按估的高度排版，上面两条会停在半路：动画完了再到最底下一次。
            .task {
                try? await Task.sleep(for: .milliseconds(450))
                proxy.scrollTo(Self.bottom, anchor: .bottom)
            }
            // 来了新的一条（包括 App 刚启动、同步才把消息推进来的对话）就到最底下。
            .onChange(of: messages.count + (live == nil ? 0 : 1)) { proxy.scrollTo(Self.bottom, anchor: .bottom) }
        }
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
        case .assistant where m.fixedMs != nil:
            FixedRow(text: m.text)
        case .assistant where m.proactive:
            ProactiveCard(message: m)
        case .assistant:
            let key = m.turn.map { TurnKey(conversationID: conversationID, turn: $0) }
            AnswerCard(message: m, local: key.flatMap { model.cache.turn($0) }?.answeredBy == "local") {
                if let key { router.detail = key }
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

private extension View {
    /// 窗口拉得再宽，对话也只占中间一栏：一行太长不好读，按钮也离得太远。
    func chatWidth() -> some View { frame(maxWidth: 860).frame(maxWidth: .infinity) }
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

/// 秘书的回答：Markdown，下面是“发给云端的原文”的入口；只在 Mac 上答的写“没发给云端”。
struct AnswerCard: View {
    let message: Message
    var local = false
    let showDetail: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            MarkdownText(text: message.text)
            HStack {
                Button(action: showDetail) {
                    if local {
                        Label("只在 Mac 上答的，没发给云端", systemImage: "lock.shield")
                    } else {
                        Label("发给云端的原文", systemImage: "doc.text.magnifyingglass")
                    }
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

/// 秘书主动发来的：带颜色的边，标着为什么发。提醒到点、跟进到点的那条连着提醒，可以直接标完成；
/// “以后都这样吗”下面是三个答法；后台出了问题的是红色的（好了的另画，`FixedRow`）。
struct ProactiveCard: View {
    @Environment(AppModel.self) private var model
    let message: Message
    @State private var failure: String?
    @State private var why: DecisionQuery?

    var kind: (title: String, icon: String, color: Color) {
        switch message.reason {
        case "reminder": ("提醒到点了", "bell.badge.fill", .orange)
        case "followup": ("秘书来问一句", "sparkles", .indigo)
        case "heartbeat": ("秘书看了一下你的清单", "checklist", .teal)
        case "learn": ("秘书想记下你的习惯", "lightbulb", .green)
        case "cloud": ("发不发给云端，问你一句", "lock.shield", .blue)
        case "weekly": ("上周我替你定的", "chart.bar", .indigo)
        case "job_failed": ("后台出了问题", "exclamationmark.triangle.fill", .red)
        default: ("秘书主动发来", "bell.badge.fill", .orange)
        }
    }

    var body: some View {
        let kind = kind
        VStack(alignment: .leading, spacing: 8) {
            Label(kind.title, systemImage: kind.icon)
                .font(.caption.weight(.semibold))
                .foregroundStyle(kind.color)
            MarkdownText(text: message.text)
            if let memo = message.memo {
                Text("\(Image(systemName: "waveform")) \(memo.label())")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if let learn = model.cache.learn(of: message) {
                LearnAnswerView(learn: learn)
            }
            if let id = message.reminderID, model.cache.reminders[id]?.isHeard == true {
                Text("\(Image(systemName: "ear")) 我听出来的：你没说“提醒我”")
                    .font(.caption2)
                    .foregroundStyle(.indigo)
            }
            HStack {
                if let id = message.reminderID, let reminder = model.cache.reminders[id] {
                    if reminder.isRepeating {
                        let occurrence = reminder.occurrence(firedAtMs: message.createdMs)
                        VStack(alignment: .leading, spacing: 6) {
                            if occurrence == .waiting {
                                Button("完成这一次") { complete(reminder) }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                            }
                            Text(Self.repeatLine(reminder, occurrence))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    } else if reminder.status == .active {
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
                if !["job_failed", "learn", "weekly"].contains(message.reason) {
                    WhyButton { why = DecisionQuery(messageID: message.id) }
                }
                Text(Fmt.short(message.createdMs)).font(.caption2).foregroundStyle(.tertiary)
            }
        }
        .sheet(item: $why) { WhySheet(query: $0) }
        .errorAlert($failure)
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(kind.color.opacity(0.08), in: RoundedRectangle(cornerRadius: 18))
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(kind.color.opacity(0.45)))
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

    /// 重复提醒的这一次怎么样了，以及它还会不会再来：“这次已完成 · 每天 08:00，下一次：明天 08:00”。
    static func repeatLine(_ r: Reminder, _ occurrence: Reminder.Occurrence, now: Date = .now) -> String {
        let rule = r.repeats!.text, next = "下一次：\(Fmt.due(r.dueMs, now: now))"
        return switch occurrence {
        case .waiting: "\(rule)，\(next)"
        case .done: "这次已完成 · \(rule)，\(next)"
        case .past: "\(rule)，\(next)"
        case .ended: "\(rule)，已经是最后一次"
        case .cancelled: "已取消，以后都不提醒"
        }
    }
}

/// 后台的毛病好了：灰的一行。
struct FixedRow: View {
    let text: String

    var body: some View {
        Label(text, systemImage: "checkmark.circle")
            .font(.footnote)
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// 连着几次都好了的后台毛病：收成一行，点开看每一次。
struct FixedGroup: View {
    @Environment(Router.self) private var router
    let messages: [Message]
    @State private var open = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button { open.toggle() } label: {
                HStack(spacing: 6) {
                    FixedRow(text: "后台出过 \(messages.count) 次毛病，都好了").fixedSize()
                    Image(systemName: open ? "chevron.down" : "chevron.right").font(.caption2).foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if open {
                ForEach(messages) { FixedRow(text: $0.text) }
                    .padding(.leading, 20)
            }
        }
        .onAppear { if router.showFixed { open = true } }
    }
}

/// 一轮建的提醒，写在这一轮下面（一句话说了几个时刻的，几条都在）。云端的回答可能说得含糊，建没建以这里为准。
/// 排法一样：第一行谁记的、什么时候（“已建提醒，明天 09:00 提醒你：”“秘书记下了，明天 09:00 来问你：”
/// “已建重复提醒，每天 08:00：”），第二行是事情本身，重复的再写下一次。秘书自己记下的可以就地取消（先问一句，可以写原因）。
struct TurnReminders: View {
    @Environment(AppModel.self) private var model
    let key: TurnKey
    @State private var failure: String?
    @State private var why: DecisionQuery?
    @State private var cancelling: Reminder?

    var body: some View {
        let reminders = model.cache.reminders(of: key)
        if !reminders.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(reminders) {
                    ReminderNote(reminder: $0, cancel: { cancelling = $0 }, why: { why = DecisionQuery(reminderID: $0.id) })
                }
            }
            .sheet(item: $why) { WhySheet(query: $0) }
            .cancelReason($cancelling, cancel: cancel)
            .errorAlert($failure)
        }
    }

    private func cancel(_ reminder: Reminder, _ reason: String) {
        Task {
            do {
                try await model.cancel(reminder, reason: reason)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

struct ReminderNote: View {
    let reminder: Reminder
    let cancel: (Reminder) -> Void
    /// 点了“为什么”（为什么有这条、时间怎么定的；跟进悄悄标完成的，为什么觉得已经办了）。
    let why: (Reminder) -> Void

    var body: some View {
        let color: Color = reminder.isInferred ? .indigo : .accentColor
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: reminder.isInferred ? "sparkles" : "bell.fill")
            VStack(alignment: .leading, spacing: 3) {
                Text(header).font(.footnote.weight(.semibold))
                Text(reminder.text)
                    .font(.callout)
                    .foregroundStyle(reminder.status == .active ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
                    .strikethrough(reminder.status == .cancelled)
                if reminder.isRepeating, reminder.status == .active {
                    Text("下一次：\(Fmt.due(reminder.dueMs))").font(.caption)
                }
                if let line = OriginLines.said(reminder) {
                    Text(line).font(.caption2)
                }
                WhyButton { why(reminder) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if reminder.isInferred, reminder.status == .active {
                Button("取消") { cancel(reminder) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
        }
        .font(.footnote)
        .foregroundStyle(reminder.status == .active ? AnyShapeStyle(color) : AnyShapeStyle(.secondary))
        .padding(10)
        .background(color.opacity(0.07), in: RoundedRectangle(cornerRadius: 12))
    }

    /// 第一行：谁记的、什么时候。重复的写规则（“已建重复提醒，每天 08:00：”），下一次另起一行。
    var header: String {
        let status = switch reminder.status {
        case .active: ""
        case .done: reminder.isRepeating ? "（已结束）" : "（已完成）"
        case .cancelled: "（已取消）"
        }
        if let rule = reminder.repeats?.text { return "已建重复提醒，\(rule)：\(status)" }
        let when = Fmt.due(reminder.dueMs)
        return reminder.isInferred ? "秘书记下了，\(when) 来问你：\(status)" : "已建提醒，\(when) 提醒你：\(status)"
    }
}

/// 这一轮秘书记下的事（接口 3.10）：“记下了（关于你）：妈妈叫王芳”和“撤销”；不在用的写已撤销、已换掉、已从文件里删掉。
struct TurnMemory: View {
    @Environment(AppModel.self) private var model
    let key: TurnKey
    @State private var failure: String?

    var body: some View {
        let entries = model.cache.memory(of: key)
        if !entries.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(entries) { MemoryNote(entry: $0, undo: undo) }
            }
            .errorAlert($failure)
        }
    }

    private func undo(_ entry: MemoryEntry) {
        Task {
            do {
                try await model.undo(entry)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

struct MemoryNote: View {
    let entry: MemoryEntry
    let undo: (MemoryEntry) -> Void

    var body: some View {
        let active = entry.status == .active
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: entry.kind == .fact ? "person.text.rectangle" : "checklist")
            VStack(alignment: .leading, spacing: 3) {
                Text("记下了（\(entry.label)）：" + (entry.statusText.map { "（\($0)）" } ?? ""))
                    .font(.footnote.weight(.semibold))
                Text(entry.line)
                    .font(.callout)
                    .foregroundStyle(active ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
                    .strikethrough(!active)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if active {
                Button("撤销") { undo(entry) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
        }
        .font(.footnote)
        .foregroundStyle(active ? AnyShapeStyle(Color.teal) : AnyShapeStyle(.secondary))
        .padding(10)
        .background(Color.teal.opacity(0.07), in: RoundedRectangle(cornerRadius: 12))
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

/// 查资料 → 换代号 → 云端回答（或只在本机答；没配云端的是查资料 → 只在本机答）：做完的打勾，正在做的转圈。
struct StageSteps: View {
    @Environment(AppModel.self) private var model
    let stage: Stage?

    var body: some View {
        if let stage {
            let steps = stage.steps(cloud: model.cloud)
            HStack(spacing: 6) {
                ForEach(steps, id: \.self) { s in
                    step(s, current: stage, in: steps)
                    if s != steps.last {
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
    private func step(_ s: Stage, current: Stage, in order: [Stage]) -> some View {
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
        .chatWidth()
        .background(.bar)
    }
}
