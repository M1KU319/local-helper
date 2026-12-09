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
    @State private var player = MemoPlayer()
    @State private var deleting: VoiceMemo?
    @State private var failure: String?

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
                if let error = hub.status.uploadError, memos.contains(where: { $0.state == .pending }) {
                    Text("还没传上去：\(error)").font(.caption).foregroundStyle(.orange)
                }
                ForEach(memos) { memo in
                    MemoRow(memo: memo, playing: player.playing == memo.id, canPlay: !recorder.recording,
                            play: { play(memo, hub) }, delete: { deleting = memo })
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
        .confirmationDialog("删掉这段录音？", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible, presenting: deleting) { memo in
            Button(memo.state == .uploaded ? "只删这一行" : "删掉，不再传", role: .destructive) { delete(memo, hub) }
            Button("先不删", role: .cancel) {}
        } message: { memo in
            Text(VoiceText.deleting(memo))
        }
        // 在前台时每秒刷新一次（“传了多少”跟着走）；不问权限；退到后台就停。
        .task(id: phase) {
            while phase == .active, !Task.isCancelled {
                await hub.refresh(auth: false)
                try? await Task.sleep(for: .seconds(1))
            }
        }
        .errorAlert($failure)
    }

    private func play(_ memo: VoiceMemo, _ hub: CollectHub) {
        Task {
            if player.playing == memo.id {
                player.stop()
                return
            }
            guard let url = await hub.playable(memo.id) else { return }
            do {
                try player.play(url, id: memo.id)
            } catch {
                failure = "放不了这段录音：\(error.localizedDescription)"
            }
        }
    }

    private func delete(_ memo: VoiceMemo, _ hub: CollectHub) {
        if player.playing == memo.id { player.stop() }
        Task {
            do {
                try await hub.deleteMemo(memo.id)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}

/// 大的录音按钮，录音中显示已录时长和音量。
private struct RecordPanel: View {
    let recorder: VoiceRecorder

    var body: some View {
        VStack(spacing: 14) {
            Button {
                Task {
                    if recorder.recording { recorder.stop() } else { await recorder.start() }
                }
            } label: {
                ZStack {
                    Circle().fill(.red).frame(width: 96, height: 96)
                    if recorder.recording {
                        RoundedRectangle(cornerRadius: 6).fill(.white).frame(width: 32, height: 32)
                    } else {
                        Image(systemName: "mic.fill").font(.system(size: 40)).foregroundStyle(.white)
                    }
                }
            }
            .buttonStyle(.plain)
            .disabled(recorder.phase == .starting)
            .accessibilityLabel(recorder.recording ? "停止录音" : "开始录音")
            switch recorder.phase {
            case .recording, .paused:
                Text(VoiceText.clock(recorder.elapsed)).font(.title.monospacedDigit())
                LevelMeter(level: recorder.level)
                Text(recorder.phase == .paused ? "被打断了，暂停着；打断结束后接着录。"
                     : "锁屏、切到别的 App 也接着录。一段最长 4 小时，到了自动停下保存。")
                    .font(.caption).foregroundStyle(recorder.phase == .paused ? .orange : .secondary)
                    .multilineTextAlignment(.center)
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
    let playing: Bool
    /// 录音的时候不能放（放会把录音的会话换掉）。
    let canPlay: Bool
    let play: () -> Void
    let delete: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            if memo.state == .uploaded {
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
                Text(VoiceText.status(memo)).font(.caption).foregroundStyle(VoiceText.color(memo))
            }
            Spacer()
            if memo.state != .uploaded {
                Button(action: delete) {
                    Image(systemName: "trash").foregroundStyle(.red)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("删除")
            }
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

    static func status(_ memo: VoiceMemo) -> String {
        switch memo.state {
        case .uploaded: "已传到 Mac"
        case .quarantined: "没传上去：\(memo.problem ?? "Mac 不收")"
        case .pending where memo.sentBytes > 0: "传了 \(bytes(memo.sentBytes)) / \(bytes(memo.size))"
        case .pending: "待传 · \(bytes(memo.size))"
        }
    }

    static func color(_ memo: VoiceMemo) -> Color {
        switch memo.state {
        case .uploaded: .secondary
        case .quarantined: .orange
        case .pending: .blue
        }
    }

    /// 删除确认框里的话：和实际做的一致。
    static func deleting(_ memo: VoiceMemo) -> String {
        switch memo.state {
        case .uploaded: "这里删的只是列表里这一行。Mac 上的录音还在，要彻底删在 Mac 上做。"
        case .pending where memo.attempted:
            "删了就不再传。这段的记录可能已经到了 Mac：会告诉 Mac 手机上删了，要彻底删在 Mac 上做。Mac 上传到一半的文件一天后自己清掉。"
        case .pending: "删了就不再传，手机上的也没了。Mac 上传到一半的文件一天后自己清掉。"
        case .quarantined: "删了就不再传，手机上的也没了。"
        }
    }

    /// “41 KB”“2.4 MB”。
    static func bytes(_ n: Int) -> String {
        n < 1_000_000 ? "\(max(1, n / 1000)) KB" : String(format: "%.1f MB", Double(n) / 1_000_000)
    }

    /// App 不在前台时录音暂停或停了：发一条本机通知（用户没开通知就不出来）。
    static func notify(_ text: String) {
        let content = UNMutableNotificationContent()
        content.title = "录音"
        content.body = text
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }
}

/// 放还没传走的录音。放完把会话关掉，别的 App 被打断的声音能接着放。
@MainActor
@Observable
final class MemoPlayer: NSObject, AVAudioPlayerDelegate {
    private(set) var playing: String?
    @ObservationIgnored private var player: AVAudioPlayer?

    func play(_ url: URL, id: String) throws {
        stop()
        try AVAudioSession.sharedInstance().setCategory(.playback)
        try AVAudioSession.sharedInstance().setActive(true)
        let p = try AVAudioPlayer(contentsOf: url)
        p.delegate = self
        p.play()
        player = p
        playing = id
    }

    func stop() {
        guard let player else { return }
        player.stop()
        self.player = nil
        playing = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in
            if self.player === player { self.stop() }
        }
    }
}
#endif
