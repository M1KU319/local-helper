import Foundation
import SecretaryCore

/// 采集的全部逻辑：从数据源读 → 写发件箱 → 挪书签 → 送到 Mac → Mac 收下才删。
///
/// 不丢：先写发件箱再挪书签（中途被杀，下次从旧书签重读）；Mac 回答收下之前不删发件箱里的文件。
/// 不重：每条记录有来源自己的编号（`ext_id`）。中途被杀重读出来的、回答丢了重送的，Mac 上同一条内容没变就什么都不做。
///
/// 存在 App 的数据目录：`outbox/`（发件箱）、`outbox-quarantine/`（Mac 收不了的）、
/// `collect/state.json`（书签和计数）、`collect/calendar.json`（日历上次扫到的）、`collect/track.jsonl`（还没装成一块的定位点）。
public actor Collector {
    public struct Sources: Sendable {
        public var health: (any HealthSource)?
        public var location: (any LocationSource)?
        public var motion: (any MotionSource)?
        public var calendar: (any CalendarSource)?
        public var microphone: (any MicrophoneSource)?

        public init(health: (any HealthSource)? = nil, location: (any LocationSource)? = nil,
                    motion: (any MotionSource)? = nil, calendar: (any CalendarSource)? = nil,
                    microphone: (any MicrophoneSource)? = nil) {
            self.health = health
            self.location = location
            self.motion = motion
            self.calendar = calendar
            self.microphone = microphone
        }
    }

    /// 健康一次读一页（一种类型）。
    static let healthPage = 500
    /// 连续定位每 10 分钟装成一条记录（docs/protocol.md：高频数据用 `samples` 成块发送）。
    static let trackChunkMs = 10 * 60_000
    /// 装好以后还记着最近这么多个点的时间：系统重新打开 App 时，会把最后那个位置再给一次。
    static let recentPoints = 600
    /// 运动状态系统只留 7 天。
    static let motionKeepMs = 7 * 24 * 3_600_000
    /// 日历从 1970 年扫到 4 年以后。
    static let calendarAheadMs = 4 * 366 * 24 * 3_600_000
    /// 过完不到这么久的日程，他自己能改的日历一定还留着：设置里日历的“同步”最短是往前 2 周，少算一天。
    static let calendarKeepMs = 13 * 24 * 3_600_000

    public nonisolated let outbox: Outbox
    public nonisolated let voice: VoiceStore
    public nonisolated let sources: Sources
    let uploader: any BatchUploader
    let now: @Sendable () -> Int
    /// 记录里 `tz_offset_min` 按哪个时区算：每次用时现问，坐了飞机换了时区马上跟着变（出样例时固定一个）。
    let timeZone: @Sendable () -> TimeZone
    let stateURL, calendarURL, trackURL: URL

    var state: CollectState
    /// 日历扫到过的（删了的不在里面，`collectCalendar`）：`ext_id` → 指纹、时间、在哪个日历里。
    var seen: [String: CalendarSeen]
    /// 还没装成一块的定位点：第一个的时间、有几个。
    var trackFirstMs: Int?
    var trackCount = 0
    /// 记过的定位点的时间（还没装成一块的，和最近装好的 `state.recentPointMs`）。系统会把同一个点给几次。
    var pointTimes: Set<Int>
    var busy: Set<CollectCategory> = []
    /// 正在读的时候又来叫读的：读完接着再读一遍。
    var again: Set<CollectCategory> = []
    /// 查健康库的权限时出的错。
    var healthAuthProblem: String?
    var uploading = false
    /// 录音那一条上一轮没送成（出错、传文件那一步没成、送的时候时间到了）：下一轮先送别的类。
    var voiceStalled = false
    /// 口述备忘，按录的先后。
    var memos: [VoiceMemo]
    /// 删掉了的录音（Mac 上彻底删的、手机上删的）：文件一时删不掉也不再找回，晚回来的一次刷新也不让它们再出现。
    public nonisolated let gone = MemoIDs()
    /// 连着几次没送成（`isStuck`）了，中间没有送成过。
    var misses = 0
    /// 连着错这么多次，就不再把一批拆开找是哪一条了：多半是 Mac 那边整个坏了，或者外层什么都不让过。
    static let maxMisses = 30
    /// 联调时用：每传一块停一下（好在传到一半时杀掉 App）。
    var chunkPause: Duration?

    /// `root`：App 的数据目录（`FileStore.directory`）。
    /// 有文件读不了（手机重启后还没解锁过）就抛错，什么都不动，等能读了再来。读得到、内容坏了的改名放到一边，从头来，
    /// 名字记在 `CollectStatus.broken` 里：
    /// - 书签没了：健康从头再读一遍、运动读最近 7 天，Mac 上已经有的不重复；
    /// - 日历上次扫到的没了：整个再送一遍；这中间删掉的日程认不出来，Mac 上还留着；
    /// - 录音的清单没了：没传到 Mac 的由 `recoverVoice` 照发件箱和录音文件认回来，在那以前一条录音都不送、不删。
    /// `chunkPause`：联调时用，每传一块停一下。
    public init(root: URL, sources: Sources, uploader: any BatchUploader,
                now: @escaping @Sendable () -> Int = { Clock.nowMs }, timeZone: @escaping @Sendable () -> TimeZone = { .current },
                chunkPause: Duration? = nil) throws {
        outbox = try Outbox(root: root)
        voice = try VoiceStore(root: root)
        let dir = root.appending(path: "collect", directoryHint: .isDirectory)
        try Outbox.makeDirectory(dir)
        stateURL = dir.appending(path: "state.json")
        calendarURL = dir.appending(path: "calendar.json")
        trackURL = dir.appending(path: "track.jsonl")
        self.sources = sources
        self.uploader = uploader
        self.now = now
        self.timeZone = timeZone
        self.chunkPause = chunkPause
        let state = try JSONFile.read(stateURL), seen = try JSONFile.read(calendarURL), memos = try JSONFile.read(voice.listURL)
        let points = try Self.journal(trackURL)
        var broken: [String] = []
        self.state = try JSONFile.decode(CollectState.self, state, from: stateURL, aside: &broken) ?? CollectState()
        self.seen = try JSONFile.decode([String: CalendarSeen].self, seen, from: calendarURL, aside: &broken) ?? [:]
        self.memos = try JSONFile.decode([VoiceMemo].self, memos, from: voice.listURL, aside: &broken) ?? []
        if !broken.isEmpty {
            self.state.broken = (self.state.broken ?? []) + broken
            try Self.write(self.state, to: stateURL)        // 已经改了名，下次打开就看不出来坏过：马上记下
        }
        trackFirstMs = points.first?.tMs
        trackCount = points.count
        pointTimes = Set(points.map(\.tMs) + (self.state.recentPointMs ?? []))
    }

    /// 删掉采集的全部文件（演示、截图时从头开始）。
    public static func erase(root: URL) throws {
        for name in ["outbox", "outbox-quarantine", "collect", "voice"] {
            let url = root.appending(path: name)
            if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
        }
    }

    // MARK: - 读

    /// 读一类数据里新的。没权限就什么都不做（不算错）。出错记在这一类上，下次再读。
    /// 正在读：记一笔就回，那一趟读完接着再读一遍（叫的时候新来的，它可能已经读过去了）。
    public func collect(_ category: CollectCategory) async {
        guard !busy.contains(category) else {
            again.insert(category)
            return
        }
        busy.insert(category)
        defer { busy.remove(category) }
        repeat {
            again.remove(category)
            await readOnce(category)
        } while again.contains(category) && !Task.isCancelled
    }

    private func readOnce(_ category: CollectCategory) async {
        do {
            switch category {
            case .health: try await collectHealth()
            case .location: try sealTrack()
            case .motion: try await collectMotion()
            case .calendar: try await collectCalendar()
            case .voice: break   // 录音页录完自己写进来
            }
            state.errors[category.rawValue] = nil
            try save()
        } catch is CancellationError {
        } catch {
            state.errors[category.rawValue] = CollectError.message(error)
            try? save()
        }
    }

    public func collectAll() async {
        for c in CollectCategory.allCases { await collect(c) }
    }

    /// 记录里“读到的时间”。Mac 上同一条拿这个时间最大的一版当现在的：手机的钟往回拨过，也要比用过的大，
    /// 不然改过的、删掉的会被当成旧的。先存下再用。
    private func stamp() throws -> Int {
        let t = max(now(), (state.lastCapturedMs ?? 0) + 1)
        state.lastCapturedMs = t
        try save()
        return t
    }

    /// 健康：每种类型从书签往后一页页读，一页写进发件箱、挪一次书签。第一次（没有书签）读全部历史。
    /// 只读问过权限的类型。一种类型出错不挡别的类型；手机锁着就停（解锁后接着读）。
    func collectHealth() async throws {
        guard let health = sources.health, try await healthAuth() == .asked else { return }
        let asked = Set(state.healthAsked ?? [])
        var failure: (any Error)?
        for type in health.types where asked.contains(type) {
            do {
                var done = false
                while !done {
                    try Task.checkCancellation()
                    let page = try await health.read(type, after: state.healthAnchors[type], limit: Self.healthPage)
                    try add(Mapping.records(page, type: type, capturedMs: stamp(), parts: state.parts), .health)
                    try setAside(page.bad)
                    state.healthAnchors[type] = page.anchor
                    try save()
                    done = page.done
                }
            } catch let error as CollectError where error == .locked {
                throw error
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                failure = failure ?? error
            }
        }
        if let failure { throw failure }
    }

    /// 转不了的样本放进隔离区，等人看：只有编号、类型、原因。书签照样往后挪，别的样本不等它。
    private func setAside(_ bad: [HealthPage.Bad]) throws {
        for b in bad {
            let t = try stamp()
            try outbox.setAside(CollectRecord(.health, kind: Mapping.healthKind(b.type), extID: b.uuid, tEventMs: t, tCapturedMs: t,
                                              payload: ["type": .string(Mapping.name(b.type)), "identifier": .string(b.type),
                                                        "problem": .string(b.reason)]), .health, id: b.uuid)
            refuse(.health, 1, "\(Mapping.name(b.type)) 的一个样本转不了，\(b.reason)")
        }
    }

    /// 运动：每次问系统留着的 7 天，送上次没见过的那几段。认的是“这个时刻开始的见过没有”，不是“比上次的晚”：
    /// 钟往回拨过，后来的几段时刻反而早。
    func collectMotion() async throws {
        guard let motion = sources.motion, await motion.authorization() == .allowed else { return }
        let t = now(), known = Set(state.motionStarts ?? [])
        let all = try await motion.activities(fromMs: t - Self.motionKeepMs, toMs: t).sorted { $0.startMs < $1.startMs }
        let new = all.filter { !known.contains($0.startMs) }
        guard !new.isEmpty else { return }
        let captured = try stamp()
        try add(new.map { Mapping.motion($0, capturedMs: captured, tz: timeZone()) }, .motion)
        state.motionStarts = all.map(\.startMs)
    }

    /// 日历：全扫一遍，和上次的比。新的、改了的送一版；不见了的，知道它不算数了才送 `gone`（`isGone`），说不准的接着记着，下次再比。
    ///
    /// 要送的编号先记进 `calendar.json`（指纹留空，下次一定再送），再写发件箱，最后补上指纹：断在哪一步，下次都认得出
    /// 它送出去过。不然断在发件箱写好、编号没记下的时候，这个日程又恰好删了，Mac 上那条就再也没人去掉。
    func collectCalendar() async throws {
        guard let calendar = sources.calendar, await calendar.authorization() == .allowed else { return }
        let today = now(), items = try await calendar.events(fromMs: 0, toMs: today + Self.calendarAheadMs), t = try stamp()
        var records: [CollectRecord] = [], next: [String: CalendarSeen] = [:]
        for item in items {
            let record = Mapping.event(item, capturedMs: t)
            let fp = try Mapping.fingerprint(record)
            next[item.extID] = try CalendarSeen(item, fingerprint: fp, today: today)
            if seen[item.extID]?.fingerprint != fp { records.append(record) }
        }
        let listed = CalendarListing(next, was: seen, today: today)
        for (id, old) in seen.sorted(by: { $0.key < $1.key }) where next[id] == nil {
            if old.gone == true || Self.isGone(id, old, listed, today) {
                records.append(Mapping.eventGone(extID: id, startMs: old.startMs, capturedMs: t))
            } else {
                next[id] = old
                next[id]!.gone = false
            }
        }
        guard !records.isEmpty else {
            if next != seen { try remember(next) }      // 日程没变，日历能不能改变了，或者开始了
            return
        }
        var sending = seen
        for r in records {
            sending[r.extID] = next[r.extID] ?? seen[r.extID]
            sending[r.extID]!.fingerprint = ""
            sending[r.extID]!.gone = r.gone
        }
        try remember(sending)
        try add(records, .calendar)
        try remember(next)
    }

    /// 不见了的日程，是不是不算数了。过完了的是真的有过的事，要有依据才算：
    /// - 还没过完：算，以后的事跟着手机走（删了，或者那个账户从手机上退出了）；
    /// - 同一个日程这次以别的编号在（账户重新同步、重复的日程改了时间）：原来那一条算；
    /// - 刚过完，它那个日历里别的日程还在：是他删的，算。再早的、整个日历都不见了的说不准（手机只同步往前一段，账户退出了）。
    ///
    /// 他自己改不了的日历（订阅的、别人共享给他只让看的）不一样：不见了不是他删的，很多订阅只列还没过完的、还没开始的。所以已经
    /// 开始了的，有依据才算：这一次以别的编号在（名字和时间都一样：有的订阅每刷新一次，服务器给的编号也全换；或者 `relisted`），
    /// 没有过就改到后面去了（`putOff`），或者日程整个没了、这个日历过完的却留着（`keepsPast`），那就是主办方去掉的。后两样看的是它
    /// 不见了的那一刻，别的日程是什么样：只在那一次定。定了留着的，以后别的几次怎么改、这个日历又列了什么，都不说明它没有过。
    private static func isGone(_ id: String, _ old: CalendarSeen, _ listed: CalendarListing, _ today: Int) -> Bool {
        guard old.editable else {
            return old.startMs > today || listed.sameness.contains(old.sameness) || listed.relisted(id, old)
                || (old.gone == nil && (listed.putOff(id, old, today) || listed.keepsPast(id, old)))
        }
        return old.endMs > today || listed.first[old.externalID] != nil
            || (old.endMs > today - calendarKeepMs && listed.calendars.contains(old.calendarID))
    }

    private func remember(_ now: [String: CalendarSeen]) throws {
        try Self.write(now, to: calendarURL)
        seen = now
    }

    // MARK: - 位置（系统推过来的）

    /// 收一个位置事件。点先记进 `track.jsonl`，满 10 分钟装成一块进发件箱；到访直接进发件箱。
    /// 返回 true：发件箱里多了东西，该送了。
    public func record(_ event: LocationEvent) -> Bool {
        do {
            switch event {
            case .points(let points):
                var sealed = false
                for p in points where !pointTimes.contains(p.tMs) {
                    if let first = trackFirstMs, abs(p.tMs - first) >= Self.trackChunkMs {
                        sealed = try sealTrack() || sealed
                    }
                    try appendToJournal(p)
                }
                return sealed
            case .visit(let visit):
                guard let record = try Mapping.visit(visit, capturedMs: stamp(), tz: timeZone()) else { return false }
                try add([record], .location)
                try save()
                return true
            case .liveStopped(let stop):
                state.liveStop = stop
                try save()
                return false
            }
        } catch {
            state.errors[CollectCategory.location.rawValue] = CollectError.message(error)
            return false
        }
    }

    private func appendToJournal(_ p: LocationPoint) throws {
        // 前面也写一个换行：上次写到一半被杀留下的半行到此为止，不会和这一行连在一起。
        let line = try Data([0x0A]) + CollectRecord.encoder().encode(p) + Data([0x0A])
        if !FileManager.default.fileExists(atPath: trackURL.path) {
            FileManager.default.createFile(atPath: trackURL.path, contents: nil, attributes: [.protectionKey: Outbox.protection])
        }
        let handle = try FileHandle(forWritingTo: trackURL)
        defer { try? handle.close() }
        try handle.seekToEnd()
        try handle.write(contentsOf: line)
        trackFirstMs = trackFirstMs ?? p.tMs
        pointTimes.insert(p.tMs)
        trackCount += 1
    }

    /// 把记下的点按时间排好、装成一块进发件箱。中途被杀：下次再装一遍，编号（第一个点的时间）一样，Mac 上不会多出一条。
    @discardableResult
    func sealTrack() throws -> Bool {
        let points = try Self.journal(trackURL).sorted { $0.tMs < $1.tMs }
        guard !points.isEmpty else { return false }
        try add([Mapping.track(points, capturedMs: stamp(), tz: timeZone())], .location)
        let recent = ((state.recentPointMs ?? []) + points.map(\.tMs)).suffix(Self.recentPoints)
        state.recentPointMs = Array(recent)
        try save()
        try FileManager.default.removeItem(at: trackURL)
        trackFirstMs = nil
        trackCount = 0
        pointTimes = Set(recent)
        return true
    }

    /// 记下的点。一行一个，追加写的：写到一半被杀留下的半行跳过。
    static func journal(_ url: URL) throws -> [LocationPoint] {
        guard FileManager.default.fileExists(atPath: url.path) else { return [] }
        return try Data(contentsOf: url).split(separator: 0x0A).compactMap { try? JSONDecoder().decode(LocationPoint.self, from: Data($0)) }
    }

    // MARK: - 送

    /// 把发件箱送到 Mac：按序号凑成一批（不超过 `maxBatchBytes`），一批一个请求，收下了才删。
    /// 录音的记录一条一批（被拒时只隔离这一条），和别的类轮着送：一条录音、一批别的、一条录音……谁也不一直挡着谁。
    ///
    /// 一条送不出去的不挡住后面的：Mac 永远收不了的（422 这类）找出是哪一条、放进隔离区；让 Mac 出错（500）的找出是哪一条、
    /// 留着下次再试，这一轮跳过它。连不上、没配对这些和哪一条没关系，这一轮就停在这里，下次再送。
    public func upload() async {
        guard !uploading else { return }
        uploading = true        // 在第一个 await 以前占住：问配没配对的时候又来一次，也只送一遍
        defer { uploading = false }
        // 这一轮跳过的文件（名字），和第一个出的错。
        var skipped = Set<String>(), trouble: (any Error)?
        // 没获准采集的类：这一轮不再问它。几类凑成的一批被拒，说不清是哪一类：从那时起一批只装一类。
        var denied = Set<CollectCategory>(), apart = false
        do {
            // 没配对：不送，也不算“送出去过”（之后在手机上删掉的不补 gone，Mac 那边什么都没有）。配对以后照常送。
            guard try await uploader.paired else { return }
            do {
                try sealTrack()
            } catch {
                state.errors[CollectCategory.location.rawValue] = CollectError.message(error)       // 点还在，别的照送
            }
            misses = 0
            // 上一轮录音那一条没送成：这一轮先送别的类（后台被叫醒只有约 30 秒，别全花在它身上）。
            var voiceTurn = !voiceStalled, voiceOff = false
            while true {
                try Task.checkCancellation()
                let all = try outbox.entries().filter { !skipped.contains($0.name) }
                let voice = voiceOff ? [] : all.filter { $0.category == .voice }
                let others = all.filter { $0.category != .voice && !denied.contains($0.category) }
                guard !voice.isEmpty || !others.isEmpty else { break }
                let isVoice = !voice.isEmpty && (voiceTurn || others.isEmpty)
                voiceTurn = !isVoice
                if isVoice {
                    // 有了结果才不算卡住；送的时候时间到了被取消，也算没送成。
                    voiceStalled = true
                    skipped.insert(voice[0].name)       // 一条一轮只试一次，不管成没成，接着送下一条
                    do {
                        try await sendVoice(voice[0])
                        voiceStalled = false
                    } catch let error where !(error is CancellationError) {
                        trouble = trouble ?? error
                        // 不是这一条的事（连不上、被拒了）：别的录音也送不了，这一轮不送录音了。
                        if !Self.isAboutOneRecording(error) { voiceOff = true }
                    }
                } else {
                    var batch: [Outbox.Entry] = [], bytes = 0
                    for e in others where !apart || e.category == others[0].category {
                        if !batch.isEmpty, bytes + e.bytes > uploader.maxBatchBytes { break }
                        batch.append(e)
                        bytes += e.bytes
                    }
                    do {
                        let kept = try await send(batch)
                        skipped.formUnion(kept.names)
                        trouble = trouble ?? kept.error
                    } catch let error where Self.isDenied(error) {
                        if batch.contains(where: { $0.category != batch[0].category }) { apart = true } else { denied.insert(batch[0].category) }
                    }
                }
                try save()
            }
            state.uploadError = trouble.map(Self.trouble)
            if !denied.isEmpty {
                let titles = CollectCategory.allCases.filter(denied.contains).map(\.title).joined(separator: "、")
                state.uploadError = ["\(titles)没有获准采集、保留，留在手机上，允许以后接着送。", state.uploadError].compactMap(\.self).joined(separator: " ")
            }
            try save()
        } catch is CancellationError {
        } catch {
            state.uploadError = Self.trouble(error)
            try? save()
        }
    }

    /// 送几个文件的记录（不是录音的）。返回留在发件箱里、这一轮不再送的文件和原因。
    private func send(_ batch: [Outbox.Entry]) async throws -> (names: [String], error: (any Error)?) {
        var ready: [(entry: Outbox.Entry, lines: [Data])] = []
        for entry in batch {
            let lines = try outbox.records(in: entry)
            guard let records = try? lines.map({ try JSONDecoder().decode(CollectRecord.self, from: $0) }) else {
                try outbox.quarantine([entry])
                refuse(entry.category, entry.count, "手机上存坏了，读不出来")
                continue
            }
            if try records.contains(where: { try Mapping.payloadBytes($0) > Mapping.maxPayload }) {
                // 里面有太大的：重新装一遍（切开，或者放进隔离区），下一圈再送。
                try enqueue(records, entry.category)
                try outbox.remove([entry])
                continue
            }
            ready.append((entry, lines))
        }
        if ready.count > 1 {
            do {
                _ = try await uploader.upload(ready.flatMap(\.lines))
                misses = 0
                for r in ready { try finish(r.entry, []) }
                return ([], nil)
            } catch let error where Self.refusal(error) != nil || Self.isStuck(error) {
                if Self.isStuck(error) { misses += 1 }
            }
        }
        // 这一批里有不行的：一个文件一个文件地送，里面再对半拆。
        var names: [String] = [], first: (any Error)?
        for (entry, lines) in ready {
            let failed = try await sift(lines[...])
            if let name = try finish(entry, failed) { names.append(name) }
            first = first ?? failed.first { Self.refusal($0.error) == nil }?.error
        }
        return (names, first)
    }

    /// 送这几条；不行就对半拆开再送，拆到一条（Mac 连着错了 `maxMisses` 次就不拆了，整段算没送成）。
    /// 返回没送成的那几条和原因，别的 Mac 都收下了。和哪一条没关系的错原样抛。
    private func sift(_ lines: ArraySlice<Data>) async throws -> [(line: Data, error: any Error)] {
        do {
            _ = try await uploader.upload(Array(lines))
            misses = 0
            return []
        } catch let error where Self.refusal(error) != nil || Self.isStuck(error) {
            if Self.isStuck(error) { misses += 1 }
            guard lines.count > 1, Self.refusal(error) != nil || misses < Self.maxMisses else { return lines.map { ($0, error) } }
            let middle = lines.startIndex + lines.count / 2
            let left = try await sift(lines[..<middle])
            return try await left + sift(lines[middle...])
        }
    }

    /// 一个文件里的都有结果了：收下的删掉，收不了的进隔离区，没送成的留着。返回留着的文件的名字。
    @discardableResult
    private func finish(_ entry: Outbox.Entry, _ failed: [(line: Data, error: any Error)]) throws -> String? {
        let refused = failed.filter { Self.refusal($0.error) != nil }
        if failed.count < entry.count { state.uploadedMs[entry.category.rawValue] = now() }
        if let last = refused.last { refuse(entry.category, refused.count, Self.refusal(last.error)!) }
        if refused.isEmpty, failed.count == entry.count { return entry.name }       // 一条都没送成：文件原样留着
        return try outbox.settle(entry, refused: refused.map(\.line), kept: failed.filter { Self.refusal($0.error) == nil }.map(\.line))
    }

    /// Mac 永远收不了（重试也没用）的说法；别的错是 nil。只认加密层里面 Mac 自己答的。
    private static func refusal(_ error: any Error) -> String? {
        if case SecretaryError.api(status: let status, code: _, detail: let detail, turn: _) = error, [400, 413, 422].contains(status) { detail } else { nil }
    }

    /// 这一批没送成，拆小了可能送得成；拆到一条（一块）还不行，就留着、这一轮跳过，下一轮再试：
    /// - Mac 收的时候自己出了错（里面的 5xx）：可能是哪一条惹的，也可能是 Mac 整个坏了；
    /// - 外层说正文太大（413）：外层没加密，谁都能伪造，不能凭它说 Mac 收不了。一条、一块本来就装得进外层的 1 MiB。
    private static func isStuck(_ error: any Error) -> Bool {
        switch error {
        case SecretaryError.api(status: 500..., code: _, detail: _, turn: _), SecretaryError.appBug(status: 413): true
        default: false
        }
    }

    /// 你没有允许采集、保留这个来源：整批什么都没存，和哪一条没关系。
    private static func isDenied(_ error: any Error) -> Bool {
        if case SecretaryError.api(status: 403, code: "not_authorized", detail: _, turn: _) = error { true } else { false }
    }

    /// 传一块时 Mac 看不懂这个请求：多半是 App 和 Mac 的版本不一样，不是录音的毛病。留着，这一轮跳过，下一轮再试。
    private static func isMalformed(_ error: any Error) -> Bool {
        if case SecretaryError.api(status: 400, code: _, detail: _, turn: _) = error { true } else { false }
    }

    /// 就是这一条录音的事：Mac 收它时出错、看不懂、重传了还说没有它的文件、手机上读不出它的文件、清单里没有它。
    private static func isAboutOneRecording(_ error: any Error) -> Bool {
        if case SecretaryError.missingBlobs = error { return true }
        return isStuck(error) || isMalformed(error) || !(error is SecretaryError)
    }

    /// 这一轮有没送成的，界面上怎么说。
    private static func trouble(_ error: any Error) -> String {
        switch error {
        case SecretaryError.appBug(status: 413): "有一条单独送也被说太大（外层 413），留在手机上，下次再送。"
        case SecretaryError.incomplete: "连接断了，没送完，下次接着送。"
        default: CollectError.message(error)
        }
    }

    /// 放进隔离区的记一句，界面上一直看得见。
    private func refuse(_ category: CollectCategory, _ count: Int, _ why: String) {
        state.refused = "\(category.title) \(count) 条：\(why)"
    }

    /// 送一条录音：引用的文件先传好，再送记录。正常返回：这一条有了结果，Mac 收下了，或者进了隔离区、在手机上删了。
    private func sendVoice(_ entry: Outbox.Entry) async throws {
        let records = try outbox.records(in: entry)
        guard let decoded = try? records.map({ try JSONDecoder().decode(CollectRecord.self, from: $0) }) else {
            try outbox.quarantine([entry])
            refuse(.voice, entry.count, "手机上存坏了，读不出来")
            return
        }
        guard decoded.allSatisfy({ r in r.gone == true || memos.contains { $0.id == r.extID } }) else { throw CollectError.notListed }
        if decoded.contains(where: { r in r.gone != true && memos.contains { $0.id == r.extID && $0.state == .quarantined } }) {
            return try outbox.quarantine([entry])       // 上次放进隔离区时断在中间：清单写了，记录还没挪过去（`quarantine`）
        }
        // 先记下“送出过”（写进清单）：传的时候在手机上删掉、或者送了回答丢了以后重开 App 再删，都会补一条 gone。
        markAttempted(decoded)
        try voice.save(memos)
        // 引用的文件先传好（接口 3.7）。文件进了隔离区、录音刚被删掉：记录不送了。
        let files = Set(decoded.flatMap { $0.blobs ?? [] }.map(\.sha256)).sorted()
        if !files.isEmpty, try await !sendFiles(files) { return }
        do {
            do {
                _ = try await uploader.upload(records)
            } catch SecretaryError.missingBlobs(let missing) {
                // 文件 Mac 那边没了（传完 7 天才送记录，或者本人删过）：重传，再送一次。
                guard try await sendFiles(missing) else { return }
                _ = try await uploader.upload(records)
            }
            misses = 0
            try finish(entry, [])
            try delivered(decoded, at: now())
        } catch let error where Self.refusal(error) != nil {
            let why = Self.refusal(error)!
            if let memo = decoded.first(where: { $0.gone != true }) {
                try quarantine(memo.extID, why)
            } else {
                try outbox.quarantine([entry])
                refuse(.voice, entry.count, why)
            }
        }
    }

    // MARK: - 口述备忘

    /// 录完一条：文件改名放进 `voice/`，边读边算指纹，写进清单和发件箱（引用这个文件的 `voice.memo`）。
    /// `durationS` 不给就从文件里读。0 字节的不收（文件删掉，抛 `.emptyRecording`）。
    /// 做完（成不成都算）这个编号就不再算“在写”。
    @discardableResult
    public func addVoiceMemo(id: String, file: URL, startMs: Int, endMs: Int, durationS: Double? = nil,
                             stop: VoiceMemo.Stop = .user, continues: String? = nil) throws -> VoiceMemo {
        defer { voice.writing.remove(id) }
        let target = voice.fileURL(id)
        if file != target { try FileManager.default.moveItem(at: file, to: target) }
        try FileManager.default.setAttributes([.protectionKey: Outbox.protection], ofItemAtPath: target.path)
        let (sha, size) = try VoiceStore.fingerprint(target)
        guard size > 0 else {
            try FileManager.default.removeItem(at: target)
            throw CollectError.emptyRecording
        }
        let memo = VoiceMemo(id: id, startMs: startMs, endMs: endMs, durationS: durationS ?? VoiceStore.duration(target),
                             tzOffsetMin: tzOffsetMin(atMs: startMs, in: timeZone()), sha256: sha, size: size, stop: stop,
                             continues: continues)
        memos.append(memo)
        try voice.save(memos)
        try add([memo.record(capturedMs: stamp())], .voice)
        try save()
        return memo
    }

    /// 删一条，照确认框里说的办。`shown`：点开框那一刻的样子，框里的字是照它写的（`VoiceMemo.deletingText`）。
    /// - 框里写“删的只是列表里这一行”（那时已经传到 Mac 了）：只去掉这一行，Mac 上的不动。
    /// - 框里写“不再传”：手机上的文件和记录都删掉；记录送出去过的补一条 `gone`，Mac 上最后一定是删了，框开着的时候传完了也一样。
    /// 返回 true：框开着的时候已经传到 Mac 了，也一起去掉了（界面说一句）。
    @discardableResult
    public func deleteVoiceMemo(_ shown: VoiceMemo) throws -> Bool {
        guard !gone.contains(shown.id) else { return false }        // 删过了，或者 Mac 上刚彻底删了
        try voice.dropBroken()
        let now = memos.firstIndex { $0.id == shown.id }
        if shown.rowOnly {
            if now != nil { try unlist(shown.id) }
            return false
        }
        guard let now else {
            // 框开着的时候传完了，这一行又被后来传完的挤出了最近的 `keepUploaded` 条：手机上什么都没有了，Mac 上的去掉。
            try addGone(shown)
            try save()
            gone.insert(shown.id)
            return true
        }
        var marked = memos
        marked[now].deleting = true
        try voice.save(marked)
        memos = marked
        try finishDeleting(marked[now])
        return marked[now].state == .uploaded
    }

    /// 标了“正在删”的，把剩下的做完：删记录、补 `gone`、删文件，最后才去掉清单里那一行。
    /// 每一步都能重来：断在哪里，那一行还在，标着“正在删”，下次打开 App 接着做（`recoverVoice`）。
    private func finishDeleting(_ memo: VoiceMemo) throws {
        for (entry, ids) in try voiceEntries() where ids == [memo.id] { try FileManager.default.removeItem(at: entry.url) }
        if memo.attempted { try addGone(memo) }
        try unlist(memo.id)
        try save()
    }

    /// 告诉 Mac 手机上删了这一条。
    private func addGone(_ memo: VoiceMemo) throws {
        try add([CollectRecord(.voice, kind: "voice.memo", extID: memo.id, tEventMs: memo.startMs, tCapturedMs: stamp(), gone: true,
                               payload: [:])], .voice)
    }

    /// 清单里去掉这一行，它的文件先删（已经传到 Mac 的本来没有文件；断在 `delivered` 中间的还有）：
    /// 不然下次打开 App 会把文件当成没收尾的录音找回来。
    private func unlist(_ id: String) throws {
        try removeFile(id)
        let rest = memos.filter { $0.id != id }
        try voice.save(rest)
        memos = rest
        gone.insert(id)
    }

    private func removeFile(_ id: String) throws {
        let file = voice.fileURL(id)
        if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
    }

    // MARK: - 口述备忘的文字（接口 3.8）

    /// 录音页取文字。只问已经传到 Mac 的：`opening`（页刚打开）全都问一次（最多 50 行，一个请求）：Mac 换模型重转以后
    /// 文字会更新，Mac 上彻底删了、这台手机没收到删除通知的也能删掉。不然（页开着，每 15 秒）问还在等的和还没问过的
    /// （页开着时刚传上去的）。回答存进清单；`erased` 的这一行连文字删掉。已经有全文的，Mac 说不认识也留着：重新配对以后，
    /// Mac 只认新的这台设备送的，以前送的都答不认识，文字还是对的。
    public func fetchTexts(opening: Bool) async throws {
        guard try await uploader.paired else { return }
        let ask = memos.filter { $0.state == .uploaded && $0.deleting != true && (opening || [nil, .waiting].contains($0.text?.status)) }.map(\.id)
        for start in stride(from: 0, to: ask.count, by: 100) {
            let answers = try await uploader.memos(Array(ask[start..<min(start + 100, ask.count)]))
            for a in answers where a.status != .erased {
                for i in memos.indices where memos[i].id == a.extID && !(a.status == .unknown && memos[i].text?.status == .done) {
                    memos[i].text = a
                }
            }
            try voice.save(memos)
            let erased = answers.filter { $0.status == .erased }.map(\.extID)
            if !erased.isEmpty { try eraseMemos(erased) }
        }
    }

    /// 在 Mac 上彻底删了这些备忘（同步里删除通知的 `memos`、`POST /v1/memos` 回 `erased`）：录音页那一行连缓存的文字删掉；
    /// 还在手机上的录音文件、发件箱里的记录也删。不补 gone：Mac 上已经删了。
    /// 几样都试一遍，有一样没删掉就抛错，调的人留着编号再来：重复调没关系，列表里已经没有它也照样查一遍文件。
    public func eraseMemos(_ ids: [String]) throws {
        ids.forEach(gone.insert)
        memos.removeAll { gone.contains($0.id) }
        var failure: (any Error)?
        func attempt(_ work: () throws -> Void) {
            do { try work() } catch { failure = failure ?? error }
        }
        for url in ids.map(voice.fileURL) where FileManager.default.fileExists(atPath: url.path) {
            attempt { try FileManager.default.removeItem(at: url) }
        }
        attempt {
            for (entry, its) in try voiceEntries() where !its.isEmpty && its.allSatisfy(ids.contains) {
                try FileManager.default.removeItem(at: entry.url)
            }
        }
        attempt { try voice.dropBroken() }
        attempt { try voice.save(memos) }
        if let failure { throw failure }
    }

    /// 还没被 Mac 收下、也不在删的录音文件（可以放）。
    public func voiceFile(_ id: String) -> URL? {
        guard let memo = memos.first(where: { $0.id == id }), memo.state != .uploaded, memo.deleting != true else { return nil }
        return voice.fileURL(id)
    }

    /// 把这些文件传到 Mac（接口 3.7）：先问 `held`，没有的从 Mac 收到的地方一块一块接着传。
    /// 返回 false：有一个文件放进了隔离区，或者录音已经删了（这一批要重新凑）。
    func sendFiles(_ shas: [String]) async throws -> Bool {
        let answer = try await uploader.held(shas)
        for sha in answer.held { update(sha) { $0.sentBytes = $0.size } }
        for sha in answer.missing {
            guard let memo = memos.first(where: { $0.sha256 == sha && $0.waiting }) else { return false }
            guard try await sendFile(memo, from: answer.partial[sha] ?? 0) else { return false }
        }
        return true
    }

    /// 一个文件一块接一块地传。回答丢了原样重发这一块一次（Mac 收下过会回 409，从它收到的地方接着）。
    private func sendFile(_ memo: VoiceMemo, from start: Int) async throws -> Bool {
        var offset = start
        while true {
            try Task.checkCancellation()
            let data = try voice.read(memo.id, offset: offset, count: min(uploader.maxChunkBytes, memo.size - offset))
            let chunk = BlobChunk(source: CollectCategory.voice.source, offset: offset, size: memo.size, mime: VoiceMemo.mime, data: data)
            let result: BlobPut
            do {
                do {
                    result = try await uploader.put(memo.sha256, chunk)
                } catch let error as SecretaryError where error.lostAnswer {
                    result = try await uploader.put(memo.sha256, chunk)
                }
            } catch SecretaryError.offsetMismatch(let received) {
                offset = received
                continue
            } catch SecretaryError.api(status: 422, code: "hash_mismatch", detail: _, turn: _) {
                // 传完了指纹对不上：从头重传一次；还是对不上，进隔离区。
                guard !(memos.first { $0.id == memo.id }?.hashRetried ?? true) else {
                    try quarantine(memo.id, "传了两次，Mac 算出的指纹都对不上")
                    return false
                }
                update(memo.sha256) { $0.hashRetried = true }
                offset = 0
                continue
            } catch let error where Self.refusal(error) != nil && !Self.isMalformed(error) {
                // 太大：重试也没用，只隔离这一条。
                try quarantine(memo.id, Self.refusal(error)!)
                return false
            }
            switch result {
            case .partial(let received):
                offset = received
                update(memo.sha256) { $0.sentBytes = received }
            case .stored, .exists:
                update(memo.sha256) { $0.sentBytes = $0.size }
                try voice.save(memos)
                // 最后一块在路上时手机上删掉了：记录不送了（已经补了 gone）。
                return memos.contains { $0.id == memo.id && $0.waiting }
            }
            try voice.save(memos)
            if let chunkPause { try await Task.sleep(for: chunkPause) }
            // 传的时候在手机上删掉了：不传了。
            guard memos.contains(where: { $0.id == memo.id && $0.waiting }) else { return false }
        }
    }

    /// 发件箱和隔离区里录音的文件，和里面的记录（存坏了、读不出来的没有）。发件箱的在前。
    private func voiceRecords() throws -> [(entry: Outbox.Entry, records: [CollectRecord])] {
        try (outbox.entries() + outbox.quarantined()).filter { $0.category == .voice }.map { entry in
            (entry, try outbox.records(in: entry).compactMap { try? JSONDecoder().decode(CollectRecord.self, from: $0) })
        }
    }

    /// 同上，里面说的是哪几条录音。
    private func voiceEntries() throws -> [(entry: Outbox.Entry, ids: [String])] {
        try voiceRecords().map { ($0.entry, $0.records.map(\.extID)) }
    }

    private func update(_ sha: String, _ change: (inout VoiceMemo) -> Void) {
        for i in memos.indices where memos[i].sha256 == sha { change(&memos[i]) }
    }

    /// 录音和引用它的记录都放进隔离区，等人看；发件箱接着送别的。列表里这一行写“没传上去”和原因。
    /// 先存清单，再挪记录：断在中间，原因已经写下了，记录下一轮轮到它时再挪（`sendVoice`）。
    private func quarantine(_ id: String, _ why: String) throws {
        var marked = memos
        for i in marked.indices where marked[i].id == id {
            marked[i].state = .quarantined
            marked[i].problem = "Mac 不收：\(why)"
        }
        try voice.save(marked)
        memos = marked
        refuse(.voice, 1, why)
        let waiting = try outbox.entries()
        for (entry, ids) in try voiceEntries() where ids.contains(id) && waiting.contains(entry) { try outbox.quarantine([entry]) }
        try save()
    }

    /// 清单里没有、却有记录的录音（清单坏过）：文件还在的照记录认回来，原来在等的接着传，Mac 不收的还在隔离区。
    /// 记录送没送出去过不知道了，当送过的：之后在手机上删掉，会补一条 gone。
    /// 文件没了的永远传不成：记录放进隔离区，说一句。
    private func relist() throws -> [String] {
        var found: [String] = []
        let waiting = Set(try outbox.entries())
        for (entry, records) in try voiceRecords() {
            for r in records where r.gone != true && !gone.contains(r.extID) && !memos.contains(where: { $0.id == r.extID }) {
                let file = voice.fileURL(r.extID)
                if FileManager.default.fileExists(atPath: file.path) {
                    let size = try FileManager.default.attributesOfItem(atPath: file.path)[.size] as! Int
                    guard var memo = VoiceMemo(r, size: size) else { continue }      // 下面照没有主的文件找回
                    memo.attempted = true
                    if !waiting.contains(entry) {
                        memo.state = .quarantined
                        memo.problem = "Mac 不收，原因没留下（清单坏过）"
                    }
                    memos.append(memo)
                    found.append(memo.id)
                } else if waiting.contains(entry) {
                    try outbox.quarantine([entry])
                    refuse(.voice, 1, "录音的文件没了")
                }
            }
        }
        if !found.isEmpty {
            memos.sort { $0.startMs < $1.startMs }
            try voice.save(memos)
        }
        return found
    }

    /// 打开 App 时把上次做到一半的做完，找回没收尾的录音（App 被划掉、崩了、被系统杀掉，或者存进清单前就没了）：
    /// 标着“正在删”的删完；认回清单里丢了的（`relist`）；已经传到 Mac、文件还没删的（断在 `delivered` 中间）删掉文件；
    /// `voice/` 里不在清单里的录音文件收进清单、照传，时长从文件里算，停下的原因记“找回的”；
    /// 清单里待传、文件还在、但发件箱里没有它的记录的，补上记录。0 字节的文件删掉。
    /// 录音器正在写的（`voice.writing`）跳过：什么时候调都不会收走正在录的文件。删掉了的也跳过。
    /// 一个文件出错不挡别的：出错的记下来，接着做下一个。
    @discardableResult
    public func recoverVoice() throws -> VoiceRecovery {
        var result = VoiceRecovery()
        for memo in memos where memo.deleting == true {
            do { try finishDeleting(memo) } catch { result.undeleted.append(CollectError.message(error)) }
        }
        do {
            result.found = try relist()
        } catch {
            result.failed.append("清单：\(CollectError.message(error))")
        }
        for file in try voice.audioFiles() where !voice.writing.contains(file.id) && !gone.contains(file.id) {
            let listed = file.unfinished ? nil : memos.first { $0.id == file.id }
            if let listed, listed.state != .uploaded { continue }       // 在等着传的、Mac 不收的：文件该在
            do {
                if listed != nil {                                      // 清单说已经传到 Mac 了
                    try FileManager.default.removeItem(at: file.url)
                    continue
                }
                let attributes = try FileManager.default.attributesOfItem(atPath: file.url.path)
                guard (attributes[.size] as! Int) > 0 else {
                    try FileManager.default.removeItem(at: file.url)
                    continue
                }
                // 编号已经用过（清单里有，或者改过名的文件已经在）：换一个新编号。
                let taken = memos.contains { $0.id == file.id }
                    || (file.unfinished && FileManager.default.fileExists(atPath: voice.fileURL(file.id).path))
                let id = taken ? UUID().uuidString.lowercased() : file.id
                try addVoiceMemo(id: id, file: file.url, startMs: (attributes[.creationDate] as! Date).ms,
                                 endMs: (attributes[.modificationDate] as! Date).ms, stop: .recovered)
                result.found.append(id)
            } catch {
                result.failed.append("\(file.url.lastPathComponent)：\(CollectError.message(error))")
            }
        }
        let waiting = Set(try outbox.entries())
        let queued = Set(try voiceEntries().filter { waiting.contains($0.entry) }.flatMap(\.ids))
        for memo in memos where memo.waiting && !queued.contains(memo.id)
            && FileManager.default.fileExists(atPath: voice.fileURL(memo.id).path) {
            do {
                try add([memo.record(capturedMs: stamp())], .voice)
                result.found.append(memo.id)
            } catch {
                result.failed.append("\(memo.id)：\(CollectError.message(error))")
            }
        }
        try save()
        return result
    }

    /// 记录要送出去了：之后在手机上删掉，要补一条 gone。
    private func markAttempted(_ records: [CollectRecord]) {
        let ids = Set(records.filter { $0.kind == "voice.memo" && $0.gone != true }.map(\.extID))
        for i in memos.indices where ids.contains(memos[i].id) { memos[i].attempted = true }
    }

    /// Mac 收下了这一批。先存清单（`uploaded`），再删录音文件：断在中间，清单说已经传到了，剩下的文件下次打开 App 时删
    /// （`recoverVoice`）。最后只留最近 `keepUploaded` 条已经传到 Mac 的：文件还没删掉的不去掉，不然它会被当成没存过的找回来。
    private func delivered(_ records: [CollectRecord], at t: Int) throws {
        let ids = Set(records.filter { $0.kind == "voice.memo" && $0.gone != true }.map(\.extID))
        guard memos.contains(where: { ids.contains($0.id) }) else { return }
        for i in memos.indices where ids.contains(memos[i].id) {
            memos[i].state = .uploaded
            memos[i].uploadedMs = t
            memos[i].sentBytes = memos[i].size
        }
        try voice.save(memos)
        for memo in memos where ids.contains(memo.id) { try removeFile(memo.id) }
        let done = memos.filter { $0.state == .uploaded && $0.deleting != true }
        guard done.count > VoiceStore.keepUploaded else { return }
        let drop = Set(done.prefix(done.count - VoiceStore.keepUploaded).map(\.id))
        memos.removeAll { drop.contains($0.id) && !FileManager.default.fileExists(atPath: voice.fileURL($0.id).path) }
        try voice.save(memos)
    }

    // MARK: - 权限、状态

    public func request(_ category: CollectCategory) async throws {
        switch category {
        case .health:
            guard let health = sources.health else { return }
            try await health.requestAuthorization()
            // 问完再看一眼：权限页没答完就关掉的不算问过。
            guard try await health.asked(health.types) else { return }
            state.healthAsked = health.types
            try save()
        case .location: await sources.location?.requestAuthorization()
        case .motion: try await sources.motion?.requestAuthorization()
        case .calendar: try await sources.calendar?.requestAuthorization()
        case .voice: _ = await sources.microphone?.requestAuthorization()
        }
    }

    /// 健康库的权限。iOS 只说“这一串类型是不是都问过了”，不说给没给。App 自己记着问过哪些（`healthAsked`）：新版多读了几种，
    /// 问过的照样读，不会因为多了没问过的就整个停下。
    /// 还没记过的（装好以后第一次）：全部类型系统都说问过了才算。记过的也再问一遍系统：他可能在系统设置里还原过隐私设置。
    private func healthAuth() async throws -> CollectAuth {
        guard let health = sources.health, health.available else { return .unavailable }
        guard try await health.asked(state.healthAsked ?? health.types) else { return .notAsked }
        if state.healthAsked == nil {
            state.healthAsked = health.types
            try save()
        }
        return .asked
    }

    public func authorization(_ category: CollectCategory) async -> CollectAuth {
        switch category {
        case .health:
            do {
                let auth = try await healthAuth()
                healthAuthProblem = nil
                return auth
            } catch {
                healthAuthProblem = "查不出健康库的权限：\(CollectError.message(error))"
                return .unknown
            }
        case .location: return await sources.location?.authorization() ?? .unavailable
        case .motion: return await sources.motion?.authorization() ?? .unavailable
        case .calendar: return await sources.calendar?.authorization() ?? .unavailable
        case .voice: return await sources.microphone?.authorization() ?? .unavailable
        }
    }

    /// `knownAuth`：权限不再问一遍，用这些（录音页每秒刷新一次，不用每次问健康库）。
    public func status(knownAuth: [CollectCategory: CollectAuth]? = nil) async -> CollectStatus {
        var auth = knownAuth ?? [:]
        for c in CollectCategory.allCases where auth[c] == nil { auth[c] = await authorization(c) }
        let paired = (try? await uploader.paired) ?? true       // 钥匙读不出来：不是没配对，原因在 `uploadError` 里
        // 该等的都等完了再照着现在的样子拼：等的时候删掉的录音不会还在里面。
        var pending: [Outbox.Entry] = [], refused: [Outbox.Entry] = [], reading = CollectStatus.Reading.done
        do {
            (pending, refused) = (try outbox.entries(), try outbox.quarantined())
        } catch {
            reading = .failed(CollectError.message(error))
        }
        var categories: [CollectCategory: CategoryStatus] = [:]
        for c in CollectCategory.allCases {
            categories[c] = CategoryStatus(auth: auth[c]!, recorded: state.recorded[c.rawValue] ?? 0,
                                           pending: pending.filter { $0.category == c }.reduce(0) { $0 + $1.count },
                                           uploadedMs: state.uploadedMs[c.rawValue], error: state.errors[c.rawValue])
        }
        categories[.location]?.liveStop = state.liveStop
        if auth[.health] == .unknown { categories[.health]?.error = healthAuthProblem }
        if auth[.health] == .asked, let health = sources.health {
            categories[.health]?.unasked = Set(health.types).subtracting(state.healthAsked ?? []).count
        }
        return CollectStatus(reading: reading, categories: categories, trackPoints: trackCount,
                             quarantined: refused.reduce(0) { $0 + $1.count },
                             uploadError: state.uploadError, refused: state.refused, memos: memos.reversed(), paired: paired,
                             broken: state.broken ?? [])
    }

    // MARK: - 存

    private func add(_ records: [CollectRecord], _ category: CollectCategory) throws {
        guard !records.isEmpty else { return }
        try enqueue(records, category)
        state.recorded[category.rawValue, default: 0] += records.count
    }

    /// 写进发件箱。每条先量大小：Mac 收不下的切成几条（记下切成了哪几条，删的时候要每条送 gone），切不开的放进隔离区。
    private func enqueue(_ records: [CollectRecord], _ category: CollectCategory) throws {
        var ready: [CollectRecord] = [], tooBig: [CollectRecord] = []
        for r in records {
            if let pieces = try Mapping.fitted(r) { ready += pieces } else { tooBig.append(r) }
        }
        try outbox.add(ready, category)
        for r in tooBig {
            try outbox.setAside(r, category)
            let bytes = try Mapping.payloadBytes(r)
            state.refused = "\(category.title) 1 条太大（\(VoiceMemo.bytes(bytes))，最多 \(VoiceMemo.bytes(Mapping.maxPayload))），切不开"
        }
        for r in ready {
            guard let whole = (r.payload["route"] ?? r.payload["series"])?.string, category == .health else { continue }
            if r.gone == true {
                state.parts[whole] = nil
            } else if state.parts[whole]?.contains(r.extID) != true {
                state.parts[whole, default: []].append(r.extID)
            }
        }
    }

    private func save() throws {
        try Self.write(state, to: stateURL)
    }

    private static func write(_ value: some Encodable, to url: URL) throws {
        try JSONEncoder().encode(value).write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    /// 坏了的文件，界面上说过了。
    func dismissBroken() throws {
        state.broken = nil
        try save()
    }
}

/// 书签和计数。
struct CollectState: Codable {
    /// 健康：每种类型的书签（HealthKit 的 anchor）。
    var healthAnchors: [String: Data] = [:]
    /// 分成几条送的样本（锻炼路线、特别长的心跳序列）：uuid → 送过的各条的 `ext_id`（删它的时候每条送一条 gone）。
    var parts: [String: [String]] = [:]
    /// 健康：问过权限的类型（HealthKit 的类型编号）。还没问过是 nil。
    var healthAsked: [String]?
    /// 运动：上次问系统时它留着的每一段的开始时间（最近 7 天）。
    var motionStarts: [Int]?
    /// 位置：最近装进发件箱的点的时间（最多 `Collector.recentPoints` 个）。
    var recentPointMs: [Int]?
    /// 位置：连续定位最近一次停下。
    var liveStop: LiveStop?
    /// 记录里用过的最大的“读到的时间”。
    var lastCapturedMs: Int?
    /// 每类写进发件箱多少条（装好以后一共）。
    var recorded: [String: Int] = [:]
    /// 每类最后一次送到 Mac 的时间。
    var uploadedMs: [String: Int] = [:]
    /// 每类最后一次读的错。
    var errors: [String: String] = [:]
    var uploadError: String?
    var refused: String?
    /// 打开时发现坏了、改名放到一边的文件，还没跟他说过。存下来：多半是系统在后台叫醒 App 时发现的，那时没人看。
    var broken: [String]?
}

/// 日历上次扫到的一个日程：送过的那一版的指纹（空的是正要送），和认“不见了是不是删了”要用的几样。
struct CalendarSeen: Codable, Hashable {
    var fingerprint: String
    var startMs, endMs: Int
    var calendarID, externalID: String
    var editable, allDay: Bool
    /// 最近一次列着它的时候，它已经开始了。
    var began: Bool
    /// `Mapping.sameness`。
    var sameness: String
    /// 不见了，定了没有：定了不算数、还没送出去（true），定了留着（false）。还列着的是 nil。
    var gone: Bool?

    init(_ e: CalendarItem, fingerprint: String, today: Int) throws {
        self.fingerprint = fingerprint
        (startMs, endMs, calendarID, externalID, editable) = (e.startMs, e.endMs, e.calendarID, e.externalID, e.editable)
        (allDay, began) = (e.payload["all_day"] == .bool(true), e.startMs <= today)
        sameness = try Mapping.sameness(e)
    }
}

/// 这一次扫到的全部日程里，认“不见了是不是不算数了”要用的几样。
struct CalendarListing {
    let calendars: Set<String>
    /// 服务器给的编号 → 最早的一次什么时候开始。
    let first: [String: Int]
    let sameness: Set<String>
    /// 服务器给的编号 → 重复的日程列着哪几次（编号里那一次原定的开始时间）。
    private let occurrences: [String: Set<Substring>]
    /// 服务器给的编号 → 这一次才列出来的几个什么时候开始。
    private let fresh: [String: Set<Int>]
    /// 服务器给的编号 → 上次记着的几个什么时候开始。
    private let known: [String: Set<Int>]
    /// 日历 → 过完了的。不看重复的（过去那几次是手机照规则算出来的，说明不了什么）、全天的（算到那天的最后一秒，白天的事早去掉了它还在）。
    private let over: [String: [CalendarSeen]]

    init(_ now: [String: CalendarSeen], was: [String: CalendarSeen], today: Int) {
        func starts(_ some: [String: CalendarSeen]) -> [String: Set<Int>] {
            Dictionary(grouping: some.values, by: \.externalID).mapValues { Set($0.map(\.startMs)) }
        }
        calendars = Set(now.values.map(\.calendarID))
        first = starts(now).mapValues { $0.min()! }
        sameness = Set(now.values.map(\.sameness))
        occurrences = Dictionary(grouping: now, by: \.value.externalID).mapValues { Set($0.compactMap { Self.occurrence($0.key) }) }
        fresh = starts(now.filter { was[$0.key] == nil })
        known = starts(was)
        over = Dictionary(grouping: now.filter { !$0.key.contains("|") && !$0.value.allDay && $0.value.endMs <= today }.map(\.value), by: \.calendarID)
    }

    /// 重复的日程，编号里那一次原定的开始时间（`EventFacts`）：单独改到别的时间也不变。
    private static func occurrence(_ id: String) -> Substring? {
        id.contains("|") ? id.split(separator: "|").last : nil
    }

    /// 不见了的这一个，就是列着的另一个：同一个日程从它那时候、或者更早列起，偏偏没有它；或者重复的同一次，单独改过，换了编号。
    func relisted(_ id: String, _ old: CalendarSeen) -> Bool {
        guard let first = first[old.externalID] else { return false }
        return first <= old.startMs || Self.occurrence(id).map(occurrences[old.externalID]!.contains) == true
    }

    /// 刚不见了的这一个，改到后面去了。没见它开始过、这时也还没过完，才知道是没有过就改了；过完了才看到的说不准，多半是有过了，编号给
    /// 下一次接着用（读书会散了，当晚把同一个日程改成下个月的日子）。
    /// 不重复的：同一个日程这一次列在后面。重复的，后面那几次本来就在，要看这一次多出来的：它和它的下一次，往后挪了一样多（不到一个来回
    /// 的一半，再多就分不清是往后挪、还是后面的往前挪了）；说不准有没有过的，挪去的那一次也得已经开始了。最后一次没有下一次可看，留着。
    func putOff(_ id: String, _ old: CalendarSeen, _ today: Int) -> Bool {
        let unheld = !old.began && old.endMs > today
        guard id.contains("|") else { return unheld && first[old.externalID] != nil }
        guard let next = known[old.externalID]?.filter({ $0 > old.startMs }).min(), let fresh = fresh[old.externalID] else { return false }
        return fresh.contains { at in
            let by = at - old.startMs
            return by > 0 && by * 2 < next - old.startMs && fresh.contains(next + by) && (unheld || at <= today)
        }
    }

    /// 刚不见了的这一个，它那个日历过完的也留着：还列着一个过完了的，开始、结束都不比它晚。过完就去掉的日历，那一个会先去掉。
    /// 不重复的，编号还在的不算：是改了日子，不是去掉了，照 `putOff`。
    func keepsPast(_ id: String, _ old: CalendarSeen) -> Bool {
        (id.contains("|") || first[old.externalID] == nil)
            && over[old.calendarID, default: []].contains { $0.startMs <= old.startMs && $0.endMs <= old.endMs }
    }
}

/// 给界面看的。
public struct CollectStatus: Sendable, Hashable {
    /// 发件箱、隔离区读到了没有。
    public enum Reading: Sendable, Hashable {
        case notYet, done
        case failed(String)
    }

    public var reading: Reading
    public var categories: [CollectCategory: CategoryStatus]
    /// 还没装成一块的定位点。
    public var trackPoints: Int
    /// 隔离区里几条。
    public var quarantined: Int
    /// 上一轮送的错；一轮都送成了就清掉。
    public var uploadError: String?
    /// 最近放进隔离区的是什么、为什么。不随送成了别的清掉：那一条还在隔离区里。
    public var refused: String?
    /// 口述备忘，新的在前。
    public var memos: [VoiceMemo] = []
    /// 和 Mac 配好对了没有：没配对时录好的留在手机上，配对以后才传。
    public var paired = true
    /// 打开时发现坏了、改名放到一边的文件：界面说一句（看完调 `CollectHub.dismissBroken`）。
    public var broken: [String] = []

    public static let empty = CollectStatus(reading: .notYet, categories: [:], trackPoints: 0, quarantined: 0, uploadError: nil, memos: [])

    public var pending: Int { categories.values.reduce(0) { $0 + $1.pending } }

    /// 手机上还有没有没送到 Mac 的，一句话（设置页那一行）。真的读过、三处都是 0，才说“都送到 Mac 了”。
    public var summary: String {
        switch reading {
        case .notYet: return "还没读"
        case .failed(let why): return "读不出还剩多少：\(why)"
        case .done:
            let left = [(pending, "条没送"), (trackPoints, "个定位点没装"), (quarantined, "条 Mac 不收")].filter { $0.0 > 0 }
            return left.isEmpty ? "都送到 Mac 了" : left.map { "\($0.0) \($0.1)" }.joined(separator: "，")
        }
    }
    public var uploadedMs: Int? { categories.values.compactMap(\.uploadedMs).max() }
}

public struct CategoryStatus: Sendable, Hashable {
    public var auth: CollectAuth
    /// 一共写进发件箱多少条。
    public var recorded: Int
    /// 发件箱里还有几条没送。
    public var pending: Int
    /// 最后一次送到 Mac 的时间。
    public var uploadedMs: Int?
    public var error: String?
    /// 健康：有几种新的类型还没问过权限（新版多读的）。问过的照常读。
    public var unasked = 0
    /// 位置：连续定位最近一次停下。停下以后自己会重新起。
    public var liveStop: LiveStop?
}
