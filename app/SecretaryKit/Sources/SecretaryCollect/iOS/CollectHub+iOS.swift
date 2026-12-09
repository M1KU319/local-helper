#if os(iOS)
import BackgroundTasks
import EventKit
import Foundation
import SecretaryCore

extension CollectHub {
    /// 读系统数据的真数据源。`uploader`：真的客户端（经加密层送到 Mac）；模拟器里验证时用假的 Mac。
    /// `chunkPause`：联调时用，传录音时每传一块停一下（好在传到一半时杀掉 App）。
    public static func real(root: URL, uploader: any BatchUploader, chunkPause: Duration? = nil) throws -> CollectHub {
        let health = HealthKitSource()
        let sources = Collector.Sources(health: health, location: CoreLocationSource(), motion: CoreMotionSource(),
                                        calendar: EventKitSource(), microphone: AudioMicrophone())
        let hub = CollectHub(collector: try Collector(root: root, sources: sources, uploader: uploader, chunkPause: chunkPause),
                             recorder: VoiceRecorder(engine: AudioRecorderEngine()), player: VoicePlayer(engine: AudioPlayerEngine()))
        hub.onStart = { hub in
            hub.registerBackgroundTasks()
            hub.observeChanges(health)
        }
        return hub
    }

    /// 系统的后台任务（Info.plist 的 `BGTaskSchedulerPermittedIdentifiers` 里要有这两个名字）：
    /// `.collect` 隔一阵叫醒一次，读一遍、送一遍；`.upload` 在充电、有网时多给几分钟，把攒下的送完。
    static var refreshTask: String { Bundle.main.bundleIdentifier! + ".collect" }
    static var uploadTask: String { Bundle.main.bundleIdentifier! + ".upload" }

    func registerBackgroundTasks() {
        for id in [Self.refreshTask, Self.uploadTask] {
            BGTaskScheduler.shared.register(forTaskWithIdentifier: id, using: .main) { task in
                nonisolated(unsafe) let task = task
                MainActor.assumeIsolated { self.handle(task) }
            }
        }
        scheduleBackgroundTasks()
    }

    func scheduleBackgroundTasks() {
        let refresh = BGAppRefreshTaskRequest(identifier: Self.refreshTask)
        refresh.earliestBeginDate = Date(timeIntervalSinceNow: 30 * 60)
        let upload = BGProcessingTaskRequest(identifier: Self.uploadTask)
        upload.requiresNetworkConnectivity = true
        upload.requiresExternalPower = true
        for request in [refresh, upload] as [BGTaskRequest] {
            do {
                try BGTaskScheduler.shared.submit(request)
            } catch {
                print("排不上后台任务 \(request.identifier)：\(error.localizedDescription)")   // 模拟器里没有后台任务
            }
        }
    }

    private func handle(_ task: BGTask) {
        scheduleBackgroundTasks()
        let work = Task { await self.run() }
        nonisolated(unsafe) let task = task
        task.expirationHandler = { work.cancel() }
        Task {
            await work.value
            task.setTaskCompleted(success: !work.isCancelled)
        }
    }

    /// 健康库变了（系统在后台叫醒）、日历变了，就读一遍、送一遍。
    func observeChanges(_ health: HealthKitSource) {
        do {
            try health.observe { done in
                Task { @MainActor in
                    await self.run()
                    done()
                }
            }
        } catch {
            print("盯不了健康库：\(error.localizedDescription)")
        }
        NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: nil, queue: .main) { _ in
            Task { @MainActor in
                await self.collector.collect(.calendar)
                await self.upload()
            }
        }
    }
}
#endif
