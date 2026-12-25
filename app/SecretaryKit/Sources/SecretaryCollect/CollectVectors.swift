import CoreLocation
import Foundation
import SecretaryCore

/// 采集记录的样例（`tests/vectors/collect-swift.json`，`make vectors` 生成）：编的数据从假数据源进来，
/// 走 App 真的那条路（拼记录 → 发件箱 → 凑成一批），把假 Mac 收到的每一行原样写下来。
/// Python 那边拿它测收件，两边对格式的理解不会走样。时刻、编号、时区都固定，同样的代码每次生成的字节一样。
///
/// 健康样本的字段照 HealthKitReporter 4.1.1 的 Codable 编码手写（它只在 iPhone 上编译）；日历先拆成 `EventFacts`，
/// 定位点由 `CLLocation` 转来，和 iPhone 上同一段代码。地点是伦敦的公共地标。
public enum CollectVectors {
    static let tz = TimeZone(identifier: "Europe/London")!
    /// 2026-07-14 12:00 UTC（伦敦夏令时 13:00）。
    static let capturedMs = 1_784_030_400_000
    static let hour = 3_600_000

    static let heartRate = "HKQuantityTypeIdentifierHeartRate"
    static let headache = "HKCategoryTypeIdentifierHeadache"

    public static func make() async throws -> Data {
        let root = FileManager.default.temporaryDirectory.appending(path: "lh-collect-vectors-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }

        let health = FakeHealth(types: [heartRate, headache, Mapping.sleep, Mapping.workout, Mapping.route], samples: samples)
        await health.delete(uuid(6), type: heartRate)
        let calendar = FakeCalendar()
        for e in events { await calendar.put(CalendarItem(e, in: tz)) }
        let motion = FakeMotion(activities: [
            MotionActivity(startMs: 1_784_013_300_000, confidence: 2, walking: true),
            MotionActivity(startMs: 1_784_014_800_000, confidence: 1, stationary: true, automotive: true),
        ])
        let mac = FakeMac()
        let c = try Collector(root: root, sources: .init(health: health, location: FakeLocation(), motion: motion, calendar: calendar),
                              uploader: mac, now: { capturedMs }, timeZone: { tz })

        await c.collect(.health)
        // 锻炼路线后来在手机上删了：每一段各送一条 gone。
        await health.delete(uuid(5), type: Mapping.route)
        await c.collect(.health)
        // 大英博物馆：到了，后来离开了（同一个 ext_id 的两版）。
        let museum = (lat: 51.51939, lon: -0.12697)
        _ = await c.record(.visit(Visit(arrivalMs: 1_784_016_000_000, departureMs: nil, lat: museum.lat, lon: museum.lon, accuracyM: 35)))
        _ = await c.record(.points(trafalgar.compactMap(LocationPoint.init)))
        await c.collect(.location)
        _ = await c.record(.visit(Visit(arrivalMs: 1_784_016_000_000, departureMs: 1_784_025_000_000, lat: museum.lat, lon: museum.lon,
                                        accuracyM: 35)))
        await c.collect(.motion)
        await c.collect(.calendar)
        await c.upload()

        let lines = await mac.received
        let cases = try lines.map { line -> Case in
            let r = try JSONDecoder().decode(CollectRecord.self, from: line)
            return Case(name: name(r), line: String(decoding: line, as: UTF8.self))
        }
        let file = File(about: about, timeZone: tz.identifier, capturedMs: capturedMs, cases: cases,
                        uploadBody: String(decoding: BatchBody.json(lines), as: UTF8.self))
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return try e.encode(file) + Data([0x0A])
    }

    static let about = """
        App 拼出来的采集记录（docs/protocol.md 第 3、4 节），每种各几条。cases[].line 是一条记录的原文（App 发出去的字节），\
        upload_body 是这些记录合成一批时 POST /v1/batches 的正文。数据全是编的，地点是伦敦的公共地标。\
        由 app/ 的 make vectors 生成，不要手改。
        """

    struct File: Encodable {
        var about: String
        var timeZone: String
        var capturedMs: Int
        var cases: [Case]
        var uploadBody: String

        enum CodingKeys: String, CodingKey {
            case about, cases
            case timeZone = "time_zone"
            case capturedMs = "captured_ms"
            case uploadBody = "upload_body"
        }
    }

    struct Case: Encodable {
        var name: String
        var line: String
    }

    static func name(_ r: CollectRecord) -> String {
        let type = r.payload["type"]?.string.map { " \($0)" } ?? ""
        if r.gone == true {
            return "\(r.kind)\(type)：来源那边删了（gone）" + (r.kind == "health.route" ? "，路线的每一段各一条" : "")
        }
        switch r.kind {
        case "health.sample": return "\(r.kind)\(type)：" + (r.payload["unit"] == nil ? "类别型" : "数量型")
        case "location.visit": return "\(r.kind)：" + (r.tEventEndMs == nil ? "到了" : "离开了（同一个 ext_id 的第二版）")
        case "calendar.event":
            if r.payload["all_day"] == .bool(true) { return "\(r.kind)：全天" + (r.payload["recurrence"] == nil ? "" : "，重复日程的一次") }
            return "\(r.kind)：" + (r.payload["recurrence"] == nil ? "普通" : "重复日程的一次")
        default: return "\(r.kind)\(type)"
        }
    }

    static func uuid(_ n: Int) -> String {
        String(format: "1F2E3D4C-5B6A-4798-8A9B-%012d", n)
    }

    // MARK: - 编的数据

    static let watch: JSONValue = [
        "name": "Apple Watch", "manufacturer": "Apple Inc.", "model": "Watch", "hardwareVersion": "Watch7,3",
        "softwareVersion": "12.1",
    ]

    static func source(_ name: String, _ bundle: String, product: String) -> JSONValue {
        ["source": ["name": .string(name), "bundleIdentifier": .string(bundle)], "version": "12.1",
         "productType": .string(product), "systemVersion": "12.1.0",
         "operatingSystem": ["majorVersion": 12, "minorVersion": 1, "patchVersion": 0]]
    }

    /// HealthKitReporter 的一个样本：公共的几项加 `harmonized`。
    static func sample(_ n: Int, _ type: String, fromMs: Int, toMs: Int, harmonized: JSONValue,
                       extra: [String: JSONValue] = [:]) -> HealthSample {
        var f: [String: JSONValue] = [
            "uuid": .string(uuid(n)), "identifier": .string(type),
            "startTimestamp": .number(Double(fromMs) / 1000), "endTimestamp": .number(Double(toMs) / 1000),
            "device": watch, "sourceRevision": source("编的手表", "com.apple.health.5B6A4798", product: "Watch7,3"),
            "harmonized": harmonized,
        ]
        f.merge(extra) { $1 }
        return HealthSample(uuid: uuid(n), type: type, startMs: fromMs, endMs: toMs, fields: .object(f))
    }

    static var samples: [HealthSample] {
        let run = (from: 1_784_007_900_000, to: 1_784_010_600_000)
        // 海德公园里跑的几步（锻炼路线）。
        let route: [JSONValue] = (0..<5).map { i in
            ["latitude": .number(51.50729 + Double(i) * 0.00009), "longitude": .number(-0.16570 + Double(i) * 0.00012),
             "altitude": 28, "course": 42, "courseAccuracy": 8, "horizontalAccuracy": 4, "verticalAccuracy": 3,
             "speed": 2.9, "speedAccuracy": 0.4, "timestamp": .number(Double(run.from) / 1000 + Double(i))]
        }
        return [
            sample(1, heartRate, fromMs: 1_784_014_200_000, toMs: 1_784_014_200_000,
                   harmonized: ["value": 64, "unit": "count/min",
                                "metadata": ["HKMetadataKeyHeartRateMotionContext": 1]]),
            sample(2, headache, fromMs: 1_783_951_200_000, toMs: 1_783_956_600_000,
                   harmonized: ["value": 2, "description": "HKCategoryValueSeverity", "detail": "Mild"]),
            sample(3, Mapping.sleep, fromMs: 1_783_984_200_000, toMs: 1_783_989_600_000,
                   harmonized: ["value": 3, "description": "HKCategoryValueSleepAnalysis", "detail": "Asleep core"]),
            sample(4, Mapping.workout, fromMs: run.from, toMs: run.to,
                   harmonized: ["value": 37, "description": "Running", "totalEnergyBurned": 412, "totalEnergyBurnedUnit": "kcal",
                                "totalDistance": 7210, "totalDistanceUnit": "m", "totalSwimmingStrokeCountUnit": "count",
                                "totalFlightsClimbedUnit": "count", "metadata": ["HKIndoorWorkout": false]],
                   extra: ["duration": 2580, "workoutEvents": []]),
            sample(5, Mapping.route, fromMs: run.from, toMs: run.to,
                   harmonized: ["count": 1, "routes": [["locations": .array(route), "done": true]]]),
        ]
    }

    /// 特拉法加广场往海军部拱门走的几步，每秒一个点。
    static var trafalgar: [CLLocation] {
        (0..<5).map { i in
            CLLocation(coordinate: CLLocationCoordinate2D(latitude: 51.50809 - Double(i) * 0.00003, longitude: -0.12804 - Double(i) * 0.00002),
                       altitude: 21, horizontalAccuracy: 5, verticalAccuracy: 4, course: 220, courseAccuracy: 10,
                       speed: 1.4, speedAccuracy: 0.5, timestamp: Date(ms: 1_784_013_300_000 + i * 1000))
        }
    }

    static var events: [EventFacts] {
        let organizer = EventFacts.Person(name: "编的：小王", url: "mailto:xiaowang@example.org", status: 2, role: 3, type: 1, isMe: false)
        let me = EventFacts.Person(name: "编的：我", url: "mailto:me@example.org", status: 2, role: 1, type: 1, isMe: true)
        return [
            // 普通的：在大英图书馆对方案，有参与人和提前 15 分钟的提醒。
            EventFacts(itemID: "7C1D2E3F-0000-4000-8000-000000000001", recurring: false, detached: false,
                       occurrenceMs: 1_784_106_000_000, startMs: 1_784_106_000_000, endMs: 1_784_109_600_000,
                       title: "编的：和小王对方案", place: "大英图书馆", note: "带上第二版", calendar: "工作",
                       calendarID: "C0FFEE00-0000-4000-8000-000000000001", account: "iCloud", editable: true, allDay: false, status: 1,
                       availability: 0, eventID: "C0FFEE00:7C1D2E3F-0001", externalID: "7c1d2e3f-ext-0001", url: nil,
                       timeZone: "Europe/London", createdMs: 1_783_900_000_000, modifiedMs: 1_783_950_000_000,
                       organizer: organizer, attendees: [organizer, me], alarms: [EventFacts.Alarm(atMs: nil, beforeS: 900)],
                       placeLat: 51.52997, placeLon: -0.12766),
            // 重复日程的一次：每周一的周会，共 10 次。
            EventFacts(itemID: "7C1D2E3F-0000-4000-8000-000000000002", recurring: true, detached: false,
                       occurrenceMs: 1_784_534_400_000, startMs: 1_784_534_400_000, endMs: 1_784_536_200_000,
                       title: "编的：周会", place: "三楼会议室", note: "", calendar: "工作",
                       calendarID: "C0FFEE00-0000-4000-8000-000000000001", account: "iCloud", editable: true, allDay: false, status: 0,
                       availability: 0, eventID: "C0FFEE00:7C1D2E3F-0002", externalID: "7c1d2e3f-ext-0002", url: nil,
                       timeZone: "Europe/London", createdMs: 1_783_000_000_000, modifiedMs: 1_783_000_000_000,
                       rules: [EventFacts.Rule(frequency: 1, interval: 1, firstWeekday: 2,
                                               weekdays: [EventFacts.Weekday(weekday: 2, week: 0)],
                                               monthDays: nil, months: nil, yearWeeks: nil, yearDays: nil, positions: nil,
                                               count: 10)]),
            // 全天的：搬家（全天的日程不带时区）。
            EventFacts(itemID: "7C1D2E3F-0000-4000-8000-000000000003", recurring: false, detached: false,
                       occurrenceMs: 1_784_329_200_000, startMs: 1_784_329_200_000, endMs: 1_784_415_599_000,
                       title: "编的：搬家", place: "", note: "", calendar: "家里",
                       calendarID: "C0FFEE00-0000-4000-8000-000000000002", account: "iCloud", editable: true, allDay: true, status: 0,
                       availability: 1, eventID: "C0FFEE00:7C1D2E3F-0003", externalID: nil, url: nil, timeZone: nil,
                       createdMs: 1_783_500_000_000, modifiedMs: 1_783_500_000_000),
            // 重复的全天日程的一次：每年的结婚纪念日，编号里是日子。
            EventFacts(itemID: "7C1D2E3F-0000-4000-8000-000000000004", recurring: true, detached: false,
                       occurrenceMs: 1_784_588_400_000, startMs: 1_784_588_400_000, endMs: 1_784_674_799_000,
                       title: "编的：结婚纪念日", place: "", note: "", calendar: "家里",
                       calendarID: "C0FFEE00-0000-4000-8000-000000000002", account: "iCloud", editable: true, allDay: true, status: 0,
                       availability: 1, eventID: "C0FFEE00:7C1D2E3F-0004", externalID: nil, url: nil, timeZone: nil,
                       createdMs: 1_783_600_000_000, modifiedMs: 1_783_600_000_000,
                       rules: [EventFacts.Rule(frequency: 3, interval: 1, firstWeekday: 2, monthDays: nil, months: nil,
                                               yearWeeks: nil, yearDays: nil, positions: nil)]),
        ]
    }
}
