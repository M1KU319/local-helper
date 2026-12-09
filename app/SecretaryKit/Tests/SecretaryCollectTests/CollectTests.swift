import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

// 采集：假的数据源（编的数据）→ 发件箱 → 假的 Mac（照 ingest.py 的规矩收）。

let hr = "HKQuantityTypeIdentifierHeartRate", steps = "HKQuantityTypeIdentifierStepCount"
let t0 = 1_765_000_000_000

final class TempDir: Sendable {
    let url = FileManager.default.temporaryDirectory.appending(path: "lh-collect-\(UUID().uuidString)")
    deinit { try? FileManager.default.removeItem(at: url) }
}

final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var ms = t0
    var now: Int { lock.withLock { ms } }
    func advance(_ d: Int) { lock.withLock { ms += d } }
}

func key(_ category: CollectCategory, _ kind: String, _ extID: String) -> FakeMac.Key {
    FakeMac.Key(source: category.source, kind: kind, extID: extID)
}

func samples(_ r: CollectRecord?) -> [JSONValue] {
    if case .array(let a)? = r?.payload["samples"] { a } else { [] }
}

struct CollectTests {
    let dir = TempDir()
    let clock = TestClock()

    func collector(_ sources: Collector.Sources, _ mac: FakeMac) throws -> Collector {
        let clock = clock
        return try Collector(root: dir.url, sources: sources, uploader: mac, now: { clock.now })
    }

    func pending(_ c: Collector) throws -> Int {
        try c.outbox.entries().reduce(0) { $0 + $1.count }
    }

    @Test func healthReadsAllHistoryThenOnlyChanges() async throws {
        let history = (0..<1234).map { FakeHealth.quantity(hr, Double(60 + $0 % 30), unit: "count/min", atMs: t0 - $0 * 60_000, uuid: "hr-\($0)") }
            + (0..<7).map { FakeHealth.quantity(steps, 100, unit: "count", atMs: t0 - $0 * 3_600_000, uuid: "st-\($0)") }
        let health = FakeHealth(types: [hr, steps], samples: history)
        let mac = FakeMac()
        let c = try collector(.init(health: health), mac)

        await c.collect(.health)
        #expect(await health.reads == 4)   // 心率三页（500、500、234），步数一页
        #expect(try pending(c) == 1241)
        await c.upload()
        #expect(try pending(c) == 0)
        #expect(await mac.current.count == 1241)
        let first = try #require(await mac.current[key(.health, "health.sample", "hr-0")])
        #expect(first.payload["type"] == "heart_rate" && first.payload["value"] == 60 && first.payload["unit"] == "count/min")
        #expect(first.tEventMs == t0 && first.tEventEndMs == nil && first.payload["sourceRevision"]?["source"]?["name"] == "Apple Watch")

        // 加 10 条、删 3 条：只送这 13 条。删掉的送一条 gone。
        await health.add((0..<10).map { FakeHealth.quantity(hr, 70, unit: "count/min", atMs: t0 + $0 * 1000, uuid: "new-\($0)") })
        for i in 0..<3 { await health.delete("hr-\(i)", type: hr) }
        await c.collect(.health)
        #expect(try pending(c) == 13)
        await c.upload()
        #expect(await mac.versionCount == 1241 + 13)
        let gone = try #require(await mac.current[key(.health, "health.sample", "hr-1")])
        #expect(gone.gone == true && gone.payload["type"] == "heart_rate")

        // 没有变化：什么都不写。
        await c.collect(.health)
        #expect(try pending(c) == 0)
        #expect(await c.status().categories[.health]?.recorded == 1254)
    }

    @Test func killedBeforeTheBookmarkMovesTheMacStillKeepsOneCopy() async throws {
        let health = FakeHealth(types: [hr], samples: (0..<300).map {
            FakeHealth.quantity(hr, 61, unit: "count/min", atMs: t0 - $0 * 60_000, uuid: "hr-\($0)")
        })
        let mac = FakeMac()
        do {
            let c = try collector(.init(health: health), mac)
            await c.collect(.health)
        }
        // 写完发件箱、还没挪书签就被杀：书签退回读之前。
        try FileManager.default.removeItem(at: dir.url.appending(path: "collect/state.json"))
        let c = try collector(.init(health: health), mac)
        await c.collect(.health)
        #expect(try pending(c) == 600)   // 发件箱里两份
        await c.upload()
        #expect(await mac.current.count == 300)
        #expect(await mac.versionCount == 300)   // Mac 上一份
    }

    @Test func outboxKeepsEverythingUntilTheMacTakesIt() async throws {
        let motion = FakeMotion(activities: (0..<50).map { MotionActivity(startMs: t0 - $0 * 60_000, confidence: 2, walking: true) })
        let mac = FakeMac()
        await mac.set(.unreachable)
        do {
            let c = try collector(.init(motion: motion), mac)
            await c.collect(.motion)
            await c.upload()
            #expect(try pending(c) == 50)
            #expect(await c.status().uploadError == "连不上家里的 Mac，稍后再试。")
        }
        // App 被杀、重开（读同一个目录）；Mac 上还没有这个接口：照样留着。
        await mac.set(.noEndpoint)
        let c = try collector(.init(motion: motion), mac)
        await c.upload()
        #expect(try pending(c) == 50)
        #expect(await c.status().uploadError == "没有这个接口。")
        await mac.set(.accept)
        clock.advance(1000)
        await c.upload()
        #expect(try pending(c) == 0)
        #expect(await mac.current.count == 50)
        let status = await c.status()
        #expect(status.categories[.motion]?.uploadedMs == t0 + 1000 && status.uploadError == nil)
    }

    @Test func noPermissionMeansNoRecordsAndNoError() async throws {
        let calendar = FakeCalendar(auth: .notAsked)
        await calendar.put(FakeCalendar.event("a", "周会", atMs: t0))
        let sources = Collector.Sources(
            health: FakeHealth(types: [hr], auth: .notAsked, samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)]),
            location: FakeLocation(auth: .denied),
            motion: FakeMotion(auth: .denied, activities: [MotionActivity(startMs: t0, confidence: 2, walking: true)]),
            calendar: calendar)
        let c = try collector(sources, FakeMac())
        await c.collectAll()
        await c.upload()
        let s = await c.status()
        #expect(s.categories.values.allSatisfy { $0.recorded == 0 && $0.error == nil && $0.pending == 0 })
        #expect(s.uploadError == nil && s.trackPoints == 0)
        #expect(s.categories[.health]?.auth == .notAsked && s.categories[.location]?.auth == .denied)
        #expect(s.categories[.motion]?.auth == .denied && s.categories[.calendar]?.auth == .notAsked)

        // 点了“允许”以后才读。
        try await c.request(.calendar)
        await c.collect(.calendar)
        #expect(try pending(c) == 1)
    }

    @Test func lockedPhoneLeavesHealthForLater() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0, uuid: "x")])
        let mac = FakeMac()
        let c = try collector(.init(health: health), mac)
        await health.lock(true)
        await c.collect(.health)
        #expect(await c.status().categories[.health]?.error == "手机锁着，健康数据要解锁后才读得到，解锁后接着读。")
        await health.lock(false)
        await c.collect(.health)
        #expect(try pending(c) == 1)
        #expect(await c.status().categories[.health]?.error == nil)
    }

    @Test func trackIsChunkedEveryTenMinutesAndSurvivesARestart() async throws {
        let mac = FakeMac()
        // 25 分钟，每秒一个点。
        let points = (0..<1500).map {
            LocationPoint(tMs: t0 + $0 * 1000, lat: 37.33 + Double($0) * 1e-5, lon: -122.0, accuracyM: 5, speed: 1.4, speedAccuracy: 0.5)
        }
        do {
            let c = try collector(.init(location: FakeLocation()), mac)
            #expect(await c.record(.points(Array(points[0..<700]))))   // 第 600 个点起装第二块：第一块进发件箱
        }
        // 被杀、重开：没装成块的 100 个点还在。
        let c = try collector(.init(location: FakeLocation()), mac)
        #expect(await c.status().trackPoints == 100)
        _ = await c.record(.points(Array(points[650..<1500])))   // 和上次重了 50 个点：不重记
        await c.upload()   // 送之前把不满 10 分钟的也装好
        let tracks = await mac.current.values.filter { $0.kind == "location.track" }.sorted { $0.tEventMs < $1.tEventMs }
        #expect(tracks.map(\.extID) == [String(t0), String(t0 + 600_000), String(t0 + 1_200_000)])
        #expect(tracks.map { samples($0).count } == [600, 600, 300])
        #expect(tracks[2].tEventEndMs == t0 + 1_499_000)
        let p = samples(tracks[0])[1]
        #expect(p["t_ms"] == .number(Double(t0 + 1000)) && p["speed"] == 1.4 && p["accuracy_m"] == 5 && p["altitude"] == nil)
        #expect(await c.status().trackPoints == 0)
    }

    @Test func aVisitIsSentAgainWhenTheDepartureIsKnown() async throws {
        let mac = FakeMac()
        let c = try collector(.init(location: FakeLocation()), mac)
        #expect(await c.record(.visit(Visit(arrivalMs: t0, departureMs: nil, lat: 37.33, lon: -122.0, accuracyM: 20))))
        await c.upload()
        _ = await c.record(.visit(Visit(arrivalMs: t0, departureMs: t0 + 3_600_000, lat: 37.33, lon: -122.0, accuracyM: 20)))
        await c.upload()
        let k = key(.location, "location.visit", String(t0))
        #expect(await mac.versions[k]?.count == 2)
        #expect(await mac.current[k]?.tEventEndMs == t0 + 3_600_000)
        #expect(await mac.current[k]?.payload["departure_ms"] == .number(Double(t0 + 3_600_000)))
    }

    @Test func motionPicksUpAfterTheLastActivity() async throws {
        let hour = 3_600_000
        let motion = FakeMotion(activities: (1...3).map { MotionActivity(startMs: t0 - $0 * hour, confidence: 1, walking: true) })
        let mac = FakeMac()
        let c = try collector(.init(motion: motion), mac)
        await c.collect(.motion)
        await c.upload()
        await motion.add([MotionActivity(startMs: t0 + hour, confidence: 2, stationary: true, automotive: true),
                          MotionActivity(startMs: t0 + 2 * hour, confidence: 0, unknown: true)])
        clock.advance(3 * hour)
        await c.collect(.motion)
        #expect(try pending(c) == 2)   // 查询带回来的“正在进行的那段”已经记过，不再记
        await c.upload()
        #expect(await mac.versionCount == 5)
        let car = try #require(await mac.current[key(.motion, "motion.activity", String(t0 + hour))])
        #expect(car.payload["type"] == "automotive" && car.payload["value"] == 2 && car.payload["confidence"] == "high")
        #expect(car.payload["stationary"] == true)
    }

    @Test func calendarSendsOnlyWhatChanged() async throws {
        let hour = 3_600_000
        let calendar = FakeCalendar()
        for (id, title, h) in [("a", "周会", 1), ("b", "看牙", 2), ("c", "交房租", 3)] {
            await calendar.put(FakeCalendar.event(id, title, atMs: t0 + h * hour))
        }
        let mac = FakeMac()
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        #expect(await mac.current.count == 3)

        await c.collect(.calendar)
        #expect(try pending(c) == 0)   // 没变：不送

        await calendar.put(FakeCalendar.event("a", "周会（改到三楼）", atMs: t0 + hour))
        await calendar.remove("b")
        await calendar.put(FakeCalendar.event("d", "编的：取快递", atMs: t0 + 5 * hour))
        await c.collect(.calendar)
        #expect(try pending(c) == 3)
        await c.upload()
        #expect(await mac.versions[key(.calendar, "calendar.event", "a")]?.count == 2)
        let gone = try #require(await mac.current[key(.calendar, "calendar.event", "b")])
        #expect(gone.gone == true && gone.tEventMs == t0 + 2 * hour)
        #expect(await mac.current[key(.calendar, "calendar.event", "d")]?.payload["title"] == "编的：取快递")

        // 删掉的又出现了：再送一版。
        await calendar.put(FakeCalendar.event("b", "看牙", atMs: t0 + 2 * hour))
        await c.collect(.calendar)
        #expect(try pending(c) == 1)
    }

    @Test func rejectedBatchesGoToQuarantineRevokedOnesStay() async throws {
        let motion = FakeMotion(activities: (0..<5).map { MotionActivity(startMs: t0 - $0 * 60_000, confidence: 2, running: true) })
        let mac = FakeMac()
        let c = try collector(.init(motion: motion), mac)
        await c.collect(.motion)
        await mac.set(.revoked)
        await c.upload()
        #expect(try pending(c) == 5)
        #expect(await c.status().uploadError == "被 Mac 拒了，这台设备可能已被吊销。")

        await mac.set(.reject)
        await c.upload()
        #expect(try pending(c) == 0)
        let s = await c.status()
        #expect(s.quarantined == 5 && s.uploadError == "Mac 不收 5 条，放进了隔离区：第 1 行：kind 不合法")

        await mac.set(.accept)
        await motion.add([MotionActivity(startMs: t0 + 60_000, confidence: 2, walking: true)])
        clock.advance(120_000)
        await c.collect(.motion)
        await c.upload()
        #expect(await mac.current.count == 1)
        #expect(await c.status().quarantined == 5)
    }

    @Test func batchesStayUnderTheSizeLimit() async throws {
        let health = FakeHealth(types: [hr], samples: (0..<6000).map {
            FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0 - $0 * 1000, uuid: "hr-\($0)")
        })
        let mac = FakeMac()
        let c = try collector(.init(health: health), mac)
        await c.collect(.health)
        let entries = try c.outbox.entries()
        #expect(entries.allSatisfy { $0.bytes <= Outbox.maxEntryBytes })
        await c.upload()
        #expect(try pending(c) == 0)
        #expect(await mac.current.count == 6000)
        let batches = await mac.batches
        #expect(batches.count >= 3 && batches.count < entries.count)   // 几个文件合成一批，每批不超过 1,000,000 字节（假 Mac 会拒）
    }

    /// 发件箱的序号只往上走：删掉的号不再用（不然正在送的那一批的文件名会被新文件占掉，送完删错）。
    @Test func outboxNeverReusesASequenceNumber() throws {
        let box = try Outbox(root: dir.url)
        let r = CollectRecord(.motion, kind: "motion.activity", extID: "1", tEventMs: 1, tCapturedMs: 1, payload: [:])
        try box.add([r], .motion)
        let first = try box.entries()
        try box.remove(first)
        try box.add([r], .motion)
        #expect(try box.entries().map(\.seq) == [first[0].seq + 1])
        try box.remove(first)   // 已经不在的跳过
        #expect(try box.entries().count == 1)
    }

    @Test func eachLineIsWhatTheProtocolSays() throws {
        let r = CollectRecord(.location, kind: "location.visit", extID: "1", tEventMs: 5, tCapturedMs: 9,
                              payload: ["lat": 51.5, "lon": -0.12, "url": "https://example.org/a"])
        #expect(String(decoding: try r.line(), as: UTF8.self) ==
                #"{"ext_id":"1","kind":"location.visit","payload":{"lat":51.5,"lon":-0.12,"url":"https://example.org/a"},"source":"iphone:location","t_captured_ms":9,"t_event_ms":5}"#)
    }
}

struct RouteDeletionTests {
    let dir = TempDir()

    /// 一条路线分了三段送；在手机上删了它，三段各送一条 gone（编号和送过的一样），Mac 上三段都标成删了。
    @Test func deletingARouteGoesOutForEverySegment() async throws {
        let locations: [JSONValue] = (0..<1300).map {
            ["timestamp": .number(Double(t0) / 1000 + Double($0)), "latitude": 51.5073, "longitude": -0.1657,
             "horizontalAccuracy": 4, "verticalAccuracy": 3, "altitude": 28, "speed": 2.9, "course": 42]
        }
        let route = HealthSample(uuid: "r", type: Mapping.route, startMs: t0, endMs: t0 + 1_299_000, fields: [
            "uuid": "r", "harmonized": ["count": 1, "routes": [["locations": .array(locations), "done": true]]],
        ])
        let health = FakeHealth(types: [Mapping.route], samples: [route])
        let mac = FakeMac()
        let c = try Collector(root: dir.url, sources: .init(health: health), uploader: mac, now: { t0 + 2_000_000 })
        await c.collect(.health)
        await c.upload()
        let parts = ["r|\(t0)", "r|\(t0 + 600_000)", "r|\(t0 + 1_200_000)"]
        #expect(await mac.current.keys.map(\.extID).sorted() == parts)

        await health.delete("r", type: Mapping.route)
        await c.collect(.health)
        await c.upload()
        let current = await mac.current
        #expect(current.count == 3 && current.values.allSatisfy { $0.gone == true && $0.kind == "health.route" })
        #expect(current.values.allSatisfy { $0.payload["route"] == "r" })
    }
}

struct MappingTests {
    @Test func healthTypeNames() {
        #expect(Mapping.name("HKQuantityTypeIdentifierHeartRate") == "heart_rate")
        #expect(Mapping.name("HKQuantityTypeIdentifierHeartRateVariabilitySDNN") == "heart_rate_variability_sdnn")
        #expect(Mapping.name("HKQuantityTypeIdentifierVO2Max") == "vo2_max")
        #expect(Mapping.name("HKQuantityTypeIdentifierUVExposure") == "uv_exposure")
        #expect(Mapping.name("HKCategoryTypeIdentifierSleepAnalysis") == "sleep_analysis")
        #expect(Mapping.name("HKWorkoutTypeIdentifier") == "workout")
        #expect(Mapping.name("HKWorkoutRouteTypeIdentifier") == "workout_route")
        #expect(Mapping.name("HKDataTypeIdentifierHeartbeatSeries") == "heartbeat_series")
        #expect(Mapping.name("HKDataTypeStateOfMind") == "state_of_mind")
        #expect(Mapping.name("HKScoredAssessmentTypeIdentifierGAD7") == "gad7")
    }

    @Test func sleepAndWorkoutAreMinutes() throws {
        let sleep = Mapping.records(FakeHealth.sleep(stage: 4, fromMs: t0, toMs: t0 + 90 * 60_000, uuid: "s"), capturedMs: t0)
        #expect(sleep.count == 1 && sleep[0].kind == "health.sleep" && sleep[0].tEventEndMs == t0 + 90 * 60_000)
        #expect(sleep[0].payload["type"] == "asleep_deep" && sleep[0].payload["value"] == 90 && sleep[0].payload["unit"] == "min")

        let workout = HealthSample(uuid: "w", type: Mapping.workout, startMs: t0, endMs: t0 + 45 * 60_000, fields: [
            "uuid": "w", "harmonized": ["value": 50, "description": "Traditional Strength Training", "totalEnergyBurned": 210],
        ])
        let w = Mapping.records(workout, capturedMs: t0)[0]
        #expect(w.kind == "health.workout" && w.payload["type"] == "traditional_strength_training" && w.payload["value"] == 45)
        #expect(w.payload["harmonized"]?["totalEnergyBurned"] == 210)
    }

    @Test func workoutRoutesAreChunkedLikeTracks() {
        let locations: [JSONValue] = (0..<1300).map {
            ["timestamp": .number(Double(t0) / 1000 + Double($0)), "latitude": 37.33, "longitude": -122.0, "altitude": 10,
             "horizontalAccuracy": 4, "verticalAccuracy": 3, "speed": 2.5, "course": 90, "speedAccuracy": 0.3]
        }
        let route = HealthSample(uuid: "r", type: Mapping.route, startMs: t0, endMs: t0 + 1_299_000, fields: [
            "uuid": "r", "harmonized": ["count": 1, "routes": [["locations": .array(locations), "done": true]]],
        ])
        let records = Mapping.records(route, capturedMs: t0)
        #expect(records.map(\.extID) == ["r|\(t0)", "r|\(t0 + 600_000)", "r|\(t0 + 1_200_000)"])
        #expect(records.map { samples($0).count } == [600, 600, 100])
        #expect(records.allSatisfy { $0.kind == "health.route" && $0.payload["harmonized"]?["routes"] == nil })
        let p = samples(records[0])[0]
        #expect(p["t_ms"] == .number(Double(t0)) && p["lat"] == 37.33 && p["accuracy_m"] == 4 && p["speed_accuracy"] == 0.3)
    }
}

struct CollectVectorTests {
    /// 仓库根的 `tests/vectors/collect-swift.json`。
    static let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "tests/vectors/collect-swift.json")

    /// 同样的代码每次生成的字节一样；和提交的那份一样（改了拼记录的代码要重新 make vectors）。
    @Test func vectorsAreStableAndCommitted() async throws {
        let a = try await CollectVectors.make(), b = try await CollectVectors.make()
        #expect(a == b)
        #expect(try Data(contentsOf: Self.file) == a)
        let v = try JSONSerialization.jsonObject(with: a) as! [String: Any]
        let lines = (v["cases"] as! [[String: String]]).map { $0["line"]! }
        let kinds = Set(try lines.map { try JSONDecoder().decode(CollectRecord.self, from: Data($0.utf8)).kind })
        #expect(kinds == ["health.sample", "health.sleep", "health.workout", "health.route", "location.track", "location.visit",
                          "motion.activity", "calendar.event"])
        #expect(v["upload_body"] as? String == String(decoding: BatchBody.json(lines.map { Data($0.utf8) }), as: UTF8.self))
    }
}
