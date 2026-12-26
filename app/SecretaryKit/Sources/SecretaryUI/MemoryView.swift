import SwiftUI
import SecretaryCore

/// 记住的事（接口 3.10）：秘书记着的关于你的事（按节分）和你的习惯。每一条能改一句、去掉（马上能撤回）、看为什么；
/// 每一块能加一条。改的就是 Mac 上“关于我”“我的习惯”那两个文件，在文件里改也一样。
/// 进这一页取一次；对话里说的、改的一同步到就重新取；在文件里刚改的点刷新（iPhone 下拉）。
struct MemoryView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    /// 正在写的：改哪一条，或者往哪一块加。
    @State private var writing: Writing?
    @State private var draft = ""
    /// 点“改一句”时看到的那一条；别处改过、又给你看了现在的，就是现在的那一条（`changed`）。
    @State private var seen: MemoryEntry?
    @State private var changed = false
    @State private var why: DecisionQuery?
    /// 没取到的说法；取到了是 nil。
    @State private var unreachable: String?
    /// 改一句、去掉这些没做成。
    @State private var failure: String?
    @State private var opened = false
    /// 正在送写好的那一句：再点一下“记下”不再送一遍（加的一条会变成两条）。
    @State private var saving = false

    enum Writing: Hashable {
        case edit(String)
        case add(MemoryEntry.Kind)
    }

    var body: some View {
        Group {
            if let entries = model.memory {
                list(entries)
            } else if let unreachable {
                ContentUnavailableView {
                    Label("取不到", systemImage: "exclamationmark.icloud")
                } description: {
                    Text(unreachable)
                } actions: {
                    Button("再取一次") { Task { await load() } }
                }
            } else {
                ProgressView("正在从 Mac 上取…").frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .navigationTitle("记住的事")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #else
        .toolbar {
            Button { Task { await load() } } label: { Label("刷新", systemImage: "arrow.clockwise") }
                .keyboardShortcut("r")
                .help("在 Mac 的文件里刚改的，点一下就取过来")
        }
        #endif
        .task(id: Reload(news: model.memoryNews, online: model.connection == .online)) {
            await load(keepDropped: opened)
            opened = true
        }
        .task(id: model.memory == nil) {
            guard let id = router.editingMemory, let e = model.memory?.first(where: { $0.id == id }) else { return }
            router.editingMemory = nil
            edit(e)
        }
        // 刚写的一条：Mac 上的本地模型认出它管着哪个默认值以后（几秒），那一句才出来；换掉的旧习惯也是那时没的。
        .task(id: waiting) {
            var pause = 2
            while !waiting.isEmpty, !Task.isCancelled {
                try? await Task.sleep(for: .seconds(pause))
                await load(keepDropped: true)
                pause = min(pause * 2, 60)
            }
        }
        // 正在改的那一条彻底删了：写到一半的字也不留。
        .onChange(of: model.erasures) {
            if case .edit(let id)? = writing, model.cache.isErased(memory: id) {
                writing = nil
                draft = ""
                seen = nil
            }
        }
        .sheet(item: $why) { WhySheet(query: $0) }
        .errorAlert($failure)
    }

    private struct Reload: Equatable {
        var news: Int
        var online: Bool
    }

    private var waiting: [String] {
        (model.memory ?? []).filter { $0.status == .active && $0.valuesFilled == false }.map(\.line)
    }

    private func list(_ entries: [MemoryEntry]) -> some View {
        ScrollViewReader { proxy in
            List {
                if let unreachable {
                    Label("\(unreachable)下面是上一次取到的。", systemImage: "wifi.exclamationmark").font(.callout).foregroundStyle(.orange)
                }
                Section {
                    #if os(iOS)
                    NavigationLink(value: Router.DecisionsPage.consent) { Label("发不发云端", systemImage: "cloud") }
                    #else
                    Button { router.openConsent() } label: { Label("发不发云端", systemImage: "cloud") }.buttonStyle(.link)
                    #endif
                }
                ForEach(Self.groups(entries)) { g in
                    Section(g.title) {
                        if g.entries.isEmpty, !entries.contains(where: { $0.kind == g.kind }) {
                            Text(Self.empty(g.kind)).foregroundStyle(.secondary)
                        }
                        ForEach(g.entries) { row($0) }
                        if g.adds { adder(g.kind) }
                    }
                }
            }
            .refreshable { await load() }
            .modifier(ScrollForScreenshot(proxy: proxy, id: "add-habit"))
        }
    }

    // MARK: - 一条

    @ViewBuilder
    private func row(_ e: MemoryEntry) -> some View {
        if writing == .edit(e.id), !e.archivedBan {
            MemoryEditor(prompt: "改成…", now: changed ? seen?.line : nil, line: $draft, save: saveEdit,
                         cancel: { writing = nil })
        } else {
            MemoryRow(entry: e, edit: { edit(e) }, drop: { run { try await model.drop(e) } },
                      putBack: { run { try await model.putBack(e) } }, why: { why = DecisionQuery(memoryID: e.id) })
        }
    }

    @ViewBuilder
    private func adder(_ kind: MemoryEntry.Kind) -> some View {
        if writing == .add(kind) {
            MemoryEditor(prompt: kind == .fact ? "关于你的一件事" : "以后都照着办的一条", line: $draft,
                         save: { save { _ = try await model.remember(kind, $0) } }, cancel: { writing = nil })
        } else {
            Button { start(.add(kind), with: "") } label: { Label("加一条", systemImage: "plus") }
                .buttonStyle(.borderless)
                .id(kind == .fact ? "add-fact" : "add-habit")
        }
    }

    private func edit(_ e: MemoryEntry) {
        guard !e.archivedBan else { return }
        seen = e
        changed = false
        start(.edit(e.id), with: e.line)
    }

    /// 点“记下”的那一下就取出看到的那一条：等送的时候再读，它可能正好彻底删了。
    private func saveEdit() {
        guard let seen else { return }
        save { try await rewrite(seen, $0) }
    }

    /// 照看到的那一句改。那一句在别处改过了：没有写，写到一半的字留着，给你看现在的那一句，再点一次“记下”照它改。
    private func rewrite(_ e: MemoryEntry, _ line: String) async throws {
        do {
            try await model.rewrite(e, line)
        } catch SecretaryError.memoryChanged(let now) {
            if writing == .edit(now.id) { (seen, changed) = (now, true) }
            throw SecretaryError.memoryChanged(now)
        }
    }

    private func start(_ what: Writing, with line: String) {
        draft = line
        writing = what
    }

    /// 写好的一句送过去；成了才收起来，没成的字还在。送的时候又点开了别的一条：不收那一条。
    private func save(_ work: @escaping @MainActor (String) async throws -> Void) {
        guard !saving else { return }
        saving = true
        let line = MemoryEditor.oneLine(draft), what = writing
        run {
            defer { saving = false }
            try await work(line)
            if writing == what { writing = nil }
        }
    }

    private func run(_ work: @escaping @MainActor () async throws -> Void) {
        Task {
            do {
                try await work()
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    private func load(keepDropped: Bool = false) async {
        do {
            try await model.loadMemory(keepDropped: keepDropped)
            unreachable = nil
        } catch {
            if !Task.isCancelled { unreachable = SecretaryError.message(error) }
        }
    }

    // MARK: - 分块

    struct Block: Identifiable {
        var id: String { title }
        let title: String
        let kind: MemoryEntry.Kind
        let entries: [MemoryEntry]
        /// 这一节最后有“加一条”。
        let adds: Bool
    }

    /// 关于你按节分（照文件里的先后），“其他”放在最后：加的一条就记在那一节。再是你的习惯，最后是以前的。
    static func groups(_ entries: [MemoryEntry]) -> [Block] {
        let past = entries.filter { $0.was != nil || $0.archivedBan }
        return [MemoryEntry.Kind.fact, .habit].flatMap { kind -> [Block] in
            let its = entries.filter { $0.kind == kind && $0.was == nil && !$0.archivedBan }, home = kind == .fact && !its.isEmpty ? "其他" : nil
            var names: [String?] = []
            for e in its where !names.contains(e.section) { names.append(e.section) }
            names = names.filter { $0 != home } + [home]
            let label = kind == .fact ? "关于你" : "你的习惯"
            return names.map { n in
                Block(title: n.map { "\(label) · \($0)" } ?? label, kind: kind, entries: its.filter { $0.section == n }, adds: n == home)
            }
        } + (past.isEmpty ? [] : [Block(title: "以前的", kind: .fact, entries: past, adds: false)])
    }

    static func empty(_ kind: MemoryEntry.Kind) -> String {
        kind == .fact ? "跟秘书说“记住……”，它就记在这里。" : "跟秘书说“以后都……”，它就记在这里，以后照着办。"
    }
}

/// 一条：那一句；下面小字写哪天、哪儿来的（“为什么”里有你说的那句话），管着程序默认值的写管着什么。去掉的划掉、留在原处，能撤回。以前的写从什么时候到什么时候，
/// 能去掉；又是这样了，点一下就回到在用。
struct MemoryRow: View {
    let entry: MemoryEntry
    let edit: () -> Void
    let drop: () -> Void
    let putBack: () -> Void
    let why: () -> Void

    var body: some View {
        let active = entry.status == .active, past = entry.was != nil && entry.status == .replaced
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(entry.line)
                    .strikethrough(!active && !past)
                    .foregroundStyle(active ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
                    .textSelection(.enabled)
                if active, entry.ban == nil, let rule = entry.rule {
                    Label(rule, systemImage: "gearshape").font(.caption).foregroundStyle(.green)
                }
                HStack(spacing: 10) {
                    Text(Self.caption(entry)).font(.caption).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    if Self.hasWhy(entry) { WhyButton(action: why) }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if !entry.archivedBan && (active || past) {
                Menu {
                    if active { Button("改一句", action: edit) } else { Button("又是这样了", action: putBack) }
                    Button(active ? "不用了" : "去掉", role: .destructive, action: drop)
                } label: {
                    Image(systemName: "ellipsis.circle").font(.title3)
                }
                .menuIndicator(.hidden)
                .buttonStyle(.borderless)
                .fixedSize()
                .accessibilityLabel(active ? "改一句或去掉" : "又是这样了，或去掉")
            } else if !entry.archivedBan {
                Button("撤回", action: putBack).buttonStyle(.bordered).controlSize(.small)
            }
        }
        .padding(.vertical, 2)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] }
        #if os(iOS)
        .swipeActions(edge: .trailing) {
            if active, !entry.archivedBan {
                Button("不用了", action: drop).tint(.red)
                Button("改一句", action: edit).tint(.orange)
            }
        }
        #endif
    }

    /// “12月9日 · 你说的”；你改过的写改的那天；去掉了的写已去掉；以前的写从什么时候到什么时候。
    static func caption(_ e: MemoryEntry, now: Date = .now) -> String {
        let origin: String
        if let was = e.was, e.status == .replaced { origin = "\(was) · \(e.originText)" }
        else if let status = e.statusText { origin = status }
        else { origin = "\(Fmt.short(e.origin == "edited" ? e.changedMs : e.createdMs, now: now)) · \(e.originText)" }
        guard let ban = e.ban else { return origin }
        return "\(ban.caption(active: e.status == .active))\n\(origin)"
    }

    /// 你亲手写的不是它定的，没有“为什么”。
    static func hasWhy(_ e: MemoryEntry) -> Bool { e.origin != "written" }
}

private extension MemoryEntry {
    var archivedBan: Bool {
        guard let ban else { return false }
        return status != .active || ban.applicability == "expired" || ban.applicability == "revoked"
    }
}

private extension MemoryEntry.Ban {
    static let tools = ["remind": "创建提醒", "move": "调整提醒时间", "rename": "修改提醒内容", "skip": "跳过一次提醒",
                        "cancel": "取消提醒", "remember": "写入记忆", "forget": "移除记忆", "followup": "主动跟进"]

    /// 有效期与执行状态是两个独立字段。未知状态、无可识别范围均不声称正在执行。
    func caption(active: Bool) -> String {
        let lifecycle = ["pending": "尚未开始", "active": "有效期内", "expired": "已到期", "revoked": "已撤销"]
        var dates = [lifecycle[applicability ?? ""] ?? "有效期未知"]
        if let starts { dates.append("\(starts) 起") }
        if let ends { dates.append("至 \(ends)（不含）") }
        var scope: [String] = []
        let names = (deny ?? []).compactMap { Self.tools[$0] }
        if !names.isEmpty { scope.append("禁止" + names.joined(separator: "、")) }
        if let daily, (0...20).contains(daily) { scope.append("主动消息每天最多 \(daily) 条") }
        if let window = hours?.label { scope.append("主动消息时段 \(window)") }
        var daysKnown = true
        if let weekdays {
            let week = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
            if !weekdays.isEmpty, weekdays.allSatisfy(week.indices.contains) {
                dates.append("仅" + weekdays.map { week[$0] }.joined(separator: "、"))
            } else {
                dates.append("适用星期未知")
                daysKnown = false
            }
        }
        let state: String
        switch enforcement {
        case "recorded": state = "仅保存原文，未强制执行"
        case "clarify": state = "待澄清，未强制执行"
        case "enforced" where daysKnown && !scope.isEmpty:
            state = active && applicability == "active" ? "执行中" : "已设执行范围"
        default: state = "执行状态未确认"
        }
        if enforcement != "enforced" { scope.removeAll() }
        return (["禁令 · \(state)", dates.joined(separator: " · ")] + scope).joined(separator: "\n")
    }
}

private extension MemoryEntry.Ban.Hours {
    var label: String? {
        func hour(_ value: Int) -> String { String(format: "%02d:00", value) }
        switch (start, end) {
        case let (a?, b?) where (0...23).contains(a) && (1...24).contains(b) && a != b:
            return "\(hour(a)) 至 \(a > b ? "次日 " : "")\(hour(b))"
        case let (a?, nil) where (0...23).contains(a): return "\(hour(a)) 开始，结束沿用默认"
        case let (nil, b?) where (1...24).contains(b): return "开始沿用默认，\(hour(b)) 结束"
        default: return nil
        }
    }
}

/// 写一句：改的、加的都用它。只有一行：贴进来的换行变成空格，按回车就是记下。
struct MemoryEditor: View {
    let prompt: String
    /// 你写的时候那一条在别处改过了：现在的那一句。
    var now: String?
    @Binding var line: String
    let save: () -> Void
    let cancel: () -> Void
    @FocusState private var focused: Bool

    var body: some View {
        let ok = Self.fits(line)
        VStack(alignment: .leading, spacing: 8) {
            if let now {
                Text("在别处改过了，现在是「\(now)」").font(.caption).foregroundStyle(.orange).textSelection(.enabled)
            }
            TextField(prompt, text: $line, axis: .vertical)
                .textFieldStyle(.roundedBorder)
                .focused($focused)
                .onSubmit { if ok { save() } }
                .onChange(of: line) { old, new in
                    guard new.contains(where: \.isNewline) else { return }
                    line = Self.oneLine(new)
                    if new.last?.isNewline == true, new.dropLast() == old, Self.fits(old) { save() }
                }
            HStack {
                Button("记下", action: save).buttonStyle(.borderedProminent).disabled(!ok)
                Button("算了", action: cancel).buttonStyle(.bordered)
                if line.unicodeScalars.count > MemoryEntry.maxLine {
                    Text("一句最多 \(MemoryEntry.maxLine) 字").font(.caption).foregroundStyle(.red)
                }
            }
            .controlSize(.small)
        }
        .padding(.vertical, 4)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] }
        .onAppear { focused = true }
    }

    static func oneLine(_ s: String) -> String {
        s.split(whereSeparator: \.isNewline).joined(separator: " ").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func fits(_ s: String) -> Bool {
        let line = oneLine(s)
        return !line.isEmpty && line.unicodeScalars.count <= MemoryEntry.maxLine
    }
}
