import SwiftUI
import SecretaryCore
import SecretaryLive
import SecretaryCollect

/// 设置：连接状态、数据截至什么时候、采集（iPhone）、通知、这台设备的配对。
public struct SettingsView: View {
    @Environment(AppModel.self) private var model
    #if os(iOS)
    @Environment(CollectHub.self) private var collect: CollectHub?
    @Environment(\.collectFailure) private var collectFailure
    #endif
    @State private var confirmForget = false
    @State private var failure: String?
    #if os(macOS)
    @Environment(Router.self) private var router
    @State private var launchAtLogin = SystemHooks.LoginItem.isOn
    @State private var showConsent = false
    #endif

    public init() {}

    public var body: some View {
        ScrollViewReader { proxy in
        Form {
            Section("连接") {
                LabeledContent("状态") { ConnectionText() }
                LabeledContent("上次同步") {
                    if let ms = model.cache.syncedMs {
                        Text("\(Fmt.short(ms))（\(Fmt.relative(ms))）")
                    } else {
                        Text("还没有")
                    }
                }
            }

            Section {
                ForEach(model.cache.freshness.keys.sorted(), id: \.self) { source in
                    LabeledContent(Self.sourceName(source)) {
                        if let last = model.cache.freshness[source]??.lastEvent {
                            Text(Fmt.iso(last))
                        } else {
                            Text("还没有数据")
                        }
                    }
                }
                if model.cache.freshness.isEmpty {
                    Text("同步以后才知道").foregroundStyle(.secondary)
                }
            } header: {
                Text("数据截至")
            } footer: {
                Text("Mac 上最后一条记录的时间。离线时显示的是本机存的，截至上次同步。")
            }

            #if os(iOS)
            if let collectFailure {
                Section("采集") {
                    Text(collectFailure).foregroundStyle(.orange)
                }
            }
            if let collect {
                Section {
                    NavigationLink(value: Router.SettingsPage.collect) {
                        LabeledContent("采集") {
                            Text(collect.status.summary)
                        }
                    }
                } footer: {
                    Text("健康、位置、运动、日历，先送到你自己的 Mac。")
                }
                .task { await collect.refresh() }
            }
            #endif

            if model.isPaired {
                Section {
                    #if os(iOS)
                    NavigationLink("发不发云端", value: Router.SettingsPage.consent)
                    #else
                    Button("发不发云端…") { showConsent = true }
                    #endif
                } footer: {
                    Text("你本人和家里人的健康、钱、身份这几类事，哪些可以发给云端的大模型。")
                }
            }

            Section {
                Toggle("通知", isOn: Binding(get: { model.notifications }, set: { setNotifications($0) }))
                #if os(macOS)
                Toggle("登录时打开", isOn: Binding(get: { launchAtLogin }, set: { setLaunchAtLogin($0) }))
                #endif
            } footer: {
                #if os(iOS)
                Text("秘书主动发消息、回答好了时推送。推送内容在 Mac 上加密，只有一两句摘要。")
                #else
                Text("秘书主动发消息、回答好了时，在这台 Mac 上弹通知。登录时打开，提醒才不会漏。")
                #endif
            }

            #if os(macOS)
            Section {
                Button("添加 iPhone…") { router.addingPhone = true }
            } footer: {
                Text("显示一个二维码，用 iPhone 上的“秘书”扫，就和这台 Mac 配好对了。")
            }
            #endif

            Section {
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
                }
                if model.isPaired {
                    Button("重新配对", role: .destructive) { confirmForget = true }
                        .id("forget")
                }
            } header: {
                Text("这台设备")
            } footer: {
                Text("看已配对的设备、吊销设备，在 Mac 的终端里用 local-helper secretary devices / revoke。")
            }
        }
        .formStyle(.grouped)
        .modifier(ScrollForScreenshot(proxy: proxy, id: "forget"))
        }
        .navigationTitle("设置")
        #if os(macOS)
        .sheet(isPresented: Binding(get: { router.addingPhone }, set: { router.addingPhone = $0 })) { AddPhoneView() }
        .sheet(isPresented: $showConsent) { ConsentSheet() }
        #endif
        .confirmationDialog("忘掉这次配对？", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("忘掉配对，重新配对", role: .destructive) { run { try await model.forgetPairing() } }
        } message: {
            let waiting = model.cache.undelivered.count
            Text("本机的钥匙和存的对话会删掉，配好以后从 Mac 重新同步。Mac 上的对话不受影响。" + Self.recordingsStay
                 + (waiting > 0 ? "还有 \(waiting) 句话没送到 Mac，会跟着删掉、找不回来。" : ""))
        }
        .errorAlert($failure)
    }

    #if os(iOS)
    static let recordingsStay = "录音和转出的文字留着，不会删。"
    #else
    static let recordingsStay = ""
    #endif

    private func setNotifications(_ on: Bool) {
        if on {
            run { try await SystemHooks.enableNotifications(model) }
        } else {
            SystemHooks.disableNotifications(model)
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

    private func run(_ action: @escaping @MainActor () async throws -> Void) {
        Task {
            do {
                try await action()
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    static func sourceName(_ source: String) -> String {
        switch source {
        case "secretary": "对话和提醒"
        case "mac:gateway": "每一轮的留底"
        default: source
        }
    }
}
