import SwiftUI
import SecretaryCore
#if os(iOS)
import SecretaryCollect
#endif

/// 最外层。iPhone 一直是标签页：没配对时“对话”“提醒”“替你定的”三页是配对页，“录音”“设置”照常（录好的留在手机上，配对以后才传）。
/// Mac 没配对就是配对页，配好了是侧栏加内容。
public struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    #if os(iOS)
    @Environment(CollectHub.self) private var collect: CollectHub?
    #endif

    public init() {}

    public var body: some View {
        Group {
            #if os(iOS)
            MainView()
            #else
            if model.isPaired {
                MainView()
            } else {
                PairingView()
            }
            #endif
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            VStack(spacing: 0) {
                StorageProblem()
                SetupProblem()
            }
        }
        .environment(\.locale, Fmt.locale)
        // 在 Mac 上彻底删了：开着的是它就关掉、退回列表；正开着那个对话时说一句（不是普通的出错，不用重试）。
        .onChange(of: model.erasures) { router.closeErased(model.cache) }
        .alert("已经删了", isPresented: Binding(get: { model.erasure != nil }, set: { if !$0 { model.dismissErasure() } })) {
            Button("好") {}
        } message: {
            Text(model.erasure?.text ?? "")
        }
        .alert("存的内容坏了", isPresented: Binding(get: { !brokenFiles.isEmpty }, set: { if !$0 { dismissBroken() } })) {
            Button("好") {}
        } message: {
            Text(Self.broken(brokenFiles))
        }
    }

    /// 打开时发现坏了的：对话那几个，iPhone 上还有采集和录音的。
    private var brokenFiles: [String] {
        #if os(iOS)
        model.brokenFiles + (collect?.status.broken ?? [])
        #else
        model.brokenFiles
        #endif
    }

    private func dismissBroken() {
        model.dismissBrokenFiles()
        #if os(iOS)
        collect?.dismissBroken()
        #endif
    }

    /// 打开时发现坏了的文件怎么说：各丢了什么、怎么补回来。
    static func broken(_ files: [String]) -> String {
        let what = files.map { file in
            switch file.split(separator: ".").first {
            case "cache": "存的对话读不出来，正在从 Mac 重新取。"
            case "unsent": "还没送到 Mac 的话读不出来：里面有的话要重新发。"
            case "state": "采集读到了哪里的记录读不出来：健康和运动数据重新读一遍，Mac 上已经有的不会重复。"
            case "calendar": "上次读到的日历读不出来：日程重新送一遍；最近删掉的日程，Mac 上可能还留着。"
            case "memos": "录音的清单读不出来：还没传到 Mac 的录音从文件里认回来、接着传；传过的在 Mac 上都在，只是不在列表里了。"
            default: "这台设备的开关读不出来，通知要在设置里重新打开。"
            }
        }
        return what.joined() + "坏的那份没有扔，改名放在旁边（\(files.joined(separator: "、"))）。"
    }
}

/// 存不进、读不出这台设备：最上面一直说着，好了就没了。
struct StorageProblem: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let problem = model.storageProblem {
            Label(problem, systemImage: "externaldrive.badge.exclamationmark")
                .font(.footnote)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal)
                .padding(.vertical, 8)
                .background(.red.opacity(0.14))
        }
    }
}

#if os(iOS)
struct MainView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(CollectHub.self) private var collect: CollectHub?

    var body: some View {
        @Bindable var router = router
        TabView(selection: $router.tab) {
            Tab("对话", systemImage: "bubble.left.and.bubble.right", value: Router.Tab.chats) {
                if model.isPaired {
                    NavigationStack(path: $router.path) {
                        ConversationListView()
                            .navigationDestination(for: String.self) { ChatView(conversationID: $0) }
                    }
                } else {
                    PairingView()
                }
            }
            .badge(model.conversations.reduce(0) { $0 + model.cache.unread(in: $1.id) })
            Tab("提醒", systemImage: "bell", value: Router.Tab.reminders) {
                if model.isPaired {
                    NavigationStack { RemindersView() }
                } else {
                    PairingView()
                }
            }
            .badge(model.reminders(now: Clock.nowMs).due.count)
            Tab("替你定的", systemImage: "list.bullet.clipboard", value: Router.Tab.decisions) {
                if model.isPaired {
                    NavigationStack(path: $router.decisionsPath) { DecisionsView() }
                } else {
                    PairingView()
                }
            }
            Tab("录音", systemImage: "mic", value: Router.Tab.voice) {
                NavigationStack(path: $router.voicePath) { VoiceView() }
            }
            Tab("设置", systemImage: "gearshape", value: Router.Tab.settings) {
                NavigationStack(path: $router.settingsPath) {
                    SettingsView()
                        .navigationDestination(for: Router.SettingsPage.self) {
                            switch $0 {
                            case .collect: CollectView()
                            case .consent: ConsentView()
                            }
                        }
                }
            }
        }
        .sheet(item: $router.detail) { TurnDetailView(key: $0) }
        .sheet(item: $router.why) { WhySheet(query: $0) }
        // 刚配好对：没配对时录的，马上送上去（走发件箱原来的路）。
        .onChange(of: model.isPaired) { _, paired in
            if paired, let collect { Task { await collect.upload() } }
        }
    }
}
#else
struct MainView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router

    var body: some View {
        @Bindable var router = router
        NavigationSplitView {
            List(selection: $router.selection) {
                Label("提醒", systemImage: "bell")
                    .badge(model.reminders(now: Clock.nowMs).due.count)
                    .tag(Router.Item.reminders)
                Label("它替你定的", systemImage: "list.bullet.clipboard")
                    .tag(Router.Item.decisions)
                Label("记住的事", systemImage: "bookmark")
                    .tag(Router.Item.memory)
                Label("发不发云端", systemImage: "cloud")
                    .tag(Router.Item.consent)
                Section("对话") {
                    ForEach(model.conversations) { c in
                        ConversationRow(conversation: c).tag(Router.Item.conversation(c.id))
                    }
                }
            }
            .navigationSplitViewColumnWidth(min: 240, ideal: 280)
            .safeAreaInset(edge: .bottom) {
                ConnectionText().font(.caption).frame(maxWidth: .infinity, alignment: .leading).padding(10).background(.bar)
            }
            .toolbar {
                Button { router.newConversation() } label: { Label("新对话", systemImage: "square.and.pencil") }
                    .keyboardShortcut("n")
            }
        } detail: {
            switch router.selection {
            case .reminders?:
                RemindersView()
            case .decisions?:
                NavigationStack(path: $router.decisionsPath) { DecisionsView() }
            case .memory?:
                MemoryView()
            case .consent?:
                ConsentView()
            case .conversation(let id)?:
                ChatView(conversationID: id).id(id)
            case nil:
                ContentUnavailableView("选一个对话", systemImage: "bubble.left.and.bubble.right",
                                       description: Text("或者点“新对话”问秘书。"))
            }
        }
        .sheet(item: $router.detail) { TurnDetailView(key: $0).frame(minWidth: 620, minHeight: 560) }
        .sheet(item: $router.why) { WhySheet(query: $0) }
    }
}
#endif

/// 连接状态，一行。
struct ConnectionText: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let (icon, text, color): (String, String, Color) = switch model.connection {
        case .idle: ("circle.dashed", "没在连", .secondary)
        case .connecting: ("arrow.triangle.2.circlepath", "正在连家里的 Mac…", .secondary)
        case .online: ("checkmark.circle.fill", "已连上家里的 Mac", .green)
        case .offline(let why): ("wifi.exclamationmark", why, .orange)
        }
        HStack(spacing: 6) {
            Image(systemName: icon)
            Text(text)
        }
        .foregroundStyle(color)
    }
}

/// 带说明的一节。Mac 的列表里 footer 只有一行高，长了就截断：在 Mac 上说明放成这一节的最后一行。
struct NotedSection<Header: View, Content: View>: View {
    let note: String
    @ViewBuilder let content: Content
    @ViewBuilder let header: Header

    var body: some View {
        #if os(macOS)
        Section {
            content
            Text(note).font(.caption).foregroundStyle(.secondary)
        } header: {
            header
        }
        #else
        Section { content } header: { header } footer: { Text(note) }
        #endif
    }
}

extension NotedSection where Header == EmptyView {
    init(note: String, @ViewBuilder content: () -> Content) {
        self.init(note: note, content: content, header: { EmptyView() })
    }
}

extension View {
    /// 出错时弹一个框，说中文原因。
    func errorAlert(_ message: Binding<String?>) -> some View {
        alert("出错了", isPresented: Binding(get: { message.wrappedValue != nil },
                                          set: { if !$0 { message.wrappedValue = nil } })) {
            Button("好") {}
        } message: {
            Text(message.wrappedValue ?? "")
        }
    }
}

/// 截图用（启动参数 `-LHScrollBottom YES`）：长页面打开一秒后把最后一行滚到最上面，
/// 看页面最底下的字能不能完整露出来、会不会被标签栏挡住。放在 `ScrollViewReader` 里，`id` 是最后一行的。
struct ScrollForScreenshot<ID: Hashable & Sendable>: ViewModifier {
    let proxy: ScrollViewProxy
    let id: ID

    func body(content: Content) -> some View {
        content.task(id: id) {
            guard UserDefaults.standard.bool(forKey: "LHScrollBottom") else { return }
            try? await Task.sleep(for: .seconds(1))
            proxy.scrollTo(id, anchor: .top)
        }
    }
}

public extension EnvironmentValues {
    /// 采集打不开时的那句话（iPhone）。
    @Entry var collectFailure: String? = nil
}
