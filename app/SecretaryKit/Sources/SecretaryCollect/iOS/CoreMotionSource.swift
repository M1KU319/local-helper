#if os(iOS)
import CoreMotion
import Foundation

/// 运动状态（走、跑、骑车、坐车、静止）。系统一直在记，只留最近 7 天；App 每次被叫醒时把上次以后的取走。
public final class CoreMotionSource: MotionSource, @unchecked Sendable {
    let manager = CMMotionActivityManager()
    let queue = OperationQueue()

    public init() {}

    public func authorization() async -> CollectAuth {
        guard CMMotionActivityManager.isActivityAvailable() else { return .unavailable }
        return switch CMMotionActivityManager.authorizationStatus() {
        case .notDetermined: .notAsked
        case .authorized: .allowed
        default: .denied
        }
    }

    /// 运动没有单独的“请求权限”：第一次查的时候系统弹框。
    public func requestAuthorization() async throws {
        let now = Date()
        _ = try? await activities(fromMs: now.addingTimeInterval(-60).ms, toMs: now.ms)
    }

    public func activities(fromMs: Int, toMs: Int) async throws -> [MotionActivity] {
        try await withCheckedThrowingContinuation { c in
            manager.queryActivityStarting(from: Date(ms: fromMs), to: Date(ms: toMs), to: queue) { activities, error in
                if let error { return c.resume(throwing: error) }
                c.resume(returning: (activities ?? []).map {
                    MotionActivity(startMs: $0.startDate.ms, confidence: $0.confidence.rawValue, stationary: $0.stationary,
                                   walking: $0.walking, running: $0.running, automotive: $0.automotive,
                                   cycling: $0.cycling, unknown: $0.unknown)
                })
            }
        }
    }
}
#endif
