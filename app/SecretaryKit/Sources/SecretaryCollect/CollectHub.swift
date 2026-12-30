import Foundation
import Observation
import SecretaryCore
#if os(iOS)
import UIKit
#endif

/// 界面和系统事件接到 `Collector` 上的一层：什么时候送，界面上显示什么。
///
/// 什么时候送：App 启动和回到前台；写了一条、录完一条；有新到访；系统的后台任务（iPhone 上见 `CollectHub+iOS.swift`）。
/// 启动、连上 Mac、配好对、后台任务里送完一轮，再问一遍送过的有没有在 Mac 上彻底删了（`sync`）。
@MainActor
@Observable
public final class CollectHub {
    public private(set) var status = CollectStatus.empty

    /// 录音页上说的一句：还有没传上去的，是什么原因。没配对时不说（每一行写着“配对以后才传”）。
    public var voiceProblem: String? {
        guard status.paired, status.memos.contains(where: \.waiting), let why = status.uploadError else { return nil }
        return "还没传上去：\(why)"
    }

    /// 手写页上说的一句，同上。
    public var notesProblem: String? {
        guard status.paired, status.notes.contains(where: { $0.state == .pending && $0.deleting != true }), let why = status.uploadError else { return nil }
        return "还没送上去：\(why)"
    }

    public let collector: Collector
    /// 录音页的录音器、播放器（只有 iPhone 版用）。
    public let recorder: VoiceRecorder
    public let player: VoicePlayer
    @ObservationIgnored private var listening: Task<Void, Never>?
    @ObservationIgnored private var brokenSeen = false

    public init(collector: Collector, recorder: VoiceRecorder = VoiceRecorder(engine: FakeRecorderEngine()),
                player: VoicePlayer = VoicePlayer(engine: FakePlayerEngine())) {
        self.collector = collector
        self.recorder = recorder
        self.player = player
        recorder.hub = self
        player.recorder = recorder
    }

    /// Mac 版：只有手写的，不记到访、不录音。
    public static func mac(root: URL, uploader: any BatchUploader) throws -> CollectHub {
        CollectHub(collector: try Collector(root: root, sources: .init(), uploader: uploader, platform: .mac))
    }

    /// 打开以后调一次（在 App 的 `init` 里；那时打不开的，之后打开了再调）。先把上次做到一半的做完、找回没收尾的录音。
    public func start() {
        listen()
        Task {
            do {
                try await collector.recoverNotes()
            } catch {
                print("手写的没理完，下次打开再理：\(CollectError.message(error))")
            }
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

    /// 照开关开始记到访（用户可能刚在系统设置里改过权限），再送一遍、问一遍。
    public func run() async {
        await collector.followSwitch()
        await sync()
    }

    /// 送一轮，再问一遍送过的有没有在 Mac 上彻底删了。先送：问不问得成，都不挡着送。
    public func sync() async {
        await upload()
        await collector.checkErased()
        await refresh()
    }

    /// 只送。
    public func upload() async {
        await collector.upload()
        await refresh()
    }

    public func refresh() async {
        var now = await collector.status()
        now.memos.removeAll { collector.gone.contains($0.id) }
        if brokenSeen { now.broken = [] }
        status = now
        // 正在放的那条在 Mac 上删过：文件没了，停下。
        if let playing = player.playing, collector.gone.contains(playing) { player.stop() }
    }

    /// 坏了的文件说过了，你点了“好”。
    public func dismissBroken() {
        brokenSeen = true
        status.broken = []
        Task {
            do {
                try await collector.dismissBroken()
            } catch {
                print("存不进状态：\(error.localizedDescription)")      // 下次打开再说一遍
            }
        }
    }

    // MARK: - 手写

    /// 写一条记录。返回了就是存在这台设备上了；送另外叫，不用等它。
    public func addNote(_ text: String, ref: String? = nil) async throws {
        try await collector.addNote(text, ref: ref)
        await refresh()
        Task { await uploadInBackground() }
    }

    /// 更正以前的一条记录：另写一条，原来的不动。
    public func addCorrection(_ text: String, of target: String) async throws {
        try await collector.addCorrection(text, of: target)
        await refresh()
        Task { await uploadInBackground() }
    }

    /// 删一条手写的（`Collector.deleteNote`）：只动这台设备上的。`shown`：确认框照它写的。
    /// 返回一份新的：框开着的时候变了，什么都没删，拿它再问一遍。
    public func deleteNote(_ shown: NoteRemoval) async throws -> NoteRemoval? {
        let result: Result<NoteRemoval?, any Error>
        do { result = .success(try await collector.deleteNote(shown)) } catch { result = .failure(error) }
        await refresh()
        return try result.get()
    }

    /// 你点了删掉坏的那份手写清单（`Collector.dropBrokenNotes`）。
    public func dropBrokenNotes() async throws {
        let result: Result<Void, any Error>
        do { result = .success(try await collector.dropBrokenNotes()) } catch { result = .failure(error) }
        await refresh()
        try result.get()
    }

    /// 同上，录音的清单（`Collector.dropBrokenMemos`）。
    public func dropBrokenMemos() async throws {
        let result: Result<Void, any Error>
        do { result = .success(try await collector.dropBrokenMemos()) } catch { result = .failure(error) }
        await refresh()
        try result.get()
    }

    // MARK: - 到访

    /// 打开、关上到访。打开时弹系统的权限框。
    public func setVisits(_ on: Bool) async throws {
        let result: Result<Void, any Error>
        do { result = .success(try await collector.setVisits(on)) } catch { result = .failure(error) }
        await refresh()
        try result.get()
    }

    /// 收系统推来的到访：来一个写一个，不等上一次送完（送得慢的时候，后来的只在内存里，App 一被杀就没了）。
    /// 写好了另起一个去送（在后台时向系统多要一点时间）；已经在送的，那一趟会把后写进发件箱的也带上。
    func listen() {
        guard let location = collector.sources.location, listening == nil else { return }
        listening = Task {
            for await visit in location.events {
                guard await collector.record(visit) else { continue }
                Task { await uploadInBackground() }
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
    /// 返回 true：框开着的时候已经传到 Mac 了，手机上的删了，告诉 Mac 的那一条在送（界面说一句 `VoiceMemo.retiredText`）。
    @discardableResult
    public func deleteMemo(_ shown: VoiceMemo) async throws -> Bool {
        if player.playing == shown.id { player.stop() }
        let result: Result<Bool, any Error>
        do { result = .success(try await collector.deleteVoiceMemo(shown)) } catch { result = .failure(error) }
        await refresh()
        if !shown.rowOnly { Task { await upload() } }
        return try result.get()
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
