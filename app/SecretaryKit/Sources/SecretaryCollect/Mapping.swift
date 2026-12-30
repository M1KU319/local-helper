import Foundation
import SecretaryCore

/// 系统给的 → 记录（docs/protocol.md 第 3、4 节）。只有到访一种；口述备忘见 `VoiceMemo.record`，手写的见 `ManualNote.record`。
enum Mapping {
    /// 一次到访：`ext_id` 是到达时间。离开以后再送一版，带上离开时间。
    /// 系统不知道什么时候到的（App 开始记以前就在那儿了）：用离开时间，前面加 `d`。两个时间都没有：不知道是哪一次，nil。
    static func visit(_ v: Visit, capturedMs: Int, tz: TimeZone) -> CollectRecord? {
        guard let start = v.arrivalMs ?? v.departureMs else { return nil }
        var p: [String: JSONValue] = ["lat": .number(v.lat), "lon": .number(v.lon), "accuracy_m": .number(v.accuracyM)]
        if let a = v.arrivalMs { p["arrival_ms"] = .number(Double(a)) }
        if let d = v.departureMs { p["departure_ms"] = .number(Double(d)) }
        return CollectRecord(.location, kind: "location.visit", extID: v.arrivalMs.map(String.init) ?? "d\(start)",
                             tEventMs: start, tEventEndMs: v.arrivalMs == nil ? nil : v.departureMs,
                             tzOffsetMin: tzOffsetMin(atMs: start, in: tz), tCapturedMs: capturedMs, payload: .object(p))
    }
}
