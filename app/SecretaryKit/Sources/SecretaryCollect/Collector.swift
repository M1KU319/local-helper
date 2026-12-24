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
    /// 运动状态系统只留 7 天。
    static let motionKeepMs = 7 * 24 * 3_600_000
    /// 日历从 1970 年扫到 4 年以后。
    static let calendarAheadMs = 4 * 366 * 24 * 3_600_000

    public nonisolated let outbox: Outbox
    public nonisolated let voice: VoiceStore
    public nonisolated let sources: Sources
    let uploader: any BatchUploader
    let now: @Sendable () -> Int
    /// 记录里 `tz_offset_min` 按哪个时区算（App 里是本机的；出样例时固定一个）。
    let timeZone: TimeZone
    let stateURL, calendarURL, trackURL: URL

    var state: CollectState
    /// 日历上次扫到的：`ext_id` → 指纹和开始时间。
    var seen: [String: CalendarSeen]
    /// 还没装成一块的定位点：第一个和最后一个的时间。
    var trackFirstMs: Int?
    var trackLastMs: Int?
    var trackCount = 0
    var busy: Set<CollectCategory> = []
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
                now: @escaping @Sendable () -> Int = { Clock.nowMs }, timeZone: TimeZone = .current,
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
        trackLastMs = points.last?.tMs
        trackCount = points.count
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
    public func collect(_ category: CollectCategory) async {
        guard !busy.contains(category) else { return }
        busy.insert(category)
        defer { busy.remove(category) }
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

    /// 健康：每种类型从书签往后一页页读，一页写进发件箱、挪一次书签。第一次（没有书签）读全部历史。
    /// 一种类型出错不挡别的类型；手机锁着就停（解锁后接着读）。
    func collectHealth() async throws {
        guard let health = sources.health, await health.authorization() == .asked else { return }
        var failure: (any Error)?
        for type in health.types {
            do {
                var done = false
                while !done {
                    try Task.checkCancellation()
                    let page = try await health.read(type, after: state.healthAnchors[type], limit: Self.healthPage)
                    try add(Mapping.records(page, type: type, capturedMs: now(), parts: state.parts), .health)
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
            let t = now()
            try outbox.setAside(CollectRecord(.health, kind: Mapping.healthKind(b.type), extID: b.uuid, tEventMs: t, tCapturedMs: t,
                                              payload: ["type": .string(Mapping.name(b.type)), "identifier": .string(b.type),
                                                        "problem": .string(b.reason)]), .health, id: b.uuid)
            refuse(.health, 1, "\(Mapping.name(b.type)) 的一个样本转不了，\(b.reason)")
        }
    }

    /// 运动：从上次读到的那段往后（最多 7 天前）。
    func collectMotion() async throws {
        guard let motion = sources.motion, await motion.authorization() == .allowed else { return }
        let t = now(), after = state.motionLastStartMs
        let activities = try await motion.activities(fromMs: max(after ?? 0, t - Self.motionKeepMs), toMs: t)
            .filter { $0.startMs > (after ?? .min) }
            .sorted { $0.startMs < $1.startMs }
        guard let last = activities.last else { return }
        try add(activities.map { Mapping.motion($0, capturedMs: t, tz: timeZone) }, .motion)
        state.motionLastStartMs = last.startMs
    }

    /// 日历：全扫一遍，和上次的比。新的、改了的送一版；不见了的送一条 `gone`。
    func collectCalendar() async throws {
        guard let calendar = sources.calendar, await calendar.authorization() == .allowed else { return }
        let t = now()
        var records: [CollectRecord] = [], next: [String: CalendarSeen] = [:]
        for item in try await calendar.events(fromMs: 0, toMs: t + Self.calendarAheadMs) {
            let record = Mapping.event(item, capturedMs: t)
            let fp = try Mapping.fingerprint(record)
            next[item.extID] = CalendarSeen(fingerprint: fp, startMs: item.startMs)
            if seen[item.extID]?.fingerprint != fp { records.append(record) }
        }
        for (id, old) in seen.sorted(by: { $0.key < $1.key }) where next[id] == nil {
            records.append(Mapping.eventGone(extID: id, startMs: old.startMs, capturedMs: t))
        }
        guard !records.isEmpty else { return }
        try add(records, .calendar)
        seen = next
        try Self.write(seen, to: calendarURL)
    }

    // MARK: - 位置（系统推过来的）

    /// 收一个位置事件。点先记进 `track.jsonl`，满 10 分钟装成一块进发件箱；到访直接进发件箱。
    /// 返回 true：发件箱里多了东西，该送了。
    public func record(_ event: LocationEvent) -> Bool {
        do {
            switch event {
            case .points(let points):
                var sealed = false
                for p in points where p.tMs > (trackLastMs ?? state.lastPointMs ?? .min) {
                    if let first = trackFirstMs, p.tMs - first >= Self.trackChunkMs {
                        sealed = try sealTrack() || sealed
                    }
                    try appendToJournal(p)
                }
                return sealed
            case .visit(let visit):
                guard let record = Mapping.visit(visit, capturedMs: now(), tz: timeZone) else { return false }
                try add([record], .location)
                try save()
                return true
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
        trackLastMs = p.tMs
        trackCount += 1
    }

    /// 把记下的点装成一块进发件箱。中途被杀：下次再装一遍，编号（第一个点的时间）一样，Mac 上不会多出一条。
    @discardableResult
    func sealTrack() throws -> Bool {
        let points = try Self.journal(trackURL)
        guard let last = points.last else { return false }
        try add([Mapping.track(points, capturedMs: now(), tz: timeZone)], .location)
        state.lastPointMs = last.tMs
        try save()
        try FileManager.default.removeItem(at: trackURL)
        trackFirstMs = nil
        trackLastMs = nil
        trackCount = 0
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
                let others = all.filter { $0.category != .voice }
                guard !voice.isEmpty || !others.isEmpty else { break }
                let isVoice = !voice.isEmpty && (voiceTurn || others.isEmpty)
                voiceTurn = !isVoice
                if isVoice {
                    // 送成了才不算卡住；送的时候时间到了被取消，也算没送成。
                    voiceStalled = true
                    do {
                        if try await sendVoice(voice[0]) { voiceStalled = false } else { voiceOff = true }
                    } catch let error where !(error is CancellationError) {
                        trouble = trouble ?? error
                        // 就是这一条的事（Mac 收它时出错、手机上读不出它的文件）：跳过它，接着送下一条录音。
                        if Self.isStuck(error) || !(error is SecretaryError) { skipped.insert(voice[0].name) } else { voiceOff = true }
                    }
                } else {
                    var batch: [Outbox.Entry] = [], bytes = 0
                    for e in others {
                        if !batch.isEmpty, bytes + e.bytes > uploader.maxBatchBytes { break }
                        batch.append(e)
                        bytes += e.bytes
                    }
                    let kept = try await send(batch)
                    skipped.formUnion(kept.names)
                    trouble = trouble ?? kept.error
                }
                try save()
            }
            state.uploadError = trouble.map(Self.trouble)
            try save()
        } catch is CancellationError {
        } catch {
            state.uploadError = SecretaryError.message(error)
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

    /// 这一轮有没送成的，界面上怎么说。
    private static func trouble(_ error: any Error) -> String {
        if case SecretaryError.appBug(status: 413) = error {
            "有一条单独送也被说太大（外层 413），留在手机上，下次再送。"
        } else {
            CollectError.message(error)
        }
    }

    /// 放进隔离区的记一句，界面上一直看得见。
    private func refuse(_ category: CollectCategory, _ count: Int, _ why: String) {
        state.refused = "\(category.title) \(count) 条：\(why)"
    }

    /// 送一条录音：引用的文件先传好，再送记录。返回 false：传文件那一步没成（录音删了、进了隔离区），记录没送。
    private func sendVoice(_ entry: Outbox.Entry) async throws -> Bool {
        let records = try outbox.records(in: entry)
        guard let decoded = try? records.map({ try JSONDecoder().decode(CollectRecord.self, from: $0) }) else {
            try outbox.quarantine([entry])
            refuse(.voice, entry.count, "手机上存坏了，读不出来")
            return true
        }
        guard decoded.allSatisfy({ r in r.gone == true || memos.contains { $0.id == r.extID } }) else { throw CollectError.notListed }
        // 先记下“送出过”（写进清单）：传的时候在手机上删掉、或者送了回答丢了以后重开 App 再删，都会补一条 gone。
        markAttempted(decoded)
        try voice.save(memos)
        // 引用的文件先传好（接口 3.7）。文件进了隔离区、或者录音刚被删掉：这一条下一轮再看。
        let files = Set(decoded.flatMap { $0.blobs ?? [] }.map(\.sha256)).sorted()
        if !files.isEmpty, try await !sendFiles(files) { return false }
        do {
            _ = try await uploader.upload(records)
            misses = 0
            try finish(entry, [])
            try delivered(decoded, at: now())
        } catch SecretaryError.missingBlobs(let missing) {
            // 文件 Mac 那边没了（传完 7 天才送记录，或者本人删过）：重传，下一圈再送这一条。
            return try await sendFiles(missing)
        } catch let error where Self.refusal(error) != nil {
            let why = Self.refusal(error)!
            if let memo = decoded.first(where: { $0.gone != true }) {
                try quarantine(memo.extID, why)
            } else {
                try outbox.quarantine([entry])
                refuse(.voice, entry.count, why)
            }
        }
        return true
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
                             tzOffsetMin: tzOffsetMin(atMs: startMs, in: timeZone), sha256: sha, size: size, stop: stop,
                             continues: continues)
        memos.append(memo)
        try voice.save(memos)
        try add([memo.record(capturedMs: now())], .voice)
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
        try add([CollectRecord(.voice, kind: "voice.memo", extID: memo.id, tEventMs: memo.startMs, tCapturedMs: now(), gone: true,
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
    /// （页开着时刚传上去的）。回答存进清单；`erased` 的这一行连文字删掉。
    public func fetchTexts(opening: Bool) async throws {
        guard try await uploader.paired else { return }
        let ask = memos.filter { $0.state == .uploaded && $0.deleting != true && (opening || [nil, .waiting].contains($0.text?.status)) }.map(\.id)
        for start in stride(from: 0, to: ask.count, by: 100) {
            let answers = try await uploader.memos(Array(ask[start..<min(start + 100, ask.count)]))
            for a in answers where a.status != .erased {
                for i in memos.indices where memos[i].id == a.extID { memos[i].text = a }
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
            let chunk = BlobChunk(offset: offset, size: memo.size, mime: VoiceMemo.mime, data: data)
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
            } catch let error where Self.refusal(error) != nil {
                // 太大、格式不对：重试也没用，只隔离这一条。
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

    /// 录音和引用它的记录都挪进隔离区，等人看；发件箱接着送别的。列表里这一行写“没传上去”和原因。
    private func quarantine(_ id: String, _ why: String) throws {
        let waiting = try outbox.entries()
        for (entry, ids) in try voiceEntries() where ids.contains(id) && waiting.contains(entry) { try outbox.quarantine([entry]) }
        for i in memos.indices where memos[i].id == id {
            memos[i].state = .quarantined
            memos[i].problem = "Mac 不收：\(why)"
        }
        try voice.save(memos)
        refuse(.voice, 1, why)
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
        let queued = Set(try voiceEntries().flatMap(\.ids))
        for memo in memos where memo.waiting && !queued.contains(memo.id)
            && FileManager.default.fileExists(atPath: voice.fileURL(memo.id).path) {
            do {
                try add([memo.record(capturedMs: now())], .voice)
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
        case .health: try await sources.health?.requestAuthorization()
        case .location: await sources.location?.requestAuthorization()
        case .motion: try await sources.motion?.requestAuthorization()
        case .calendar: try await sources.calendar?.requestAuthorization()
        case .voice: _ = await sources.microphone?.requestAuthorization()
        }
    }

    public func authorization(_ category: CollectCategory) async -> CollectAuth {
        switch category {
        case .health: await sources.health?.authorization() ?? .unavailable
        case .location: await sources.location?.authorization() ?? .unavailable
        case .motion: await sources.motion?.authorization() ?? .unavailable
        case .calendar: await sources.calendar?.authorization() ?? .unavailable
        case .voice: await sources.microphone?.authorization() ?? .unavailable
        }
    }

    /// `knownAuth`：权限不再问一遍，用这些（录音页每秒刷新一次，不用每次问健康库）。
    public func status(knownAuth: [CollectCategory: CollectAuth]? = nil) async -> CollectStatus {
        var auth = knownAuth ?? [:]
        for c in CollectCategory.allCases where auth[c] == nil { auth[c] = await authorization(c) }
        let paired = (try? await uploader.paired) ?? true       // 钥匙读不出来：不是没配对，原因在 `uploadError` 里
        // 该等的都等完了再照着现在的样子拼：等的时候删掉的录音不会还在里面。
        let pending = (try? outbox.entries()) ?? []
        var categories: [CollectCategory: CategoryStatus] = [:]
        for c in CollectCategory.allCases {
            categories[c] = CategoryStatus(auth: auth[c]!, recorded: state.recorded[c.rawValue] ?? 0,
                                           pending: pending.filter { $0.category == c }.reduce(0) { $0 + $1.count },
                                           uploadedMs: state.uploadedMs[c.rawValue], error: state.errors[c.rawValue])
        }
        return CollectStatus(categories: categories, trackPoints: trackCount,
                             quarantined: ((try? outbox.quarantined()) ?? []).reduce(0) { $0 + $1.count },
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
    /// 运动：读到的最后一段的开始时间。
    var motionLastStartMs: Int?
    /// 位置：装进发件箱的最后一个点的时间。
    var lastPointMs: Int?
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

struct CalendarSeen: Codable, Hashable {
    var fingerprint: String
    var startMs: Int
}

/// 给界面看的。
public struct CollectStatus: Sendable, Hashable {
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

    public static let empty = CollectStatus(categories: [:], trackPoints: 0, quarantined: 0, uploadError: nil, memos: [])

    public var pending: Int { categories.values.reduce(0) { $0 + $1.pending } }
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
}
