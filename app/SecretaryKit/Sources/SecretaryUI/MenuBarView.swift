#if os(macOS)
import AppKit
import SwiftUI
import SecretaryCore

/// Mac 菜单栏里的小窗：连接状态、到点的提醒、最近的对话。
public struct MenuBarView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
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
            let due = model.reminders(now: Clock.nowMs).due
            if !due.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("到点的提醒").font(.caption).foregroundStyle(.secondary)
                    ForEach(due.prefix(3)) { r in
                        Button {
                            router.openReminders()
                            show()
                        } label: {
                            Label(r.text, systemImage: "bell.fill").lineLimit(2).foregroundStyle(.red)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            if !model.conversations.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("最近的对话").font(.caption).foregroundStyle(.secondary)
                    ForEach(model.conversations.prefix(5)) { c in
                        Button {
                            router.openConversation(c.id)
                            show()
                        } label: {
                            HStack {
                                Text(c.title).lineLimit(1)
                                Spacer()
                                if model.isRunning(c.id) {
                                    ProgressView().controlSize(.mini)
                                } else if model.cache.unread(in: c.id) > 0 {
                                    Circle().fill(.tint).frame(width: 8, height: 8)
                                }
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            Divider()
            HStack {
                Button("新对话") {
                    router.newConversation()
                    show()
                }
                .disabled(!model.isPaired)
                Spacer()
                Button("打开秘书") { show() }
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
