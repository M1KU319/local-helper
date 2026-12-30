#if os(iOS)
import CoreLocation
import Foundation

/// 到访：只用系统的 Visits（`startMonitoringVisits`），不要连续的定位点，也不要显著变化。
/// 到了、走了各报一次，由系统自己判断；要“始终”权限，锁屏、App 没开时才报，系统会为它在后台叫醒 App。
public final class CoreLocationSource: NSObject, LocationSource, CLLocationManagerDelegate, @unchecked Sendable {
    public let events: AsyncStream<Visit>
    let continuation: AsyncStream<Visit>.Continuation
    // 下面这些只在主线程上用。
    let manager: CLLocationManager
    /// 等着用户答权限框的（点了两次就有两个）。
    var asking: [CheckedContinuation<Void, Never>] = []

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
                asking.append(c)
                manager.requestAlwaysAuthorization()
            }
        }
    }

    public func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        MainActor.assumeIsolated {
            guard status != .notDetermined else { return }
            for c in asking { c.resume() }
            asking = []
        }
    }

    /// 有权限就开始。重复调没关系。
    public func start() async {
        await MainActor.run {
            manager.stopMonitoringSignificantLocationChanges()      // 旧版登记过，换了版本系统还记着
            guard [.authorizedAlways, .authorizedWhenInUse].contains(manager.authorizationStatus) else { return }
            manager.startMonitoringVisits()
        }
    }

    public func stop() async {
        await MainActor.run {
            manager.stopMonitoringVisits()
            manager.stopMonitoringSignificantLocationChanges()
        }
    }

    public func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        guard visit.horizontalAccuracy >= 0 else { return }     // 系统拿负数当“无效”：不知道在哪儿
        continuation.yield(Visit(
            arrivalMs: visit.arrivalDate == .distantPast ? nil : visit.arrivalDate.ms,
            departureMs: visit.departureDate == .distantFuture ? nil : visit.departureDate.ms,
            lat: visit.coordinate.latitude, lon: visit.coordinate.longitude, accuracyM: visit.horizontalAccuracy))
    }

    public func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
        print("定位出错：\(error.localizedDescription)")
    }
}
#endif
