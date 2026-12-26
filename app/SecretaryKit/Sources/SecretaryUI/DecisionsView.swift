import SwiftUI
import SecretaryCore

/// 它替你定的：秘书替你定的事，新的在前（接口 3.9）。最上面是这一周到现在它自己定了几处、你改了几处。
/// 可以只看它自己定的（从你的资料里找到的、我自己定的）。你改过的，下面写着你改了什么。
/// 办的事一件一行、判断过的名字一共一行，点进去看每一处（ErrandView、NamesView）；别的点一条去它的提醒或对话。
/// 每次打开现取，不存本机；往下再取一页。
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
            #if os(iOS)
            // 标签栏满五个了，再多一个就收进“更多”：“记住的事”从这里点进去（Mac 上在侧栏里）。
            NavigationLink(value: Router.DecisionsPage.memory) { Label("记住的事", systemImage: "bookmark") }
            #endif
            if let week {
                Section {
                    WeekHeader(week: week)
                } header: {
                    Text("这一周")
                }
            }
            NotedSection(note: "它自己定的：从你的资料里找到的、我自己定的。你说的、“关于我”里记着的、按你习惯的、网页上写的不算。") {
                Toggle("只看它自己定的", isOn: $mine).id("mine")
            }
            Section {
                if loaded, rows.isEmpty {
                    Text("没有").foregroundStyle(.secondary)
                }
                ForEach(rows) { d in
                    switch (d.point, d.errandID) {
                    case ("errand", let id?):
                        NavigationLink(value: Router.DecisionsPage.errand(id)) { GroupRow(decision: d) }
                    case ("names", _):
                        NavigationLink(value: Router.DecisionsPage.names(mine: mine)) { GroupRow(decision: d) }
                    default:
                        Button { router.open(d, cache: model.cache) } label: {
                            DecisionRow(decision: d).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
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
        .navigationDestination(for: Router.DecisionsPage.self) {
            switch $0 {
            case .errand(let id): ErrandView(id: id)
            case .names(let mine): NamesView(mine: mine)
            case .memory: MemoryView()
            case .consent: ConsentView()
            }
        }
        .onAppear {
            if router.decisionsMine {
                router.decisionsMine = false
                mine = true
            }
        }
        .task(id: mine) { await load(before: nil) }
        .refreshable { await load(before: nil) }
        .onChange(of: model.erasures) {
            rows.removeAll { model.cache.isErased($0) }
            Task { await load(before: nil) }
        }
        .errorAlert($failure)
    }

    private func load(before: Int?) async {
        let mine = mine
        do {
            let page = try await model.decisions(DecisionQuery(limit: 50, before: before, mine: mine ? true : nil))
            // 等的时候换了开关、又点了一次“再往前看”：这一页不是现在要的，不接。
            guard mine == self.mine, before == nil || before == rows.last?.seq else { return }
            rows = (before == nil ? [] : rows) + page.decisions
            more = page.more
            week = page.week
            loaded = true
        } catch {
            failure = SecretaryError.message(error)
        }
    }
}

/// 合成的一行：办的一件事（哪个网站、填了几处、猜了几处……）、判断过的名字。
struct GroupRow: View {
    let decision: Decision

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Text("\(Image(systemName: decision.errand == nil ? "person.text.rectangle" : "cursorarrow.click.2")) \(decision.errand == nil ? "名字是不是你的隐私" : "替你办的事")")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(Color.accentColor)
                Spacer()
                Text(Fmt.short(decision.createdMs)).font(.caption2).foregroundStyle(.tertiary)
            }
            if let title = decision.errand?.title { Text(title).fontWeight(.medium) }
            Text(decision.chose)
            Text(decision.why).font(.caption).foregroundStyle(.secondary).lineLimit(2)
        }
        .padding(.vertical, 2)
    }
}

/// 办的一件事：每一格现在填的是什么、依据是什么，猜的在最前；再是停下来问过你的（当时的清单、你怎么答的）、
/// 难题问过 Gemini 的（每次发出去的全文和回答）、从你的话里记下的。
struct ErrandView: View {
    @Environment(AppModel.self) private var model
    let id: String
    @State private var page: DecisionPage?
    @State private var failure: String?
    /// 清单展开着的几处（截图用的 `-LHScrollBottom YES`：都展开）。
    @State private var open: Set<String> = []

    var body: some View {
        ScrollViewReader { proxy in List {
            if let page {
                if let e = page.errand {
                    NotedSection(note: "要彻底删掉这件事，在 Mac 上用命令 local-helper erase errand 加这个编号。") {
                        if let said = e.said { LabeledContent("你说的") { Text(said) } }
                        LabeledContent("网站", value: e.site)
                        if let title = e.title { LabeledContent("网页", value: title) }
                        LabeledContent("按了的", value: e.pressed.isEmpty ? (e.over ? "没提交" : "还没提交") : e.pressed.joined(separator: "、"))
                        LabeledContent("编号") { Text(e.id).textSelection(.enabled).monospacedDigit() }
                    }
                    if let v = e.verdict {
                        NotedSection(note: "每一轮末尾对着存下的网页一条一条查：每条都有证据地办到了才算办完；它自己说办完了不算。") {
                            ForEach(v.requirements) { r in
                                Label {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(r.text)
                                        if let reason = r.reason { Text(reason).font(.caption).foregroundStyle(.secondary) }
                                    }
                                } icon: {
                                    Image(systemName: r.status == "satisfied" ? "checkmark.circle" : r.status == "unmet" ? "xmark.circle" : "questionmark.circle")
                                        .foregroundStyle(r.status == "satisfied" ? Color.green : r.status == "unmet" ? Color.red : Color.orange)
                                }
                            }
                            ForEach(v.why, id: \.self) { Text($0).font(.caption).foregroundStyle(.secondary) }
                        } header: {
                            Text("办完了没有：\(v.verdict)")
                        }
                    }
                    ForEach(Self.groups(page.decisions), id: \.title) { g in
                        Section("\(g.title)（\(g.rows.count) 处）") {
                            ForEach(g.rows) { d in
                                DecisionRow(decision: d)
                                if let asked = d.detail.asked {
                                    DisclosureGroup(d.point == "gemini" ? "发出去的全文和回答" : "停下来问你时给你看的", isExpanded: Binding(
                                        get: { open.contains(d.id) }, set: { if $0 { open.insert(d.id) } else { open.remove(d.id) } })) {
                                        Text(asked).font(.caption).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                                    }
                                    .font(.caption)
                                }
                            }
                        }
                        .id(g.title)
                    }
                } else {
                    Text("没有这件事，可能已经在 Mac 上删了。").foregroundStyle(.secondary)
                }
            }
        }
        .task(id: page?.decisions.count) {
            guard let page, UserDefaults.standard.bool(forKey: "LHScrollBottom") else { return }
            open = Set(page.decisions.map(\.id))
        }
        .modifier(ScrollForScreenshot(proxy: proxy, id: "停下来问过你的"))
        }
        .navigationTitle("替你办的事")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task { await load() }
        .refreshable { await load() }
        // 办的事删了没有通知：别的东西删的时候重新取一次，它也没了就看得出来。
        .onChange(of: model.erasures) { Task { await load() } }
        .errorAlert($failure)
    }

    /// 入口给的先后不变，按是哪一种分开：猜的、推的、有依据的、停下来问过的、记下的。
    static func groups(_ rows: [Decision]) -> [(title: String, rows: [Decision])] {
        let kind = { (d: Decision) in
            switch d.point {
            case "fill": d.basis == .own ? "猜的" : d.detail.exact == false ? "推出来的" : "有依据的"
            case "ask": "停下来问过你的"
            case "gemini": "难题问过 Gemini 的"
            default: "记下的"
            }
        }
        return ["猜的", "推出来的", "有依据的", "停下来问过你的", "难题问过 Gemini 的", "记下的"].map { t in (t, rows.filter { kind($0) == t }) }.filter { !$0.rows.isEmpty }
    }

    private func load() async {
        do {
            page = try await model.decisions(DecisionQuery(errandID: id))
        } catch {
            failure = SecretaryError.message(error)
        }
    }
}

/// 判断过的名字：每个现在判成什么（隐私、公开、拿不准）、为什么，新判断的在前。
struct NamesView: View {
    @Environment(AppModel.self) private var model
    let mine: Bool
    @State private var rows: [Decision] = []
    @State private var more = false
    @State private var failure: String?

    var body: some View {
        List {
            ForEach(rows) { DecisionRow(decision: $0) }
            if more {
                Button("再往前看") { Task { await load(before: rows.last?.seq) } }
            }
        }
        .navigationTitle("名字")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task { await load(before: nil) }
        .refreshable { await load(before: nil) }
        .onChange(of: model.erasures) {
            rows.removeAll { model.cache.isErased($0) }
            Task { await load(before: nil) }
        }
        .errorAlert($failure)
    }

    private func load(before: Int?) async {
        let mine = mine
        do {
            let page = try await model.decisions(DecisionQuery(limit: 50, before: before, mine: mine ? true : nil, point: "name"))
            // 等的时候换了开关、又点了一次“再往前看”：这一页不是现在要的，不接。
            guard mine == self.mine, before == nil || before == rows.last?.seq else { return }
            rows = (before == nil ? [] : rows) + page.decisions
            more = page.more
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
            if let change = decision.change {
                Text("\(Image(systemName: "arrow.turn.down.right")) \(change)").font(.caption).foregroundStyle(.secondary)
            }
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

/// 依据的标签：你说的 / “关于我”里记着的 / 按你的习惯 / 从你的资料里找到的 / 网页上写的 / 我自己定的。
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
        case .page: .brown
        case .own: .indigo
        }
    }
}

/// “为什么”：一条提醒或主动消息背后替你定的事（为什么有这条、时间怎么定的、为什么这时候才说），先发生的在上。
/// 记住的一条：什么时候记下的、你后来怎么改的，下面是你说的那句原话，点进去看那一轮。
struct WhySheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let query: DecisionQuery
    @State private var rows: [Decision]?
    @State private var failure: String?
    /// 正打开着的那一轮。
    @State private var turn: TurnKey?

    var body: some View {
        NavigationStack {
            Group {
                if let rows, rows.isEmpty {
                    let (title, text) = model.cache.unexplained(query)
                    ContentUnavailableView(title, systemImage: "list.bullet.clipboard", description: Text(text))
                } else if let rows {
                    List(rows.reversed()) { d in
                        DecisionRow(decision: d)
                        if query.memoryID != nil, let c = d.conversationID, let n = d.turn {
                            let key = TurnKey(conversationID: c, turn: n)
                            Button { turn = key } label: { said(key).contentShape(Rectangle()) }.buttonStyle(.plain)
                        }
                    }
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
        .sheet(item: $turn) { key in
            #if os(macOS)
            TurnDetailView(key: key).frame(minWidth: 620, minHeight: 560)
            #else
            TurnDetailView(key: key)
            #endif
        }
        .onChange(of: model.erasures) {
            rows?.removeAll { model.cache.isErased($0) }
            if model.cache.isErased(query) { dismiss() }
        }
        .task {
            do {
                rows = try await model.decisions(query).decisions
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    /// 那一轮你说的那句（本机同步来的）。
    private func said(_ key: TurnKey) -> some View {
        let question = model.messages(in: key.conversationID).first { $0.role == .user && $0.turn == key.turn }
        return HStack {
            VStack(alignment: .leading, spacing: 3) {
                Text(question.map { "你 \(Fmt.short($0.createdMs)) 说的" } ?? "你说的那一轮").font(.caption).foregroundStyle(.secondary)
                if let question { Text(question.text) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
        }
        .accessibilityHint("看这一轮的过程")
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
