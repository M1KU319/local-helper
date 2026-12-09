#if os(iOS)
import AVFoundation
import Foundation
import SecretaryCore

/// 真的录音器：系统自带的 AVAudioRecorder，m4a（AAC），单声道，44.1 kHz，64 kbps（一小时约 29 MB）。
/// 锁屏、切到后台接着录（Info.plist 的 `UIBackgroundModes` 有 `audio`）。来电之类的打断：停下，保存已录的部分，
/// 不自动续录。录满 4 小时自动停下保存。
@MainActor
public final class AudioRecorderEngine: NSObject, RecorderEngine, AVAudioRecorderDelegate {
    var recorder: AVAudioRecorder?
    var onFinish: (@MainActor (VoiceMemo.Stop?) -> Void)?
    /// 这次是怎么停的（按了停止是 nil；没设就是录满了）。
    var reason: VoiceMemo.Stop??
    var recorded: TimeInterval = 0
    var interruption: NSObjectProtocol?

    public override init() {}

    public func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    public func start(url: URL, limit: TimeInterval, onFinish: @escaping @MainActor (VoiceMemo.Stop?) -> Void) throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
        try session.setActive(true)
        let recorder = try AVAudioRecorder(url: url, settings: [
            AVFormatIDKey: kAudioFormatMPEG4AAC,
            AVSampleRateKey: 44_100,
            AVNumberOfChannelsKey: 1,
            AVEncoderBitRateKey: 64_000,
        ])
        recorder.delegate = self
        recorder.isMeteringEnabled = true
        guard recorder.record(forDuration: limit) else { throw CocoaError(.fileWriteUnknown) }
        self.recorder = recorder
        self.onFinish = onFinish
        reason = nil
        recorded = 0
        interruption = NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: session,
                                                              queue: .main) { [weak self] note in
            let began = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt) == AVAudioSession.InterruptionType.began.rawValue
            MainActor.assumeIsolated {
                if began { self?.end(.interrupted) }
            }
        }
    }

    public func stop() {
        end(nil)
    }

    private func end(_ why: VoiceMemo.Stop?) {
        guard let recorder, reason == nil else { return }
        reason = .some(why)
        recorded = recorder.currentTime
        recorder.stop()
    }

    public nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        MainActor.assumeIsolated {
            // 没按停止、也没被打断就停了：录满了 4 小时。
            let why: VoiceMemo.Stop? = reason ?? VoiceMemo.Stop.limit
            if reason == nil { recorded = VoiceRecorder.limit }
            self.recorder = nil
            if let interruption { NotificationCenter.default.removeObserver(interruption) }
            interruption = nil
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            onFinish?(why)
            onFinish = nil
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
    /// 联调时用（模拟器里不录真的声音）：把一个现成的 m4a 当成刚录完的，走后面的全流程。时长从文件里读。
    public func importRecording(_ url: URL) async throws {
        let id = UUID().uuidString.lowercased()
        let copy = collector.voice.recordingURL(id)
        try FileManager.default.copyItem(at: url, to: copy)
        let duration = try await AVURLAsset(url: copy).load(.duration).seconds
        let end = Clock.nowMs
        try await addRecording(id: id, file: copy, startMs: end - Int(duration * 1000), endMs: end, durationS: duration, stop: nil)
    }
}
#endif
