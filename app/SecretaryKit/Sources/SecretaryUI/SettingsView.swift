import SwiftUI
import SecretaryCore

/// 设置：连接状态、数据截至什么时候、通知、这台设备的配对。
public struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var confirmForget = false

    public init() {}

    public var body: some View {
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

            Section {
                Toggle("通知", isOn: Binding(get: { model.notifications }, set: { model.setNotifications($0) }))
            } footer: {
                #if os(iOS)
                Text("秘书主动发消息、回答好了时推送。推送内容在 Mac 上加密，只有一两句摘要。")
                #else
                Text("秘书主动发消息、回答好了时，在这台 Mac 上弹通知。")
                #endif
            }

            Section {
                LabeledContent("名字", value: model.device.name)
                if let p = model.pairing {
                    LabeledContent("设备编号") { Text(verbatim: p.deviceID).monospaced().textSelection(.enabled) }
                    LabeledContent("连的地址") {
                        Text(verbatim: model.device.platform == .ios ? p.url : p.local).monospaced().textSelection(.enabled)
                    }
                    LabeledContent("配对时间", value: Fmt.short(p.pairedMs))
                }
                Button("重新配对", role: .destructive) { confirmForget = true }
            } header: {
                Text("这台设备")
            } footer: {
                Text("看已配对的设备、吊销设备，在 Mac 的终端里用 local-helper secretary devices / revoke。")
            }
        }
        .formStyle(.grouped)
        .navigationTitle("设置")
        .confirmationDialog("忘掉这次配对？", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("忘掉配对，重新扫码", role: .destructive) { model.forgetPairing() }
        } message: {
            Text("本机存的对话会删掉，配好以后从 Mac 重新同步。Mac 上的对话不受影响。")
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
