import Foundation
import SecretaryCore

/// 系统权限。
public enum CollectAuth: String, Codable, Sendable, Hashable {
    /// 还没问过。
    case notAsked
    case allowed
    case denied
    /// 位置：只在用 App 时（锁屏、在后台时记不到）。
    case whileUsing
    /// 这台设备没有（Mac 版不记到访、不录音）。
    case unavailable

    public var text: String {
        switch self {
        case .notAsked: "没问过"
        case .allowed: "允许"
        case .denied: "拒绝"
        case .whileUsing: "只在用 App 时"
        case .unavailable: "这台设备没有"
        }
    }
}

/// 到访（Core Location 的 Visits）：系统往里推，App 不去拉，也不要连续的定位点。真的是 `CoreLocationSource`，测试用 `FakeLocation`。
public protocol LocationSource: Sendable {
    func authorization() async -> CollectAuth
    func requestAuthorization() async
    /// 有权限就开始盯到访。重复调没关系。
    func start() async
    /// 停下：系统不再盯，也不再为它叫醒 App。没开始过也能调（旧版在系统里登记过的一起撤掉）。
    func stop() async
    /// 一次次到访，按发生的顺序。
    var events: AsyncStream<Visit> { get }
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
