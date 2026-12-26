import CryptoKit
import Foundation
import SecretaryCore

/// 系统给的数据 → 记录（docs/protocol.md 第 4 节的种类和字段）。
enum Mapping {
    // MARK: 健康

    static let sleep = "HKCategoryTypeIdentifierSleepAnalysis"
    static let workout = "HKWorkoutTypeIdentifier"
    static let route = "HKWorkoutRouteTypeIdentifier"
    /// 锻炼路线一条记录最多几个点（每秒一个点就是 10 分钟）。
    static let routeChunk = 600

    /// HealthKit 的类型编号 → 记录里的 `type`：`HKQuantityTypeIdentifierHeartRate` → `heart_rate`。
    static func name(_ identifier: String) -> String {
        guard let r = identifier.range(of: "Identifier") else {
            // `HKDataTypeStateOfMind` → `state_of_mind`。
            for prefix in ["HKDataType", "HK"] where identifier.hasPrefix(prefix) {
                return snake(identifier.dropFirst(prefix.count))
            }
            return snake(identifier)
        }
        let tail = identifier[r.upperBound...]
        if !tail.isEmpty { return snake(tail) }
        // `HKWorkoutTypeIdentifier` → `workout`，`HKWorkoutRouteTypeIdentifier` → `workout_route`。
        let head = identifier.range(of: "TypeIdentifier")?.lowerBound ?? r.lowerBound
        return snake(identifier[identifier.index(identifier.startIndex, offsetBy: 2)..<head])
    }

    /// `HeartRateVariabilitySDNN` → `heart_rate_variability_sdnn`，`VO2Max` → `vo2_max`，`Traditional Strength Training` → `traditional_strength_training`。
    static func snake(_ s: some StringProtocol) -> String {
        let chars = Array(s)
        var out = ""
        for (i, c) in chars.enumerated() {
            guard c.isLetter || c.isNumber else {
                if !out.isEmpty, out.last != "_" { out.append("_") }
                continue
            }
            if c.isUppercase, i > 0, !out.isEmpty, out.last != "_" {
                let prev = chars[i - 1], next = i + 1 < chars.count ? chars[i + 1] : nil
                if prev.isLowercase || prev.isNumber || (prev.isUppercase && next?.isLowercase == true) {
                    out.append("_")
                }
            }
            out.append(contentsOf: c.lowercased())
        }
        return out.hasSuffix("_") ? String(out.dropLast()) : out
    }

    static func healthKind(_ identifier: String) -> String {
        switch identifier {
        case sleep: "health.sleep"
        case workout: "health.workout"
        case route: "health.route"
        default: "health.sample"
        }
    }

    /// 睡眠阶段（`HKCategoryValueSleepAnalysis` 的值）。
    static let sleepStages = ["in_bed", "asleep", "awake", "asleep_core", "asleep_deep", "asleep_rem"]

    /// `parts`：分成几条送的样本（锻炼路线、特别长的心跳序列）的 uuid → 送过的各条的 `ext_id`。删掉它时每条各送一条 `gone`。
    static func records(_ page: HealthPage, type: String, capturedMs: Int, parts: [String: [String]]) throws -> [CollectRecord] {
        var out: [CollectRecord] = []
        for s in page.samples {
            out += try records(s, capturedMs: capturedMs)
        }
        for uuid in page.deleted {
            // HealthKit 不说删掉的样本原来是什么时候的：时间写发现删除的时间。
            var payload: [String: JSONValue] = ["type": .string(name(type)), "identifier": .string(type)]
            var ids = parts[uuid] ?? [uuid]
            if type == route {
                payload["route"] = .string(uuid)
                ids = parts[uuid] ?? []
            } else if parts[uuid] != nil {
                payload["series"] = .string(uuid)
            }
            for id in ids {
                out.append(CollectRecord(.health, kind: healthKind(type), extID: id, tEventMs: capturedMs, tCapturedMs: capturedMs,
                                         gone: true, payload: .object(payload)))
            }
        }
        return out
    }

    /// 一个样本一条记录：HealthKitReporter 给的字段原样放，另加 `type`、`value`、`unit`。
    /// 睡眠：`type` 是阶段、`value` 是分钟。锻炼：`type` 是运动种类、`value` 是分钟。锻炼路线：按 600 个点一条，点在 `samples` 里。
    static func records(_ s: HealthSample, capturedMs: Int) throws -> [CollectRecord] {
        guard case .object(var p) = s.fields else { preconditionFailure("HealthKitReporter 的样本应当是一个对象") }
        if s.detailsMissing { p["details_missing"] = true }
        let harmonized = s.fields["harmonized"]
        let end = s.endMs == s.startMs ? nil : s.endMs
        let minutes = JSONValue.number(Double(s.endMs - s.startMs) / 60_000)
        func record(_ payload: [String: JSONValue], extID: String) -> CollectRecord {
            CollectRecord(.health, kind: healthKind(s.type), extID: extID, tEventMs: s.startMs, tEventEndMs: end,
                          tCapturedMs: capturedMs, payload: .object(payload))
        }
        switch s.type {
        case sleep:
            let stage = harmonized?["value"]?.number.map(Int.init) ?? -1
            p["type"] = .string(sleepStages.indices.contains(stage) ? sleepStages[stage] : "stage_\(stage)")
            p["value"] = minutes
            p["unit"] = "min"
        case workout:
            // HealthKit 的 duration 不算暂停的时间；没有就用起止时间。
            p["type"] = .string(snake(harmonized?["description"]?.string ?? "workout"))
            p["value"] = s.fields["duration"]?.number.map { .number($0 / 60) } ?? minutes
            p["unit"] = "min"
        case route:
            guard case .object(var h) = harmonized, case .array(let routes)? = h.removeValue(forKey: "routes") else {
                preconditionFailure("锻炼路线没有 routes")
            }
            p["harmonized"] = .object(h)
            p["type"] = "workout_route"
            p["route"] = .string(s.uuid)
            let points = routes.flatMap { r -> [LocationPoint] in
                guard case .array(let locations)? = r["locations"] else { return [] }
                return locations.compactMap(routePoint)
            }
            return try stride(from: 0, to: max(points.count, 1), by: routeChunk).map { i in
                let chunk = Array(points[i..<min(i + routeChunk, points.count)])
                var q = p
                q["samples"] = try JSONValue(encoding: chunk)
                return record(q, extID: "\(s.uuid)|\(chunk.first?.tMs ?? s.startMs)")
            }
        default:
            p["type"] = .string(name(s.type))
            if let v = harmonized?["value"], case .number = v { p["value"] = v }
            if let u = harmonized?["unit"], case .string = u { p["unit"] = u }
        }
        return [record(p, extID: s.uuid)]
    }

    /// HealthKitReporter 的一个路线点 → 和 `location.track` 一样的点（同一段判断）。系统说位置无效的是 nil。
    /// 除了三样可以没有的，字段它总是写。
    static func routePoint(_ l: JSONValue) -> LocationPoint? {
        func n(_ key: String) -> Double { l[key]!.number! }
        return LocationPoint(system: Int((n("timestamp") * 1000).rounded()), lat: n("latitude"), lon: n("longitude"),
                             accuracyM: n("horizontalAccuracy"), altitude: n("altitude"), verticalAccuracyM: n("verticalAccuracy"),
                             speed: n("speed"), speedAccuracy: l["speedAccuracy"]?.number, course: n("course"),
                             courseAccuracy: l["courseAccuracy"]?.number, floor: l["floor"]?.number.map { Int($0) })
    }

    // MARK: 太大的一条

    /// 一条的 `payload` 最多多大（docs/protocol.md 第 3 节）。Mac 量的是不转义的 UTF-8 紧凑 JSON，和这里发出去的写法一样。
    static let maxPayload = 512 * 1024

    static func payloadBytes(_ r: CollectRecord) throws -> Int { try CollectRecord.encoder().encode(r.payload).count }

    /// 装得下的原样；装不下的，里面是一串点的按大小切成几条：连续定位、锻炼路线（`ext_id` 照各自第一个点的时间，和本来就分开的一样）、
    /// 心跳序列（`ext_id` 是 uuid + `|` + 从第几下开始，`payload` 里加 `series`、`from`）。别的切不了、切开了也装不下：nil。
    static func fitted(_ r: CollectRecord) throws -> [CollectRecord]? {
        guard try payloadBytes(r) > maxPayload else { return [r] }
        func with(_ list: String, _ part: ArraySlice<JSONValue>, in object: JSONValue?) -> [String: JSONValue] {
            guard case .object(var o)? = object else { return [:] }
            o[list] = .array(Array(part))
            return o
        }
        func ms(_ point: JSONValue?) -> Int? { point?["t_ms"]?.number.map { Int($0) } }
        if case .array(let points)? = r.payload["samples"] {
            return try cut(points) { _, part in
                var piece = r
                piece.payload = .object(with("samples", part, in: r.payload))
                guard let first = ms(part.first), let last = ms(part.last) else { return piece }
                if let route = r.payload["route"]?.string {
                    piece.extID = "\(route)|\(first)"
                } else {
                    piece.extID = String(first)
                    piece.tEventMs = first
                    piece.tEventEndMs = last == first ? nil : last
                }
                return piece
            }
        }
        if case .array(let beats)? = r.payload["harmonized"]?["measurements"] {
            return try cut(beats) { from, part in
                var piece = r, payload = with("harmonized", [], in: r.payload)
                payload["harmonized"] = .object(with("measurements", part, in: r.payload["harmonized"]))
                payload["series"] = .string(r.extID)
                payload["from"] = .number(Double(from))
                piece.payload = .object(payload)
                piece.extID = "\(r.extID)|\(from)"
                return piece
            }
        }
        return nil
    }

    /// 从头往后装，装满一条再装下一条：同样的点总是切成同样的几条，后面多了点也不动前面切好的。
    private static func cut(_ points: [JSONValue], _ piece: (Int, ArraySlice<JSONValue>) -> CollectRecord) throws -> [CollectRecord]? {
        let base = try payloadBytes(piece(points.count, []))
        var out: [CollectRecord] = [], start = 0, bytes = base
        for (i, p) in points.enumerated() {
            let n = try CollectRecord.encoder().encode(p).count + 1
            guard base + n <= maxPayload else { return nil }
            if i > start, bytes + n > maxPayload {
                out.append(piece(start, points[start..<i]))
                (start, bytes) = (i, base)
            }
            bytes += n
        }
        return out + [piece(start, points[start...])]
    }

    // MARK: 位置

    /// 一段连续定位：`samples` 成块（docs/protocol.md 第 4 节），`ext_id` 是第一个点的时间。
    static func track(_ points: [LocationPoint], capturedMs: Int, tz: TimeZone) throws -> CollectRecord {
        let first = points[0].tMs, last = points[points.count - 1].tMs
        return CollectRecord(.location, kind: "location.track", extID: String(first), tEventMs: first,
                             tEventEndMs: last == first ? nil : last, tzOffsetMin: tzOffsetMin(atMs: first, in: tz),
                             tCapturedMs: capturedMs, payload: ["samples": try JSONValue(encoding: points)])
    }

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

    // MARK: 运动

    static let confidence = ["low", "medium", "high"]

    /// `type` 取最具体的一个状态（车 > 骑车 > 跑 > 走 > 静止 > 不知道），`value` 是置信度；各个状态原样放。
    static func motion(_ a: MotionActivity, capturedMs: Int, tz: TimeZone) -> CollectRecord {
        let type = [("automotive", a.automotive), ("cycling", a.cycling), ("running", a.running), ("walking", a.walking),
                    ("stationary", a.stationary), ("unknown", a.unknown)].first { $0.1 }?.0 ?? "none"
        let payload: JSONValue = [
            "type": .string(type), "value": .number(Double(a.confidence)),
            "confidence": .string(confidence.indices.contains(a.confidence) ? confidence[a.confidence] : String(a.confidence)),
            "stationary": .bool(a.stationary), "walking": .bool(a.walking), "running": .bool(a.running),
            "automotive": .bool(a.automotive), "cycling": .bool(a.cycling), "unknown": .bool(a.unknown),
        ]
        return CollectRecord(.motion, kind: "motion.activity", extID: String(a.startMs), tEventMs: a.startMs,
                             tzOffsetMin: tzOffsetMin(atMs: a.startMs, in: tz), tCapturedMs: capturedMs, payload: payload)
    }

    // MARK: 日历

    static func event(_ e: CalendarItem, capturedMs: Int) -> CollectRecord {
        CollectRecord(.calendar, kind: "calendar.event", extID: e.extID, tEventMs: e.startMs,
                      tEventEndMs: e.endMs == e.startMs ? nil : e.endMs, tzOffsetMin: e.tzOffsetMin,
                      tCapturedMs: capturedMs, payload: e.payload)
    }

    static func eventGone(extID: String, startMs: Int, capturedMs: Int) -> CollectRecord {
        CollectRecord(.calendar, kind: "calendar.event", extID: extID, tEventMs: startMs, tCapturedMs: capturedMs,
                      gone: true, payload: [:])
    }

    /// 内容指纹：读到的时间不算。日历每次全扫，指纹变了才送。
    static func fingerprint(_ r: CollectRecord) throws -> String {
        var r = r
        r.tCapturedMs = 0
        return try digest(r.line())
    }

    /// 日程的名字和时间的指纹：编号全换了，照这个认出还是那一个。全天的照日子：换了时区，时刻会变。
    static func sameness(_ e: CalendarItem) throws -> String {
        let p = e.payload
        return try digest(CollectRecord.encoder().encode([p["title"], p["start_day"] ?? .number(Double(e.startMs)),
                                                          p["end_day"] ?? .number(Double(e.endMs))]))
    }

    private static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).prefix(12).map { String(format: "%02x", $0) }.joined()
    }
}
