#if os(iOS)
import AVFoundation
import SwiftUI
import SecretaryCore
import SecretaryCollect

/// 录音页（只有 iPhone）：一个大的录音按钮；下面是录音列表。
/// 还没被 Mac 收下的可以放、可以删（先问一句）；传到 Mac 的，手机上的文件删了，列表里留一行。
struct VoiceView: View {
    @Environment(CollectHub.self) private var hub
    @State private var player = MemoPlayer()
    @State private var deleting: VoiceMemo?
    @State private var failure: String?

    var body: some View {
        let recorder = hub.recorder
        let memos = hub.status.memos
        List {
            Section {
                RecordPanel(recorder: recorder)
            }
            Section {
                if memos.isEmpty {
                    Text("还没有录音").foregroundStyle(.secondary)
                }
                ForEach(memos) { memo in
                    MemoRow(memo: memo, playing: player.playing == memo.id,
                            play: { play(memo) }, delete: { deleting = memo })
                        .swipeActions {
                            if memo.state != .uploaded {
                                Button("删除") { deleting = memo }.tint(.red)
                            }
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
            Button("删掉，不再传", role: .destructive) { delete(memo) }
            Button("先不删", role: .cancel) {}
        } message: { _ in
            Text("删了就不再传，手机上的也没了。Mac 上已经收到的部分，一天内自动清掉。")
        }
        .task {
            // 传的时候“传了多少”跟着走。
            while !Task.isCancelled {
                await hub.refresh()
                try? await Task.sleep(for: .seconds(1))
            }
        }
        .errorAlert($failure)
    }

    private func play(_ memo: VoiceMemo) {
        Task {
            if player.playing == memo.id {
                player.stop()
                return
            }
            guard let url = await hub.collector.voiceFile(memo.id) else { return }
            do {
                try player.play(url, id: memo.id)
            } catch {
                failure = "放不了这段录音：\(error.localizedDescription)"
            }
        }
    }

    private func delete(_ memo: VoiceMemo) {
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
            .accessibilityLabel(recorder.recording ? "停止录音" : "开始录音")
            if recorder.recording {
                Text(VoiceText.clock(recorder.elapsed)).font(.title.monospacedDigit())
                LevelMeter(level: recorder.level)
                Text("锁屏、切到别的 App 也接着录。一段最长 4 小时，到了自动停下保存。")
                    .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
            } else {
                Text("点一下开始录，再点一下停下").foregroundStyle(.secondary)
                if let note = VoiceText.lastStop(recorder.lastStop) {
                    Text(note).font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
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
        case .quarantined: "Mac 不收，放进了隔离区"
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

    static func lastStop(_ stop: VoiceMemo.Stop?) -> String? {
        switch stop {
        case .limit?: "上一段录满 4 小时，自动停下保存了。"
        case .interrupted?: "上一段被来电之类的打断，已录的部分保存了。"
        case nil: nil
        }
    }

    /// “41 KB”“2.4 MB”。
    static func bytes(_ n: Int) -> String {
        n < 1_000_000 ? "\(max(1, n / 1000)) KB" : String(format: "%.1f MB", Double(n) / 1_000_000)
    }
}

/// 放还没传走的录音。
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
        player?.stop()
        player = nil
        playing = nil
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        MainActor.assumeIsolated { stop() }
    }
}
#endif
