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

        public init(health: (any HealthSource)? = nil, location: (any LocationSource)? = nil,
                    motion: (any MotionSource)? = nil, calendar: (any CalendarSource)? = nil) {
            self.health = health
            self.location = location
            self.motion = motion
            self.calendar = calendar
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

    /// `root`：App 的数据目录（`FileStore.directory`）。
    public init(root: URL, sources: Sources, uploader: any BatchUploader,
                now: @escaping @Sendable () -> Int = { Clock.nowMs }, timeZone: TimeZone = .current) throws {
        outbox = try Outbox(root: root)
        let dir = root.appending(path: "collect", directoryHint: .isDirectory)
        try Outbox.makeDirectory(dir)
        stateURL = dir.appending(path: "state.json")
        calendarURL = dir.appending(path: "calendar.json")
        trackURL = dir.appending(path: "track.jsonl")
        self.sources = sources
        self.uploader = uploader
        self.now = now
        self.timeZone = timeZone
        state = try Self.load(CollectState.self, from: stateURL) ?? CollectState()
        seen = try Self.load([String: CalendarSeen].self, from: calendarURL) ?? [:]
        let points = try Self.journal(trackURL)
        trackFirstMs = points.first?.tMs
        trackLastMs = points.last?.tMs
        trackCount = points.count
    }

    /// 删掉采集的全部文件（演示、截图时从头开始）。
    public static func erase(root: URL) throws {
        for name in ["outbox", "outbox-quarantine", "collect"] {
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

    static func journal(_ url: URL) throws -> [LocationPoint] {
        guard FileManager.default.fileExists(atPath: url.path) else { return [] }
        return try Data(contentsOf: url).split(separator: 0x0A).map { try JSONDecoder().decode(LocationPoint.self, from: Data($0)) }
    }

    // MARK: - 送

    /// 把发件箱送到 Mac：按序号凑成一批（不超过 `maxBatchBytes`），一批一个请求，收下了才删。
    /// Mac 拒收（422）的挪到隔离区；别的错（连不上、没配对、Mac 还没有这个接口）留着下次再送。
    public func upload() async {
        guard !uploading else { return }
        uploading = true
        defer { uploading = false }
        do {
            try sealTrack()
            while true {
                try Task.checkCancellation()
                let all = try outbox.entries()
                guard !all.isEmpty else { break }
                var batch: [Outbox.Entry] = [], bytes = 0
                for e in all {
                    if !batch.isEmpty, bytes + e.bytes > uploader.maxBatchBytes { break }
                    batch.append(e)
                    bytes += e.bytes
                }
                let records = try batch.flatMap { try outbox.records(in: $0) }
                do {
                    _ = try await uploader.upload(records)
                    try outbox.remove(batch)
                    let t = now()
                    for c in Set(batch.map(\.category)) { state.uploadedMs[c.rawValue] = t }
                    state.uploadError = nil
                } catch SecretaryError.api(status: 422, code: _, detail: let detail, turn: _) {
                    try outbox.quarantine(batch)
                    state.uploadError = "Mac 不收 \(records.count) 条，放进了隔离区：\(detail)"
                }
                try save()
            }
        } catch is CancellationError {
        } catch {
            state.uploadError = SecretaryError.message(error)
            try? save()
        }
    }

    // MARK: - 权限、状态

    public func request(_ category: CollectCategory) async throws {
        switch category {
        case .health: try await sources.health?.requestAuthorization()
        case .location: await sources.location?.requestAuthorization()
        case .motion: try await sources.motion?.requestAuthorization()
        case .calendar: try await sources.calendar?.requestAuthorization()
        }
    }

    public func authorization(_ category: CollectCategory) async -> CollectAuth {
        switch category {
        case .health: await sources.health?.authorization() ?? .unavailable
        case .location: await sources.location?.authorization() ?? .unavailable
        case .motion: await sources.motion?.authorization() ?? .unavailable
        case .calendar: await sources.calendar?.authorization() ?? .unavailable
        }
    }

    public func status() async -> CollectStatus {
        let pending = (try? outbox.entries()) ?? []
        var categories: [CollectCategory: CategoryStatus] = [:]
        for c in CollectCategory.allCases {
            categories[c] = CategoryStatus(auth: await authorization(c), recorded: state.recorded[c.rawValue] ?? 0,
                                           pending: pending.filter { $0.category == c }.reduce(0) { $0 + $1.count },
                                           uploadedMs: state.uploadedMs[c.rawValue], error: state.errors[c.rawValue])
        }
        return CollectStatus(categories: categories, trackPoints: trackCount,
                             quarantined: ((try? outbox.quarantined()) ?? []).reduce(0) { $0 + $1.count },
                             uploadError: state.uploadError)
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

    public static let empty = CollectStatus(categories: [:], trackPoints: 0, quarantined: 0, uploadError: nil)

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
