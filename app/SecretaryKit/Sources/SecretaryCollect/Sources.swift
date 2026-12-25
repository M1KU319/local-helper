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
    /// 查的时候出错了，不知道问没问过。
    case unknown

    public var text: String {
        switch self {
        case .notAsked: "没问过"
        case .allowed: "允许"
        case .denied: "拒绝"
        case .whileUsing: "只在用 App 时"
        case .asked: "问过了"
        case .unavailable: "这台设备没有"
        case .unknown: "查不出来"
        }
    }
}

// MARK: - 健康

/// 健康数据（HealthKit）。真的是 `HealthKitSource`，测试用 `FakeHealth`。
public protocol HealthSource: Sendable {
    /// 要读的全部类型（HealthKit 的类型编号，比如 `HKQuantityTypeIdentifierHeartRate`）。
    var types: [String] { get }
    /// 这台设备有健康库。
    var available: Bool { get }
    /// 这几种类型是不是都问过权限了。iOS 只说这个，不说给没给；查不出来就抛错，不当成没问过。
    func asked(_ types: [String]) async throws -> Bool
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
    /// 里面的点（路线、心跳、心电图的电压）没查到：先送没有点的，记录里写明 `details_missing`。
    public var detailsMissing = false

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
    /// 这一页里转不了的样本：进隔离区，书签照样往后挪，不挡着别的。
    public var bad: [Bad]

    /// 转不了的一个样本：只有编号、类型和原因，不带里面的数值。
    public struct Bad: Sendable, Hashable {
        public var uuid: String
        /// HealthKit 的类型编号。
        public var type: String
        public var reason: String

        public init(uuid: String, type: String, reason: String) {
            self.uuid = uuid
            self.type = type
            self.reason = reason
        }
    }

    public init(samples: [HealthSample], deleted: [String], anchor: Data, done: Bool, bad: [Bad] = []) {
        self.samples = samples
        self.deleted = deleted
        self.anchor = anchor
        self.done = done
        self.bad = bad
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
    /// 连续定位停下了（自己会重新起，`followLive`）。
    case liveStopped(LiveStop)
}

/// 连续定位停下的一次：什么时候、为什么。
public struct LiveStop: Codable, Sendable, Hashable {
    public var atMs: Int
    public var why: String

    public init(atMs: Int, why: String) {
        self.atMs = atMs
        self.why = why
    }
}

/// 一个定位点。系统标成无效的不写（`init(system:…)`）。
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

    /// 系统给的原始数字 → 点。系统拿负数当“无效”：水平精度是负的，这个点就不在那儿，整个不要（nil）；
    /// 高度看垂直精度；速度、方向看自己和自己的精度，有一个是负的就不写。连续定位和锻炼路线都走这里。
    init?(system tMs: Int, lat: Double, lon: Double, accuracyM: Double, altitude: Double, verticalAccuracyM: Double,
          speed: Double, speedAccuracy: Double?, course: Double, courseAccuracy: Double?, floor: Int?, simulated: Bool = false) {
        guard accuracyM >= 0 else { return nil }
        let hasAltitude = verticalAccuracyM >= 0
        let hasSpeed = speed >= 0 && speedAccuracy ?? 0 >= 0, hasCourse = course >= 0 && courseAccuracy ?? 0 >= 0
        self.init(tMs: tMs, lat: lat, lon: lon, accuracyM: accuracyM,
                  altitude: hasAltitude ? altitude : nil, verticalAccuracyM: hasAltitude ? verticalAccuracyM : nil,
                  speed: hasSpeed ? speed : nil, speedAccuracy: hasSpeed ? speedAccuracy : nil,
                  course: hasCourse ? course : nil, courseAccuracy: hasCourse ? courseAccuracy : nil,
                  floor: floor, simulated: simulated ? true : nil)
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

/// 一次到访。刚到时只有到达时间，走了以后系统再报一次，带上离开时间。两个时间系统都没给的不记。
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
    /// 这段时间里的全部日程（重复的日程每次一条）。系统一个日历都没给就抛 `.noCalendars`：账户正在重新登录、数据库还没准备好
    /// 时会这样，不能当成日程全删了。
    func events(fromMs: Int, toMs: Int) async throws -> [CalendarItem]
}

public struct CalendarItem: Sendable, Hashable {
    /// 不重复的日程：日程的编号；重复的：编号 + `|` + 这一次原定的开始时间。
    public var extID: String
    public var startMs: Int
    public var endMs: Int
    public var tzOffsetMin: Int?
    /// 在哪个日历里（系统给日历的编号）。
    public var calendarID: String
    /// 他自己能不能改这个日历里的日程。订阅的、别人共享给他只让看的不能。
    public var editable: Bool
    /// 服务器给日程的编号：账户重新同步，日程的编号会全换掉，这个不变。重复的日程每次都一样。
    public var externalID: String
    /// `title`、`place`、`note`、`calendar` 和日程的其余字段。
    public var payload: JSONValue

    public init(extID: String, startMs: Int, endMs: Int, tzOffsetMin: Int? = nil, calendarID: String, editable: Bool,
                externalID: String, payload: JSONValue) {
        self.extID = extID
        self.startMs = startMs
        self.endMs = endMs
        self.tzOffsetMin = tzOffsetMin
        self.calendarID = calendarID
        self.editable = editable
        self.externalID = externalID
        self.payload = payload
    }
}
