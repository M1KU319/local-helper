import AVFoundation
import Foundation
import Observation
import SecretaryCore

/// 录音器告诉录音页的事（原样转告系统的通知，怎么办由 `VoiceRecorder` 定）。
public enum RecorderEvent: Sendable, Hashable {
    /// 被打断了（接了电话、Siri、闹钟）：系统已经把录音器停下了。一次打断里可能连来两次。
    case interruptionBegan
    /// 打断结束。`mayResume`：系统说可以接着来。
    case interruptionEnded(mayResume: Bool)
    /// 录音器自己停了（出错、磁盘满、媒体服务重启）。
    case failed
}

/// 录音器：真的在 iPhone 上用 AVAudioRecorder（`AudioRecorderEngine`），演示和测试用 `FakeRecorderEngine`。
@MainActor
public protocol RecorderEngine: AnyObject {
    /// 第一次录音时系统会问。返回给没给麦克风。
    func requestPermission() async -> Bool
    /// 开会话（还没开的话），往 `url` 录一段。之后系统的事经 `onEvent` 说。
    func start(url: URL, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws
    /// 停下这一段，把文件写完。会话不关（被打断时还要等“打断结束”）。没在录就什么都不做。
    func stop()
    /// 不录了：停下、关会话（别的 App 被打断的声音接着放）、不再说事。
    func close()
    /// 这一段已录的秒数。
    var currentTime: TimeInterval { get }
    /// 音量，0…1。
    var level: Double { get }
}

/// 录音页的状态：开始、停止、被打断、已录时长和音量。每一段停下就交给采集：存进清单、马上试着传。
///
/// 状态：
/// - `idle`：没在录。
/// - `starting`：按了开始，正在问麦克风、起录音器（连点两下只起一个）。
/// - `recording`：在录一段。
/// - `interrupted`：被打断了，前面的那一段已经停下存好；录音器关着，等系统说“打断结束”。
///   系统说可以接着来、离打断开始不到 5 分钟：自动开新的一段（新的一条备忘，记录里带 `continues`：接的是哪一条）；
///   超过 5 分钟、或者系统不让接着来：回到 `idle`。这时按停止也回到 `idle`，不再接着录。
@MainActor
@Observable
public final class VoiceRecorder {
    public enum Phase: Sendable, Hashable {
        case idle, starting, recording, interrupted
    }

    /// 一段最长 4 小时，到了自动停下保存。
    public static let limit: TimeInterval = 4 * 3600
    /// 剩余空间不到这么多不录（4 小时约 115 MB）。
    public static let minimumFreeBytes: Int64 = 200_000_000
    /// 打断超过这么久，结束时不自动接着录（用户多半已经不想录了，麦克风不该自己开）。
    public static let resumeWindow: Duration = .seconds(300)

    public private(set) var phase = Phase.idle
    public private(set) var startMs: Int?
    public private(set) var elapsed: TimeInterval = 0
    public private(set) var level: Double = 0
    /// 上一段是怎么停下的、存下了没有。存完才写上：没存下的不能先说存下了。
    public private(set) var lastStop: Stopped?
    /// 没成的事，一行一件，留到下次按开始。
    public private(set) var failure: String?

    /// 停下的一段。
    public struct Stopped: Sendable, Hashable {
        public enum Kept: Sendable, Hashable {
            case saved
            /// 一帧都没录上。
            case empty
            /// 没存下，原因在 `failure` 里。
            case failed
        }

        public var stop: VoiceMemo.Stop
        public var kept: Kept

        /// 录音页上说的一句。按停止停下的不说（空的、没存下的在 `failure` 里说）；刚开始就被打断的空段也不说。
        public var text: String? {
            guard let why = VoiceRecorder.why(stop), !(stop == .interrupted && kept == .empty) else { return nil }
            return "上一段：\(why)，\(outcome)。"
        }

        var outcome: String {
            switch kept {
            case .saved: "已录的部分存下了"
            case .empty: "没录上声音"
            case .failed: "已录的部分没存下"
            }
        }
    }

    /// 大按钮是“停”：在录，或者被打断了、等着接着录。
    public var active: Bool { phase == .recording || phase == .interrupted }

    /// App 在前台：只有这时刷新时长和音量（后台录音时不白费电）。
    @ObservationIgnored public private(set) var foreground = true
    /// App 不在前台时录音停了、又自动开始了：发一条本机通知（iPhone 上接系统通知）。
    @ObservationIgnored public var notify: (@MainActor (String) -> Void)?
    /// 按开始、有了麦克风以后、开始录之前：问一次通知的权限（iPhone 上只在还没问过时弹框；没配对时也要，
    /// 录音停了的通知靠它）。自动接着录的新一段不问。
    @ObservationIgnored public var askNotifications: (@MainActor () async -> Void)?
    /// 剩余空间（字节）。
    @ObservationIgnored let freeSpace: @MainActor () -> Int64
    /// 一段最长多少秒（测试里改短）。
    @ObservationIgnored let segmentLimit: TimeInterval
    /// 打断多久以内结束才自动接着录（测试里改短）。
    @ObservationIgnored let resumeWindow: Duration
    /// 这次打断从什么时候开始（连续时钟：App 被挂起、手机睡着时也走）。
    @ObservationIgnored private var interruptedAt: ContinuousClock.Instant?

    @ObservationIgnored public let engine: any RecorderEngine
    @ObservationIgnored weak var hub: CollectHub?
    @ObservationIgnored private var id: String?
    /// 这一次（按开始到按停止）录下的上一段：被打断后自动接着录的新一段，记录里带上它。
    @ObservationIgnored private var previous: String?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var limitTimer: Task<Void, Never>?
    /// 正在存的那一段、正要说的那一句。后来的等先来的做完：说的先后和发生的先后一样。
    @ObservationIgnored private(set) var saving: Task<Void, Never>?

    public init(engine: any RecorderEngine, freeSpace: (@MainActor () -> Int64)? = nil, limit: TimeInterval = VoiceRecorder.limit,
                resumeWindow: Duration = VoiceRecorder.resumeWindow) {
        self.engine = engine
        segmentLimit = limit
        self.resumeWindow = resumeWindow
        self.freeSpace = freeSpace ?? {
            let values = try? URL.applicationSupportDirectory.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            return values?.volumeAvailableCapacityForImportantUsage ?? 0
        }
    }

    public func start() async {
        guard phase == .idle, let hub else { return }
        phase = .starting
        failure = nil
        // 先停掉正在放的旧录音：不然它放完关会话，会把正在录的停掉。
        hub.player.stop()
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
        await askNotifications?()
        lastStop = nil
        previous = nil
        if let error = begin(hub) {
            phase = .idle
            engine.close()
            failure = "开始不了录音：\(error)"
        }
    }

    /// 按了停止：在录就收尾；被打断着就不再接着录。
    public func stop() {
        switch phase {
        case .recording: end(.user)
        case .interrupted:
            phase = .idle
            engine.close()
        case .idle, .starting: break
        }
    }

    /// 录音页上说一句（比如找回上次的录音时出错）。前面说过的还留着；同一句不说两遍。
    public func report(_ text: String) {
        guard let failure else { return failure = text }
        if !failure.contains(text) { self.failure = "\(failure)\n\(text)" }
    }

    /// App 进前台、退后台（iPhone 上接 scenePhase）。
    public func setForeground(_ value: Bool) {
        foreground = value
        tick()
    }

    func handle(_ event: RecorderEvent) {
        switch event {
        case .interruptionBegan:
            // 一次打断里系统连发两次“开始”：只收一次尾、发一条通知。
            guard phase == .recording else { return }
            interruptedAt = .now
            save(.interrupted)
            phase = .interrupted
        case .interruptionEnded(let mayResume):
            guard phase == .interrupted, let hub else { return }
            guard mayResume else {
                phase = .idle
                engine.close()
                return
            }
            if let at = interruptedAt, ContinuousClock.now - at > resumeWindow {
                phase = .idle
                engine.close()
                report("打断超过 5 分钟，没有自动接着录。")
                tell("打断超过 5 分钟，没有自动接着录。")
                return
            }
            if let error = begin(hub) {
                phase = .idle
                engine.close()
                report("打断结束了，但没能接着录：\(error)")
                tell("打断结束了，但没能接着录：\(error)")
            } else {
                tell("打断结束，又开始录了（新的一段），麦克风开着。")
            }
        case .failed:
            switch phase {
            case .recording: end(.failed)
            case .interrupted:
                phase = .idle
                engine.close()
            case .idle, .starting: break
            }
        }
    }

    /// 开一段：先登记“在写”（打开 App 时的找回跳过它），再起录音器。返回出错的原因。
    private func begin(_ hub: CollectHub) -> String? {
        let id = UUID().uuidString.lowercased()
        let voice = hub.collector.voice
        voice.writing.insert(id)
        do {
            try engine.start(url: voice.recordingURL(id)) { [weak self] in self?.handle($0) }
        } catch {
            voice.writing.remove(id)
            return error.localizedDescription
        }
        self.id = id
        phase = .recording
        startMs = Clock.nowMs
        elapsed = 0
        tick()
        limitTimer?.cancel()
        limitTimer = Task { [weak self, segmentLimit] in
            try? await Task.sleep(for: .seconds(segmentLimit))
            if !Task.isCancelled { self?.end(.limit) }
        }
        return nil
    }

    /// 这一次录音到此为止：收好这一段的尾、关会话。
    private func end(_ stop: VoiceMemo.Stop) {
        guard phase == .recording else { return }
        save(stop)
        phase = .idle
        engine.close()
    }

    /// 停下这一段、收尾：先同步向系统要后台时间（不然停下以后 App 可能马上被挂起），再存进清单、说一句存下了没有、开始上传。
    private func save(_ stop: VoiceMemo.Stop) {
        guard let id, let startMs, let hub else { return }
        let release = hub.holdBackgroundTime()
        engine.stop()
        ticker?.cancel()
        ticker = nil
        limitTimer?.cancel()
        limitTimer = nil
        level = 0
        let end = Clock.nowMs
        let file = hub.collector.voice.recordingURL(id)
        // 刚开始录就被打断，一帧都没写进去：这一段是空的。不报错（存的时候删掉）；下一段接的还是再上一段。
        let empty = ((try? FileManager.default.attributesOfItem(atPath: file.path))?[.size] as? Int ?? 0) == 0
        let continues = previous
        if !empty { previous = id }
        self.id = nil
        self.startMs = nil
        let before = saving
        let saving = Task {
            await before?.value
            var kept = Stopped.Kept.saved
            do {
                try await hub.addRecording(id: id, file: file, startMs: startMs, endMs: end, durationS: nil, stop: stop,
                                           continues: continues)
            } catch CollectError.emptyRecording {
                kept = .empty
                if stop == .user { report(CollectError.message(CollectError.emptyRecording)) }
            } catch {
                kept = .failed
                report("保存不了这段录音：\(CollectError.message(error))")
            }
            let stopped = Stopped(stop: stop, kept: kept)
            lastStop = stopped
            // 第几分钟从 1 数起：录了 40 秒就是“第 1 分钟”。
            if let why = Self.why(stop) { say("录音停在第 \((end - startMs) / 60_000 + 1) 分钟：\(why)。\(stopped.outcome)。") }
        }
        self.saving = saving
        Task {
            defer { release() }
            await saving.value
            await hub.uploadInBackground()
        }
    }

    /// 只在前台、在录的时候刷新时长和音量。
    private func tick() {
        ticker?.cancel()
        ticker = nil
        guard foreground, phase == .recording else { return }
        ticker = Task { [weak self] in
            while !Task.isCancelled, let self {
                self.elapsed = self.engine.currentTime
                self.level = self.engine.level
                try? await Task.sleep(for: .milliseconds(100))
            }
        }
    }

    /// 前面那一段存完了再说：先说停了、存下了没有，再说又开始了。
    private func tell(_ text: String) {
        let before = saving
        saving = Task {
            await before?.value
            say(text)
        }
    }

    private func say(_ text: String) {
        if !foreground { notify?(text) }
    }

    /// 不是按停止停下的，说一句为什么。
    public nonisolated static func why(_ stop: VoiceMemo.Stop) -> String? {
        switch stop {
        case .user: nil
        case .interrupted: "被打断了"
        case .limit: "录满 4 小时，自动停了"
        case .failed: "录音器出错停了"
        case .recovered: "没正常收尾"
        }
    }
}

/// 假的录音器：演示、测试用（不碰麦克风）。第一段从 `startAt` 秒开始计时，音量起伏；停下时写一段真的 ADTS 静音（时长对得上）。
/// 测试可以 `interrupt()`、`endInterruption(mayResume:)`、`fail()`。
@MainActor
public final class FakeRecorderEngine: RecorderEngine {
    let startAt: TimeInterval
    var began: Date?
    var base: TimeInterval = 0
    var url: URL?
    var onEvent: (@MainActor (RecorderEvent) -> Void)?
    public private(set) var starts = 0
    public private(set) var closes = 0
    public var permission = true
    /// 下一次 `start` 抛错（系统不让开始录）。
    public var refuseNextStart = false
    /// 这一段一帧都没写进去（刚开始就被打断）：停下时文件是空的。
    public var writeNothing = false

    public init(startAt: TimeInterval = 0) {
        self.startAt = startAt
    }

    public func requestPermission() async -> Bool { permission }

    public func start(url: URL, onEvent: @escaping @MainActor (RecorderEvent) -> Void) throws {
        if refuseNextStart {
            refuseNextStart = false
            throw CocoaError(.fileWriteNoPermission)
        }
        starts += 1
        self.url = url
        self.onEvent = onEvent
        base = starts == 1 ? startAt : 0
        began = Date()
    }

    public func stop() {
        guard let url else { return }
        let seconds = currentTime
        began = nil
        self.url = nil
        if writeNothing {
            writeNothing = false
            FileManager.default.createFile(atPath: url.path, contents: Data())
        } else {
            try! Self.writeSilence(seconds: max(seconds, 0.1), to: url)
        }
    }

    public func close() {
        stop()
        onEvent = nil
        closes += 1
    }

    public func interrupt() {
        onEvent?(.interruptionBegan)
    }

    public func endInterruption(mayResume: Bool) {
        onEvent?(.interruptionEnded(mayResume: mayResume))
    }

    /// 录音器自己停了：文件写完，再说一声。
    public func fail() {
        stop()
        onEvent?(.failed)
    }

    public var currentTime: TimeInterval {
        began.map { base + Date().timeIntervalSince($0) } ?? 0
    }

    public var level: Double {
        began == nil ? 0 : 0.45 + 0.35 * sin(currentTime * 5)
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
