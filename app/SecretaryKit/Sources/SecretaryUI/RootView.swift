import SwiftUI
import SecretaryCore
import SecretaryCollect

/// 最外层。iPhone 三个标签页：手写、录音、设置；Mac 只有手写一页，设置另开一个窗口。
/// 没配对也能写、能录：先留在这台设备上，配对以后才送。
public struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(CollectHub.self) private var collect: CollectHub?

    public init() {}

    public var body: some View {
        @Bindable var router = router
        MainView()
            .environment(\.locale, Fmt.locale)
            .sheet(isPresented: $router.pairing) { PairingSheet() }
            // 刚配好对：没配对时写的、录的，马上送上去（走发件箱原来的路），以前送过的也问一遍。忘掉了配对：每一行的状态跟着变。
            .onChange(of: model.isPaired) { _, paired in
                if paired { self.router.pairing = false }
                if let collect { Task { await collect.sync() } }
            }
            .alert("存的内容坏了", isPresented: Binding(get: { !brokenFiles.isEmpty }, set: { if !$0 { collect?.dismissBroken() } })) {
                Button("好") {}
            } message: {
                Text(Self.broken(brokenFiles))
            }
    }

    private var brokenFiles: [String] { collect?.status.broken ?? [] }

    /// 打开时发现坏了的文件怎么说：各丢了什么、怎么补回来。
    static func broken(_ files: [String]) -> String {
        let what = files.map { file in
            switch file.split(separator: ".").first {
            case "state": "开关和计数读不出来：到访先当成关着，要记的话在设置里重新打开；发件箱里没送的照样送。"
            case "notes": "手写的清单读不出来：还没送到 Mac 的从发件箱里认回来、接着送；送过的在 Mac 上都在，只是不在列表里了。"
            case "memos": "录音的清单读不出来：还没传到 Mac 的录音从文件里认回来、接着传；传过的在 Mac 上都在，只是不在列表里了。"
            default: "有一个文件读不出来。"
            }
        }
        return what.joined() + "坏的那份没有扔，改名放在旁边（\(files.joined(separator: "、"))）。"
    }
}

#if os(iOS)
struct MainView: View {
    @Environment(Router.self) private var router

    var body: some View {
        @Bindable var router = router
        TabView(selection: $router.tab) {
            Tab("手写", systemImage: "square.and.pencil", value: Router.Tab.notes) {
                NavigationStack { NotesView() }
            }
            Tab("录音", systemImage: "mic", value: Router.Tab.voice) {
                NavigationStack { VoiceView() }
            }
            Tab("设置", systemImage: "gearshape", value: Router.Tab.settings) {
                NavigationStack(path: $router.settingsPath) {
                    SettingsView()
                        .navigationDestination(for: Router.SettingsPage.self) {
                            switch $0 {
                            case .collect: CollectView()
                            }
                        }
                }
            }
        }
    }
}
#else
struct MainView: View {
    var body: some View {
        NavigationStack {
            NotesView()
                .safeAreaInset(edge: .bottom) {
                    ConnectionText().font(.caption).frame(maxWidth: .infinity, alignment: .leading).padding(10).background(.bar)
                }
        }
    }
}
#endif

/// 没配对、钥匙读不出来：手写页和设置页上说一句，点开配对页。配好了就没有这一节。
struct PairSection: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif

    var body: some View {
        if !model.isPaired {
            Section {
                if model.keysProblem != nil {
                    Text("配对的钥匙现在读不出来。写的、录的先留在这台设备上。").foregroundStyle(.orange)
                } else {
                    Text("还没和 Mac 配对。写的、录的先留在这台设备上，配对以后才送。")
                }
                Button(model.keysProblem != nil ? "看看怎么办…" : "配对…") {
                    router.pairing = true
                    #if os(macOS)
                    openWindow(id: "main")      // 配对页开在主窗口上；从设置窗口点的时候它可能关着
                    #endif
                }
            }
        }
    }
}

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

/// 坏过、改名放在旁边的清单还在（手写页、录音页共用）：一直说着，点了、再问一遍才整份删。
struct BrokenCopySection: View {
    /// 哪一份，里面可能有什么。
    let what: String
    /// 什么时候会动它。
    let note: String
    /// 确认框里说的：删了会没了什么，什么不动。
    let warning: String
    let drop: @MainActor () async throws -> Void
    @State private var asking = false
    @State private var failure: String?

    var body: some View {
        NotedSection(note: note) {
            Text(what).font(.callout).foregroundStyle(.orange)
            Button("删掉坏的那份…", role: .destructive) { asking = true }
                .confirmationDialog("删掉坏的那份清单？", isPresented: $asking, titleVisibility: .visible) {
                    Button("整份删掉", role: .destructive) { remove() }
                    Button("先不删", role: .cancel) {}
                } message: {
                    Text(warning)
                }
                .errorAlert($failure)
        } header: {
            Text("坏了的清单")
        }
    }

    private func remove() {
        Task {
            do {
                try await drop()
            } catch {
                failure = "没删成：\(CollectError.message(error))"
            }
        }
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

public extension EnvironmentValues {
    /// 发件箱、手写、录音打不开时的那句话。
    @Entry var collectFailure: String? = nil
    /// 旧版留下、这一版不用的文件（`FileStore.leftovers`）。
    @Entry var leftoverFiles: [String] = []
}
