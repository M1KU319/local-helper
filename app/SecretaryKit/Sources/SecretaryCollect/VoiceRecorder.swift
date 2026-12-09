import Foundation
import Observation
import SecretaryCore

/// 录音器：真的在 iPhone 上用 AVAudioRecorder（`AudioRecorderEngine`），演示和测试用 `FakeRecorderEngine`。
@MainActor
public protocol RecorderEngine: AnyObject {
    /// 第一次录音时系统会问。返回给没给麦克风。
    func requestPermission() async -> Bool
    /// 开始往 `url` 录。录满 `limit` 秒、被打断时自己停下，调 `onFinish`（停下的原因）。
    func start(url: URL, limit: TimeInterval, onFinish: @escaping @MainActor (VoiceMemo.Stop?) -> Void) throws
    /// 按了停止：停下，调 `onFinish(nil)`。
    func stop()
    /// 已录的秒数；停下以后是录下的总长。
    var currentTime: TimeInterval { get }
    /// 音量，0…1。
    var level: Double { get }
}

/// 录音页的状态：开始、停止、已录时长、音量。录完交给采集（写进清单和发件箱，马上试着传一次）。
@MainActor
@Observable
public final class VoiceRecorder {
    /// 一段最长 4 小时，到了自动停下保存。
    public static let limit: TimeInterval = 4 * 3600

    public private(set) var recording = false
    public private(set) var startMs: Int?
    public private(set) var elapsed: TimeInterval = 0
    public private(set) var level: Double = 0
    /// 上一段是怎么停下的（录满 4 小时、被打断）：页面上说一句。
    public private(set) var lastStop: VoiceMemo.Stop?
    public private(set) var failure: String?

    @ObservationIgnored let engine: any RecorderEngine
    @ObservationIgnored weak var hub: CollectHub?
    @ObservationIgnored private var id: String?
    @ObservationIgnored private var ticker: Task<Void, Never>?

    public init(engine: any RecorderEngine) {
        self.engine = engine
    }

    public func start() async {
        guard !recording, let hub else { return }
        failure = nil
        guard await engine.requestPermission() else {
            failure = "没有麦克风的权限。到系统设置 → 隐私与安全性 → 麦克风 里打开“秘书”。"
            return
        }
        let id = UUID().uuidString.lowercased()
        do {
            try engine.start(url: hub.collector.voice.recordingURL(id), limit: Self.limit) { [weak self] stop in
                self?.finish(stop)
            }
        } catch {
            failure = "开始不了录音：\(error.localizedDescription)"
            return
        }
        self.id = id
        recording = true
        startMs = Clock.nowMs
        lastStop = nil
        ticker = Task { [weak self] in
            while !Task.isCancelled, let self {
                self.elapsed = self.engine.currentTime
                self.level = self.engine.level
                try? await Task.sleep(for: .milliseconds(100))
            }
        }
    }

    public func stop() {
        guard recording else { return }
        engine.stop()
    }

    private func finish(_ stop: VoiceMemo.Stop?) {
        guard recording, let id, let startMs, let hub else { return }
        ticker?.cancel()
        let duration = engine.currentTime
        recording = false
        level = 0
        lastStop = stop
        self.id = nil
        self.startMs = nil
        Task {
            do {
                try await hub.addRecording(id: id, file: hub.collector.voice.recordingURL(id), startMs: startMs,
                                           endMs: startMs + Int(duration * 1000), durationS: duration, stop: stop)
            } catch {
                failure = "保存不了这段录音：\(error.localizedDescription)"
            }
        }
    }
}

/// 假的录音器：演示、截图用（不碰麦克风）。从 `startAt` 秒开始计时，音量起伏；停下时写一个编的小文件。
@MainActor
public final class FakeRecorderEngine: RecorderEngine {
    let startAt: TimeInterval
    var began: Date?
    var recorded: TimeInterval = 0
    var url: URL?
    var onFinish: (@MainActor (VoiceMemo.Stop?) -> Void)?

    public init(startAt: TimeInterval = 0) {
        self.startAt = startAt
    }

    public func requestPermission() async -> Bool { true }

    public func start(url: URL, limit: TimeInterval, onFinish: @escaping @MainActor (VoiceMemo.Stop?) -> Void) throws {
        self.url = url
        self.onFinish = onFinish
        began = Date()
    }

    public func stop() {
        recorded = currentTime
        began = nil
        try? Data("编的录音".utf8).write(to: url!)
        onFinish?(nil)
    }

    public var currentTime: TimeInterval {
        began.map { startAt + Date().timeIntervalSince($0) } ?? recorded
    }

    public var level: Double {
        0.45 + 0.35 * sin(currentTime * 5)
    }
}
