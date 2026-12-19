import SwiftUI
import SecretaryCore

/// 它替你定的：秘书替你定的事，新的在前（接口 3.9）。最上面是这一周到现在它自己定了几处、你改了几处。
/// 可以只看它自己定的（从你的资料里找到的、我自己定的）。你改过的，下面写着你改了什么。
/// 点一条去它的提醒或对话。每次打开现取，不存本机；往下再取一页。
struct DecisionsView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @State private var mine = false
    @State private var rows: [Decision] = []
    @State private var more = false
    @State private var loaded = false
    @State private var week: WeekCount?
    @State private var failure: String?

    var body: some View {
        ScrollViewReader { proxy in List {
            if let week {
                Section {
                    WeekHeader(week: week)
                } header: {
                    Text("这一周")
                }
            }
            Section {
                Toggle("只看它自己定的", isOn: $mine).id("mine")
            } footer: {
                Text("它自己定的：从你的资料里找到的、我自己定的。你说的、“关于我”里记着的、按你习惯的不算。")
            }
            Section {
                if loaded, rows.isEmpty {
                    Text("没有").foregroundStyle(.secondary)
                }
                ForEach(rows) { d in
                    Button { router.open(d, cache: model.cache) } label: {
                        DecisionRow(decision: d).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                if more {
                    Button("再往前看") { Task { await load(before: rows.last?.seq) } }
                }
            }
        }
        // 截图用：开关停在最上面，下面多露几条。
        .modifier(ScrollForScreenshot(proxy: proxy, id: "mine"))
        }
        .navigationTitle("它替你定的")
        .onAppear {
            if router.decisionsMine {
                router.decisionsMine = false
                mine = true
            }
        }
        .task(id: mine) { await load(before: nil) }
        .refreshable { await load(before: nil) }
        .errorAlert($failure)
    }

    private func load(before: Int?) async {
        do {
            let page = try await model.decisions(DecisionQuery(limit: 50, before: before, mine: mine ? true : nil))
            rows = (before == nil ? [] : rows) + page.decisions
            more = page.more
            week = page.week
            loaded = true
        } catch {
            failure = SecretaryError.message(error)
        }
    }
}

/// 一处决定：依据（一个带颜色的标签）、定成了什么、为什么。
struct DecisionRow: View {
    let decision: Decision

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                BasisBadge(basis: decision.basis)
                if decision.by == "model" {
                    Text("本地模型判断的").font(.caption2).foregroundStyle(.secondary)
                }
                Spacer()
                Text(Fmt.short(decision.createdMs)).font(.caption2).foregroundStyle(.tertiary)
            }
            Text(decision.chose)
            Text(decision.why).font(.caption).foregroundStyle(.secondary)
            if let memo = decision.memo {
                Text("\(Image(systemName: "waveform")) \(memo.label())")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            ForEach(decision.corrections) { k in
                Text("\(Image(systemName: "pencil.line")) \(k.line)")
                    .font(.caption)
                    .foregroundStyle(k.status == "done" ? AnyShapeStyle(Color.orange) : AnyShapeStyle(.secondary))
            }
        }
        .padding(.vertical, 2)
    }
}

/// 依据的标签：你说的 / “关于我”里记着的 / 按你的习惯 / 从你的资料里找到的 / 我自己定的。
struct BasisBadge: View {
    let basis: Decision.Basis

    var body: some View {
        Text(basis.label)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .foregroundStyle(color)
            .background(color.opacity(0.12), in: Capsule())
    }

    private var color: Color {
        switch basis {
        case .said: .accentColor
        case .aboutMe: .teal
        case .habit: .green
        case .found: .orange
        case .own: .indigo
        }
    }
}

/// “为什么”：一条提醒或主动消息背后替你定的事（为什么有这条、时间怎么定的、为什么这时候才说），先发生的在上。
struct WhySheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let query: DecisionQuery
    @State private var rows: [Decision]?
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            Group {
                if let rows, rows.isEmpty {
                    ContentUnavailableView("没有记下替你定的事", systemImage: "list.bullet.clipboard",
                                           description: Text("这条不是秘书定的，比如在 Mac 上用命令建的提醒。"))
                } else if let rows {
                    List(rows.reversed()) { DecisionRow(decision: $0) }
                } else if let failure {
                    ContentUnavailableView("取不到", systemImage: "exclamationmark.icloud", description: Text(failure))
                } else {
                    ProgressView("正在从 Mac 上取…")
                }
            }
            .navigationTitle("为什么")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
            }
        }
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 360)
        #endif
        .task {
            do {
                rows = try await model.decisions(query).decisions
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

/// 打开“为什么”的小按钮。
struct WhyButton: View {
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Label("为什么", systemImage: "questionmark.circle")
        }
        .buttonStyle(.borderless)
        .font(.caption)
        .help("为什么有这条、时间怎么定的")
    }
}
