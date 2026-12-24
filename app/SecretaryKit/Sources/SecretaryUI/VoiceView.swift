#if os(iOS)
import AVFoundation
import SwiftUI
import UserNotifications
import SecretaryCore
import SecretaryCollect

/// 录音页（只有 iPhone）：一个大的录音按钮；下面是录音列表。
/// 还没被 Mac 收下的可以放、可以删（先问一句）；传到 Mac 的，手机上的文件删了，列表里留一行（删它只删这一行）。
struct VoiceView: View {
    @Environment(CollectHub.self) private var hub: CollectHub?
    @Environment(\.collectFailure) private var collectFailure
    @Environment(\.scenePhase) private var phase
    @State private var deleting: VoiceMemo?
    @State private var failure: String?
    @State private var alsoOnMac = false

    var body: some View {
        if let hub {
            content(hub)
        } else {
            ContentUnavailableView("录音用不了", systemImage: "mic.slash", description: Text(collectFailure ?? ""))
                .navigationTitle("录音")
        }
    }

    private func content(_ hub: CollectHub) -> some View {
        let recorder = hub.recorder
        let memos = hub.status.memos
        return List {
            Section {
                RecordPanel(recorder: recorder)
            }
            Section {
                if memos.isEmpty {
                    Text("还没有录音").foregroundStyle(.secondary)
                }
                if let problem = hub.voiceProblem {
                    Text(problem).font(.caption).foregroundStyle(.orange)
                }
                ForEach(memos) { memo in
                    NavigationLink(value: memo.id) {
                        MemoRow(memo: memo, paired: hub.status.paired, playing: hub.player.playing == memo.id,
                                canPlay: recorder.phase == .idle,
                                play: { play(memo, hub) }, delete: { deleting = memo })
                    }
                    .swipeActions {
                        Button("删除") { deleting = memo }.tint(.red)
                    }
                }
            } header: {
                Text("录音")
            } footer: {
                Text("传到 Mac 以后，手机上的录音就删了，这里只留一行（最近 50 条）。已经传到 Mac 的，要彻底删在 Mac 上做。")
            }
        }
        .navigationTitle("录音")
        .navigationDestination(for: String.self) { MemoDetailView(id: $0) }
        .confirmationDialog("删掉这段录音？", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible, presenting: deleting) { memo in
            Button(memo.rowOnly ? "只删这一行" : "删掉，不再传", role: .destructive) { delete(memo, hub) }
            Button("先不删", role: .cancel) {}
        } message: { memo in
            Text(memo.deletingText)
        }
        // 在前台时每秒刷新一次（“传了多少”跟着走）；不问权限；退到后台就停。
        // 转出的文字（接口 3.8）：页打开时问一次，页开着时每 15 秒问还在等的。
        .task(id: phase) {
            guard phase == .active else { return }
            await hub.fetchTexts(opening: true)
            var asked = ContinuousClock.now
            while phase == .active, !Task.isCancelled {
                await hub.refresh(auth: false)
                if ContinuousClock.now - asked >= .seconds(15) {
                    await hub.fetchTexts(opening: false)
                    asked = .now
                }
                try? await Task.sleep(for: .seconds(1))
            }
        }
        .errorAlert($failure)
        .alert("删掉了", isPresented: $alsoOnMac) {
            Button("好") {}
        } message: {
            Text("这段已经传到 Mac 了，也一起去掉了。")
        }
    }

    private func play(_ memo: VoiceMemo, _ hub: CollectHub) {
        Task {
            do {
                try await hub.togglePlay(memo.id)
            } catch {
                failure = "放不了这段录音：\(error.localizedDescription)"
            }
        }
    }

    private func delete(_ memo: VoiceMemo, _ hub: CollectHub) {
        Task {
            do {
                alsoOnMac = try await hub.deleteMemo(memo)
            } catch {
                let marked = hub.status.memos.contains { $0.id == memo.id && $0.deleting == true }
                failure = (marked ? "没删完，下次打开 App 接着删：" : "没删成：") + CollectError.message(error)
            }
        }
    }
}

/// 大的录音按钮，录音中显示这一段已录的时长和音量；被打断时说一句，按钮还是“停”（不再接着录）。
private struct RecordPanel: View {
    let recorder: VoiceRecorder

    var body: some View {
        VStack(spacing: 14) {
            Button {
                Task {
                    if recorder.active { recorder.stop() } else { await recorder.start() }
                }
            } label: {
                ZStack {
                    Circle().fill(.red).frame(width: 96, height: 96)
                    if recorder.active {
                        RoundedRectangle(cornerRadius: 6).fill(.white).frame(width: 32, height: 32)
                    } else {
                        Image(systemName: "mic.fill").font(.system(size: 40)).foregroundStyle(.white)
                    }
                }
            }
            .buttonStyle(.plain)
            .disabled(recorder.phase == .starting)
            .accessibilityLabel(recorder.phase == .recording ? "停止录音" : recorder.phase == .interrupted ? "不再接着录" : "开始录音")
            switch recorder.phase {
            case .recording:
                Text(VoiceText.clock(recorder.elapsed)).font(.title.monospacedDigit())
                LevelMeter(level: recorder.level)
                Text("锁屏、切到别的 App 也接着录。一段最长 4 小时，到了自动停下保存。")
                    .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
            case .interrupted:
                Text("被打断了，前面录的已经存成一条。打断 5 分钟以内结束的话，自动接着录（新的一条）；点一下就不接着录了。")
                    .font(.callout).foregroundStyle(.orange).multilineTextAlignment(.center)
            case .idle, .starting:
                Text("点一下开始录，再点一下停下").foregroundStyle(.secondary)
                if let stop = recorder.lastStop, let why = VoiceRecorder.why(stop) {
                    Text("上一段：\(why)，已录的部分存下了。").font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
                }
            }
            if let failure = recorder.failure {
                Text(failure).font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 12)
    }
}

/// 音量：一排竖条，响的多亮几根。
private struct LevelMeter: View {
    let level: Double

    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<20, id: \.self) { i in
                Capsule()
                    .fill(Double(i) / 20 < level ? AnyShapeStyle(.red) : AnyShapeStyle(.quaternary))
                    .frame(width: 6, height: 10 + Double(i % 5) * 4)
            }
        }
        .accessibilityLabel("音量")
    }
}

private struct MemoRow: View {
    let memo: VoiceMemo
    let paired: Bool
    let playing: Bool
    /// 录音器闲着才能放（放会把录音的会话换掉）。
    let canPlay: Bool
    let play: () -> Void
    let delete: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            if memo.deleting == true {
                Image(systemName: "trash.circle.fill").font(.title2).foregroundStyle(.secondary)
            } else if memo.state == .uploaded {
                Image(systemName: "checkmark.circle.fill").font(.title2).foregroundStyle(.green)
            } else {
                Button(action: play) {
                    Image(systemName: playing ? "stop.circle.fill" : "play.circle.fill").font(.title2)
                }
                .buttonStyle(.borderless)
                .disabled(!canPlay)
                .accessibilityLabel(playing ? "停止播放" : "播放")
            }
            VStack(alignment: .leading, spacing: 3) {
                Text("\(Fmt.short(memo.startMs)) · \(VoiceText.clock(memo.durationS))")
                Text(memo.statusText(paired: paired)).font(.caption).foregroundStyle(VoiceText.color(memo))
                if memo.deleting != true, let preview = memo.textPreview {
                    Text(preview)
                        .font(.callout)
                        .lineLimit(3)
                        .foregroundStyle(memo.text?.status == .done ? .primary : .secondary)
                }
            }
            Spacer()
            if !memo.rowOnly {
                Button(action: delete) {
                    Image(systemName: "trash").foregroundStyle(.red)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("删除")
            }
        }
    }
}

/// 点开一条：录的时间、时长、状态，转出的全文按段列出，每段带从开始录算起的时间。
private struct MemoDetailView: View {
    @Environment(CollectHub.self) private var hub
    let id: String

    var body: some View {
        if let memo = hub.status.memos.first(where: { $0.id == id }) {
            List {
                Section {
                    LabeledContent("录的时间", value: Fmt.short(memo.startMs))
                    LabeledContent("时长", value: VoiceText.clock(memo.durationS))
                    Text(memo.statusText(paired: hub.status.paired)).font(.caption).foregroundStyle(VoiceText.color(memo))
                }
                Section("文字") {
                    if memo.text?.status == .done, let segments = memo.text?.segments, !segments.isEmpty {
                        ForEach(segments.indices, id: \.self) { i in
                            VStack(alignment: .leading, spacing: 4) {
                                Text("\(VoiceText.clock(segments[i].start))–\(VoiceText.clock(segments[i].end))")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(.secondary)
                                Text(segments[i].text).textSelection(.enabled)
                            }
                        }
                    } else {
                        Text(memo.textPreview ?? "还没有文字：传到 Mac 以后在 Mac 上转").foregroundStyle(.secondary)
                    }
                }
            }
            .navigationTitle("口述备忘")
        } else {
            ContentUnavailableView("这条录音没了", systemImage: "waveform.slash")
        }
    }
}

/// 录音页上的字。
enum VoiceText {
    /// “01:23”“1:02:03”。
    static func clock(_ seconds: TimeInterval) -> String {
        let s = Int(seconds.rounded(.down))
        return s >= 3600 ? String(format: "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60) : String(format: "%02d:%02d", s / 60, s % 60)
    }

    static func color(_ memo: VoiceMemo) -> Color {
        switch memo.state {
        case .uploaded: .secondary
        case .quarantined: .orange
        case .pending: .blue
        }
    }

    /// App 不在前台时录音停了、又开始了：发一条本机通知（用户没开通知就不出来）。点开跳到录音页。
    static func notify(_ text: String) {
        let content = UNMutableNotificationContent()
        content.title = "录音"
        content.body = text
        content.userInfo = [Router.tabKey: Router.Tab.voice.rawValue]
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }
}
#endif
