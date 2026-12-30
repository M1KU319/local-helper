import SwiftUI
import SecretaryCore
import SecretaryCollect
#if os(iOS)
import UIKit
#endif

/// 发件箱这一节（iPhone 在“采集”页，Mac 在设置里）：还剩多少、Mac 不收的、旧版留下的、上次送到的时间，现在送一次。
struct QueueSection: View {
    let hub: CollectHub
    @State private var sending = false

    var body: some View {
        let status = hub.status
        NotedSection(note: "Mac 收下以后才从这台设备上删。连不上时留着，下次再送。") {
            if case .failed = status.reading {
                Text(status.summary).font(.callout).foregroundStyle(.orange)
            } else {
                LabeledContent("发件箱", value: "\(status.pending) 条")
            }
            LabeledContent("上次送到 Mac") { Text(Self.time(status.uploadedMs)) }
            if status.quarantined > 0 {
                LabeledContent("隔离区（Mac 收不了的）", value: "\(status.quarantined) 条")
            }
            if let refused = status.refused {
                Text("最近一次没收的：\(refused)").font(.callout).foregroundStyle(.orange)
            }
            if status.retired > 0 {
                Text("旧版留下的 \(status.retired) 条（健康、运动、日历、连续定位）留在这台设备上：不送，也没有删。")
                    .font(.callout).foregroundStyle(.secondary)
            }
            if let error = status.uploadError {
                Text(error).font(.callout).foregroundStyle(.orange)
            }
            ForEach(CollectCategory.allCases.compactMap { status.unchecked[$0] }, id: \.self) {
                Text($0).font(.callout).foregroundStyle(.orange)
            }
            Button(sending ? "正在送…" : "现在送一次") {
                sending = true
                Task {
                    await hub.run()
                    sending = false
                }
            }
            .disabled(sending || !status.paired)
        } header: {
            Text("送到 Mac")
        }
    }

    static func time(_ ms: Int?) -> String {
        ms.map { "\(Fmt.short($0))（\(Fmt.relative($0))）" } ?? "还没送过"
    }
}

#if os(iOS)
/// 设置 → 采集（只有 iPhone）：到访的开关，每类记了多少、还剩多少，发件箱。
struct CollectView: View {
    @Environment(CollectHub.self) private var hub: CollectHub?
    @Environment(\.collectFailure) private var collectFailure
    @Environment(\.scenePhase) private var phase

    var body: some View {
        Group {
            if let hub {
                Form {
                    VisitsSection(hub: hub)
                    Section("记了多少") {
                        ForEach(CollectCategory.allCases) { CollectRow(category: $0, status: hub.status.categories[$0]) }
                    }
                    QueueSection(hub: hub)
                }
                .formStyle(.grouped)
                // 在前台时每 2 秒刷新一次；退到后台就停。
                .task(id: phase) {
                    while phase == .active, !Task.isCancelled {
                        await hub.refresh()
                        try? await Task.sleep(for: .seconds(2))
                    }
                }
            } else {
                ContentUnavailableView("采集用不了", systemImage: "tray", description: Text(collectFailure ?? ""))
            }
        }
        .navigationTitle("采集")
    }
}

/// 到访的开关：默认关着，你打开了才问系统权限、才记。
private struct VisitsSection: View {
    let hub: CollectHub
    @State private var changing = false
    @State private var failure: String?

    var body: some View {
        let on = hub.status.visitsOn, auth = hub.status.categories[.location]?.auth ?? .notAsked
        NotedSection(note: "只记系统判断出的“到了哪里、什么时候到、什么时候走”，不记路线。关掉以后不再记；已经记下、还没送的照样送到你的 Mac。") {
            Toggle("记到访", isOn: Binding(get: { on }, set: { set($0) })).disabled(changing)
            if on, let problem = Self.problem(auth) {
                Text(problem).font(.caption).foregroundStyle(.orange)
                Button("去系统设置里改") {
                    UIApplication.shared.open(URL(string: UIApplication.openSettingsURLString)!)
                }
            }
        } header: {
            Text("到访")
        }
        .errorAlert($failure)
    }

    private func set(_ on: Bool) {
        changing = true
        Task {
            do {
                try await hub.setVisits(on)
            } catch {
                failure = "没改成：\(CollectError.message(error))"
            }
            changing = false
        }
    }

    /// 开关开着、系统权限却不够：说一句。
    static func problem(_ auth: CollectAuth) -> String? {
        switch auth {
        case .allowed: nil
        case .whileUsing: "现在只允许“使用 App 时”。改成“始终”，锁屏和没开 App 时系统才会报到访。"
        case .notAsked: "系统还没问过定位权限。"
        case .denied: "系统没允许定位，现在记不到。"
        case .unavailable: "这台设备没有定位。"
        }
    }
}

private struct CollectRow: View {
    let category: CollectCategory
    let status: CategoryStatus?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(category.title, systemImage: icon)
            Text("已记 \(status?.recorded ?? 0) 条 · 待送 \(status?.pending ?? 0) 条 · 上次送到 Mac：\(QueueSection.time(status?.uploadedMs))")
                .font(.caption).foregroundStyle(.secondary)
            if category == .voice, status?.auth == .denied {
                Text("系统没允许用麦克风，在系统设置里改。").font(.caption).foregroundStyle(.orange)
            }
            if let error = status?.error {
                Text(error).font(.caption).foregroundStyle(.orange)
            }
        }
        .padding(.vertical, 2)
    }

    private var icon: String {
        switch category {
        case .location: "location"
        case .voice: "mic"
        case .manual: "square.and.pencil"
        }
    }
}
#endif
