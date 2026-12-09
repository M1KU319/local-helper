#if os(iOS)
import CoreLocation
import Foundation

/// 位置：到访、显著变化、移动时的连续点。要“始终”权限，锁屏、在后台也记。
///
/// 连续点用 `CLLocationUpdate.liveUpdates`：人不动时系统自动暂停，动起来自动接上；
/// 拿着 `CLBackgroundActivitySession` 在后台也收得到，App 被系统杀掉后有新位置时系统在后台重新打开 App。
/// 到访和显著变化（约 500 米）用 `CLLocationManager`，它们也会在 App 没开时叫醒 App。
public final class CoreLocationSource: NSObject, LocationSource, CLLocationManagerDelegate, @unchecked Sendable {
    public let events: AsyncStream<LocationEvent>
    let continuation: AsyncStream<LocationEvent>.Continuation
    // 下面这些只在主线程上用。
    let manager: CLLocationManager
    var session: CLBackgroundActivitySession?
    var live: Task<Void, Never>?
    var answered: CheckedContinuation<Void, Never>?

    @MainActor
    public override init() {
        (events, continuation) = AsyncStream.makeStream()
        manager = CLLocationManager()
        super.init()
        manager.delegate = self
    }

    public func authorization() async -> CollectAuth {
        await MainActor.run { Self.auth(manager.authorizationStatus) }
    }

    static func auth(_ status: CLAuthorizationStatus) -> CollectAuth {
        switch status {
        case .notDetermined: .notAsked
        case .authorizedAlways: .allowed
        case .authorizedWhenInUse: .whileUsing
        default: .denied
        }
    }

    /// 弹系统的框，等用户答完。iOS 先给“使用 App 时”，过一阵系统再问要不要改成“始终”。
    public func requestAuthorization() async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            Task { @MainActor in
                guard manager.authorizationStatus == .notDetermined else { return c.resume() }
                answered = c
                manager.requestAlwaysAuthorization()
            }
        }
    }

    public func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        MainActor.assumeIsolated {
            guard status != .notDetermined else { return }
            answered?.resume()
            answered = nil
        }
    }

    /// 有权限就开始。重复调没关系。
    public func start() async {
        await MainActor.run {
            guard [.authorizedAlways, .authorizedWhenInUse].contains(manager.authorizationStatus), live == nil else { return }
            manager.allowsBackgroundLocationUpdates = true
            manager.pausesLocationUpdatesAutomatically = true
            manager.startMonitoringVisits()
            manager.startMonitoringSignificantLocationChanges()
            session = CLBackgroundActivitySession()
            let continuation = continuation
            live = Task.detached {
                do {
                    for try await update in CLLocationUpdate.liveUpdates() {
                        if let location = update.location {
                            continuation.yield(.points([Self.point(location)]))
                        }
                    }
                } catch {
                    print("连续定位停了：\(error.localizedDescription)")
                }
            }
        }
    }

    public func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        continuation.yield(.points(locations.map(Self.point)))
    }

    public func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        continuation.yield(.visit(Visit(
            arrivalMs: visit.arrivalDate == .distantPast ? nil : visit.arrivalDate.ms,
            departureMs: visit.departureDate == .distantFuture ? nil : visit.departureDate.ms,
            lat: visit.coordinate.latitude, lon: visit.coordinate.longitude, accuracyM: visit.horizontalAccuracy)))
    }

    public func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
        print("定位出错：\(error.localizedDescription)")
    }

    /// 系统标成无效的值（精度是负数）不写。
    static func point(_ l: CLLocation) -> LocationPoint {
        LocationPoint(tMs: l.timestamp.ms, lat: l.coordinate.latitude, lon: l.coordinate.longitude,
                      accuracyM: l.horizontalAccuracy,
                      altitude: l.verticalAccuracy >= 0 ? l.altitude : nil,
                      verticalAccuracyM: l.verticalAccuracy >= 0 ? l.verticalAccuracy : nil,
                      speed: l.speedAccuracy >= 0 ? l.speed : nil,
                      speedAccuracy: l.speedAccuracy >= 0 ? l.speedAccuracy : nil,
                      course: l.courseAccuracy >= 0 ? l.course : nil,
                      courseAccuracy: l.courseAccuracy >= 0 ? l.courseAccuracy : nil,
                      floor: l.floor?.level,
                      simulated: l.sourceInformation?.isSimulatedBySoftware == true ? true : nil)
    }
}
#endif
