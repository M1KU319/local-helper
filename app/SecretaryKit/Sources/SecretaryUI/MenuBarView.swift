#if os(macOS)
import AppKit
import SwiftUI
import SecretaryCore
import SecretaryCollect

/// Mac 菜单栏里的小窗：连接状态、还有几条没送、去写一条。
public struct MenuBarView: View {
    @Environment(AppModel.self) private var model
    @Environment(CollectHub.self) private var collect: CollectHub?
    @Environment(\.collectFailure) private var collectFailure
    @Environment(\.openWindow) private var openWindow

    public init() {}

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("秘书").font(.headline)
                Spacer()
                ConnectionText().font(.caption).lineLimit(1)
            }
            if model.keysProblem != nil {
                Text("配对的钥匙现在读不出来。打开秘书看看。").font(.callout).foregroundStyle(.orange)
            } else if !model.isPaired {
                Text("还没配对。打开秘书，点“配对”。").font(.callout).foregroundStyle(.secondary)
            }
            if let collectFailure {
                Text(collectFailure).font(.callout).foregroundStyle(.orange)
            }
            if let collect {
                Text(collect.status.summary).font(.callout).foregroundStyle(.secondary)
                    .task { await collect.refresh() }
            }
            Divider()
            HStack {
                Button("写一条") { show() }
                Spacer()
                Button("退出") { NSApplication.shared.terminate(nil) }
            }
        }
        .padding(14)
        .frame(width: 320)
        .environment(\.locale, Fmt.locale)
    }

    private func show() {
        openWindow(id: "main")
        NSApplication.shared.activate()
    }
}
#endif
