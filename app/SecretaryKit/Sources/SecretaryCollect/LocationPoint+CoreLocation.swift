import CoreLocation
import Foundation

extension LocationPoint {
    /// 系统给的一个点。系统标成无效的值（精度是负数）不写。iPhone 和 Mac 上都能编译，好在 Mac 上测试、出样例。
    init(_ l: CLLocation) {
        self.init(tMs: l.timestamp.ms, lat: l.coordinate.latitude, lon: l.coordinate.longitude,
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
