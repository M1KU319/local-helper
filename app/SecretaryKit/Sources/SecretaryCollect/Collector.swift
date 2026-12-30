import Foundation
import SecretaryCore

/// 这个 App 存和送的全部逻辑：到访、口述备忘、手写的 → 写发件箱 → 送到 Mac → Mac 收下才删。
///
/// 不丢：Mac 回答收下之前不删发件箱里的文件。
/// 不重：每条记录有自己的编号（`ext_id`）。回答丢了重送的，Mac 上同一条内容没变就什么都不做。
///
/// 存在 App 的数据目录：`outbox/`（发件箱）、`outbox-quarantine/`（Mac 收不了的）、`outbox-retired/`（旧版留下、不送不删的）、
/// `collect/state.json`（开关和计数）、`manual/notes.json`（手写的清单）、`voice/`（录音和清单）。
/// 旧版在 `collect/` 里还留着日历的清单（`calendar.json`）和没装成块的定位点（`track.jsonl`）：不读、不送、不删，设置里说一句还在
/// （`FileStore.leftovers`）。
public actor Collector {
    public struct Sources: Sendable {
        public var location: (any LocationSource)?
        public var microphone: (any MicrophoneSource)?

        /// Mac 版两样都没有：只有手写的。
        public init(location: (any LocationSource)? = nil, microphone: (any MicrophoneSource)? = nil) {
            self.location = location
            self.microphone = microphone
        }
    }

    public nonisolated let outbox: Outbox
    public nonisolated let voice: VoiceStore
    public nonisolated let sources: Sources
    let platform: CollectPlatform
    let uploader: any BatchUploader
    let now: @Sendable () -> Int
    /// 记录里 `tz_offset_min` 按哪个时区算：每次用时现问，坐了飞机换了时区马上跟着变（出样例时固定一个）。
    let timeZone: @Sendable () -> TimeZone
    let stateURL, notesURL: URL
    /// 旧版的对话缓存：只读里面的一样（`eraseOld`），不改、不删。
    let cacheURL: URL

    var state: CollectState
    var uploading = false
    /// 录音那一条上一轮没送成（出错、传文件那一步没成、送的时候时间到了）：下一轮先送别的类。
    var voiceStalled = false
    /// 口述备忘，按录的先后。
    var memos: [VoiceMemo]
    /// 手写的，按写的先后。
    var notes: [ManualNote]
    /// 删掉了的录音（Mac 上彻底删的、手机上删的）：文件一时删不掉也不再找回、不再送、不能放，晚回来的一次刷新也不让它们再出现。
    /// Mac 上删了、这里还没删干净的，编号存着（`CollectState.erasing`），重开以后也在里面。
    public nonisolated let gone = MemoIDs()
    /// 连着几次没送成（`isStuck`）了，中间没有送成过。
    var misses = 0
    /// 连着错这么多次，就不再把一批拆开找是哪一条了：多半是 Mac 那边整个坏了，或者外层什么都不让过。
    static let maxMisses = 30
    /// 手写的清单里最多留几条已经送到 Mac 的（更正要在清单里挑）。
    static let keepNotes = 200
    /// 旧版的都挪开了（每次打开做一遍，没做成的每一轮再试）。
    private var retired = false
    private var retiredCount = 0
    /// 旧版记着删过的录音都照着删过了（每次打开做一遍，没做成的每次送录音以前再试，见 `eraseOld`）。
    private var oldErased = false
    /// 坏了放在旁边的手写清单里，有认不出一条条的：删手写的时候，删不删得到它里面的字说不准（`purgeAside`），送的时候被拒收要说一句。
    private var asideUnread = false
    /// 正在问 Mac 有没有彻底删过（`checkErased`）。
    private var checking = false
    /// 上一次没问成的，每类一句。
    private var unchecked: [CollectCategory: String] = [:]
    /// 一次最多问几条（Mac 定的）。
    static let maxAsked = 100
    /// 存开关和计数。测试里换成存不下的。
    var writeState: @Sendable (CollectState, URL) throws -> Void = { try Collector.write($0, to: $1) }
    /// 单元测试用，模拟传输中断。
    var chunkPause: Duration?

    /// `root`：App 的数据目录（`FileStore.directory`）。
    /// 有文件读不了（手机重启后还没解锁过）就抛错，什么都不动，等能读了再来。读得到、内容坏了的改名放到一边，从头来，
    /// 名字记在 `CollectStatus.broken` 里：
    /// - 开关和计数没了：到访的开关回到关着，要你再打开；
    /// - 手写的清单没了：没送到 Mac 的照发件箱认回来接着送；送到了的不在列表里了，也不再问 Mac 删没删。坏的那份里还有它们的字：
    ///   一直说它还在（`CollectStatus.notesAside`、`memosAside`），删不删由你点；
    /// - 录音的清单没了：没传到 Mac 的由 `recoverVoice` 照发件箱和录音文件认回来，在那以前一条录音都不送、不删。
    /// `chunkPause`：单元测试用，每传一块停一下。
    public init(root: URL, sources: Sources, uploader: any BatchUploader, platform: CollectPlatform = .current,
                now: @escaping @Sendable () -> Int = { Clock.nowMs }, timeZone: @escaping @Sendable () -> TimeZone = { .current },
                chunkPause: Duration? = nil) throws {
        outbox = try Outbox(root: root)
        voice = try VoiceStore(root: root)
        let dir = root.appending(path: "collect", directoryHint: .isDirectory), manual = root.appending(path: "manual", directoryHint: .isDirectory)
        try Outbox.makeDirectory(dir)
        try Outbox.makeDirectory(manual)
        stateURL = dir.appending(path: "state.json")
        notesURL = manual.appending(path: "notes.json")
        cacheURL = root.appending(path: "cache.json")
        self.sources = sources
        self.uploader = uploader
        self.platform = platform
        self.now = now
        self.timeZone = timeZone
        self.chunkPause = chunkPause
        let state = try JSONFile.read(stateURL), notes = try JSONFile.read(notesURL), memos = try JSONFile.read(voice.listURL)
        var broken: [String] = []
        self.state = try JSONFile.decode(CollectState.self, state, from: stateURL, aside: &broken) ?? CollectState()
        self.notes = try JSONFile.decode([ManualNote].self, notes, from: notesURL, aside: &broken) ?? []
        self.memos = try JSONFile.decode([VoiceMemo].self, memos, from: voice.listURL, aside: &broken) ?? []
        if !broken.isEmpty {
            self.state.broken = (self.state.broken ?? []) + broken
            try Self.write(self.state, to: stateURL)        // 已经改了名，下次打开就看不出来坏过：马上记下
        }
        retired = (try? outbox.retire()) != nil     // 没挪成也照样打开：不认识的类本来就不送，`upload` 里再试
        retiredCount = outbox.retiredCount()
        (self.state.erasing ?? []).forEach(gone.insert)
        asideUnread = Self.hasUnread(notesURL)
    }

    /// 记录里“读到的时间”。Mac 上同一条拿这个时间最大的一版当现在的：手机的钟往回拨过，也要比用过的大，
    /// 不然后来的（离开了的到访、删掉的录音）会被当成旧的。先存下再用。
    private func stamp() throws -> Int {
        let t = max(now(), (state.lastCapturedMs ?? 0) + 1)
        state.lastCapturedMs = t
        try save()
        return t
    }

    // MARK: - 到访（你打开了才记）

    /// 打开、关上到访。打开时才问系统权限；关上就叫系统停下，之后到的也不记。已经在发件箱里的照样送。
    public func setVisits(_ on: Bool) async throws {
        var changed = state
        changed.visitsOn = on
        try Self.write(changed, to: stateURL)
        state = changed
        if on { await sources.location?.requestAuthorization() }
        await followSwitch()
    }

    /// 照开关开始或停下（打开 App 时、改了开关以后）。关着也叫一次停：旧版可能在系统里登记过。
    public func followSwitch() async {
        if state.visitsOn == true { await sources.location?.start() } else { await sources.location?.stop() }
    }

    /// 收一次到访，写进发件箱。关着的时候不记。返回 true：发件箱里多了东西，该送了。
    public func record(_ visit: Visit) -> Bool {
        guard state.visitsOn == true else { return false }
        do {
            guard let record = try Mapping.visit(visit, capturedMs: stamp(), tz: timeZone()) else { return false }
            try add([record], .location)
            state.errors[CollectCategory.location.rawValue] = nil
            try save()
            return true
        } catch {
            state.errors[CollectCategory.location.rawValue] = CollectError.message(error)
            return false
        }
    }

    // MARK: - 手写的

    /// 写一条记录。`ref` 空着就是没有。原样存，不改你的字。不合规矩抛 `badNote`。返回了就是存下了。`id`：出样例时固定。
    @discardableResult
    public func addNote(_ text: String, ref: String? = nil, id: String = UUID().uuidString.lowercased()) throws -> ManualNote {
        let ref = ref.flatMap { ManualNote.isBlank($0) ? nil : $0 }
        if let why = ManualNote.problem(text: text, ref: ref) { throw CollectError.badNote(why) }
        let t = now()
        return try write(ManualNote(id: id, kind: .note, text: text, ref: ref, writtenMs: t, tzOffsetMin: tzOffsetMin(atMs: t, in: timeZone())))
    }

    /// 更正以前的一条记录：另写一条，原来的不动。只能更正 Mac 认得是这台设备送的（或者还等着送的）。
    @discardableResult
    public func addCorrection(_ text: String, of target: String, id: String = UUID().uuidString.lowercased()) async throws -> ManualNote {
        if let why = ManualNote.problem(text: text) { throw CollectError.badNote(why) }
        let device = try await uploader.deviceID
        guard let original = notes.first(where: { $0.kind == .note && $0.id == target }), original.canCorrect(on: device) else {
            throw CollectError.badNote("这一条更正不了：它不在这台设备上了、Mac 没有收，或者是以前那次配对送的。可以另写一条记录。")
        }
        let t = now()
        return try write(ManualNote(id: id, kind: .correction, text: text, target: target, writtenMs: t,
                                    tzOffsetMin: tzOffsetMin(atMs: t, in: timeZone())))
    }

    /// 先存清单，再写发件箱；断在中间，下次打开时照清单补上（`recoverNotes`）。写不进发件箱就把清单里的也去掉，报错。
    /// 报了错，就真的哪里都没留：你会照着再写一条，留着的话 Mac 上就成了两条。去不掉清单里那一行的，算存下了，下次打开补进发件箱。
    private func write(_ note: ManualNote) throws -> ManualNote {
        let record = try note.record(on: platform, capturedMs: stamp())
        try save(notes: notes + [note])
        do {
            try add([record], .manual)
        } catch {
            do { try save(notes: notes.filter { $0.key != note.key }) } catch { return note }
            throw error
        }
        try? save()         // 只差计数没存下：这一条已经在发件箱里了
        return note
    }

    /// 删一条，照确认框里说的办（`NoteRemoval.text`）：清单里这一行、还没送的记录都去掉。Mac 上的不动，也不告诉 Mac。
    /// 肯定没到过 Mac 的那一条，等着更正它的也跟着删；到过、说不准到没到过的，更正留着照样送。
    ///
    /// `shown`：框里的字是照它写的。返回 nil：照框里说的删了，或者早就没有了（编号一样的另一种不算它）。
    /// 返回一份新的：框开着的时候变了，什么都没动，拿新的再问一遍。
    @discardableResult
    public func deleteNote(_ shown: NoteRemoval) throws -> NoteRemoval? {
        guard let now = NoteRemoval(shown.key, in: notes) else { return nil }
        guard now == shown else { return now }
        let along = now.dropped.map { ManualNote.Key(kind: .correction, id: $0) }
        try remove(notes: Set(along + [now.key]))
        return nil
    }

    /// 标上“正在删”再删完。留着的更正，它更正的那一条这就不在列表里了：记下那一条是哪台设备送的，不知道就空着。
    private func remove(notes keys: Set<ManualNote.Key>) throws {
        var marked = notes
        for i in marked.indices {
            if keys.contains(marked[i].key) {
                marked[i].deleting = true
            } else if marked[i].state != .uploaded, let target = marked[i].targetKey, keys.contains(target),
                      let original = notes.first(where: { $0.key == target }) {
                marked[i].targetDevice = original.device
            }
        }
        try save(notes: marked)
        try finishRemoving(notes: keys)
    }

    /// 标了“正在删”的删完：先删记录，再去掉坏了放在旁边的清单里的，最后去掉那一行。断在哪里都能再来。
    private func finishDeletingNotes() throws {
        let keys = Set(notes.filter { $0.deleting == true }.map(\.key))
        if !keys.isEmpty { try finishRemoving(notes: keys) }
    }

    private func finishRemoving(notes keys: Set<ManualNote.Key>) throws {
        for (entry, records) in try manualRecords() where !records.isEmpty {
            let isTheirs = records.allSatisfy { ManualNote.Key($0, on: platform).map(keys.contains) == true }
            if isTheirs { try outbox.remove([entry]) }
        }
        try purgeAside(keys)
        try save(notes: notes.filter { !keys.contains($0.key) })
    }

    /// 这一种里的这几条在 Mac 上彻底删过，这里的也删，列表里、发件箱里、隔离区里的都不留一份。删的是记录：更正它们的也跟着删，
    /// 不管送没送到。删的是更正：只删那几条，编号碰巧一样的记录、更正那条记录的都不动。
    private func erase(notes ids: Set<String>, _ kind: ManualNote.Kind) throws {
        var keys = Set(ids.map { ManualNote.Key(kind: kind, id: $0) })
        if kind == .note {
            func isAbout(_ target: String?) -> Bool { target.map(ids.contains) == true }
            let listed = notes.filter { isAbout($0.target) }.map(\.key)
            let queued = try manualRecords().flatMap(\.records).filter { isAbout($0.payload["target"]?.string) }
                .compactMap { ManualNote.Key($0, on: platform) }
            let aside = try JSONFile.brokenCopies(notesURL).flatMap { try Self.rows($0) ?? [] }
                .filter { isAbout($0["target"] as? String) }.compactMap { Self.key(of: $0) }
            keys.formUnion((listed + queued + aside).filter { $0.kind == .correction })
        }
        try remove(notes: keys)
    }

    /// 发件箱和隔离区里手写的文件，和里面的记录（存坏了、读不出来的没有）。
    private func manualRecords() throws -> [(entry: Outbox.Entry, records: [CollectRecord])] {
        try (outbox.entries() + outbox.quarantined()).filter { $0.category == .manual }.map { entry in
            (entry, try outbox.records(in: entry).compactMap { try? JSONDecoder().decode(CollectRecord.self, from: $0) })
        }
    }

    // 坏了放在旁边的手写清单（`notes.broken.json`）：里面可能有要删的字，也可能有别的、只剩这一份的话。

    /// 一条条带着编号的清单才认得出哪一条是要删的；认不出是 nil。
    private static func rows(_ url: URL) throws -> [[String: Any]]? {
        guard let data = try JSONFile.read(url) else { return [] }
        guard let rows = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]], rows.allSatisfy({ $0["id"] is String }) else { return nil }
        return rows
    }

    /// 那份清单里的一行是哪一条。种类没了、不认识的是 nil：只有编号对得上不算数，不删它，不猜。
    private static func key(of row: [String: Any]) -> ManualNote.Key? {
        guard let id = row["id"] as? String, let name = row["kind"] as? String, let kind = ManualNote.Kind(rawValue: name) else { return nil }
        return ManualNote.Key(kind: kind, id: id)
    }

    /// 坏过、放在旁边的那份还在不在（看不了也算在：不说没有）。
    private static func hasCopy(_ list: URL) -> Bool { (try? JSONFile.brokenCopies(list).isEmpty) != true }

    /// 有没有认不出的：整份认不出、里面有一行认不出是哪一条，读不了的也算。
    private static func hasUnread(_ list: URL) -> Bool {
        do {
            return try JSONFile.brokenCopies(list).contains { url in
                guard let rows = try Self.rows(url) else { return true }
                return rows.contains { Self.key(of: $0) == nil }
            }
        } catch {
            return true
        }
    }

    /// 从坏了放在旁边的清单里去掉这几条：认得出的照种类和编号去掉，别的一条不动，去完空了就把文件删掉；认不出的不动。
    /// 剩下的那份还在，界面上就一直说（`CollectStatus.notesAside`），删不删由你点（`dropBrokenNotes`）。
    private func purgeAside(_ keys: Set<ManualNote.Key>) throws {
        for url in try JSONFile.brokenCopies(notesURL) {
            guard let rows = try Self.rows(url) else { continue }
            try Self.drop(from: url, rows) { Self.key(of: $0).map(keys.contains) == true }
        }
        asideUnread = Self.hasUnread(notesURL)
    }

    /// 同上，录音的清单，照编号去掉。认不出的、这时读不了的原样留着，不挡着删录音：里面可能还有，界面上一直说（`CollectStatus.memosAside`），
    /// 删不删由你点（`dropBrokenMemos`）。认得出、却改不了的抛错。
    private func purgeAside(memos ids: Set<String>) throws {
        for url in try JSONFile.brokenCopies(voice.listURL) {
            guard let rows = try? Self.rows(url) else { continue }
            try Self.drop(from: url, rows) { ($0["id"] as? String).map(ids.contains) == true }
        }
    }

    /// 坏了的录音清单里有没有照编号认不出、读不了的。
    private var memosUnread: Bool {
        (try? JSONFile.brokenCopies(voice.listURL).allSatisfy { try Self.rows($0) != nil }) != true
    }

    /// 删了以后，坏了的清单里还有认不出的：说的那句后面接着说。
    private static let mayRemain = "；坏了放在旁边的那份清单认不出来，里面可能还有，没有动"

    /// 从这份清单（`rows` 是它的全部）里去掉这几行，别的一条不动；去完空了就把文件删掉。
    private static func drop(from url: URL, _ rows: [[String: Any]], where isTheirs: ([String: Any]) -> Bool) throws {
        let rest = rows.filter { !isTheirs($0) }
        if rest.isEmpty {
            try JSONFile.remove([url])
        } else if rest.count < rows.count {
            try JSONSerialization.data(withJSONObject: rest)
                .write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

    /// 你点了“删掉坏的那份”、又确认过：放在旁边的整份删掉，认不认得出都删。列表里的、发件箱里的、Mac 上的不动。
    public func dropBrokenNotes() throws {
        try JSONFile.remove(JSONFile.brokenCopies(notesURL))
        asideUnread = Self.hasUnread(notesURL)
    }

    /// 同上，录音的清单，几份都删。找回录音（`recoverVoice`）照的是发件箱和录音文件，不看它：什么时候删都行。
    public func dropBrokenMemos() throws { try voice.dropBroken() }

    /// 打开 App 时把手写的做到一半的做完：要删的删完；清单里没有、发件箱和隔离区里有的认回来（清单坏过）；清单里等着送、
    /// 发件箱里没有的补上（写到一半被杀）。来源不是这台设备的不认，文件原样留着。
    public func recoverNotes() throws {
        try finishDeletingNotes()
        let waiting = Set(try outbox.entries())
        var queued = Set<ManualNote.Key>(), found: [ManualNote] = []
        for (entry, records) in try manualRecords() {
            for r in records {
                guard let key = ManualNote.Key(r, on: platform) else { continue }
                if waiting.contains(entry) { queued.insert(key) }
                guard !(notes + found).contains(where: { $0.key == key }), var note = ManualNote(r, on: platform) else { continue }
                if !waiting.contains(entry) {
                    note.state = .quarantined
                    note.problem = "Mac 不收，原因没留下（清单坏过）"
                }
                found.append(note)
            }
        }
        if !found.isEmpty { try save(notes: (notes + found).sorted { $0.writtenMs < $1.writtenMs }) }
        for note in notes where note.state == .pending && !queued.contains(note.key) {
            try outbox.add([note.record(on: platform, capturedMs: stamp())], .manual)
        }
    }

    private func save(notes new: [ManualNote]) throws {
        try Self.write(new, to: notesURL)
        notes = new
    }

    /// 改清单里的一条；已经删了的什么都不做。
    private func update(note key: ManualNote.Key, _ change: (inout ManualNote) -> Void) throws {
        guard let i = notes.firstIndex(where: { $0.key == key }) else { return }
        var changed = notes
        change(&changed[i])
        try save(notes: changed)
    }

    /// 送一条手写的。正常返回：有了结果（Mac 收下了、放进了隔离区、已经删了），或者它更正的那一条还没送到，这一轮先不送。
    private func sendNote(_ entry: Outbox.Entry) async throws {
        let lines = try outbox.records(in: entry)
        let read = lines.first.flatMap { try? JSONDecoder().decode(CollectRecord.self, from: $0) }
        guard lines.count == 1, let r = read, let fresh = ManualNote(r, on: platform) else {
            let elsewhere = read.map { $0.isAllowed && $0.source != CollectCategory.manual.source(on: platform) } == true
            try outbox.quarantine([entry])
            refuse(.manual, entry.count, elsewhere ? "写着的来源不是这台设备，没有送，原样留着" : "这台设备上存坏了，读不出来")
            return
        }
        let key = fresh.key
        guard let device = try await uploader.deviceID else { throw SecretaryError.notPaired }
        guard FileManager.default.fileExists(atPath: entry.url.path) else { return }      // 刚才等的时候删了
        if notes.contains(where: { $0.key == key && $0.deleting == true }) { return }  // 要删、还没删完：不送，下次打开接着删
        if !notes.contains(where: { $0.key == key }) { try save(notes: (notes + [fresh]).sorted { $0.writtenMs < $1.writtenMs }) }
        guard let before = notes.first(where: { $0.key == key }) else { return }
        if let target = fresh.targetKey {
            let original = notes.first { $0.key == target }
            if original?.state == .pending { return }
            let sender = original == nil ? before.targetDevice : original?.device
            // 说不准是哪台设备送的（空着）：照送，由 Mac 认，不替它猜。
            let why = original?.state == .quarantined ? "它更正的那一条 Mac \(original?.attempted == true ? "这次" : "")没有收"
                : sender != nil && sender != device ? "它更正的那一条是以前那次配对送的，Mac 不认是这台设备的" : nil
            if let why { return try quarantine(note: key, entry, why) }
        }
        try update(note: key) {
            $0.device = !$0.attempted || $0.device == device ? device : nil
            $0.attempted = true
        }
        let receipt: BatchReceipt
        do {
            receipt = try await deliver(lines)
        } catch let error where Self.refusal(error) != nil || Self.isDenied(error) {
            // Mac 自己明确说这一次没收：回到送以前的样子。以前那次没等到回答的，照样说不准。
            try update(note: key) { ($0.attempted, $0.device) = (before.attempted, before.device) }
            guard let why = Self.refusal(error) else { throw error }
            return try quarantine(note: key, entry, why + (before.attempted ? "（以前送的那次说不准到没到，它可能已经在 Mac 上）" : ""))
        }
        misses = 0
        state.uploadedMs[CollectCategory.manual.rawValue] = now()
        if receipt.refused > 0 {
            // 你在 Mac 上删过它（或者删过那一段时间）：Mac 收到就扔，这里的也删，更正它的也是，不留一份。
            try forget([r.extID], r.kind)
            return refuse(.manual, 1, "你在 Mac 上删过，这台设备上的也删了"
                          + (asideUnread ? Self.mayRemain : ""))
        }
        // 送的时候换了一次配对：说不准是哪台设备送的，不让更正它。
        let still = (try? await uploader.deviceID) == device
        let t = now()
        var changed = notes
        if let i = changed.firstIndex(where: { $0.key == key }) {
            changed[i].state = .uploaded
            changed[i].uploadedMs = t
            changed[i].device = still ? device : nil
            changed[i].problem = nil
        }
        // Mac 已经收下了：这里存不下也照“已送到”显示，不说没送到。记录还在发件箱里的话，下一轮再对一遍，Mac 上还是一条。
        notes = changed
        do {
            try save(notes: changed)
            try outbox.remove([entry])
            try trimNotes()
        } catch {
            throw CollectError.sentNotNoted(CollectError.message(error))
        }
    }

    /// 先存清单，再挪记录：断在中间，原因已经写下了，下一轮再送一次、再挪。
    private func quarantine(note key: ManualNote.Key, _ entry: Outbox.Entry, _ why: String) throws {
        try update(note: key) {
            $0.state = .quarantined
            $0.problem = why
        }
        try outbox.quarantine([entry])
        if notes.contains(where: { $0.key == key }) { refuse(.manual, 1, why) }
    }

    /// 只留最近 `keepNotes` 条送到了的。还有更正等着送的那一条不去掉：列表上要看得到更正的是什么。
    private func trimNotes() throws {
        let done = notes.filter { $0.state == .uploaded && $0.deleting != true }
        guard done.count > Self.keepNotes else { return }
        let needed = Set(notes.filter { $0.state == .pending }.compactMap(\.targetKey))
        let drop = Set(done.prefix(done.count - Self.keepNotes).map(\.key)).subtracting(needed)
        if !drop.isEmpty { try save(notes: notes.filter { !drop.contains($0.key) }) }
    }

    // MARK: - 送

    /// 把发件箱送到 Mac，收下了才删。到访按序号凑成一批（不超过 `maxBatchBytes`）；手写的一条一个请求，照写的先后；
    /// 录音的记录也是一条一批，和别的轮着送：一条录音、一批别的、一条录音……谁也不一直挡着谁。
    ///
    /// 一条送不出去的不挡住后面的：Mac 永远收不了的（422 这类）找出是哪一条、放进隔离区；让 Mac 出错（500）的找出是哪一条、
    /// 留着下次再试，这一轮跳过它。到访的回执对不上：到访都留着，这一轮不再送，别的类照送。
    /// 连不上、没配对这些和哪一条没关系，这一轮就停在这里，下次再送。
    public func upload() async {
        guard !uploading else { return }
        uploading = true        // 在第一个 await 以前占住：问配没配对的时候又来一次，也只送一遍
        defer { uploading = false }
        // 这一轮跳过的文件（名字），和第一个出的错。
        var skipped = Set<String>(), trouble: (any Error)?
        // 没获准采集的类：这一轮不再问它。
        var denied = Set<CollectCategory>()
        if let ids = state.erasing {        // 在 Mac 上删过、上次没删干净的：先接着删，配没配对都删
            do { try eraseMemos(ids) } catch { trouble = error }
        }
        if !retired {
            do {
                try outbox.retire()
                retired = true
            } catch {
                trouble = trouble ?? CollectError.retiredStuck      // 它们不送，别的照送
            }
            retiredCount = outbox.retiredCount()
        }
        do {
            // 没配对：不送，也不算“送出去过”（之后在手机上删掉的不补 gone，Mac 那边什么都没有）。配对以后照常送。
            guard try await uploader.deviceID != nil else {
                state.uploadError = trouble.map(Self.trouble)
                return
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
                } else if others[0].category == .manual {
                    skipped.insert(others[0].name)      // 也是一条一轮只试一次
                    do {
                        try await sendNote(others[0])
                    } catch let error where Self.isDenied(error) {
                        denied.insert(.manual)
                    } catch let error where Self.isStuck(error) || !(error is SecretaryError || error is CancellationError) {
                        // Mac 收它时出错，或者这台设备上读不了、改不了它的文件：留着下次再试，后面的照送。
                        misses += 1
                        trouble = trouble ?? error
                        // Mac 那边整个坏了：剩下的手写的都留着，不一条条去撞。
                        if misses >= Self.maxMisses { skipped.formUnion(others.filter { $0.category == .manual }.map(\.name)) }
                    }
                } else {
                    var batch: [Outbox.Entry] = [], bytes = 0
                    for e in others where e.category == others[0].category {
                        if !batch.isEmpty, bytes + e.bytes > uploader.maxBatchBytes { break }
                        batch.append(e)
                        bytes += e.bytes
                    }
                    do {
                        let kept = try await send(batch)
                        skipped.formUnion(kept.names)
                        trouble = trouble ?? kept.error
                    } catch let error where Self.isDenied(error) {
                        denied.insert(batch[0].category)
                    } catch CollectError.badReceipt {
                        // 照发件箱现在的样子列：拆开送过的，留下的那个文件换了名字，也不能这一轮又送一遍。
                        skipped.formUnion(try outbox.entries().filter { $0.category == .location }.map(\.name))
                        trouble = trouble ?? CollectError.badReceipt
                    }
                }
                try? save()     // 只是计数：存不下也接着送，最后说一句
            }
            state.uploadError = trouble.map(Self.trouble)
            if !denied.isEmpty {
                let titles = CollectCategory.allCases.filter(denied.contains).map(\.title).joined(separator: "、")
                state.uploadError = ["\(titles)没有获准采集、保留，留在这台设备上，允许以后接着送。", state.uploadError].compactMap(\.self).joined(separator: " ")
            }
        } catch is CancellationError {
            return
        } catch {
            state.uploadError = Self.trouble(error)
        }
        do {
            try save()
        } catch {
            // 送的结果不受影响：不说没送到。
            let uncounted = "条数和上次送到的时间没存下，记录不受影响，不用重写：\(CollectError.message(error))"
            state.uploadError = [state.uploadError, uncounted].compactMap(\.self).joined(separator: " ")
        }
    }

    /// 送几个文件的到访。返回留在发件箱里、这一轮不再送的文件和原因。
    private func send(_ batch: [Outbox.Entry]) async throws -> (names: [String], error: (any Error)?) {
        var names: [String] = [], first: (any Error)?
        var ready: [(entry: Outbox.Entry, lines: [Data])] = []
        for entry in batch {
            let lines = try outbox.records(in: entry)
            guard let records = try? lines.map({ try JSONDecoder().decode(CollectRecord.self, from: $0) }) else {
                try outbox.quarantine([entry])
                refuse(entry.category, entry.count, "这台设备上存坏了，读不出来")
                continue
            }
            guard records.allSatisfy(\.isAllowed) else {
                // 旧版的定位点还没挪开（`Outbox.retire` 没成）：一条都不送，留着。
                names.append(entry.name)
                first = first ?? CollectError.retiredStuck
                continue
            }
            ready.append((entry, lines))
        }
        if ready.count > 1 {
            do {
                _ = try await deliver(ready.flatMap(\.lines))
                misses = 0
                for r in ready { try finish(r.entry, []) }
                return (names, first)
            } catch let error where Self.refusal(error) != nil || Self.isStuck(error) {
                if Self.isStuck(error) { misses += 1 }
            }
        }
        // 这一批里有不行的：一个文件一个文件地送，里面再对半拆。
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
            _ = try await deliver(Array(lines))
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

    /// 送一批，送记录的都走这里。回执把这一批每一条的下落都说清了才算数：条数正好，三样都不是负的，加起来正好是这么多条。
    /// 对不上的抛 `badReceipt`：说不准 Mac 收没收下、删没删过，这台设备上的都不动，下次再送。
    private func deliver(_ records: [Data]) async throws -> BatchReceipt {
        let receipt = try await uploader.upload(records), count = records.count
        // 先看每一样都不超过剩下的，再减：多大的数都不会溢出。
        guard receipt.records == count, (0...count).contains(receipt.new), (0...count - receipt.new).contains(receipt.same),
              receipt.refused == count - receipt.new - receipt.same else { throw CollectError.badReceipt }
        return receipt
    }

    /// Mac 永远收不了（重试也没用）的说法；别的错是 nil。只认加密层里面 Mac 自己答的。
    private static func refusal(_ error: any Error) -> String? {
        if case SecretaryError.api(status: let status, code: _, detail: let detail) = error, [400, 413, 422].contains(status) { detail } else { nil }
    }

    /// 这一批没送成，拆小了可能送得成；拆到一条（一块）还不行，就留着、这一轮跳过，下一轮再试：
    /// - Mac 收的时候自己出了错（里面的 5xx）：可能是哪一条惹的，也可能是 Mac 整个坏了；
    /// - 外层说正文太大（413）：外层没加密，谁都能伪造，不能凭它说 Mac 收不了。一条、一块本来就装得进外层的 1 MiB。
    private static func isStuck(_ error: any Error) -> Bool {
        switch error {
        case SecretaryError.api(status: 500..., code: _, detail: _), SecretaryError.appBug(status: 413): true
        default: false
        }
    }

    /// 这个来源没有权限，和哪一条没关系。送记录、传文件时说的是采集、保留（什么都没存）；问删没删时说的是查看。
    private static func isDenied(_ error: any Error) -> Bool {
        if case SecretaryError.api(status: 403, code: "not_authorized", detail: _) = error { true } else { false }
    }

    /// 传一块时 Mac 看不懂这个请求：多半是 App 和 Mac 的版本不一样，不是录音的毛病。留着，这一轮跳过，下一轮再试。
    private static func isMalformed(_ error: any Error) -> Bool {
        if case SecretaryError.api(status: 400, code: _, detail: _) = error { true } else { false }
    }

    /// 就是这一条录音的事：Mac 收它时出错、看不懂、重传了还说没有它的文件、手机上读不出它的文件、清单里没有它。
    private static func isAboutOneRecording(_ error: any Error) -> Bool {
        if case SecretaryError.missingBlobs = error { return true }
        return isStuck(error) || isMalformed(error) || !(error is SecretaryError)
    }

    /// 这一轮有没送成的，界面上怎么说。
    private static func trouble(_ error: any Error) -> String {
        switch error {
        case SecretaryError.appBug(status: 413): "有一条单独送也被说太大（外层 413），留在这台设备上，下次再送。"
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
            refuse(.voice, entry.count, "这台设备上存坏了，读不出来")
            return
        }
        guard decoded.allSatisfy(\.isAllowed) else {
            try outbox.quarantine([entry])
            refuse(.voice, entry.count, "不是口述备忘的记录，不送")
            return
        }
        // 送可能比打开时的找回还早：旧版记着删过的先删；认不出是哪些，录音一段都不送。“手机上删了”那种里面没有录音，照送。
        if decoded.contains(where: { $0.gone != true }) { try eraseOld() }
        // Mac 上彻底删过、这里还没删干净的：不再送，下一轮接着删。
        if decoded.contains(where: { $0.gone != true && gone.contains($0.extID) }) { return }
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
            var receipt: BatchReceipt
            do {
                receipt = try await deliver(records)
            } catch SecretaryError.missingBlobs(let missing) {
                // 文件 Mac 那边没了（传完超过 24 小时才送记录，或者本人删过）：重传，再送一次。
                guard try await sendFiles(missing) else { return }
                receipt = try await deliver(records)
            }
            misses = 0
            let erased = receipt.refused > 0 ? decoded.filter { $0.gone != true }.map(\.extID) : []
            if !erased.isEmpty {
                // 你在 Mac 上彻底删过它（或者删过那一段时间）：Mac 收到就扔，手机上的录音、记录、那一行也删。
                try eraseMemos(erased)
                return refuse(.voice, erased.count, "你在 Mac 上删过，手机上的也删了" + (memosUnread ? Self.mayRemain : ""))
            }
            do {
                try finish(entry, [])
                try delivered(decoded, at: now())
            } catch {
                throw CollectError.sentNotNoted(CollectError.message(error))
            }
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
    /// 录的时候钟往回拨过，结束会比开始还早（Mac 不收这样的）：结束改成开始加上录了多久。
    /// `attempted`：这个编号以前可能送过（找回来的，说不准）。做完（成不成都算）这个编号就不再算“在写”。
    @discardableResult
    public func addVoiceMemo(id: String, file: URL, startMs: Int, endMs: Int, durationS: Double? = nil,
                             stop: VoiceMemo.Stop = .user, continues: String? = nil, attempted: Bool = false) throws -> VoiceMemo {
        defer { voice.writing.remove(id) }
        let target = voice.fileURL(id)
        if file != target { try FileManager.default.moveItem(at: file, to: target) }
        try FileManager.default.setAttributes([.protectionKey: Outbox.protection], ofItemAtPath: target.path)
        let (sha, size) = try VoiceStore.fingerprint(target)
        guard size > 0 else {
            try FileManager.default.removeItem(at: target)
            throw CollectError.emptyRecording
        }
        let duration = durationS ?? VoiceStore.duration(target)
        var memo = VoiceMemo(id: id, startMs: startMs, endMs: endMs >= startMs ? endMs : startMs + Int((duration * 1000).rounded()),
                             durationS: duration, tzOffsetMin: tzOffsetMin(atMs: startMs, in: timeZone()), sha256: sha, size: size,
                             stop: stop, continues: continues)
        memo.attempted = attempted
        memos.append(memo)
        try voice.save(memos)
        try add([memo.record(capturedMs: stamp())], .voice)
        try? save()         // 只差计数没存下：录音、清单、记录都在了
        return memo
    }

    /// 删一条，照确认框里说的办。`shown`：点开框那一刻的样子，框里的字是照它写的（`VoiceMemo.deletingText`）。
    /// - 框里写“删的只是列表里这一行”（那时已经传到 Mac 了）：只去掉这一行，Mac 上的不动。
    /// - 框里写“不再传”：手机上的文件和记录都删掉；记录送出去过的补一条 `gone`，框开着的时候传完了也一样。
    ///   `gone` 只叫 Mac 不再列出它，原件还在 Mac 上；换了一次配对，Mac 不认这句话，它进隔离区，写着为什么。
    /// 返回 true：框开着的时候已经传到 Mac 了，手机上的删了，要告诉 Mac 的那一条在发件箱里（界面说一句 `VoiceMemo.retiredText`）。
    @discardableResult
    public func deleteVoiceMemo(_ shown: VoiceMemo) throws -> Bool {
        guard !gone.contains(shown.id) else { return false }        // 删过了，或者 Mac 上刚彻底删了
        let now = memos.firstIndex { $0.id == shown.id }
        if now == nil { try purgeAside(memos: [shown.id]) }         // 这一行还在的，`unlist` 里去
        if shown.rowOnly {
            if now != nil { try unlist(shown.id) }
            return false
        }
        guard let now else {
            // 框开着的时候传完了，这一行又被后来传完的挤出了最近的 `keepUploaded` 条：手机上什么都没有了，告诉 Mac 就行。
            try addGone(shown)
            try? save()     // 只是计数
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
        try? save()         // 只是计数
    }

    /// 告诉 Mac 手机上删了这一条。
    private func addGone(_ memo: VoiceMemo) throws {
        try add([CollectRecord(.voice, kind: "voice.memo", extID: memo.id, tEventMs: memo.startMs, tCapturedMs: stamp(), gone: true,
                               payload: [:])], .voice)
    }

    /// 清单里去掉这一行，它的文件先删（已经传到 Mac 的本来没有文件；断在 `delivered` 中间的还有）：
    /// 不然下次打开 App 会把文件当成没收尾的录音找回来。坏了放在旁边的清单里认得出是它的也去掉。
    private func unlist(_ id: String) throws {
        try removeFile(id)
        try purgeAside(memos: [id])
        let rest = memos.filter { $0.id != id }
        try voice.save(rest)
        memos = rest
        gone.insert(id)
    }

    private func removeFile(_ id: String) throws {
        let file = voice.fileURL(id)
        if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
    }

    /// 这些备忘在 Mac 上彻底删过（送记录时 Mac 答“拒收”，或者问到的）：录音页那一行、手机上的录音文件（没收尾的也算）、发件箱和隔离区里的记录都删，
    /// 坏了放在旁边的清单里认得出是它们的也去掉（`purgeAside`）；别的录音的一样不动。
    /// 不补 gone：Mac 上已经删了。先记下要删的是哪几条（`CollectState.erasing`），都删干净了才划掉：几样都试一遍，有一样没删掉就抛
    /// `eraseStuck`，下一轮、下次打开接着删，在那以前文件不会被当成没收尾的录音找回来。重复调没关系，列表里已经没有它也照样查一遍文件。
    func eraseMemos(_ ids: [String]) throws {
        ids.forEach(gone.insert)
        memos.removeAll { ids.contains($0.id) }
        var failure: (any Error)?
        func attempt(_ work: () throws -> Void) {
            do { try work() } catch { failure = failure ?? error }
        }
        state.erasing = Set(state.erasing ?? []).union(ids).sorted()
        attempt { try save() }
        for url in ids.flatMap({ [voice.fileURL($0), voice.recordingURL($0)] }) where FileManager.default.fileExists(atPath: url.path) {
            attempt { try FileManager.default.removeItem(at: url) }
        }
        attempt {
            for (entry, its) in try voiceEntries() where !its.isEmpty && its.allSatisfy(ids.contains) {
                try FileManager.default.removeItem(at: entry.url)
            }
        }
        attempt { try purgeAside(memos: Set(ids)) }
        attempt { try voice.save(memos) }
        if let failure { throw CollectError.eraseStuck(CollectError.message(failure)) }
        let left = Set(state.erasing ?? []).subtracting(ids)
        state.erasing = left.isEmpty ? nil : left.sorted()
        try? save()         // 没存下的话下次再删一遍，什么都不会多删
    }

    /// 旧版在 Mac 上彻底删了、没来得及从手机上删干净的录音（`cache.json` 的 `erasedMemos`，里面只有录音的编号）：照编号一模一样的删。
    /// 只删录音，手写的、到访碰巧是同一个编号也不动。`cache.json` 本身不动；里面另有一份 `erased`，是删过的消息、对话，不看。
    /// 找回录音（`recoverVoice`）、送录音（`sendVoice`）都先过这里：不然没删干净的会被当成没收尾的找回来，或者又传到 Mac 上。
    /// 没有这个文件、里面没有这一样，就是没有要删的。文件在、却读不了或者坏了就抛错：不知道哪些是删过的，录音都不动、不找回、不送。
    /// 旧版遇到坏的会改名成 `cache.broken.json`，再从空的开始，没删干净的编号可能只在那一份里。它还在就照坏了的办，
    /// 不管新的 `cache.json` 在不在、完不完好；只看它在不在，不读、不照它删，等你核对好、移出去。
    /// 没删干净的不抛：编号已经记下（`CollectState.erasing`），不找回、不送，下一轮接着删，别的录音照常。
    private func eraseOld() throws {
        guard !oldErased else { return }
        struct Old: Decodable {
            enum Key: CodingKey { case erasedMemos }
            let erasedMemos: [String]
            init(from decoder: Decoder) throws {
                let fields = try decoder.container(keyedBy: Key.self)
                erasedMemos = fields.contains(.erasedMemos) ? try fields.decode([String].self, forKey: .erasedMemos) : []
            }
        }
        let aside: [URL], data: Data?, ids: [String]
        do { aside = try JSONFile.brokenCopies(cacheURL) } catch { throw CollectError.oldUnread(CollectError.message(error)) }
        guard aside.isEmpty else { throw CollectError.oldBroken }
        do { data = try JSONFile.read(cacheURL) } catch { throw CollectError.oldUnread(CollectError.message(error)) }
        do { ids = try data.map { try JSONDecoder().decode(Old.self, from: $0) }?.erasedMemos ?? [] } catch { throw CollectError.oldBroken }
        guard !ids.isEmpty else { oldErased = true; return }
        // 有一处这时看不了也先挡住所有已知编号，不能在随后的找回中恢复。看得到的先删，下次再来一遍。
        ids.forEach(gone.insert)
        let files = try? voice.audioFiles().map(\.id), queued = try? voiceEntries().flatMap(\.ids)
        let here = Set(ids).intersection(memos.map(\.id) + (files ?? []) + (queued ?? []))
        if !here.isEmpty { try? eraseMemos(here.sorted()) }
        let cleared = (try? purgeAside(memos: Set(ids))) != nil     // 只剩在坏了的清单里的
        oldErased = files != nil && queued != nil && cleared
    }

    /// 还没被 Mac 收下、也不在删的录音文件（可以放）。
    public func voiceFile(_ id: String) -> URL? {
        guard !gone.contains(id), let memo = memos.first(where: { $0.id == id }), memo.state != .uploaded, memo.deleting != true else { return nil }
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
            let chunk = BlobChunk(source: CollectCategory.voice.source(), offset: offset, size: memo.size, mime: VoiceMemo.mime, data: data)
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
            } catch SecretaryError.api(status: 422, code: "hash_mismatch", detail: _) {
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
        try? save()         // 只是计数和那一句话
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

    /// 打开 App 时把上次做到一半的做完，找回没收尾的录音（App 被划掉、崩了、被系统杀掉，或者存进清单前就没了）。
    /// 旧版记着删过的先删；认不出是哪些就抛错，什么都不动（`eraseOld`）。然后：
    /// 标着“正在删”的删完；认回清单里丢了的（`relist`）；已经传到 Mac、文件还没删的（断在 `delivered` 中间）删掉文件；
    /// `voice/` 里不在清单里的录音文件收进清单、照传，时长从文件里算，停下的原因记“找回的”；
    /// 清单里待传、文件还在、但发件箱里没有它的记录的，补上记录。0 字节的文件删掉。
    /// 录音器正在写的（`voice.writing`）跳过：什么时候调都不会收走正在录的文件。删掉了的不找回：在 Mac 上删过、上次没删干净的先接着删；
    /// 发件箱里有“手机上删了”、文件却还在的（清单坏过，“正在删”的记号没了），把文件删掉。
    /// 一个文件出错不挡别的：出错的记下来，接着做下一个。
    @discardableResult
    public func recoverVoice() throws -> VoiceRecovery {
        try eraseOld()
        var result = VoiceRecovery()
        if let ids = state.erasing {
            do { try eraseMemos(ids) } catch { result.undeleted.append(CollectError.message(error)) }
        }
        for memo in memos where memo.deleting == true {
            do { try finishDeleting(memo) } catch { result.undeleted.append(CollectError.message(error)) }
        }
        do {
            result.found = try relist()
        } catch {
            result.failed.append("清单：\(CollectError.message(error))")
        }
        let deleted = Set(try voiceRecords().flatMap(\.records).filter { $0.gone == true }.map(\.extID))
        for file in try voice.audioFiles() where !voice.writing.contains(file.id) && !gone.contains(file.id) {
            let listed = file.unfinished ? nil : memos.first { $0.id == file.id }
            if let listed, listed.state != .uploaded { continue }       // 在等着传的、Mac 不收的：文件该在
            do {
                if listed != nil || (!file.unfinished && deleted.contains(file.id)) {       // 清单说已经传到 Mac 了，或者你删过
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
                // 改过名的存进过清单，送没送过说不准；没收尾的一定没送过。
                try addVoiceMemo(id: id, file: file.url, startMs: (attributes[.creationDate] as! Date).ms,
                                 endMs: (attributes[.modificationDate] as! Date).ms, stop: .recovered, attempted: !file.unfinished)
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
        try? save()         // 只是计数
        return result
    }

    /// 记录要送出去了：之后在手机上删掉，要补一条 gone。
    private func markAttempted(_ records: [CollectRecord]) {
        let ids = Set(records.filter { $0.kind == "voice.memo" && $0.gone != true }.map(\.extID))
        for i in memos.indices where ids.contains(memos[i].id) { memos[i].attempted = true }
    }

    /// Mac 收下了这一批。先存清单（`uploaded`），再删录音文件：断在中间，清单说已经传到了，剩下的文件下次打开 App 时删
    /// （`recoverVoice`）。最后只留最近 `keepUploaded` 条已经传到 Mac 的：文件还没删掉的不去掉，不然它会被当成没存过的找回来；
    /// 有旧版转写文字的也不去掉，可能只剩这一份。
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
        let drop = Set(done.prefix(done.count - VoiceStore.keepUploaded).filter { !$0.holdsOldText }.map(\.id))
        memos.removeAll { drop.contains($0.id) && !FileManager.default.fileExists(atPath: voice.fileURL($0.id).path) }
        try voice.save(memos)
    }

    // MARK: - 在 Mac 上彻底删过的

    /// 问 Mac：送去的（和说不准到没到的）里，哪几条你在 Mac 上彻底删了；删了的，这台设备上还留着的也删，更正它的也是。
    /// 只问这台设备清单上有的编号，一次最多 `maxAsked` 条；没送出去过的不问。
    ///
    /// Mac 明确答“删了”、又正好是这次问的种类和编号，才动。别的回答、没问成，什么都说明不了：什么都不动，界面上说一句没问成
    /// （`CollectStatus.unchecked`）。和送记录是两回事：问不成不挡着送。没配对时不问。
    public func checkErased() async {
        guard !checking else { return }
        checking = true
        defer { checking = false }
        var kinds: [(kind: String, category: CollectCategory)] = [(ManualNote.Kind.note.rawValue, .manual),
                                                                  (ManualNote.Kind.correction.rawValue, .manual)]
        if platform == .iphone { kinds.append(("voice.memo", .voice)) }
        var device: String?, stopped: (any Error)?, problems: [CollectCategory: String] = [:]
        do { device = try await uploader.deviceID } catch { stopped = error }
        guard device != nil || stopped != nil else {
            unchecked = [:]
            return
        }
        for (kind, category) in kinds where problems[category] == nil {
            let ids = sent(kind)
            guard !ids.isEmpty else { continue }
            do {
                if let stopped { throw stopped }
                for start in stride(from: 0, to: ids.count, by: Self.maxAsked) {
                    try Task.checkCancellation()
                    let asked = Array(ids[start..<min(start + Self.maxAsked, ids.count)])
                    let answer = try await uploader.erased(kind: kind, among: asked)
                    guard try await uploader.deviceID == device else { return }     // 等的时候换了配对：不算，下次再问
                    let erased = Set(answer).intersection(asked)
                    if !erased.isEmpty { try forget(erased, kind) }
                }
            } catch is CancellationError {
                return
            } catch let error as CollectError {
                problems[category] = error.message      // 问到了，没删干净：别的照问
            } catch let error where Self.isDenied(error) {
                // 只看“查看”（`uploads.erased`）：送得到不等于问得到，采集、保留收回了也照样问得到。
                problems[category] = "没问成 Mac 上有没有彻底删过送去的\(category.title)：没有允许这台设备“查看”（access）\(category.source(on: platform))。"
                    + "在 Mac 上允许以后才问得到，设备编号在设置里；采集、保留是另外两项。这台设备上的先留着。"
            } catch {
                stopped = error
                problems[category] = "没问成 Mac 上有没有彻底删过送去的\(category.title)：\(CollectError.message(error))这台设备上的先留着。"
            }
        }
        unchecked = problems
    }

    /// 这一种里要问的：送到了的、说不准到没到的。正在删的不问。编号不是小写 UUID 的（旧版的）Mac 不答，也不问。
    private func sent(_ kind: String) -> [String] {
        var ids: [String]
        if let manual = ManualNote.Kind(rawValue: kind) {
            let rows = notes.filter { $0.deleting != true }
            ids = rows.filter { $0.kind == manual && $0.reached }.map(\.id)
            // 更正还留着、它更正的那一条已经不在列表里了：那一条也问，它删了，更正也该删。
            if manual == .note { ids += rows.compactMap(\.targetKey).filter { target in !notes.contains { $0.key == target } }.map(\.id) }
        } else {
            ids = memos.filter { ($0.state == .uploaded || $0.attempted) && $0.deleting != true }.map(\.id)
        }
        var seen = Set<String>()
        return ids.filter { UUID(uuidString: $0)?.uuidString.lowercased() == $0 && seen.insert($0).inserted }
    }

    /// Mac 上彻底删过的、这一种里的这几条，这台设备上的也删；别的种类里编号一样的不动。
    /// 没删干净抛 `eraseStuck`：手写的那一行写着“正在删”，录音的编号记着，下次接着删。
    private func forget(_ ids: Set<String>, _ kind: String) throws {
        if kind == "voice.memo" { return try eraseMemos(ids.sorted()) }
        guard let manual = ManualNote.Kind(rawValue: kind) else { return }
        do { try erase(notes: ids, manual) } catch { throw CollectError.eraseStuck(CollectError.message(error)) }
    }

    // MARK: - 状态

    /// 给界面看的。
    public func status() async -> CollectStatus {
        let auth: [CollectCategory: CollectAuth] = [
            .location: await sources.location?.authorization() ?? .unavailable,
            .voice: await sources.microphone?.authorization() ?? .unavailable,
            .manual: .allowed,      // 你自己写的，不用问系统
        ]
        var device: String?, paired = true
        do {
            device = try await uploader.deviceID
            paired = device != nil
        } catch {}      // 钥匙读不出来：不是没配对，原因在 `uploadError` 里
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
        return CollectStatus(reading: reading, categories: categories, visitsOn: state.visitsOn == true,
                             quarantined: refused.reduce(0) { $0 + $1.count }, uploadError: state.uploadError, refused: state.refused,
                             memos: memos.reversed(), notes: notes.reversed(), paired: paired, device: device, retired: retiredCount,
                             broken: state.broken ?? [], notesAside: Self.hasCopy(notesURL), memosAside: Self.hasCopy(voice.listURL),
                             erasing: state.erasing?.count ?? 0, unchecked: unchecked)
    }

    // MARK: - 存

    private func add(_ records: [CollectRecord], _ category: CollectCategory) throws {
        guard !records.isEmpty else { return }
        try outbox.add(records, category)
        state.recorded[category.rawValue, default: 0] += records.count
    }

    private func save() throws {
        try writeState(state, stateURL)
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

/// 开关和计数。旧版在这个文件里还有健康、运动的书签：读的时候跳过，下次存就没了（那些数据不再读，书签没有用）。
struct CollectState: Codable {
    /// 到访：你打开了没有。没打开过是 nil，和关着一样：系统以前给过权限也不算。
    var visitsOn: Bool?
    /// 记录里用过的最大的“读到的时间”。
    var lastCapturedMs: Int?
    /// 每类写进发件箱多少条（装好以后一共）。
    var recorded: [String: Int] = [:]
    /// 每类最后一次送到 Mac 的时间。
    var uploadedMs: [String: Int] = [:]
    /// 每类最后一次记的错。
    var errors: [String: String] = [:]
    var uploadError: String?
    var refused: String?
    /// 打开时发现坏了、改名放到一边的文件，还没跟你说过。存下来：多半是系统在后台叫醒 App 时发现的，那时没人看。
    var broken: [String]?
    /// 在 Mac 上彻底删过、手机上还没删干净的录音的编号（`Collector.eraseMemos`）。和录音的清单分开存：那份存不下、坏了，也不会忘。
    var erasing: [String]?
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
    /// 到访的开关。
    public var visitsOn = false
    /// 隔离区里几条。
    public var quarantined = 0
    /// 上一轮送的错；一轮都送成了就清掉。
    public var uploadError: String?
    /// 最近一次 Mac 不收的是什么、为什么。不随送成了别的清掉。
    public var refused: String?
    /// 口述备忘，新的在前。
    public var memos: [VoiceMemo] = []
    /// 手写的，新的在前。
    public var notes: [ManualNote] = []
    /// 和 Mac 配好对了没有：没配对时记下的留在这台设备上，配对以后才送。
    public var paired = true
    /// 现在的设备编号；没配对、钥匙读不出来是 nil。
    public var device: String?
    /// 旧版留在发件箱、隔离区里，不送也不删的有几条。`collect/` 里旧版的两个文件没有条数，不算在里面（`FileStore.leftovers`）。
    public var retired = 0
    /// 打开时发现坏了、改名放到一边的文件：界面说一句（看完调 `CollectHub.dismissBroken`）。
    public var broken: [String] = []
    /// 坏了放在旁边的手写清单还在：里面可能有列表里已经没有的话，也可能有你在 Mac 上彻底删过的。
    public var notesAside = false
    /// 同上，录音的清单：里面没有录音，旧版的可能有转写的文字，也可能还有删过的。没核实过，删录音时也不整份删。
    public var memosAside = false
    /// 在 Mac 上彻底删过、手机上还没删干净的录音有几段。
    public var erasing = 0
    /// 上一次没问成 Mac 上有没有彻底删过，每类一句，写着为什么；问成了、没有送过的就没有。不等于没删过。
    public var unchecked: [CollectCategory: String] = [:]

    public static let empty = CollectStatus(reading: .notYet, categories: [:])

    public var pending: Int { categories.values.reduce(0) { $0 + $1.pending } }

    /// 这台设备上还有没有没送到 Mac 的，一句话（设置页那一行）。真的读过、两处都是 0，才说“都送到 Mac 了”。
    public var summary: String {
        switch reading {
        case .notYet: return "还没读"
        case .failed(let why): return "读不出还剩多少：\(why)"
        case .done:
            let left = [(pending, "条没送"), (quarantined, "条 Mac 不收")].filter { $0.0 > 0 }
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
}
