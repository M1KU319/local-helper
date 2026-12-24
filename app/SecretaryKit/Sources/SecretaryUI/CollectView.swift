#if os(iOS)
import SwiftUI
import UIKit
import SecretaryCore
import SecretaryCollect

/// 设置 → 采集（只有 iPhone）：每类一行，权限、记了多少、发件箱还剩多少、上次送到 Mac 的时间。
struct CollectView: View {
    @Environment(CollectHub.self) private var hub
    @Environment(\.scenePhase) private var phase
    @State private var failure: String?
    @State private var sending = false

    var body: some View {
        let status = hub.status
        ScrollViewReader { proxy in
        Form {
            Section {
                ForEach(CollectCategory.allCases) { c in
                    CollectRow(category: c, status: status.categories[c]) { ask(c) }
                }
            } footer: {
                Text("先送到你自己的 Mac。秘书回答时用到的，名字号码换成代号才发给云端；你本人的健康、钱这几类照「发不发云端」里你点的。")
            }

            Section {
                if case .failed = status.reading {
                    Text(status.summary).font(.callout).foregroundStyle(.orange)
                } else {
                    LabeledContent("发件箱", value: "\(status.pending) 条")
                }
                if status.trackPoints > 0 {
                    LabeledContent("还没装成块的定位点", value: "\(status.trackPoints) 个")
                }
                LabeledContent("上次送到 Mac") { Text(Self.time(status.uploadedMs)) }
                if status.quarantined > 0 {
                    LabeledContent("隔离区（Mac 收不了的）", value: "\(status.quarantined) 条")
                    if let refused = status.refused { Text("最近一次：\(refused)").font(.callout).foregroundStyle(.orange) }
                }
                if let error = status.uploadError {
                    Text(error).font(.callout).foregroundStyle(.orange)
                }
                Button(sending ? "正在送…" : "现在送一次") {
                    sending = true
                    Task {
                        await hub.run()
                        sending = false
                    }
                }
                .disabled(sending)
                .id("send")
            } header: {
                Text("送到 Mac")
            } footer: {
                Text("Mac 收下以后才从手机上删。连不上时留在手机上，下次再送。")
            }
        }
        .formStyle(.grouped)
        .modifier(ScrollForScreenshot(proxy: proxy, id: "send"))
        }
        .navigationTitle("采集")
        // 在前台时每 2 秒刷新一次；退到后台就停。
        .task(id: phase) {
            while phase == .active, !Task.isCancelled {
                await hub.refresh()
                try? await Task.sleep(for: .seconds(2))
            }
        }
        .errorAlert($failure)
    }

    private func ask(_ category: CollectCategory) {
        Task {
            do {
                try await hub.request(category)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    static func time(_ ms: Int?) -> String {
        ms.map { "\(Fmt.short($0))（\(Fmt.relative($0))）" } ?? "还没送过"
    }
}

private struct CollectRow: View {
    let category: CollectCategory
    let status: CategoryStatus?
    let ask: () -> Void

    var body: some View {
        let auth = status?.auth ?? .notAsked
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Label(category.title, systemImage: icon)
                Spacer()
                Text(auth.text).foregroundStyle(color(auth))
            }
            Text("\(category == .voice ? "已录" : "已记") \(status?.recorded ?? 0) 条 · 待\(category == .voice ? "传" : "送") \(status?.pending ?? 0) 条 · 上次送到 Mac：\(CollectView.time(status?.uploadedMs))")
                .font(.caption).foregroundStyle(.secondary)
            if let note = note(auth) {
                Text(note).font(.caption).foregroundStyle(.secondary)
            }
            if let error = status?.error {
                Text(error).font(.caption).foregroundStyle(.orange)
            }
            if let stop = status?.liveStop {
                Text("连续定位停过一次：\(Fmt.short(stop.atMs))，\(stop.why)。过一分钟自动重新开始。").font(.caption).foregroundStyle(.orange)
            }
            if let n = status?.unasked, n > 0 {
                Text("有 \(n) 种新的没问过，点“允许读取”再问一次；问过的照常读。").font(.caption).foregroundStyle(.orange)
                Button("允许读取", action: ask).buttonStyle(.borderless)
            }
            switch auth {
            case .notAsked where category == .voice:
                EmptyView()   // 第一次点录音时系统会问
            case .notAsked:
                Button("允许读取", action: ask).buttonStyle(.borderless)
            case .denied, .whileUsing:
                Button("去系统设置里改") {
                    UIApplication.shared.open(URL(string: UIApplication.openSettingsURLString)!)
                }
                .buttonStyle(.borderless)
            default:
                EmptyView()
            }
        }
        .padding(.vertical, 2)
    }

    private var icon: String {
        switch category {
        case .health: "heart"
        case .location: "location"
        case .motion: "figure.walk"
        case .calendar: "calendar"
        case .voice: "mic"
        }
    }

    private func color(_ auth: CollectAuth) -> Color {
        switch auth {
        case .allowed, .asked: .green
        case .denied, .whileUsing, .unknown: .orange
        default: .secondary
        }
    }

    private func note(_ auth: CollectAuth) -> String? {
        switch (category, auth) {
        case (.health, .asked): "iOS 不告诉 App 读权限给了哪些；没给的类型读出来是空的。"
        case (.location, .whileUsing): "改成“始终”，锁屏和在后台时才记得到。"
        case (.location, .allowed): "到访、显著变化、移动时的连续点；不动时系统自动暂停。"
        case (.motion, .allowed): "系统只留最近 7 天：7 天没打开、也没被叫醒过，中间的就没了。"
        case (.voice, .notAsked): "在“录音”页第一次录音时，系统会问能不能用麦克风。"
        case (.voice, _): "录音传到 Mac 以后，手机上的就删了。"
        default: nil
        }
    }
}
#endif
