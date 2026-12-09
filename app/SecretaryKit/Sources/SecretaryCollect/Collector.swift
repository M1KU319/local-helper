import Foundation
import SecretaryCore

/// 采集的全部逻辑：从数据源读 → 写发件箱 → 挪书签 → 送到 Mac → Mac 收下才删。
///
/// 不丢：先写发件箱再挪书签（中途被杀，下次从旧书签重读）；Mac 回答收下之前不删发件箱里的文件。
/// 不重：每条记录有来源自己的编号（`ext_id`）。中途被杀重读出来的、回答丢了重送的，Mac 上同一条内容没变就什么都不做。
///
/// 存在 App 的数据目录：`outbox/`（发件箱）、`outbox-quarantine/`（Mac 拒收的）、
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
    /// 联调时用：每传一块停一下（好在传到一半时杀掉 App）。
    var chunkPause: Duration?

    /// `root`：App 的数据目录（`FileStore.directory`）。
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
        state = try Self.load(CollectState.self, from: stateURL) ?? CollectState()
        seen = try Self.load([String: CalendarSeen].self, from: calendarURL) ?? [:]
        memos = try voice.load()
        let points = try Self.journal(trackURL)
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
                    let records = Mapping.records(page, type: type, capturedMs: now(), routeParts: state.routeParts)
                    try add(records, .health)
                    for r in records where r.kind == "health.route" {
                        let uuid = r.payload["route"]!.string!
                        if r.gone == true {
                            state.routeParts[uuid] = nil
                        } else if state.routeParts[uuid]?.contains(r.extID) != true {
                            state.routeParts[uuid, default: []].append(r.extID)
                        }
                    }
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
        try write(seen, to: calendarURL)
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
                try add([Mapping.visit(visit, capturedMs: now(), tz: timeZone)], .location)
                try save()
                return true
            }
        } catch {
            state.errors[CollectCategory.location.rawValue] = CollectError.message(error)
            return false
        }
    }

    private func appendToJournal(_ p: LocationPoint) throws {
        let line = try CollectRecord.encoder().encode(p) + Data([0x0A])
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

    /// 记下的点。最后一行是追加写的，写到一半被杀就不完整：跳过这一行（前面的行都是完整的）。
    static func journal(_ url: URL) throws -> [LocationPoint] {
        guard FileManager.default.fileExists(atPath: url.path) else { return [] }
        var lines = try Data(contentsOf: url).split(separator: 0x0A)
        if let last = lines.last, (try? JSONDecoder().decode(LocationPoint.self, from: Data(last))) == nil { lines.removeLast() }
        return try lines.map { try JSONDecoder().decode(LocationPoint.self, from: Data($0)) }
    }

    // MARK: - 送

    /// 把发件箱送到 Mac：按序号凑成一批（不超过 `maxBatchBytes`），一批一个请求，收下了才删。
    /// 录音的记录一条一批（被拒时只隔离这一条），和别的类轮着送：一条录音、一批别的、一条录音……谁也不一直挡着谁。
    /// 录音这一条出了别的错（连不上以外的也算），这一轮不再送录音，别的类接着送。
    /// Mac 拒收（422 这类重试也没用的）的挪到隔离区；别的错（连不上、没配对、500）留着下次再送。
    public func upload() async {
        guard !uploading else { return }
        // 没配对：不送，也不算“送出去过”（之后在手机上删掉的不补 gone，Mac 那边什么都没有）。配对以后照常送。
        guard await uploader.paired else { return }
        uploading = true
        defer { uploading = false }
        do {
            try sealTrack()
            // 上一轮录音那一条没送成：这一轮先送别的类（后台被叫醒只有约 30 秒，别全花在它身上）。
            var voiceTurn = !voiceStalled, voiceOff = false, voiceError: (any Error)?
            while true {
                try Task.checkCancellation()
                let all = try outbox.entries()
                let voice = voiceOff ? [] : all.filter { $0.category == .voice }
                let others = all.filter { $0.category != .voice }
                guard !voice.isEmpty || !others.isEmpty else { break }
                let isVoice = !voice.isEmpty && (voiceTurn || others.isEmpty)
                voiceTurn = !isVoice
                var batch: [Outbox.Entry] = [], bytes = 0
                if isVoice {
                    batch = [voice[0]]
                } else {
                    for e in others {
                        if !batch.isEmpty, bytes + e.bytes > uploader.maxBatchBytes { break }
                        batch.append(e)
                        bytes += e.bytes
                    }
                }
                // 录音这一条送成了才不算卡住；送的时候时间到了被取消，也算没送成。
                if isVoice { voiceStalled = true }
                do {
                    let sent = try await send(batch)
                    if isVoice {
                        if sent { voiceStalled = false } else { voiceOff = true }
                    }
                } catch let error where isVoice && !(error is CancellationError) {
                    voiceOff = true
                    voiceError = error
                }
                try save()
            }
            if let voiceError {
                state.uploadError = SecretaryError.message(voiceError)
                try save()
            }
        } catch is CancellationError {
        } catch {
            state.uploadError = SecretaryError.message(error)
            try? save()
        }
    }

    /// 送一批：引用的文件先传好，再送记录。返回 false：传文件那一步没成（录音删了、进了隔离区），这一批没送。
    private func send(_ batch: [Outbox.Entry]) async throws -> Bool {
        let records = try batch.flatMap { try outbox.records(in: $0) }
        let decoded = try records.map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
        // 先记下“送出过”（写进清单）：传的时候在手机上删掉、或者送了回答丢了以后重开 App 再删，都会补一条 gone。
        markAttempted(decoded)
        try voice.save(memos)
        // 引用的文件（录音）先传好（接口 3.7）。文件进了隔离区、或者录音刚被删掉：这一批下一轮重新凑。
        let files = Set(decoded.flatMap { $0.blobs ?? [] }.map(\.sha256)).sorted()
        if !files.isEmpty, try await !sendFiles(files) { return false }
        do {
            _ = try await uploader.upload(records)
            try outbox.remove(batch)
            let t = now()
            for c in Set(batch.map(\.category)) { state.uploadedMs[c.rawValue] = t }
            state.uploadError = nil
            try delivered(decoded, at: t)
        } catch SecretaryError.api(status: let status, code: _, detail: let detail, turn: _)
                    where [400, 413, 422].contains(status) {
            // 这一批 Mac 永远收不了。录音的那一批只有一条：只隔离这一条录音。
            if let memo = decoded.first(where: { $0.kind == "voice.memo" && $0.gone != true }) {
                try quarantine(memo.extID, detail)
            } else {
                try outbox.quarantine(batch)
                state.uploadError = "Mac 不收 \(records.count) 条，放进了隔离区：\(detail)"
            }
        } catch SecretaryError.missingBlobs(let missing) {
            // 文件 Mac 那边没了（传完 7 天才送记录，或者本人删过）：重传，下一圈再送这一批。
            return try await sendFiles(missing)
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

    /// 删一条。已经传到 Mac 的：只删清单里这一行（要彻底删在 Mac 上做）。
    /// 还没被 Mac 收下的：文件、清单里那一行、发件箱和隔离区里的记录都删掉，不再传；
    /// 记录送出去过（正在传、或者回答丢了，Mac 可能已经收下）：再送一条 `gone`。
    public func deleteVoiceMemo(_ id: String) throws {
        guard let i = memos.firstIndex(where: { $0.id == id }) else { return }
        let memo = memos.remove(at: i)
        guard memo.state != .uploaded else {
            try voice.save(memos)
            return
        }
        // 顺序：删文件、删发件箱里的记录、补 gone、最后写清单。崩在中间的话：文件已经没了，打开 App 时的找回
        // 不会把它收回来再传；gone 在清单之前写好，这一行还在列表里的话，再删一次就是，Mac 最后还是 gone。
        if FileManager.default.fileExists(atPath: voice.fileURL(id).path) {
            try FileManager.default.removeItem(at: voice.fileURL(id))
        }
        for entry in try outbox.entries() + outbox.quarantined() where entry.category == .voice {
            let ids = try outbox.records(in: entry).map { try JSONDecoder().decode(CollectRecord.self, from: $0).extID }
            if ids == [id] { try FileManager.default.removeItem(at: entry.url) }
        }
        if memo.attempted {
            let t = now()
            try add([CollectRecord(.voice, kind: "voice.memo", extID: id, tEventMs: memo.startMs, tCapturedMs: t, gone: true,
                                   payload: [:])], .voice)
        }
        try voice.save(memos)
        try save()
    }

    // MARK: - 口述备忘的文字（接口 3.8）

    /// 录音页取文字。只问已经传到 Mac 的：`opening`（页刚打开）全都问一次（最多 50 行，一个请求）：Mac 换模型重转以后
    /// 文字会更新，Mac 上彻底删了、这台手机没收到删除通知的也能删掉。不然（页开着，每 15 秒）问还在等的和还没问过的
    /// （页开着时刚传上去的）。回答存进清单；`erased` 的这一行连文字删掉。
    public func fetchTexts(opening: Bool) async throws {
        guard await uploader.paired else { return }
        let ask = memos.filter { $0.state == .uploaded && (opening || [nil, .waiting].contains($0.text?.status)) }.map(\.id)
        for start in stride(from: 0, to: ask.count, by: 100) {
            let answers = try await uploader.memos(Array(ask[start..<min(start + 100, ask.count)]))
            for a in answers where a.status != .erased {
                for i in memos.indices where memos[i].id == a.extID { memos[i].text = a }
            }
            try voice.save(memos)
            try eraseMemos(answers.filter { $0.status == .erased }.map(\.extID))
        }
    }

    /// 在 Mac 上彻底删了这些备忘（同步里删除通知的 `memos`、`POST /v1/memos` 回 `erased`）：录音页那一行连缓存的文字删掉；
    /// 还在手机上的录音文件、发件箱里的记录也删。不补 gone：Mac 上已经删了。
    public func eraseMemos(_ ids: [String]) throws {
        let erased = Set(ids)
        guard memos.contains(where: { erased.contains($0.id) }) else { return }
        for id in erased where FileManager.default.fileExists(atPath: voice.fileURL(id).path) {
            try FileManager.default.removeItem(at: voice.fileURL(id))
        }
        for entry in try outbox.entries() + outbox.quarantined() where entry.category == .voice {
            let ids = try outbox.records(in: entry).map { try JSONDecoder().decode(CollectRecord.self, from: $0).extID }
            if ids.allSatisfy(erased.contains) { try FileManager.default.removeItem(at: entry.url) }
        }
        memos.removeAll { erased.contains($0.id) }
        try voice.save(memos)
    }

    /// 还没被 Mac 收下的录音文件（可以放）。
    public func voiceFile(_ id: String) -> URL? {
        guard let memo = memos.first(where: { $0.id == id }), memo.state != .uploaded else { return nil }
        return voice.fileURL(id)
    }

    /// 把这些文件传到 Mac（接口 3.7）：先问 `held`，没有的从 Mac 收到的地方一块一块接着传。
    /// 返回 false：有一个文件放进了隔离区，或者录音已经删了（这一批要重新凑）。
    func sendFiles(_ shas: [String]) async throws -> Bool {
        let answer = try await uploader.held(shas)
        for sha in answer.held { update(sha) { $0.sentBytes = $0.size } }
        for sha in answer.missing {
            guard let memo = memos.first(where: { $0.sha256 == sha && $0.state == .pending }) else { return false }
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
            } catch SecretaryError.api(status: let status, code: _, detail: let detail, turn: _) where status == 400 || status == 413 {
                // 太大、格式不对：重试也没用，只隔离这一条。
                try quarantine(memo.id, detail)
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
                return memos.contains { $0.id == memo.id && $0.state == .pending }
            }
            try voice.save(memos)
            if let chunkPause { try await Task.sleep(for: chunkPause) }
            // 传的时候在手机上删掉了：不传了。
            guard memos.contains(where: { $0.id == memo.id && $0.state == .pending }) else { return false }
        }
    }

    private func update(_ sha: String, _ change: (inout VoiceMemo) -> Void) {
        for i in memos.indices where memos[i].sha256 == sha { change(&memos[i]) }
    }

    /// 录音和引用它的记录都挪进隔离区，等人看；发件箱接着送别的。列表里这一行写“没传上去”和原因。
    private func quarantine(_ id: String, _ why: String) throws {
        for entry in try outbox.entries() where entry.category == .voice {
            let ids = try outbox.records(in: entry).map { try JSONDecoder().decode(CollectRecord.self, from: $0).extID }
            if ids.contains(id) { try outbox.quarantine([entry]) }
        }
        for i in memos.indices where memos[i].id == id {
            memos[i].state = .quarantined
            memos[i].problem = "Mac 不收：\(why)"
        }
        try voice.save(memos)
        state.uploadError = "有一条录音 Mac 不收，放进了隔离区：\(why)"
        try save()
    }

    /// 打开 App 时找回上次没收尾的录音（App 被划掉、崩了、被系统杀掉，或者存进清单前就没了）：
    /// `voice/` 里不在清单里的录音文件收进清单、照传，时长从文件里算，停下的原因记“找回的”；
    /// 清单里待传、文件还在、但发件箱里没有它的记录的，补上记录。0 字节的文件删掉。
    /// 录音器正在写的（`voice.writing`）跳过：什么时候调都不会收走正在录的文件。
    /// 一个文件出错不挡别的：出错的记下来，接着做下一个。
    @discardableResult
    public func recoverVoice() throws -> VoiceRecovery {
        var result = VoiceRecovery()
        for file in try voice.audioFiles() where !voice.writing.contains(file.id)
            && (file.unfinished || !memos.contains(where: { $0.id == file.id })) {
            do {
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
        var queued = Set<String>()
        for entry in try outbox.entries() + outbox.quarantined() where entry.category == .voice {
            for line in try outbox.records(in: entry) { queued.insert(try JSONDecoder().decode(CollectRecord.self, from: line).extID) }
        }
        for memo in memos where memo.state == .pending && !queued.contains(memo.id)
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

    /// Mac 收下了这一批：录音文件删掉，清单里留一行（已经传到 Mac 的最多留 50 条）。
    private func delivered(_ records: [CollectRecord], at t: Int) throws {
        let ids = Set(records.filter { $0.kind == "voice.memo" && $0.gone != true }.map(\.extID))
        guard !ids.isEmpty else { return }
        for i in memos.indices where ids.contains(memos[i].id) {
            memos[i].state = .uploaded
            memos[i].uploadedMs = t
            memos[i].sentBytes = memos[i].size
            let file = voice.fileURL(memos[i].id)
            if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
        }
        let uploaded = memos.filter { $0.state == .uploaded }
        if uploaded.count > VoiceStore.keepUploaded {
            let drop = Set(uploaded.prefix(uploaded.count - VoiceStore.keepUploaded).map(\.id))
            memos.removeAll { drop.contains($0.id) }
        }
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
        let pending = (try? outbox.entries()) ?? []
        var categories: [CollectCategory: CategoryStatus] = [:]
        for c in CollectCategory.allCases {
            let auth = if let known = knownAuth?[c] { known } else { await authorization(c) }
            categories[c] = CategoryStatus(auth: auth, recorded: state.recorded[c.rawValue] ?? 0,
                                           pending: pending.filter { $0.category == c }.reduce(0) { $0 + $1.count },
                                           uploadedMs: state.uploadedMs[c.rawValue], error: state.errors[c.rawValue])
        }
        return CollectStatus(categories: categories, trackPoints: trackCount,
                             quarantined: ((try? outbox.quarantined()) ?? []).reduce(0) { $0 + $1.count },
                             uploadError: state.uploadError, memos: memos.reversed(), paired: await uploader.paired)
    }

    // MARK: - 存

    private func add(_ records: [CollectRecord], _ category: CollectCategory) throws {
        guard !records.isEmpty else { return }
        try outbox.add(records, category)
        state.recorded[category.rawValue, default: 0] += records.count
    }

    private func save() throws {
        try write(state, to: stateURL)
    }

    private func write(_ value: some Encodable, to url: URL) throws {
        try JSONEncoder().encode(value).write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    static func load<T: Decodable>(_ type: T.Type, from url: URL) throws -> T? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try JSONDecoder().decode(type, from: Data(contentsOf: url))
    }
}

/// 书签和计数。
struct CollectState: Codable {
    /// 健康：每种类型的书签（HealthKit 的 anchor）。
    var healthAnchors: [String: Data] = [:]
    /// 锻炼路线送过的几段：路线的 uuid → 各段的 `ext_id`（删路线时每段送一条 gone）。
    var routeParts: [String: [String]] = [:]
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
    /// 上次送的错；送成功就清掉。
    public var uploadError: String?
    /// 口述备忘，新的在前。
    public var memos: [VoiceMemo] = []
    /// 和 Mac 配好对了没有：没配对时录好的留在手机上，配对以后才传。
    public var paired = true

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
