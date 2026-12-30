#if os(iOS)
import BackgroundTasks
import Foundation
import SecretaryCore

extension CollectHub {
    /// 真的定位和麦克风。`uploader`：真的客户端（经加密层送到 Mac）。
    public static func real(root: URL, uploader: any BatchUploader) throws -> CollectHub {
        let sources = Collector.Sources(location: CoreLocationSource(), microphone: AudioMicrophone())
        return CollectHub(collector: try Collector(root: root, sources: sources, uploader: uploader, platform: .iphone),
                          recorder: VoiceRecorder(engine: AudioRecorderEngine()), player: VoicePlayer(engine: AudioPlayerEngine()))
    }

    /// 系统的后台任务（Info.plist 的 `BGTaskSchedulerPermittedIdentifiers` 里要有这两个名字）：
    /// 两个都只是把发件箱里攒下的送到 Mac：`.collect` 隔一阵叫醒一次；`.upload` 在充电、有网时多给几分钟，把大的录音送完。
    static var refreshTask: String { Bundle.main.bundleIdentifier! + ".collect" }
    static var uploadTask: String { Bundle.main.bundleIdentifier! + ".upload" }

    /// 要在 App 启动完成前登记，那时文件不一定打得开：叫醒以后做什么（`run`）到时候再看。
    public static func registerBackgroundTasks(_ run: @escaping @MainActor () async -> Void) {
        for id in [refreshTask, uploadTask] {
            BGTaskScheduler.shared.register(forTaskWithIdentifier: id, using: .main) { task in
                nonisolated(unsafe) let task = task
                MainActor.assumeIsolated { handle(task, run) }
            }
        }
        scheduleBackgroundTasks()
    }

    private static func scheduleBackgroundTasks() {
        let refresh = BGAppRefreshTaskRequest(identifier: refreshTask)
        refresh.earliestBeginDate = Date(timeIntervalSinceNow: 30 * 60)
        let upload = BGProcessingTaskRequest(identifier: uploadTask)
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

    private static func handle(_ task: BGTask, _ run: @escaping @MainActor () async -> Void) {
        scheduleBackgroundTasks()
        let work = Task { await run() }
        nonisolated(unsafe) let task = task
        task.expirationHandler = { work.cancel() }
        Task {
            await work.value
            task.setTaskCompleted(success: !work.isCancelled)
        }
    }
}
#endif
