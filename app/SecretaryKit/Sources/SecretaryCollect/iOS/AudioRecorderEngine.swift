#if os(iOS)
import AVFoundation
import Foundation
import SecretaryCore
import UIKit

/// 真的录音器：系统自带的 AVAudioRecorder。录成 ADTS 的 AAC（`.aac`，单声道，44.1 kHz，64 kbps，一小时约 29 MB）：
/// 一帧一帧自带帧头，录到一半 App 被杀也读得出来。
///
/// 只管录和转告系统的事，怎么办都由 `VoiceRecorder` 定：
/// - 会话 `.playAndRecord`，不和别的 App 混音（最常规的配置）。来电用横幅显示时，拒接、不接不打断，接了才打断
///   （`setPrefersNoInterruptionsFromSystemAlerts`；来电设成全屏显示的照样打断）。
/// - 锁屏、切到后台接着录（Info.plist 的 `UIBackgroundModes` 有 `audio`）。
/// - 打断开始、打断结束、录音器自己停了（出错、媒体服务重启），都原样告诉 `VoiceRecorder`。
/// - App 要结束（录音时被划掉）：同步停下把文件写完，留着 `recording-` 的名字，下次打开 App 时找回。
@MainActor
public final class AudioRecorderEngine: NSObject, RecorderEngine, AVAudioRecorderDelegate {
    var recorder: AVAudioRecorder?
    var onEvent: (@MainActor (RecorderEvent) -> Void)?
    var observers: [NSObjectProtocol] = []

    public override init() {}

    public func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    public func start(url: URL, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
        try session.setPrefersNoInterruptionsFromSystemAlerts(true)
        try session.setActive(true)
        let recorder = try AVAudioRecorder(url: url, settings: [
            AVAudioFileTypeKey: kAudioFileAAC_ADTSType,
            AVFormatIDKey: kAudioFormatMPEG4AAC,
            AVSampleRateKey: 44_100,
            AVNumberOfChannelsKey: 1,
            AVEncoderBitRateKey: 64_000,
        ])
        recorder.delegate = self
        recorder.isMeteringEnabled = true
        guard recorder.record() else { throw CocoaError(.fileWriteUnknown) }
        self.recorder = recorder
        self.onEvent = onEvent
        if observers.isEmpty { observe(session) }
    }

    private func observe(_ session: AVAudioSession) {
        let center = NotificationCenter.default
        observers = [
            center.addObserver(forName: AVAudioSession.interruptionNotification, object: session, queue: .main) { [weak self] note in
                let info = note.userInfo ?? [:]
                let began = info[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.began.rawValue
                let options = AVAudioSession.InterruptionOptions(rawValue: info[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                Task { @MainActor in
                    self?.onEvent?(began ? .interruptionBegan : .interruptionEnded(mayResume: options.contains(.shouldResume)))
                }
            },
            // 苹果没说这个通知由谁发出：不限定发送者。媒体服务重启后录音器失效，当作出错。
            center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in
                    self?.recorder = nil
                    self?.onEvent?(.failed)
                }
            },
            center.addObserver(forName: UIApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
                // 主队列上来的，直接在主线程同步做：停下把文件写完。存进清单来不及，下次打开 App 时找回（`stop: recovered`）。
                MainActor.assumeIsolated {
                    guard let self, let recorder = self.recorder else { return }
                    self.recorder = nil
                    recorder.stop()
                }
            },
        ]
    }

    public func stop() {
        guard let recorder else { return }
        self.recorder = nil
        recorder.stop()
    }

    public func close() {
        stop()
        onEvent = nil
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// 录音器自己停了（我们没叫它停：出错、磁盘满）。
    public nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in self.stoppedByItself(recorder) }
    }

    public nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: (any Error)?) {
        Task { @MainActor in self.stoppedByItself(recorder) }
    }

    private func stoppedByItself(_ recorder: AVAudioRecorder) {
        guard self.recorder === recorder else { return }
        self.recorder = nil
        recorder.stop()
        onEvent?(.failed)
    }

    public var currentTime: TimeInterval {
        recorder?.currentTime ?? 0
    }

    public var level: Double {
        guard let recorder else { return 0 }
        recorder.updateMeters()
        // -60 dB 以下算没声音，0 dB 最响。
        return max(0, min(1, (Double(recorder.averagePower(forChannel: 0)) + 60) / 60))
    }
}

/// 真的播放器：系统自带的 AVAudioPlayer。放着的时候被打断（来电之类），系统把它停了：当作放完了，那一行回到“播放”。
@MainActor
public final class AudioPlayerEngine: NSObject, PlayerEngine, AVAudioPlayerDelegate {
    var player: AVAudioPlayer?
    var onFinish: (@MainActor () -> Void)?
    var interruption: NSObjectProtocol?

    public override init() {}

    public func play(_ url: URL, onFinish: @escaping @MainActor () -> Void) throws {
        try AVAudioSession.sharedInstance().setCategory(.playback)
        try AVAudioSession.sharedInstance().setActive(true)
        let player = try AVAudioPlayer(contentsOf: url)
        player.delegate = self
        player.play()
        self.player = player
        self.onFinish = onFinish
        interruption = NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil,
                                                              queue: .main) { [weak self] note in
            guard note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.began.rawValue
            else { return }
            Task { @MainActor in self?.onFinish?() }
        }
    }

    public func stop() {
        player?.stop()
        player = nil
        onFinish = nil
        interruption.map(NotificationCenter.default.removeObserver)
        interruption = nil
    }

    public func releaseSession() {
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    public nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in
            if self.player === player { self.onFinish?() }
        }
    }
}

/// 麦克风的权限。
public struct AudioMicrophone: MicrophoneSource {
    public init() {}

    public func authorization() async -> CollectAuth {
        switch AVAudioApplication.shared.recordPermission {
        case .undetermined: .notAsked
        case .granted: .allowed
        default: .denied
        }
    }

    public func requestAuthorization() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }
}

extension CollectHub {
    /// 联调时用（模拟器里不录真的声音）：把一个现成的 `.aac`（ADTS）当成刚录完的，走后面的全流程。时长从文件里读。
    /// 先登记“在写”：复制到存进清单之间，打开 App 时的找回不会把它收走。
    public func importRecording(_ url: URL) async throws {
        let id = UUID().uuidString.lowercased()
        let copy = collector.voice.recordingURL(id)
        collector.voice.writing.insert(id)
        try FileManager.default.copyItem(at: url, to: copy)
        let end = Clock.nowMs
        let duration = VoiceStore.duration(copy)
        try await addRecording(id: id, file: copy, startMs: end - Int(duration * 1000), endMs: end, durationS: nil, stop: .user)
        await uploadInBackground()
    }
}
#endif
