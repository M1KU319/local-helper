import CoreLocation
import Foundation

extension LocationPoint {
    /// 系统给的一个点；系统说位置无效的是 nil。精度是 NaN 的当没给（HealthKitReporter 读路线时也这样）。
    /// iPhone 和 Mac 上都能编译，好在 Mac 上测试、出样例。
    init?(_ l: CLLocation) {
        self.init(system: l.timestamp.ms, lat: l.coordinate.latitude, lon: l.coordinate.longitude, accuracyM: l.horizontalAccuracy,
                  altitude: l.altitude, verticalAccuracyM: l.verticalAccuracy, speed: l.speed,
                  speedAccuracy: l.speedAccuracy.isNaN ? nil : l.speedAccuracy,
                  course: l.course, courseAccuracy: l.courseAccuracy.isNaN ? nil : l.courseAccuracy,
                  floor: l.floor?.level,
                  simulated: l.sourceInformation?.isSimulatedBySoftware == true)
    }
}
