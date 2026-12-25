import Foundation
import SecretaryCore

// 假的数据源：测试和演示用，数据全是编的。

/// 假的健康库：每种类型一串变化（加、删），书签是读到第几个变化。
public actor FakeHealth: HealthSource {
    enum Change { case add(HealthSample), delete(String) }

    public nonisolated let types: [String]
    public nonisolated let available: Bool
    /// 系统的权限框里问过的类型。
    var asked: Set<String>
    /// 下一次查权限时出错。
    var authBroken = false
    var log: [String: [Change]] = [:]
    /// 下一次读时手机锁着。
    var locked = false
    /// 转不了的样本：和真的库一样，一页里有一个，整页都读不出来。
    var unreadable: Set<String> = []
    struct Unreadable: Error {}
    public private(set) var reads = 0
    /// 问了几次权限（录音页刷新时不该问）。
    public private(set) var authCalls = 0

    /// `asked` 不给就是全都问过了。
    public init(types: [String], available: Bool = true, asked: Set<String>? = nil, samples: [HealthSample] = []) {
        self.types = types
        self.available = available
        self.asked = asked ?? Set(types)
        for s in samples { log[s.type, default: []].append(.add(s)) }
    }

    public func breakAuth(_ on: Bool) { authBroken = on }
    /// 在系统设置里还原了隐私设置：都变成没问过。
    public func forgetAuth() { asked = [] }
    public func lock(_ on: Bool) { locked = on }
    public func garble(_ uuids: Set<String>) { unreadable = uuids }

    public func add(_ samples: [HealthSample]) {
        for s in samples { log[s.type, default: []].append(.add(s)) }
    }

    public func delete(_ uuid: String, type: String) {
        log[type, default: []].append(.delete(uuid))
    }

    public func asked(_ types: [String]) throws -> Bool {
        authCalls += 1
        if authBroken { throw CollectError.healthAuthUnknown }
        return asked.isSuperset(of: types)
    }

    /// 权限页没答完就关掉：还是没问过。
    var dismisses = false
    public func dismissRequests(_ on: Bool) { dismisses = on }
    public func requestAuthorization() { if !dismisses { asked = Set(types) } }

    public func read(_ type: String, after anchor: Data?, limit: Int) async throws -> HealthPage {
        try await HealthReading.page(limit: limit, unreadable: { $0 is Unreadable }, read: { try page(type, after: anchor, limit: $0) },
                                     skip: { _ in
            let from = anchor.map { Int(String(decoding: $0, as: UTF8.self))! } ?? 0
            guard case .add(let s) = log[type]![from] else { throw Unreadable() }
            return HealthPage(samples: [], deleted: [], anchor: Data(String(from + 1).utf8), done: false,
                              bad: [HealthPage.Bad(uuid: s.uuid, type: type, reason: "读不懂它")])
        })
    }

    private func page(_ type: String, after anchor: Data?, limit: Int) throws -> HealthPage {
        if locked { throw CollectError.locked }
        reads += 1
        let changes = log[type] ?? []
        let from = anchor.map { Int(String(decoding: $0, as: UTF8.self))! } ?? 0
        let page = changes[from..<min(from + limit, changes.count)]
        var samples: [HealthSample] = [], deleted: [String] = []
        for c in page {
            switch c {
            case .add(let s) where unreadable.contains(s.uuid): throw Unreadable()
            case .add(let s): samples.append(s)
            case .delete(let id): deleted.append(id)
            }
        }
        return HealthPage(samples: samples, deleted: deleted, anchor: Data(String(from + page.count).utf8),
                          done: page.count < limit)
    }

    /// 一个编的样本，字段的形状和 HealthKitReporter 给的一样。
    public static func quantity(_ type: String, _ value: Double, unit: String, atMs: Int, uuid: String = UUID().uuidString) -> HealthSample {
        HealthSample(uuid: uuid, type: type, startMs: atMs, endMs: atMs, fields: [
            "uuid": .string(uuid), "identifier": .string(type),
            "startTimestamp": .number(Double(atMs) / 1000), "endTimestamp": .number(Double(atMs) / 1000),
            "sourceRevision": ["source": ["name": "Apple Watch", "bundleIdentifier": "com.apple.health.example"],
                               "systemVersion": "27.1"],
            "harmonized": ["value": .number(value), "unit": .string(unit)],
        ])
    }

    public static func sleep(stage: Int, fromMs: Int, toMs: Int, uuid: String = UUID().uuidString) -> HealthSample {
        HealthSample(uuid: uuid, type: Mapping.sleep, startMs: fromMs, endMs: toMs, fields: [
            "uuid": .string(uuid), "identifier": .string(Mapping.sleep),
            "startTimestamp": .number(Double(fromMs) / 1000), "endTimestamp": .number(Double(toMs) / 1000),
            "harmonized": ["value": .number(Double(stage)), "description": "HKCategoryValueSleepAnalysis", "detail": "Asleep core"],
        ])
    }
}

/// 假的定位：测试往里推点和到访。
public actor FakeLocation: LocationSource {
    public nonisolated let events: AsyncStream<LocationEvent>
    nonisolated let continuation: AsyncStream<LocationEvent>.Continuation
    var auth: CollectAuth
    public private(set) var started = false

    public init(auth: CollectAuth = .allowed) {
        (events, continuation) = AsyncStream.makeStream()
        self.auth = auth
    }

    public func authorization() -> CollectAuth { auth }
    public func requestAuthorization() { if auth == .notAsked { auth = .allowed } }
    public func start() { started = auth == .allowed || auth == .whileUsing }

    public nonisolated func send(_ event: LocationEvent) {
        continuation.yield(event)
    }
}

/// 假的运动记录：和 Core Motion 一样，查一段时间时把那时正在进行的一段也带上。
public actor FakeMotion: MotionSource {
    var auth: CollectAuth
    var all: [MotionActivity] = []

    public init(auth: CollectAuth = .allowed, activities: [MotionActivity] = []) {
        self.auth = auth
        all = activities
    }

    public func add(_ activities: [MotionActivity]) { all += activities }
    public func authorization() -> CollectAuth { auth }
    public func requestAuthorization() { if auth == .notAsked { auth = .allowed } }

    public func activities(fromMs: Int, toMs: Int) -> [MotionActivity] {
        let sorted = all.sorted { $0.startMs < $1.startMs }
        let ongoing = sorted.last { $0.startMs < fromMs }
        return (ongoing.map { [$0] } ?? []) + sorted.filter { $0.startMs >= fromMs && $0.startMs <= toMs }
    }
}

/// 假的日历。
public actor FakeCalendar: CalendarSource {
    var auth: CollectAuth
    var items: [String: CalendarItem] = [:]

    public init(auth: CollectAuth = .allowed) { self.auth = auth }

    /// 系统一个日历都不给（账户正在重新登录）。
    var hidden = false
    public func hide(_ on: Bool) { hidden = on }
    /// 每次扫到最后、交出结果以前先做的事（仿“扫到一半又变了”）。
    var onScan: @Sendable () async -> Void = {}
    func beforeAnswer(_ work: @escaping @Sendable () async -> Void) { onScan = work }

    public func put(_ item: CalendarItem) { items[item.extID] = item }
    public func remove(_ extID: String) { items[extID] = nil }
    public func clear() { items = [:] }
    public func authorization() -> CollectAuth { auth }
    public func requestAuthorization() { if auth == .notAsked { auth = .allowed } }

    public func events(fromMs: Int, toMs: Int) async throws -> [CalendarItem] {
        if hidden { throw CollectError.noCalendars }
        let found = items.values.filter { $0.startMs >= fromMs && $0.startMs <= toMs }.sorted { $0.startMs < $1.startMs }
        await onScan()
        return found
    }

    /// `external` 是服务器给的编号，不写就是编号自己。`editable`：订阅的日历是 false。
    public static func event(_ id: String, _ title: String, atMs: Int, minutes: Int = 60, place: String = "", calendar: String = "工作",
                             external: String? = nil, editable: Bool = true) -> CalendarItem {
        CalendarItem(extID: id, startMs: atMs, endMs: atMs + minutes * 60_000, tzOffsetMin: 0, calendarID: calendar, editable: editable,
                     externalID: external ?? id,
                     payload: ["title": .string(title), "place": .string(place), "note": "", "calendar": .string(calendar)])
    }
}

/// 假的麦克风权限。
public actor FakeMicrophone: MicrophoneSource {
    var auth: CollectAuth

    public init(auth: CollectAuth = .allowed) { self.auth = auth }

    public func authorization() -> CollectAuth { auth }

    public func requestAuthorization() -> Bool {
        if auth == .notAsked { auth = .allowed }
        return auth == .allowed
    }
}
