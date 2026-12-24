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
    /// 录音页最近一次取文字出的错（连不上之类）；取成了清掉。
    public private(set) var textError: String?

    /// 录音页上说的一句：还有没传上去的、取不到文字，并成一行，说一个原因（两样都有时说传的那个）。
    /// 没配对时不说（每一行写着“配对以后才传”）。
    public var voiceProblem: String? {
        guard status.paired else { return nil }
        let upload = status.memos.contains(where: \.waiting) ? status.uploadError : nil
        switch (upload, textError) {
        case let (upload?, _?): return "还没传上去，也取不到转出的文字：\(upload)"
        case let (upload?, nil): return "还没传上去：\(upload)"
        case let (nil, text?): return "取不到转出的文字：\(text)"
        case (nil, nil): return nil
        }
    }
    public let collector: Collector
    /// 录音页的录音器、播放器（只有 iPhone 版用）。
    public let recorder: VoiceRecorder
    public let player: VoicePlayer
    @ObservationIgnored private var listening: Task<Void, Never>?
    @ObservationIgnored private var brokenSeen = false
    /// 找回录音以前先做完的：把删除通知里还没清完的录音清掉，不然会被当成还没传的找回来（`Launch.connect`）。
    @ObservationIgnored public var beforeRecovery: () async -> Void = {}
    /// 启动时再做的事（iPhone 上：盯健康库和日历的变化）。
    @ObservationIgnored var onStart: (CollectHub) -> Void = { _ in }
    /// 点了“允许”、系统的框答完以后再做的事（iPhone 上：健康库的后台叫醒要有了权限再登记一遍）。
    @ObservationIgnored var onAsked: (CollectHub, CollectCategory) -> Void = { _, _ in }

    public init(collector: Collector, recorder: VoiceRecorder = VoiceRecorder(engine: FakeRecorderEngine()),
                player: VoicePlayer = VoicePlayer(engine: FakePlayerEngine())) {
        self.collector = collector
        self.recorder = recorder
        self.player = player
        recorder.hub = self
        player.recorder = recorder
    }

    /// 打开以后调一次（在 App 的 `init` 里；那时打不开的，之后打开了再调）。先找回上次没收尾的录音。
    public func start() {
        onStart(self)
        listen()
        Task {
            await beforeRecovery()
            do {
                let recovered = try await collector.recoverVoice()
                let problems = [("段上次的录音没能找回", recovered.failed), ("段要删的录音还是没删完，下次打开 App 接着删", recovered.undeleted)]
                    .filter { !$0.1.isEmpty }.map { "有 \($0.1.count) \($0.0)：\($0.1.joined(separator: "；"))" }
                if !problems.isEmpty { recorder.report(problems.joined(separator: "\n")) }
            } catch {
                recorder.report("找回上次的录音时出错：\(CollectError.message(error))")
            }
            await run()
        }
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

    /// `auth: false`：权限不再问一遍（录音页每秒刷新，不用每次问健康库）。
    public func refresh(auth: Bool = true) async {
        var now = await collector.status(knownAuth: auth ? nil : status.categories.mapValues(\.auth))
        now.memos.removeAll { collector.gone.contains($0.id) }
        if brokenSeen { now.broken = [] }
        status = now
    }

    /// 坏了的文件说过了，他点了“好”。
    public func dismissBroken() {
        brokenSeen = true
        status.broken = []
        Task {
            do {
                try await collector.dismissBroken()
            } catch {
                print("存不进采集的状态：\(error.localizedDescription)")      // 下次打开再说一遍
            }
        }
    }

    // MARK: - 口述备忘

    /// 录完一条：写进清单和发件箱。时长不给就从文件里读。返回了就是存下了；传另外叫（`uploadInBackground`）。
    public func addRecording(id: String, file: URL, startMs: Int, endMs: Int, durationS: Double?,
                             stop: VoiceMemo.Stop, continues: String? = nil) async throws {
        try await collector.addVoiceMemo(id: id, file: file, startMs: startMs, endMs: endMs, durationS: durationS, stop: stop,
                                         continues: continues)
        await refresh()
    }

    /// 送一次，在后台时向系统多要一点时间。
    func uploadInBackground() async {
        let collector = collector
        await withBackgroundTime { await collector.upload() }
        await refresh()
    }

    /// 录音页取转出的文字（接口 3.8）：`opening` 页刚打开；不然是页开着时每 15 秒一次。
    public func fetchTexts(opening: Bool) async {
        do {
            try await collector.fetchTexts(opening: opening)
            textError = nil
        } catch {
            textError = SecretaryError.message(error)
        }
        await refresh(auth: false)
    }

    /// 在 Mac 上彻底删了这些备忘（同步里的删除通知）：录音页那一行、录音文件和缓存的文字删掉，正在放的停下。
    /// 没删干净就说一句、抛错：编号由调的人留着，下次再来。
    public func eraseMemos(_ ids: [String]) async throws {
        var failure: (any Error)?
        do {
            try await collector.eraseMemos(ids)
        } catch {
            recorder.report("在 Mac 上删掉的录音，手机上没删干净，下次接着删：\(CollectError.message(error))")
            failure = error
        }
        if let playing = player.playing, ids.contains(playing) { player.stop() }
        await refresh(auth: false)
        if let failure { throw failure }
    }

    /// 能放的录音文件：还没传走的才有；录音器不闲着时不给（放会把录音的会话换掉，正在录的那段就坏了）。
    public func playable(_ id: String) async -> URL? {
        guard recorder.phase == .idle else { return nil }
        let url = await collector.voiceFile(id)
        return collector.gone.contains(id) || recorder.phase != .idle ? nil : url      // 问的时候删了、开始录了
    }

    /// 放一条还没传走的录音；再点一次停。
    public func togglePlay(_ id: String) async throws {
        if player.playing == id {
            player.stop()
        } else if let url = await playable(id) {
            try player.play(id, url: url)
        }
    }

    /// 删一条录音（`Collector.deleteVoiceMemo`）。`shown`：点开确认框那一刻的样子。正在放的就先停掉；要告诉 Mac 的马上送。
    /// 返回 true：框开着的时候已经传到 Mac 了，也一起去掉了。
    @discardableResult
    public func deleteMemo(_ shown: VoiceMemo) async throws -> Bool {
        if player.playing == shown.id { player.stop() }
        let result: Result<Bool, any Error>
        do { result = .success(try await collector.deleteVoiceMemo(shown)) } catch { result = .failure(error) }
        await refresh(auth: false)
        if !shown.rowOnly { Task { await upload() } }
        return try result.get()
    }

    /// 点“允许”：弹系统的权限框，答完接着读。
    public func request(_ category: CollectCategory) async throws {
        try await collector.request(category)
        onAsked(self, category)
        await run()
    }

    /// 收系统推来的位置：来一个写一个，不等上一次送完（送得慢的时候，后来的只在内存里，App 一被杀就没了）。
    /// 满一块、有到访就另起一个去送（在后台时向系统多要一点时间）；已经在送的，那一趟会把后写进发件箱的也带上。
    func listen() {
        guard let location = collector.sources.location, listening == nil else { return }
        listening = Task {
            for await event in location.events {
                guard await collector.record(event) else { continue }
                Task { await uploadInBackground() }
            }
        }
    }

    /// 马上（同步地）向系统要后台时间，做完调返回的那个。录音停下时用：不然停下以后 App 可能马上被挂起，
    /// 来不及把这段存进清单。
    public func holdBackgroundTime() -> @MainActor () -> Void {
        #if os(iOS)
        let time = BackgroundTime()
        time.id = UIApplication.shared.beginBackgroundTask(withName: "voice") { time.end() }
        return { time.end() }
        #else
        return {}
        #endif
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
