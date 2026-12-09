#if os(iOS)
import AVFoundation
import Foundation
import SecretaryCore
import UIKit

/// 真的录音器：系统自带的 AVAudioRecorder。录成 ADTS 的 AAC（`.aac`，单声道，44.1 kHz，64 kbps，一小时约 29 MB）：
/// 一帧一帧自带帧头，录到一半 App 被杀也读得出来。
///
/// - 锁屏、切到后台接着录（Info.plist 的 `UIBackgroundModes` 有 `audio`）。
/// - 会话可以和别的 App 的声音混着放（`.mixWithOthers`）：别的 App 放声音时接着录。来电用横幅显示时，拒接、不接不打断，
///   接了才打断（`setPrefersNoInterruptionsFromSystemAlerts`；来电设成全屏显示的照样打断）。
/// - 真被打断（接了电话、Siri、闹钟）：暂停；打断结束、系统说可以接着来，就接着录进同一个文件；不让接着来就收尾。
/// - 收尾不靠委托：按了停止、被打断、到上限、媒体服务重启、App 要结束，都在这里直接 `stop()` 收尾。
///   委托只管“录音器自己停了”（出错）。
@MainActor
public final class AudioRecorderEngine: NSObject, RecorderEngine, AVAudioRecorderDelegate {
    var recorder: AVAudioRecorder?
    var onEvent: (@MainActor (RecorderEvent) -> Void)?
    var limit: TimeInterval = 0
    var recorded: TimeInterval = 0
    var observers: [NSObjectProtocol] = []
    var limitTimer: Task<Void, Never>?

    public override init() {}

    public func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    public func start(url: URL, limit: TimeInterval, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker, .mixWithOthers])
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
        self.limit = limit
        recorded = 0
        scheduleLimit()
        let center = NotificationCenter.default
        observers = [
            center.addObserver(forName: AVAudioSession.interruptionNotification, object: session, queue: .main) { [weak self] note in
                let info = note.userInfo ?? [:]
                let type = info[AVAudioSessionInterruptionTypeKey] as? UInt
                let options = AVAudioSession.InterruptionOptions(rawValue: info[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                Task { @MainActor in self?.interrupted(began: type == AVAudioSession.InterruptionType.began.rawValue,
                                                       mayResume: options.contains(.shouldResume)) }
            },
            center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: session, queue: .main) { [weak self] _ in
                // 媒体服务重启：录音器失效了，按出错收尾。
                Task { @MainActor in self?.end(.failed) }
            },
            center.addObserver(forName: UIApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
                // App 要结束了（录音时被划掉）：同步停下把文件写完（主队列上来的，直接在主线程做）。
                // 存进清单来不及：文件留着 `recording-` 的名字，下次打开 App 时找回（`stop: recovered`）。
                MainActor.assumeIsolated {
                    guard let self, let recorder = self.recorder else { return }
                    self.recorder = nil
                    recorder.stop()
                }
            },
        ]
    }

    public func stop() {
        end(.user)
    }

    private func interrupted(began: Bool, mayResume: Bool) {
        guard let recorder else { return }
        if began {
            recorded = recorder.currentTime
            recorder.pause()
            limitTimer?.cancel()
            onEvent?(.paused)
        } else if mayResume, (try? AVAudioSession.sharedInstance().setActive(true)) != nil, recorder.record() {
            scheduleLimit()
            onEvent?(.resumed)
        } else {
            end(.interrupted)
        }
    }

    /// 录满上限自己停：按已录的时长排一个钟。
    private func scheduleLimit() {
        limitTimer?.cancel()
        let left = limit - (recorder?.currentTime ?? 0)
        limitTimer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(left))
            if !Task.isCancelled { self?.end(.limit) }
        }
    }

    /// 收尾：停下、写完文件、关会话（别的 App 被打断的声音能接着放），再说一声。
    private func end(_ why: VoiceMemo.Stop) {
        guard let recorder else { return }
        recorded = max(recorded, recorder.currentTime)
        self.recorder = nil
        recorder.stop()
        limitTimer?.cancel()
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        onEvent?(.finished(why))
        onEvent = nil
    }

    /// 录音器自己停了（我们没叫它停）：出错了。
    public nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in
            if self.recorder === recorder { self.end(.failed) }
        }
    }

    public nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: (any Error)?) {
        Task { @MainActor in
            if self.recorder === recorder { self.end(.failed) }
        }
    }

    public var currentTime: TimeInterval {
        recorder?.currentTime ?? recorded
    }

    public var level: Double {
        guard let recorder else { return 0 }
        recorder.updateMeters()
        // -60 dB 以下算没声音，0 dB 最响。
        return max(0, min(1, (Double(recorder.averagePower(forChannel: 0)) + 60) / 60))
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
    public func importRecording(_ url: URL) async throws {
        let id = UUID().uuidString.lowercased()
        let copy = collector.voice.recordingURL(id)
        try FileManager.default.copyItem(at: url, to: copy)
        let end = Clock.nowMs
        let duration = VoiceStore.duration(copy)
        try await addRecording(id: id, file: copy, startMs: end - Int(duration * 1000), endMs: end, durationS: nil, stop: .user)
    }
}
#endif
