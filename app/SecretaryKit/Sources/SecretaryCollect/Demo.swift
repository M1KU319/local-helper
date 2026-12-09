import Foundation
import SecretaryCore

extension CollectHub {
    /// 演示和截图：假的数据源（编的数据）、假的 Mac。健康、位置、运动已允许，日历没问过。
    public static func demo(root: URL) throws -> CollectHub {
        let now = Clock.nowMs, hour = 3_600_000
        let heart = (0..<120).map {
            FakeHealth.quantity("HKQuantityTypeIdentifierHeartRate", Double(58 + $0 % 17), unit: "count/min", atMs: now - $0 * 600_000)
        }
        let steps = (0..<48).map {
            FakeHealth.quantity("HKQuantityTypeIdentifierStepCount", Double(200 + $0 * 13 % 900), unit: "count", atMs: now - $0 * hour)
        }
        let sleep = (0..<6).map { FakeHealth.sleep(stage: 3 + $0 % 3, fromMs: now - (30 - $0) * hour, toMs: now - (29 - $0) * hour) }
        let health = FakeHealth(types: ["HKQuantityTypeIdentifierHeartRate", "HKQuantityTypeIdentifierStepCount", Mapping.sleep],
                                samples: heart + steps + sleep)
        let motion = FakeMotion(activities: (0..<24).map {
            MotionActivity(startMs: now - $0 * hour, confidence: 2, walking: $0 % 3 == 0, automotive: $0 % 5 == 0)
        })
        let location = FakeLocation()
        // 编的点：苹果园区附近（模拟器默认的位置），不是谁的家或公司。
        location.send(.points((0..<40).map {
            LocationPoint(tMs: now - (40 - $0) * 15_000, lat: 37.3349 + Double($0) * 0.0001, lon: -122.0090, accuracyM: 5)
        }))
        location.send(.visit(Visit(arrivalMs: now - 5 * hour, departureMs: now - 3 * hour, lat: 37.3349, lon: -122.0090, accuracyM: 30)))
        let sources = Collector.Sources(health: health, location: location, motion: motion, calendar: FakeCalendar(auth: .notAsked))
        return CollectHub(collector: try Collector(root: root, sources: sources, uploader: FakeMac()))
    }
}
