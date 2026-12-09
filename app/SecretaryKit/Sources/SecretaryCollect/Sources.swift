import Foundation
import SecretaryCore

/// 一类数据的权限。
public enum CollectAuth: String, Codable, Sendable, Hashable {
    /// 还没问过。
    case notAsked
    case allowed
    case denied
    /// 位置：只在用 App 时（锁屏、在后台时记不到）。
    case whileUsing
    /// 健康：问过了。iOS 不告诉 App 读权限是允许还是拒绝，拒绝的类型读出来是空的。
    case asked
    /// 这台设备没有（比如模拟器没有运动数据）。
    case unavailable

    public var text: String {
        switch self {
        case .notAsked: "没问过"
        case .allowed: "允许"
        case .denied: "拒绝"
        case .whileUsing: "只在用 App 时"
        case .asked: "问过了"
        case .unavailable: "这台设备没有"
        }
    }
}

// MARK: - 健康

/// 健康数据（HealthKit）。真的是 `HealthKitSource`，测试用 `FakeHealth`。
public protocol HealthSource: Sendable {
    /// 要读的全部类型（HealthKit 的类型编号，比如 `HKQuantityTypeIdentifierHeartRate`）。
    var types: [String] { get }
    func authorization() async -> CollectAuth
    func requestAuthorization() async throws
    /// 从书签往后读一页：新增的样本、删掉的样本、新书签。`anchor` 为 nil 从头读（全部历史）。
    func read(_ type: String, after anchor: Data?, limit: Int) async throws -> HealthPage
}

/// 一个样本：HealthKitReporter 把 HealthKit 的样本转成的 JSON（`fields`，原样放进记录）。
public struct HealthSample: Sendable, Hashable {
    public var uuid: String
    /// HealthKit 的类型编号。
    public var type: String
    public var startMs: Int
    public var endMs: Int
    public var fields: JSONValue

    public init(uuid: String, type: String, startMs: Int, endMs: Int, fields: JSONValue) {
        self.uuid = uuid
        self.type = type
        self.startMs = startMs
        self.endMs = endMs
        self.fields = fields
    }
}

public struct HealthPage: Sendable {
    public var samples: [HealthSample]
    /// 删掉的样本的 UUID。
    public var deleted: [String]
    public var anchor: Data
    /// 读完了（这一页没装满）。
    public var done: Bool

    public init(samples: [HealthSample], deleted: [String], anchor: Data, done: Bool) {
        self.samples = samples
        self.deleted = deleted
        self.anchor = anchor
        self.done = done
    }
}

// MARK: - 位置

/// 位置（Core Location）：系统往里推，App 不去拉。真的是 `CoreLocationSource`，测试用 `FakeLocation`。
public protocol LocationSource: Sendable {
    func authorization() async -> CollectAuth
    func requestAuthorization() async
    /// 有权限就开始：到访、显著变化、移动时的连续点。点和到访从 `events` 出来，按发生的顺序。
    func start() async
    var events: AsyncStream<LocationEvent> { get }
}

public enum LocationEvent: Sendable, Hashable {
    case points([LocationPoint])
    case visit(Visit)
}

/// 一个定位点。系统标成无效的（精度是负数）不写。
public struct LocationPoint: Codable, Sendable, Hashable {
    public var tMs: Int
    public var lat: Double
    public var lon: Double
    public var accuracyM: Double
    public var altitude: Double?
    public var verticalAccuracyM: Double?
    public var speed: Double?
    public var speedAccuracy: Double?
    public var course: Double?
    public var courseAccuracy: Double?
    public var floor: Int?
    /// 系统说这个点是软件模拟的（模拟器、调试）。
    public var simulated: Bool?

    public init(tMs: Int, lat: Double, lon: Double, accuracyM: Double, altitude: Double? = nil, verticalAccuracyM: Double? = nil,
                speed: Double? = nil, speedAccuracy: Double? = nil, course: Double? = nil, courseAccuracy: Double? = nil,
                floor: Int? = nil, simulated: Bool? = nil) {
        self.tMs = tMs
        self.lat = lat
        self.lon = lon
        self.accuracyM = accuracyM
        self.altitude = altitude
        self.verticalAccuracyM = verticalAccuracyM
        self.speed = speed
        self.speedAccuracy = speedAccuracy
        self.course = course
        self.courseAccuracy = courseAccuracy
        self.floor = floor
        self.simulated = simulated
    }

    enum CodingKeys: String, CodingKey {
        case lat, lon, altitude, speed, course, floor, simulated
        case tMs = "t_ms"
        case accuracyM = "accuracy_m"
        case verticalAccuracyM = "vertical_accuracy_m"
        case speedAccuracy = "speed_accuracy"
        case courseAccuracy = "course_accuracy"
    }
}

/// 一次到访。刚到时只有到达时间，走了以后系统再报一次，带上离开时间。
public struct Visit: Sendable, Hashable {
    public var arrivalMs: Int?
    public var departureMs: Int?
    public var lat: Double
    public var lon: Double
    public var accuracyM: Double

    public init(arrivalMs: Int?, departureMs: Int?, lat: Double, lon: Double, accuracyM: Double) {
        self.arrivalMs = arrivalMs
        self.departureMs = departureMs
        self.lat = lat
        self.lon = lon
        self.accuracyM = accuracyM
    }
}

// MARK: - 运动

/// 运动状态（Core Motion）：系统只留最近 7 天。真的是 `CoreMotionSource`，测试用 `FakeMotion`。
public protocol MotionSource: Sendable {
    func authorization() async -> CollectAuth
    func requestAuthorization() async throws
    func activities(fromMs: Int, toMs: Int) async throws -> [MotionActivity]
}

/// 一段运动状态：从 `startMs` 起，到下一段开始为止。几个状态可以同时为真（比如在车里停着）。
public struct MotionActivity: Sendable, Hashable {
    public var startMs: Int
    /// 0 低、1 中、2 高。
    public var confidence: Int
    public var stationary, walking, running, automotive, cycling, unknown: Bool

    public init(startMs: Int, confidence: Int, stationary: Bool = false, walking: Bool = false, running: Bool = false,
                automotive: Bool = false, cycling: Bool = false, unknown: Bool = false) {
        self.startMs = startMs
        self.confidence = confidence
        self.stationary = stationary
        self.walking = walking
        self.running = running
        self.automotive = automotive
        self.cycling = cycling
        self.unknown = unknown
    }
}

// MARK: - 日历

/// 日历（EventKit）：系统不给“变了什么”，App 每次全扫一遍，和上次的比。真的是 `EventKitSource`，测试用 `FakeCalendar`。
public protocol CalendarSource: Sendable {
    func authorization() async -> CollectAuth
    func requestAuthorization() async throws
    /// 这段时间里的全部日程（重复的日程每次一条）。
    func events(fromMs: Int, toMs: Int) async throws -> [CalendarItem]
}

public struct CalendarItem: Sendable, Hashable {
    /// 不重复的日程：日程的编号；重复的：编号 + `|` + 这一次原定的开始时间。
    public var extID: String
    public var startMs: Int
    public var endMs: Int
    public var tzOffsetMin: Int?
    /// `title`、`place`、`note`、`calendar` 和日程的其余字段。
    public var payload: JSONValue

    public init(extID: String, startMs: Int, endMs: Int, tzOffsetMin: Int? = nil, payload: JSONValue) {
        self.extID = extID
        self.startMs = startMs
        self.endMs = endMs
        self.tzOffsetMin = tzOffsetMin
        self.payload = payload
    }
}
