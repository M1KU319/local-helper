import AVFoundation
import Foundation
import Observation
import SecretaryCore

/// 录音器告诉录音页的事。
public enum RecorderEvent: Sendable, Hashable {
    /// 被打断了（接了电话、Siri、闹钟）：暂停，等系统说可以接着来。
    case paused
    /// 打断结束，接着录进同一个文件。
    case resumed
    /// 停了，文件收好了尾。
    case finished(VoiceMemo.Stop)
}

/// 录音器：真的在 iPhone 上用 AVAudioRecorder（`AudioRecorderEngine`），演示和测试用 `FakeRecorderEngine`。
@MainActor
public protocol RecorderEngine: AnyObject {
    /// 第一次录音时系统会问。返回给没给麦克风。
    func requestPermission() async -> Bool
    /// 开始往 `url` 录。暂停、接着录、停下（录满 `limit` 秒、被打断后不能接着、出错、按了停止）都经 `onEvent` 说。
    func start(url: URL, limit: TimeInterval, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws
    /// 按了停止：收好尾，`onEvent(.finished(.user))`。
    func stop()
    /// 已录的秒数。
    var currentTime: TimeInterval { get }
    /// 音量，0…1。
    var level: Double { get }
}

/// 录音页的状态：开始、暂停、停止、已录时长和音量。停下以后交给采集：存进清单、马上试着传一次。
@MainActor
@Observable
public final class VoiceRecorder {
    public enum Phase: Sendable, Hashable {
        case idle
        /// 按了开始，正在问麦克风、起录音器（连点两下只起一个）。
        case starting
        case recording
        /// 被打断，等着接着录。
        case paused
    }

    /// 一段最长 4 小时，到了自动停下保存。
    public static let limit: TimeInterval = 4 * 3600
    /// 剩余空间不到这么多不录（4 小时约 115 MB）。
    public static let minimumFreeBytes: Int64 = 200_000_000

    public private(set) var phase = Phase.idle
    public private(set) var startMs: Int?
    public private(set) var elapsed: TimeInterval = 0
    public private(set) var level: Double = 0
    /// 上一段是怎么停下的（不是按停止的才说）。
    public private(set) var lastStop: VoiceMemo.Stop?
    public private(set) var failure: String?

    /// App 在前台：只有这时刷新时长和音量（后台录音时不白费电）。
    @ObservationIgnored public private(set) var foreground = true
    /// App 不在前台时录音暂停或停了：发一条本机通知（iPhone 上接系统通知）。
    @ObservationIgnored public var notify: (@MainActor (String) -> Void)?
    /// 剩余空间（字节）。
    @ObservationIgnored let freeSpace: @MainActor () -> Int64

    @ObservationIgnored let engine: any RecorderEngine
    @ObservationIgnored weak var hub: CollectHub?
    @ObservationIgnored private var id: String?
    @ObservationIgnored private var ticker: Task<Void, Never>?

    public var recording: Bool { phase == .recording || phase == .paused }

    public init(engine: any RecorderEngine, freeSpace: (@MainActor () -> Int64)? = nil) {
        self.engine = engine
        self.freeSpace = freeSpace ?? {
            let values = try? URL.applicationSupportDirectory.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            return values?.volumeAvailableCapacityForImportantUsage ?? 0
        }
    }

    public func start() async {
        guard phase == .idle, let hub else { return }
        phase = .starting
        failure = nil
        guard freeSpace() >= Self.minimumFreeBytes else {
            phase = .idle
            failure = "手机剩余空间不到 200 MB，没开始录。先腾出点地方再录。"
            return
        }
        guard await engine.requestPermission() else {
            phase = .idle
            failure = "没有麦克风的权限。到系统设置 → 隐私与安全性 → 麦克风 里打开“秘书”。"
            return
        }
        let id = UUID().uuidString.lowercased()
        do {
            try engine.start(url: hub.collector.voice.recordingURL(id), limit: Self.limit) { [weak self] event in
                self?.handle(event)
            }
        } catch {
            phase = .idle
            failure = "开始不了录音：\(error.localizedDescription)"
            return
        }
        self.id = id
        phase = .recording
        startMs = Clock.nowMs
        lastStop = nil
        tick()
    }

    public func stop() {
        guard recording else { return }
        engine.stop()
    }

    /// 录音页上说一句（比如找回上次的录音时出错）。
    public func report(_ text: String) {
        failure = text
    }

    /// App 进前台、退后台（iPhone 上接 scenePhase）。
    public func setForeground(_ value: Bool) {
        foreground = value
        tick()
    }

    /// 只在前台、录着的时候刷新时长和音量。
    private func tick() {
        ticker?.cancel()
        ticker = nil
        guard foreground, recording else { return }
        ticker = Task { [weak self] in
            while !Task.isCancelled, let self {
                self.elapsed = self.engine.currentTime
                self.level = self.phase == .recording ? self.engine.level : 0
                try? await Task.sleep(for: .milliseconds(100))
            }
        }
    }

    func handle(_ event: RecorderEvent) {
        switch event {
        case .paused:
            phase = .paused
            tell("录音在第 \(minutes) 分钟被打断，暂停了；打断结束后接着录。")
        case .resumed:
            phase = .recording
            tick()
        case .finished(let stop):
            finish(stop)
        }
    }

    private var minutes: Int { Int(engine.currentTime / 60) }

    private func tell(_ text: String) {
        if !foreground { notify?(text) }
    }

    /// 收尾：先同步向系统要后台时间（不然停下以后 App 可能马上被挂起），再存进清单、开始上传。
    private func finish(_ stop: VoiceMemo.Stop) {
        guard recording, let id, let startMs, let hub else { return }
        let release = hub.holdBackgroundTime()
        ticker?.cancel()
        ticker = nil
        if let why = Self.why(stop) { tell("录音停在第 \(minutes) 分钟：\(why)。已录的部分存下了。") }
        phase = .idle
        level = 0
        lastStop = stop == .user ? nil : stop
        self.id = nil
        self.startMs = nil
        let end = Clock.nowMs
        Task {
            defer { release() }
            do {
                try await hub.addRecording(id: id, file: hub.collector.voice.recordingURL(id), startMs: startMs, endMs: end,
                                           durationS: nil, stop: stop)
            } catch {
                failure = "保存不了这段录音：\(CollectError.message(error))"
            }
        }
    }

    /// 不是按停止停下的，说一句为什么。
    public static func why(_ stop: VoiceMemo.Stop) -> String? {
        switch stop {
        case .user: nil
        case .interrupted: "被打断了，系统没让接着录"
        case .limit: "录满 4 小时，自动停了"
        case .failed: "录音器出错停了"
        case .recovered: "没正常收尾"
        }
    }
}

/// 假的录音器：演示、测试用（不碰麦克风）。从 `startAt` 秒开始计时，音量起伏；停下时写一段真的 ADTS 静音（时长对得上）。
/// 测试可以 `interrupt()`、`resume()`、`fail()`。
@MainActor
public final class FakeRecorderEngine: RecorderEngine {
    let startAt: TimeInterval
    var began: Date?
    var recorded: TimeInterval = 0
    var url: URL?
    var onEvent: (@MainActor (RecorderEvent) -> Void)?
    public private(set) var starts = 0
    public var permission = true

    public init(startAt: TimeInterval = 0) {
        self.startAt = startAt
    }

    public func requestPermission() async -> Bool { permission }

    public func start(url: URL, limit: TimeInterval, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws {
        starts += 1
        self.url = url
        self.onEvent = onEvent
        began = Date()
        recorded = startAt
    }

    public func stop() {
        finish(.user)
    }

    public func interrupt() {
        recorded = currentTime
        began = nil
        onEvent?(.paused)
    }

    public func resume() {
        began = Date()
        onEvent?(.resumed)
    }

    public func fail() {
        finish(.failed)
    }

    private func finish(_ stop: VoiceMemo.Stop) {
        recorded = currentTime
        began = nil
        try! Self.writeSilence(seconds: max(recorded, 0.1), to: url!)
        onEvent?(.finished(stop))
    }

    public var currentTime: TimeInterval {
        began.map { recorded + Date().timeIntervalSince($0) } ?? recorded
    }

    public var level: Double {
        0.45 + 0.35 * sin(currentTime * 5)
    }

    /// 一段 ADTS 的 AAC 静音（单声道 16 kHz，演示用小一点）。
    nonisolated static func writeSilence(seconds: TimeInterval, to url: URL) throws {
        let file = try AVAudioFile(forWriting: url, settings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 16_000,
                                                               AVNumberOfChannelsKey: 1, AVEncoderBitRateKey: 32_000])
        let frames = AVAudioFrameCount(seconds * 16_000)
        let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: frames)!
        buffer.frameLength = frames
        try file.write(from: buffer)
    }
}
