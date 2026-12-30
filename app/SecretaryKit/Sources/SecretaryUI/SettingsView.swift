import SwiftUI
import SecretaryCore
import SecretaryLive
import SecretaryCollect

/// 设置：连接状态、采集和发件箱、这台设备的配对；Mac 上还有添加 iPhone、登录时打开。
public struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(CollectHub.self) private var collect: CollectHub?
    @Environment(\.collectFailure) private var collectFailure
    @Environment(\.leftoverFiles) private var leftovers
    @State private var confirmForget = false
    @State private var failure: String?
    #if os(macOS)
    @State private var launchAtLogin = SystemHooks.LoginItem.isOn
    #endif

    public init() {}

    public var body: some View {
        Form {
            PairSection()

            if model.isPaired {
                Section("连接") {
                    LabeledContent("状态") { ConnectionText() }
                    Button("现在连一次") { model.reconnect() }
                }
            }

            if let collectFailure {
                Section("采集和发件箱") {
                    Text(collectFailure).foregroundStyle(.orange)
                }
            }
            if let collect {
                #if os(iOS)
                NotedSection(note: "到访、口述备忘、手写的，只送到你自己的 Mac。") {
                    NavigationLink(value: Router.SettingsPage.collect) {
                        LabeledContent("采集") { Text(collect.status.summary) }
                    }
                }
                .task { await collect.refresh() }
                #else
                QueueSection(hub: collect).task { await collect.refresh() }
                #endif
            }

            #if os(macOS)
            NotedSection(note: "添加时显示一个二维码，用 iPhone 上的“秘书”扫，就和这台 Mac 配好对了。") {
                Button("添加 iPhone…") { router.addingPhone = true }
                Toggle("登录时打开", isOn: Binding(get: { launchAtLogin }, set: { setLaunchAtLogin($0) }))
            }
            #endif

            NotedSection(note: "看已配对的设备、吊销设备，在 Mac 的终端里用 local-helper secretary devices / revoke。") {
                LabeledContent("名字", value: model.device.name)
                if let problem = model.keysProblem {
                    Text(SecretaryError.keysUnreadable(problem).message).foregroundStyle(.orange)
                }
                if let p = model.pairing {
                    LabeledContent("设备编号") { Text(verbatim: p.deviceID).monospaced().textSelection(.enabled) }
                    LabeledContent("连的地址") {
                        Text(verbatim: LiveSecretaryClient.Endpoint.thisDevice == .local ? p.local : p.url)
                            .monospaced().textSelection(.enabled)
                    }
                    LabeledContent("配对时间", value: Fmt.short(p.pairedMs))
                    Button("忘掉配对…", role: .destructive) { confirmForget = true }
                }
                if !leftovers.isEmpty {
                    Text("旧版留下的文件还在这台设备上（\(leftovers.joined(separator: "、"))）：对话缓存、连续定位、日历这些。这一版不送、不改，也没有删。")
                        .font(.caption).foregroundStyle(.secondary)
                }
            } header: {
                Text("这台设备")
            }
        }
        .formStyle(.grouped)
        .navigationTitle("设置")
        #if os(macOS)
        .sheet(isPresented: Binding(get: { router.addingPhone }, set: { router.addingPhone = $0 })) { AddPhoneView() }
        #endif
        .confirmationDialog("忘掉这次配对？", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("忘掉配对", role: .destructive) { forget() }
        } message: {
            Text(Self.forgetText)
        }
        .errorAlert($failure)
    }

    /// 忘掉配对时实际做的（`AppModel.forgetPairing`）：只删钥匙。
    static let forgetText = "只删这台设备上的钥匙和配对信息。写的、录的、没送的记录、到访的开关都留着，再配对以后接着送。"
        + "Mac 上的记录不受影响；以前那次配对送的记录，之后不能在这里更正。"

    private func forget() {
        Task {
            do {
                try await model.forgetPairing()
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    #if os(macOS)
    private func setLaunchAtLogin(_ on: Bool) {
        do {
            try SystemHooks.LoginItem.set(on)
        } catch {
            failure = SecretaryError.message(error)
        }
        launchAtLogin = SystemHooks.LoginItem.isOn
    }
    #endif
}
