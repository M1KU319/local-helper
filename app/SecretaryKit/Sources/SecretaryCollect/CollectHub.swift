import Foundation
import Observation
import SecretaryCore
#if os(iOS)
import UIKit
#endif

/// 界面和系统事件接到采集上的一层：什么时候读、什么时候送，界面上显示什么。
///
/// 什么时候读、送：App 启动和回到前台；定位满一块、有新到访；健康库有变化（系统在后台叫醒）；
/// 系统的后台任务（iPhone 上见 `CollectHub+iOS.swift`）。
@MainActor
@Observable
public final class CollectHub {
    public private(set) var status = CollectStatus.empty
    public let collector: Collector
    /// 录音页的录音器（只有 iPhone 版用）。
    public let recorder: VoiceRecorder
    @ObservationIgnored private var listening: Task<Void, Never>?
    /// 启动时再做的事（iPhone 上：登记后台任务、盯健康库和日历的变化）。
    @ObservationIgnored var onStart: (CollectHub) -> Void = { _ in }

    public init(collector: Collector, recorder: VoiceRecorder = VoiceRecorder(engine: FakeRecorderEngine())) {
        self.collector = collector
        self.recorder = recorder
        recorder.hub = self
    }

    /// App 启动时调（在 App 的 `init` 里：后台任务要在启动完成前登记）。
    public func start() {
        onStart(self)
        listen()
        Task { await run() }
    }

    /// 读一遍四类，再送一遍。位置有了权限就开始收（用户可能刚在系统设置里改过）。
    public func run() async {
        await collector.sources.location?.start()
        await collector.collectAll()
        await collector.upload()
        await refresh()
    }

    /// 只送。
    public func upload() async {
        await collector.upload()
        await refresh()
    }

    public func refresh() async {
        status = await collector.status()
    }

    // MARK: - 口述备忘

    /// 录完一条：写进清单和发件箱，马上试着传一次（在后台时向系统多要一点时间）。
    public func addRecording(id: String, file: URL, startMs: Int, endMs: Int, durationS: Double,
                             stop: VoiceMemo.Stop?) async throws {
        try await collector.addVoiceMemo(id: id, file: file, startMs: startMs, endMs: endMs, durationS: durationS, stop: stop)
        await refresh()
        let collector = collector
        await withBackgroundTime { await collector.upload() }
        await refresh()
    }

    /// 删一条还没传到 Mac 的录音：不再传。
    public func deleteMemo(_ id: String) async throws {
        try await collector.deleteVoiceMemo(id)
        await refresh()
    }

    /// 点“允许”：弹系统的权限框，答完接着读。
    public func request(_ category: CollectCategory) async throws {
        try await collector.request(category)
        if category == .location { await collector.sources.location?.start() }
        await run()
    }

    /// 收系统推来的位置。满一块、有到访就送（在后台时向系统多要一点时间）。
    private func listen() {
        guard let location = collector.sources.location, listening == nil else { return }
        let collector = collector
        listening = Task {
            for await event in location.events {
                if await collector.record(event) {
                    await withBackgroundTime { await collector.upload() }
                    await refresh()
                }
            }
        }
    }

    /// 在后台被叫醒时做完这件事（iPhone 上向系统多要一点时间，约 30 秒；到时没做完就停下，下次接着送）。
    func withBackgroundTime(_ work: @escaping @Sendable () async -> Void) async {
        #if os(iOS)
        let task = Task { await work() }
        let time = BackgroundTime()
        time.id = UIApplication.shared.beginBackgroundTask(withName: "collect") {
            task.cancel()
            time.end()
        }
        await task.value
        time.end()
        #else
        await work()
        #endif
    }
}

#if os(iOS)
@MainActor
final class BackgroundTime {
    var id = UIBackgroundTaskIdentifier.invalid

    func end() {
        guard id != .invalid else { return }
        UIApplication.shared.endBackgroundTask(id)
        id = .invalid
    }
}
#endif
