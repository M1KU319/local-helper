import CoreLocation
import Foundation
import Synchronization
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
            health: FakeHealth(types: [hr], asked: [], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)]),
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
        #expect(s.summary == "都送到 Mac 了")

        // 点了“允许”以后才读。
        try await c.request(.calendar)
        await c.collect(.calendar)
        #expect(try pending(c) == 1)
    }

    /// 新版多读一种健康数据：问过的照常读，单独说有几种新的没问过；点了“允许”以后新的也读。
    @Test func aNewHealthTypeDoesNotStopTheAskedOnes() async throws {
        let mac = FakeMac()
        let old = FakeHealth(types: [hr], asked: [], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0, uuid: "h1")])
        let c = try collector(.init(health: old), mac)
        #expect(await c.status().categories[.health]?.auth == .notAsked)
        await old.dismissRequests(true)                     // 权限页没答完就关掉：还是没问过
        try await c.request(.health)
        await c.collect(.health)
        #expect(await c.status().categories[.health]?.auth == .notAsked)
        #expect(try pending(c) == 0)
        await old.dismissRequests(false)
        try await c.request(.health)
        await c.collect(.health)
        #expect(try pending(c) == 1)

        let new = FakeHealth(types: [hr, steps], asked: [hr], samples: [
            FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0, uuid: "h1"), FakeHealth.quantity(hr, 61, unit: "count/min", atMs: t0, uuid: "h2"),
            FakeHealth.quantity(steps, 100, unit: "count", atMs: t0, uuid: "s1"),
        ])
        let next = try collector(.init(health: new), mac)
        await next.collect(.health)
        await next.upload()
        #expect(await Set(mac.current.keys.map(\.extID)) == ["h1", "h2"])
        var row = await next.status().categories[.health]
        #expect(row?.auth == .asked && row?.unasked == 1 && row?.error == nil)
        try await next.request(.health)
        await next.collect(.health)
        await next.upload()
        row = await next.status().categories[.health]
        #expect(await mac.current.count == 3 && row?.unasked == 0)

        // 在系统设置里还原了隐私设置：又成了没问过。
        await new.forgetAuth()
        #expect(await next.status().categories[.health]?.auth == .notAsked)
    }

    /// 查权限出错：说查不出来和原因，不当成没问过；好了照常读。
    @Test func aBrokenPermissionCheckIsAnError() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let c = try collector(.init(health: health), FakeMac())
        await health.breakAuth(true)
        await c.collect(.health)
        var row = await c.status().categories[.health]
        #expect(row?.auth == .unknown && row?.error == "查不出健康库的权限：系统没说问没问过。")
        #expect(try pending(c) == 0)
        await health.breakAuth(false)
        await c.collect(.health)
        row = await c.status().categories[.health]
        #expect(row?.auth == .asked && row?.error == nil)
        #expect(try pending(c) == 1)
    }

    /// 点了“允许”、框答完以后，健康库的后台叫醒再登记一遍（没有权限时登记的，系统不叫）。
    @Test @MainActor func allowingHealthRegistersTheWakeUpAgain() async throws {
        let hub = CollectHub(collector: try collector(.init(health: FakeHealth(types: [hr], asked: [])), FakeMac()))
        var asked: [CollectCategory] = []
        hub.onAsked = { asked.append($1) }
        try await hub.request(.health)
        #expect(asked == [.health] && hub.status.categories[.health]?.auth == .asked)
    }

    /// 设置页那一行：真的读过、三处都是 0，才说“都送到 Mac 了”。
    @Test @MainActor func theSummaryOnlySaysAllSentWhenItIs() async throws {
        let mac = FakeMac(), location = FakeLocation(), motion = FakeMotion(activities: [MotionActivity(startMs: t0, confidence: 2, walking: true)])
        let c = try collector(.init(location: location, motion: motion), mac)
        let hub = CollectHub(collector: c)
        #expect(hub.status.summary == "还没读")
        _ = await c.record(.points([LocationPoint(tMs: t0, lat: 1, lon: 2, accuracyM: 5), LocationPoint(tMs: t0 + 1, lat: 1, lon: 2, accuracyM: 5)]))
        await hub.refresh()
        #expect(hub.status.summary == "2 个定位点没装")
        await c.collect(.motion)
        await hub.refresh()
        #expect(hub.status.summary == "1 条没送，2 个定位点没装")
        await mac.reject(kind: "motion.activity")
        await hub.upload()
        #expect(hub.status.summary == "1 条 Mac 不收")
        for e in try c.outbox.quarantined() { try FileManager.default.removeItem(at: e.url) }
        await hub.refresh()
        #expect(hub.status.summary == "都送到 Mac 了")
        try FileManager.default.removeItem(at: c.outbox.directory)
        await hub.refresh()
        #expect(hub.status.summary.hasPrefix("读不出还剩多少："))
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

    /// 有几个样本转不了（真的库是整页都不给）：别的照样到 Mac，书签往后挪，坏的进隔离区，只有编号、类型、原因。
    @Test func aSampleThatCannotBeConvertedDoesNotHoldTheOthers() async throws {
        let health = FakeHealth(types: [hr, steps], samples: (0..<1200).map {
            FakeHealth.quantity(hr, 61.5, unit: "count/min", atMs: t0 - $0 * 60_000, uuid: "HR-\($0)")
        } + [FakeHealth.quantity(steps, 100, unit: "count", atMs: t0, uuid: "ST")])
        let bad: Set = ["HR-0", "HR-700", "HR-701", "HR-1199"]
        await health.garble(bad)
        let mac = FakeMac()
        let c = try collector(.init(health: health), mac)
        await c.collect(.health)
        await c.upload()
        #expect(await mac.current.count == 1197)
        #expect(await Set(mac.current.keys.map(\.extID)).isDisjoint(with: bad))
        let status = await c.status()
        #expect(status.quarantined == 4 && status.categories[.health]?.error == nil && status.categories[.health]?.recorded == 1197)
        #expect(status.refused == "健康 1 条：heart_rate 的一个样本转不了，读不懂它")
        let kept = try c.outbox.quarantined().flatMap { try c.outbox.records(in: $0) }.map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
        #expect(Set(kept.map(\.extID)) == bad)
        #expect(kept.allSatisfy { $0.payload == ["type": "heart_rate", "identifier": .string(hr), "problem": "读不懂它"] })

        // 再读：没有新的，不再碰坏的那几个。
        let reads = await health.reads
        await c.collect(.health)
        #expect(try await health.reads == reads + 2 && c.outbox.entries().isEmpty)

        // 书签没存下就被杀，从头重读：隔离区里不多一份。
        try FileManager.default.removeItem(at: dir.url.appending(path: "collect/state.json"))
        let again = try collector(.init(health: health), mac)
        await again.collect(.health)
        await again.upload()
        #expect(await again.status().quarantined == 4)
        #expect(await mac.versionCount == 1197)
    }

    /// 里面的点查不到的（路线、心跳、心电图）：没有点的那一条照样送，写明少了点；后来在手机上删了也对得上。
    @Test func aSeriesWithoutItsPointsIsSentAndSaysSo() async throws {
        var route = HealthSample(uuid: "R", type: Mapping.route, startMs: t0, endMs: t0 + 60_000,
                                 fields: ["uuid": "R", "harmonized": ["count": 60, "routes": []]])
        route.detailsMissing = true
        var beats = HealthSample(uuid: "B", type: "HKDataTypeIdentifierHeartbeatSeries", startMs: t0, endMs: t0 + 60_000,
                                 fields: ["uuid": "B", "harmonized": ["count": 70, "measurements": []]])
        beats.detailsMissing = true
        let health = FakeHealth(types: [route.type, beats.type], samples: [route, beats])
        let mac = FakeMac()
        let c = try collector(.init(health: health), mac)
        await c.collect(.health)
        await c.upload()
        let current = await mac.current
        let r = current[key(.health, "health.route", "R|\(t0)")], b = current[key(.health, "health.sample", "B")]
        #expect(current.count == 2 && r?.payload["details_missing"] == true && samples(r).isEmpty)
        #expect(b?.payload["details_missing"] == true && b?.payload["type"] == "heartbeat_series")
        await health.delete("R", type: route.type)
        await c.collect(.health)
        await c.upload()
        #expect(await mac.current[key(.health, "health.route", "R|\(t0)")]?.gone == true)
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

    /// 连续定位被系统停了（出错、自己结束）：记一笔，等一会儿重新起，后来的点还收得到。
    @Test func liveLocationStartsAgainAfterItStops() async throws {
        struct Broken: LocalizedError { var errorDescription: String? { "编的错" } }
        let events = Mutex<[LocationEvent]>([]), round = Mutex(0)
        let point = { @Sendable (t: Int) in LocationPoint(tMs: t, lat: 1, lon: 2, accuracyM: 5) }
        await followLive({
            let n = round.withLock { $0 += 1; return $0 }
            return AsyncThrowingStream<LocationPoint?, any Error> { c in
                c.yield(nil)                                // 系统说现在没有位置
                c.yield(point(n))
                c.finish(throwing: n == 1 ? Broken() : nil)
            }
        }, now: { t0 }, pause: { if round.withLock({ $0 }) == 2 { throw CancellationError() } }, yield: { e in events.withLock { $0.append(e) } })
        #expect(events.withLock { $0 } == [
            .points([point(1)]), .liveStopped(LiveStop(atMs: t0, why: "编的错")),
            .points([point(2)]), .liveStopped(LiveStop(atMs: t0, why: "系统把它停了")),
        ])
        // 采集页上说停过，重开还在；读了一遍别的也不清掉。
        let c = try collector(.init(location: FakeLocation()), FakeMac())
        #expect(await c.record(.liveStopped(LiveStop(atMs: t0, why: "编的错"))) == false)
        await c.collectAll()
        let again = try collector(.init(location: FakeLocation()), FakeMac())
        #expect(await again.status().categories[.location]?.liveStop == LiveStop(atMs: t0, why: "编的错"))
    }

    /// 系统重新打开 App 时把最后那个位置又给一次、两条来路给同一个点：都只记一次，重开以后也认得。
    @Test func theSamePointIsRecordedOnce() async throws {
        let mac = FakeMac()
        let p = LocationPoint(tMs: t0, lat: 1, lon: 2, accuracyM: 5), q = LocationPoint(tMs: t0 + 1000, lat: 1, lon: 2, accuracyM: 5)
        do {
            let c = try collector(.init(location: FakeLocation()), mac)
            _ = await c.record(.points([p, p, q]))
            #expect(await c.status().trackPoints == 2)
            await c.upload()
        }
        let c = try collector(.init(location: FakeLocation()), mac)
        _ = await c.record(.points([q, p]))
        #expect(await c.status().trackPoints == 0)
    }

    /// 手机的钟往回拨了 20 分钟：之后的定位点、运动照记；日程删了，Mac 上也是删了（不会因为“读到的时间”变早被当成旧的）。
    @Test func theClockIsSetBack() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("e", "编的会", atMs: t0 + 3_600_000))
        let motion = FakeMotion(activities: [MotionActivity(startMs: t0 - 60_000, confidence: 2, walking: true)])
        let sources = Collector.Sources(location: FakeLocation(), motion: motion, calendar: calendar)
        do {
            let c = try collector(sources, mac)
            await c.collectAll()
            _ = await c.record(.points([LocationPoint(tMs: t0, lat: 1, lon: 2, accuracyM: 5)]))
            await c.upload()
        }
        clock.advance(-1_200_000)
        await calendar.remove("e")
        await motion.add([MotionActivity(startMs: t0 - 1_260_000, confidence: 2, stationary: true)])
        let c = try collector(sources, mac)                 // 重开过也一样
        await c.collectAll()
        let back = t0 - 1_200_000
        _ = await c.record(.points([LocationPoint(tMs: back + 2000, lat: 3, lon: 4, accuracyM: 5), LocationPoint(tMs: back, lat: 3, lon: 4, accuracyM: 5)]))
        #expect(await c.status().trackPoints == 2)
        await c.upload()
        let now = await mac.current
        #expect(now[key(.calendar, "calendar.event", "e")]?.gone == true)
        #expect(now[key(.motion, "motion.activity", String(t0 - 1_260_000))] != nil)
        // 先后按时间排好：结束不早于开始。
        let track = try #require(now[key(.location, "location.track", String(back))])
        #expect(track.tEventEndMs == back + 2000 && samples(track).count == 2)
        #expect(await mac.current.values.filter { $0.kind == "motion.activity" }.count == 2)
    }

    /// 记着的点跨过往回拨的那一下：装成一条时也按时间排好，Mac 收得下。
    @Test func aTrackAcrossTheSetBackIsInOrder() async throws {
        let mac = FakeMac()
        let c = try collector(.init(location: FakeLocation()), mac)
        for t in [t0, t0 + 1000, t0 - 300_000, t0 - 299_000] { _ = await c.record(.points([LocationPoint(tMs: t, lat: 1, lon: 2, accuracyM: 5)])) }
        await c.upload()
        let track = try #require(await mac.current[key(.location, "location.track", String(t0 - 300_000))])
        #expect(track.tEventMs == t0 - 300_000 && track.tEventEndMs == t0 + 1000)
        #expect(samples(track).compactMap { $0["t_ms"]?.number } == [t0 - 300_000, t0 - 299_000, t0, t0 + 1000].map(Double.init))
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

    /// 到达、离开两个时间系统都没给：跳过这一次，后面的照记。
    @Test func aVisitWithoutAnyTimeIsSkipped() async throws {
        let c = try collector(.init(location: FakeLocation()), FakeMac())
        #expect(await !c.record(.visit(Visit(arrivalMs: nil, departureMs: nil, lat: 37.33, lon: -122.0, accuracyM: 20))))
        #expect(try pending(c) == 0)
        #expect(await c.record(.visit(Visit(arrivalMs: nil, departureMs: t0, lat: 37.33, lon: -122.0, accuracyM: 20))))
        #expect(try pending(c) == 1)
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

    /// 送到一半被杀，这中间日程又删了：Mac 上那条不会没人管。断在发件箱写好以前、以后都一样。
    @Test(arguments: [false, true]) func anEventDeletedAfterACrashIsStillTakenDown(written: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("e", "编的会", atMs: t0 + 3_600_000))
        let seen = dir.url.appending(path: "collect/calendar.json")
        do {
            let c = try collector(.init(calendar: calendar), mac)
            try freeze(c.outbox.directory, true)
            await c.collect(.calendar)                      // 编号记下了，发件箱写不进：断在中间
            try freeze(c.outbox.directory, false)
            #expect(try pending(c) == 0)
            if written {
                let halfway = try Data(contentsOf: seen)
                await c.collect(.calendar)
                #expect(try pending(c) == 1)
                try halfway.write(to: seen)                 // 发件箱写好了，指纹还没补上
            }
        }
        await calendar.remove("e")
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        #expect(await mac.current[key(.calendar, "calendar.event", "e")]?.gone == true)
        await c.collect(.calendar)
        #expect(try pending(c) == 0)
    }

    /// 送到一半被杀，日程没变：再送一次，Mac 上不多一版。
    @Test func aCrashWhileSendingEventsDoesNotAddAVersion() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("e", "编的会", atMs: t0 + 3_600_000))
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        let seen = dir.url.appending(path: "collect/calendar.json")
        let halfway = try CalendarSeen(FakeCalendar.event("e", "编的会", atMs: t0 + 3_600_000), fingerprint: "", today: t0)
        try JSONEncoder().encode(["e": halfway]).write(to: seen)
        let again = try collector(.init(calendar: calendar), mac)
        await again.collect(.calendar)
        await again.upload()
        #expect(await mac.versionCount == 1)
    }

    static let day = 24 * 3_600_000

    /// Mac 上现在还算数的日程。
    func standing(_ mac: FakeMac) async -> Set<String> {
        Set(await mac.current.filter { $0.key.kind == "calendar.event" && $0.value.gone != true }.keys.map(\.extID))
    }

    /// 手机的日历只同步往前一段（设置里最短 2 周）：早就过完的从手机上不见了，Mac 上还在，过一会儿再扫也在。
    /// 改回“所有日程”又见到了：没变就不再送。
    @Test func whatIsLongOverStaysWhenThePhoneNoLongerKeepsIt() async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), old = FakeCalendar.event("old", "编的：看牙", atMs: t0 - 40 * Self.day)
        await calendar.put(old)
        await calendar.put(FakeCalendar.event("next", "编的：复查", atMs: t0 + Self.day))
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        await calendar.remove("old")
        for _ in 0..<2 {
            await c.collect(.calendar)
            #expect(try pending(c) == 0)
        }
        await calendar.put(old)
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == ["old", "next"])
        #expect(await mac.versionCount == 2)
    }

    /// 一个账户从手机上退出了，别的日历还在：它那边过完的都还算数，昨天的也是；还没到的跟着手机走。登录回来，没到的再送。
    @Test func anAccountLeavingThePhoneKeepsWhatTookPlace() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        let work = [("long", -40), ("yesterday", -1), ("ahead", 3)].map {
            FakeCalendar.event($0.0, "编的：例会", atMs: t0 + $0.1 * Self.day, calendar: "公司")
        }
        for e in work { await calendar.put(e) }
        await calendar.put(FakeCalendar.event("home", "编的：交房租", atMs: t0 + Self.day, calendar: "家里"))
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        for e in work { await calendar.remove(e.extID) }
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == ["long", "yesterday", "home"])
        for e in work { await calendar.put(e) }
        await c.collect(.calendar)
        #expect(try pending(c) == 1)
        await c.upload()
        #expect(await standing(mac) == ["long", "yesterday", "ahead", "home"])
    }

    /// 账户重新同步过，系统给每个日程换了编号（服务器给的编号不变）：Mac 上还是一样多，不会每次看牙变成两次。
    /// 日程还没下载回来的时候恰好扫了一遍，也一样。
    @Test(arguments: [false, true]) func aFullSyncDoesNotDoubleThePast(scannedHalfway: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("local", "编的：浇花", atMs: t0 + Self.day, calendar: "手机上"))
        func fill(_ round: String) async {
            for (name, days) in [("long", -40), ("yesterday", -1), ("ahead", 3)] {
                await calendar.put(FakeCalendar.event("\(round)-\(name)", "编的：看牙", atMs: t0 + days * Self.day, calendar: "\(round)-家里",
                                                      external: name))
            }
        }
        await fill("a")
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        for name in ["long", "yesterday", "ahead"] { await calendar.remove("a-\(name)") }
        if scannedHalfway { await c.collect(.calendar) }
        await fill("b")
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == ["local", "b-long", "b-yesterday", "b-ahead"])
    }

    /// 真删了的照样去掉：他自己能改的日历里，刚过完的（没见成，事后删的；或者到点以前就删了，App 过后才扫到），正在进行的，
    /// 还有重复的日程整个改了时间、原来那几次（多早的都算）。
    @Test func whatWasReallyDeletedIsTakenDown() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("next", "编的：复查", atMs: t0 + Self.day))
        await calendar.put(FakeCalendar.event("yesterday", "编的：吃饭", atMs: t0 - Self.day))
        await calendar.put(FakeCalendar.event("trip", "编的：出差", atMs: t0 - 20 * Self.day, minutes: 30 * 24 * 60, calendar: "只有这一条"))
        for week in 1...6 {
            await calendar.put(FakeCalendar.event("gym|\(week)-10", "编的：游泳", atMs: t0 - week * 7 * Self.day, external: "gym"))
        }
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        await calendar.remove("yesterday")
        await calendar.remove("trip")
        for week in 1...6 {
            await calendar.remove("gym|\(week)-10")
            await calendar.put(FakeCalendar.event("gym|\(week)-11", "编的：游泳", atMs: t0 - week * 7 * Self.day + 3_600_000, external: "gym"))
        }
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == Set(["next"] + (1...6).map { "gym|\($0)-11" }))
    }

    /// 订阅的日历只列还没过完的（有的只列还没开始的）：听过的讲座、上过的课过后从订阅里没了，Mac 上都还在；没到就取消的照样去掉。
    @Test(arguments: [false, true]) func aFeedThatDropsWhatTookPlaceDoesNotEraseIt(onceStarted: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000
        func event(_ id: String, day: Int, minutes: Int = 60, external: String? = nil) -> CalendarItem {
            FakeCalendar.event(id, "编的：\(id)", atMs: t0 + day * Self.day + 2 * hour, minutes: minutes, calendar: "订阅", external: external,
                               editable: false)
        }
        let events = (0..<5).flatMap { [event("talk\($0)", day: $0), event("class|\($0)", day: $0, external: "class")] }
            + [event("fair", day: 0, minutes: 3 * 24 * 60), event("cancelled", day: 4)]
        for e in events { await calendar.put(e) }
        let c = try collector(.init(calendar: calendar), mac)
        for day in 0..<5 {
            for e in events where (onceStarted ? e.startMs : e.endMs) <= clock.now { await calendar.remove(e.extID) }
            if day == 3 { await calendar.remove("cancelled") }
            await c.collect(.calendar)
            await c.upload()
            clock.advance(Self.day)
        }
        #expect(await standing(mac) == Set(events.map(\.extID)).subtracting(["cancelled"]))
        #expect(await mac.versionCount == events.count + 1)
    }

    /// 订阅的日历每刷新一次，日程都换一遍编号（有的连服务器给的编号也换）：Mac 上还是一样多，过了多久的都是。
    /// 全天的认日子：这中间换了时区也一样。主办方把每周的课整个改了时间，原来那几次去掉。
    @Test(arguments: [false, true]) func aFeedThatRenumbersEverythingDoesNotDoubleThePast(externalToo: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000
        func fill(_ round: String, _ zone: String, classAt: Int) async {
            let tz = TimeZone(identifier: zone)!, external = externalToo ? round : ""
            await calendar.clear()
            for (name, days) in [("long", -40), ("yesterday", -1), ("ahead", 3)] {
                await calendar.put(FakeCalendar.event("\(round)-\(name)", "编的：\(name)", atMs: t0 + days * Self.day, calendar: "订阅",
                                                      external: "\(external)\(name)", editable: false))
            }
            for week in 1...3 {
                await calendar.put(FakeCalendar.event("\(round)-class|\(week)", "编的：课", atMs: t0 - week * 7 * Self.day + classAt * hour,
                                                      calendar: "订阅", external: "\(external)class", editable: false))
            }
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = tz
            let start = cal.date(from: DateComponents(year: 2025, month: 11, day: 20))!.ms
            await calendar.put(CalendarItem(EventFacts(
                itemID: "\(round)-holiday", recurring: false, detached: false, occurrenceMs: start, startMs: start, endMs: start + Self.day - 1000,
                title: "编的：放假", place: "", note: "", calendar: "订阅", calendarID: "订阅", account: "订阅", editable: false, allDay: true, status: 0,
                availability: 1, eventID: round, externalID: "\(external)holiday"), in: tz))
        }
        func all(_ round: String) -> Set<String> {
            Set(["long", "yesterday", "ahead", "holiday", "class|1", "class|2", "class|3"].map { "\(round)-\($0)" })
        }
        let c = try collector(.init(calendar: calendar), mac)
        for (round, zone) in [("a", "Europe/London"), ("b", "Europe/London"), ("c", "Asia/Tokyo")] {
            await fill(round, zone, classAt: 0)
            await c.collect(.calendar)
            await c.upload()
            #expect(await standing(mac) == all(round), "\(round)")
        }
        guard !externalToo else { return }
        await fill("c", "Asia/Tokyo", classAt: 0)
        for (was, now, by) in [("", "-early", -hour), ("-early", "-late", hour)] {
            for week in 1...3 {
                await calendar.remove("c-class|\(week)\(was)")
                await calendar.put(FakeCalendar.event("c-class|\(week)\(now)", "编的：课", atMs: t0 - week * 7 * Self.day + by, calendar: "订阅",
                                                      external: "class", editable: false))
            }
            await c.collect(.calendar)
            await c.upload()
            #expect(await standing(mac) == Set(all("c").map { $0.contains("class") ? $0 + now : $0 }))
        }
    }

    /// 只让看的日历，过完的也留着：主办方事后去掉的、到点以前去掉而 App 过后才扫到的，都去掉。还没完的重复日程过去那几次是手机照规则
    /// 算出来的，不说明这个日历留着过完的：只有它在，过完的讲座没了就还留着。
    @Test(arguments: [false, true]) func whatTheOrganiserRemovedIsTakenDown(keeps: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000
        func put(_ id: String, _ at: Int, calendar name: String = "共享", external: String? = nil) async {
            await calendar.put(FakeCalendar.event(id, "编的：\(id)", atMs: t0 + at, calendar: name, external: external, editable: false))
        }
        for week in -2...2 { await put("class|\(week)", week * 7 * Self.day, external: "class") }
        if keeps { await put("talk", -Self.day) }
        await put("other", -3 * Self.day, calendar: "别的")
        await put("dinner", hour)
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        await calendar.remove("dinner")
        clock.advance(2 * hour)
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac).contains("dinner") == !keeps)
        #expect(await standing(mac).isSuperset(of: (-2...2).map { "class|\($0)" } + ["other"]))
    }

    /// 过完一件就去掉一件的订阅，还没过完就看到改到后面去了的，认得出来：讲座推到下周（编号换了，服务器给的没换）、每周的课整个改晚
    /// 一小时、合唱这一次单独改到晚上（编号换了），原来那一次都去掉。课没改，只是过完的去掉了：留着，一周两次的也是。写到一半断了，重新打开也一样。
    @Test(arguments: [false, true]) func whatWasPutOffIsNotThereTwice(crashed: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000
        func put(_ id: String, _ at: Int, external: String) async {
            await calendar.put(FakeCalendar.event(id, "编的：\(external)", atMs: t0 + at, calendar: "订阅", external: external, editable: false))
        }
        await put("talk", hour, external: "talk")
        for week in 0...3 {
            await put("yoga|\(week)-10", hour + week * 7 * Self.day, external: "yoga")
            await put("maths|\(week)-a", hour + week * 7 * Self.day, external: "maths")
            await put("maths|\(week)-b", hour + (week * 7 + 2) * Self.day, external: "maths")
            await put("choir|\(week)", hour + week * 7 * Self.day, external: "choir")
        }
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        for id in ["talk", "yoga|0-10", "yoga|1-10", "yoga|2-10", "yoga|3-10", "maths|0-a", "choir|0"] { await calendar.remove(id) }
        await put("choir2|0", 9 * hour, external: "choir")
        await put("talk2", hour + 7 * Self.day, external: "talk")
        for week in 0...3 { await put("yoga|\(week)-11", 2 * hour + week * 7 * Self.day, external: "yoga") }
        clock.advance(3 * hour / 2)
        if crashed {
            try freeze(c.outbox.directory, true)
            await c.collect(.calendar)                      // 编号记下了，发件箱写不进：断在中间
            try freeze(c.outbox.directory, false)
            #expect(try pending(c) == 0)
        }
        let last = try collector(.init(calendar: calendar), mac)
        await last.collect(.calendar)
        await last.upload()
        #expect(await standing(mac) == Set(["talk2", "yoga|0-11", "maths|0-a", "maths|0-b", "choir2|0"]
                                            + (1...3).flatMap { ["yoga|\($0)-11", "maths|\($0)-a", "maths|\($0)-b", "choir|\($0)"] }))
    }

    /// 过完一件就去掉一件的订阅，上过的课一直留着：以后主办方怎么改剩下的几次（`Rest`），都不说明上过的没有过。App 每周打开一次，
    /// 或者改的时候才打开（`late`：最后上过的那一次，这时才知道它不见了）。
    enum Rest: CaseIterable { case anHourLater, anHourEarlier, inAnotherZone, lastCancelled, lastMoved, allCancelled }
    @Test(arguments: Rest.allCases, [false, true]) func classesHeTookStay(rest: Rest, late: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000, week = 7 * Self.day
        func put(_ row: String, _ n: Int, _ at: Int) async {
            await calendar.put(FakeCalendar.event("\(row)|\(t0 + n * week + (row == "E" ? at : 10) * hour)", "编的课", atMs: t0 + n * week + at * hour,
                                                  calendar: "订阅", external: "class", editable: false))
        }
        for n in 0..<6 { await put("E", n, 10) }
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        let took = (0..<3).map { "E|\(t0 + $0 * week + 10 * hour)" }
        for n in 0..<3 {
            clock.advance(n == 0 ? 12 * hour : week)
            await calendar.remove(took[n])
            if n < 2 || !late { await c.collect(.calendar) }
        }
        if !late { clock.advance(Self.day) }
        func takeOff(_ n: Int) async { await calendar.remove("E|\(t0 + n * week + 10 * hour)") }
        switch rest {
        case .anHourLater: for n in 3..<6 { await takeOff(n); await put("E", n, 11) }
        case .anHourEarlier: for n in 3..<6 { await takeOff(n); await put("E", n, 9) }
        case .inAnotherZone: for n in 3..<6 { await takeOff(n); await put("E", n, 2) }
        case .lastCancelled: await takeOff(5)
        case .lastMoved: await takeOff(5); await put("D", 5, 58)
        case .allCancelled: for n in 3..<6 { await takeOff(n) }
        }
        for _ in 0..<2 {
            await c.collect(.calendar)
            await c.upload()
            let now = try await calendar.events(fromMs: 0, toMs: .max).map(\.extID)
            #expect(await standing(mac) == Set(took + now))
        }
        clock.advance(4 * week)                                       // 剩下的也过完了，都去掉了
        await calendar.clear()
        await calendar.put(FakeCalendar.event("new", "编的课", atMs: clock.now + week, calendar: "订阅", external: "class", editable: false))
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac).isSuperset(of: took + ["new"]))
    }

    /// 每天一次、时间不带时区的课：上着今天的，飞到早 14 小时的地方，剩下的都换了时刻，明天的落在今天晚上。今天的上过了，留着。
    @Test func aDailyClassAndALongFlight() async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000
        func put(_ day: Int, _ at: Int) async {
            let ms = t0 + day * Self.day + at * hour
            await calendar.put(FakeCalendar.event("E|\(ms)", "编的课", atMs: ms, calendar: "课表", external: "class", editable: false))
        }
        for day in 0..<5 { await put(day, 10) }
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        clock.advance(10 * hour + hour / 2)
        await c.collect(.calendar)
        await calendar.clear()
        for day in 1..<5 { await put(day, -4) }
        clock.advance(hour)
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == Set(["E|\(t0 + 10 * hour)"] + (1..<5).map { "E|\(t0 + $0 * Self.day - 4 * hour)" }))
    }

    /// 同一个日程每个月改成下一次的日子（服务器给的编号不变），过完就去掉：去过的每一次都留着。去掉了隔一阵才改、开始以后才改（App 在它开始
    /// 以后看见过它）都一样。
    @Test(arguments: [false, true]) func theSameEventSetToItsNextDate(atOnce: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000, c = try collector(.init(calendar: calendar), mac)
        for month in 0..<4 {
            if atOnce { await calendar.clear() }
            await calendar.put(FakeCalendar.event("row\(month)", "编的读书会", atMs: clock.now + 5 * Self.day, calendar: "读书会", external: "book", editable: false))
            await c.collect(.calendar)
            clock.advance(5 * Self.day + hour / 2)
            if atOnce { await c.collect(.calendar) }
            clock.advance(hour)
            if !atOnce {
                await calendar.clear()
                await c.collect(.calendar)
            }
            clock.advance(20 * Self.day)
        }
        await c.upload()
        #expect(await standing(mac) == ["row0", "row1", "row2", "row3"])
    }

    /// 每月聚会两小时，散了当晚就把同一个日程改成下个月的日子；App 下午扫过一次，第二天早上才又扫：说不准是推迟了还是有过了，留着。每周的
    /// 课上完了，当晚整个往后挪了两天，也是。那个日历过完的留着不留着都一样。
    @Test(arguments: [false, true]) func whatWasOverBeforeTheNextScanStays(keeps: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), hour = 3_600_000, c = try collector(.init(calendar: calendar), mac)
        func put(_ id: String, _ at: Int, external: String) async {
            await calendar.put(FakeCalendar.event(id, "编的：\(external)", atMs: at, minutes: 120, calendar: "读书会", external: external, editable: false))
        }
        if keeps { await put("old", t0 - Self.day, external: "old") }
        for week in 0..<4 { await put("yoga|\(week)", t0 + week * 7 * Self.day + 5 * hour, external: "yoga") }
        await put("row0", t0 + 5 * hour, external: "book")
        for month in 1...3 {
            await c.collect(.calendar)
            clock.advance(18 * hour)
            await calendar.remove("row\(month - 1)")
            await put("row\(month)", clock.now + 29 * Self.day, external: "book")
            if month == 1, !keeps {
                for week in 0..<4 {
                    await calendar.remove("yoga|\(week)")
                    await put("yoga|\(week)-late", t0 + (week * 7 + 2) * Self.day + 5 * hour, external: "yoga")
                }
            }
            await c.collect(.calendar)
            await c.upload()
            #expect(await standing(mac).isSuperset(of: ["yoga|0"] + (0...month).map { "row\($0)" }))
            clock.advance(29 * Self.day - 5 * hour)
        }
    }

    /// 开始了就去掉的日历，说明不了它留着过完的：还列着今天一整天的（到半夜才算过完），或者早就上完了、还列着的一门课。
    @Test(arguments: [false, true]) func whatStillStandsThereDoesNotProveItKeepsThePast(allDay: Bool) async throws {
        let mac = FakeMac(), calendar = FakeCalendar(), c = try collector(.init(calendar: calendar), mac), hour = 3_600_000
        let midnight = t0 / Self.day * Self.day
        clock.advance(midnight - t0 + 9 * hour)
        if allDay {
            await calendar.put(CalendarItem(EventFacts(
                itemID: "old", recurring: false, detached: false, occurrenceMs: midnight, startMs: midnight, endMs: midnight + Self.day - 1000,
                title: "编的节日", place: "", note: "", calendar: "节目", calendarID: "节目", account: "节目", editable: false, allDay: true, status: 0,
                availability: 1, eventID: "old", externalID: "old"), in: TimeZone(identifier: "UTC")!))
        } else {
            await calendar.put(FakeCalendar.event("old|1", "编的课", atMs: midnight - 60 * Self.day, calendar: "节目", external: "old", editable: false))
        }
        await calendar.put(FakeCalendar.event("gig", "编的演出", atMs: midnight + 22 * hour, minutes: 150, calendar: "节目", editable: false))
        await c.collect(.calendar)
        await calendar.remove("gig")
        clock.advance(allDay ? 16 * hour : 14 * hour)                 // 演出开始以后才扫：半夜过了，那一天也算过完了
        await c.collect(.calendar)
        clock.advance(2 * hour)
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == [allDay ? "old" : "old|1", "gig"])
    }

    /// 别人共享的日历从能改变成只让看，日程一个没变：也记下，后来不见了的照只让看的算。
    @Test func aCalendarThatBecomesReadOnlyIsRemembered() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        let c = try collector(.init(calendar: calendar), mac)
        for editable in [true, false] {
            for (id, days) in [("yesterday", -1), ("next", 1)] {
                await calendar.put(FakeCalendar.event(id, "编的：值班", atMs: t0 + days * Self.day, editable: editable))
            }
            await c.collect(.calendar)
        }
        await calendar.remove("yesterday")
        await c.collect(.calendar)
        await c.upload()
        #expect(await standing(mac) == ["yesterday", "next"])
    }

    /// 系统一个日历都不给（账户正在重新登录）：这一遍不扫，不当成全删了；给了再照常比。
    @Test func noCalendarsAtAllIsNotDeletion() async throws {
        let mac = FakeMac(), calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("e", "编的会", atMs: t0 + 3_600_000))
        let c = try collector(.init(calendar: calendar), mac)
        await c.collect(.calendar)
        await c.upload()
        await calendar.hide(true)
        await c.collect(.calendar)
        #expect(try pending(c) == 0)
        #expect(await c.status().categories[.calendar]?.error == "系统一个日历都没给，这一遍没扫，下次再扫。")
        await calendar.hide(false)
        await c.collect(.calendar)
        #expect(try pending(c) == 0)
        #expect(await c.status().categories[.calendar]?.error == nil)
    }

    /// 正在扫的时候日历又变了、又来叫扫：这一遍扫完接着再扫一遍，不等下一次。
    @Test func aChangeDuringAScanIsReadRightAfter() async throws {
        let calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("a", "编的会", atMs: t0 + 3_600_000))
        let c = try collector(.init(calendar: calendar), FakeMac())
        await calendar.beforeAnswer {
            await calendar.beforeAnswer {}
            await calendar.put(FakeCalendar.event("b", "编的：看牙", atMs: t0 + 7_200_000))
            await c.collect(.calendar)                      // 正忙着：马上回来，只记一笔
        }
        await c.collect(.calendar)
        #expect(try pending(c) == 2)
    }

    /// 全天的日程：手机换了时区，系统给的起止时刻变了，日子和编号都不变；Mac 上还是那几条，没有一条被当成删了。
    @Test func allDayEventsKeepTheirDayInAnotherTimeZone() async throws {
        // 2026-12-25、2026-12-26 两天；从 23 号起重复的全天日程，26 号那一次。
        func facts(_ id: String, _ tz: TimeZone, days: ClosedRange<Int>, repeats: Bool, midnight: Bool = false) -> EventFacts {
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = tz
            func at(_ day: Int) -> Int { cal.date(from: DateComponents(year: 2026, month: 12, day: day))!.ms }
            return EventFacts(itemID: id, recurring: repeats, detached: false, occurrenceMs: at(days.lowerBound), startMs: at(days.lowerBound),
                              endMs: at(days.upperBound + 1) - (midnight ? 0 : 1000), title: "编的", place: "", note: "", calendar: "家里",
                              calendarID: "c", account: "iCloud", editable: true, allDay: true, status: 0, availability: 1, eventID: id)
        }
        let mac = FakeMac(), calendar = FakeCalendar()
        let c = try collector(.init(calendar: calendar), mac)
        for zone in ["Asia/Shanghai", "America/Los_Angeles", "Pacific/Kiritimati"] {
            let tz = TimeZone(identifier: zone)!
            await calendar.clear()
            for f in [facts("trip", tz, days: 25...26, repeats: false), facts("pill", tz, days: 26...26, repeats: true),
                      facts("midnight", tz, days: 25...25, repeats: false, midnight: true)] {
                await calendar.put(CalendarItem(f, in: tz))
            }
            clock.advance(1000)
            await c.collect(.calendar)
            await c.upload()
            let now = await mac.current
            #expect(Set(now.keys.map(\.extID)) == ["trip", "pill|2026-12-26", "midnight"], "\(zone)")
            #expect(now.values.allSatisfy { $0.gone != true })
            func days(_ id: String) -> [String?] {
                let p = now[key(.calendar, "calendar.event", id)]?.payload
                return [p?["start_day"]?.string, p?["end_day"]?.string]
            }
            #expect(days("trip") == ["2026-12-25", "2026-12-26"], "\(zone)")
            #expect(days("pill|2026-12-26") == ["2026-12-26", "2026-12-26"] && days("midnight") == ["2026-12-25", "2026-12-25"], "\(zone)")
        }
    }

    /// 不是全天的不写日子；重复的照原定的毫秒编号。参与人的先后变了不算改过。
    @Test func timedEventsAndAttendeeOrder() throws {
        func person(_ name: String?, _ url: String) -> EventFacts.Person {
            EventFacts.Person(name: name, url: url, status: 2, role: 1, type: 1, isMe: false)
        }
        let people = [person("编的甲", "mailto:a@example.org"), person("编的乙", "mailto:b@example.org"), person(nil, "mailto:b@example.org")]
        func item(_ attendees: [EventFacts.Person]) -> CalendarItem {
            CalendarItem(EventFacts(itemID: "x", recurring: true, detached: false, occurrenceMs: t0, startMs: t0 + 60_000, endMs: t0 + 120_000,
                                    title: "编的周会", place: "", note: "", calendar: "工作", calendarID: "c", account: "iCloud", editable: true, allDay: false,
                                    status: 0, availability: 0, eventID: "x", attendees: attendees), in: TimeZone(identifier: "Asia/Tokyo")!)
        }
        let a = item(people)
        #expect(a.extID == "x|\(t0)" && a.payload["start_day"] == nil && a.payload["end_day"] == nil)
        for other in [item(people.reversed()), item([people[1], people[0], people[2]])] {
            #expect(try Mapping.fingerprint(Mapping.event(other, capturedMs: 1)) == Mapping.fingerprint(Mapping.event(a, capturedMs: 2)))
        }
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
        #expect(s.quarantined == 5 && s.uploadError == nil && s.refused == "运动 5 条：第 1 行：kind 不合法")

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
        let sleep = try Mapping.records(FakeHealth.sleep(stage: 4, fromMs: t0, toMs: t0 + 90 * 60_000, uuid: "s"), capturedMs: t0)
        #expect(sleep.count == 1 && sleep[0].kind == "health.sleep" && sleep[0].tEventEndMs == t0 + 90 * 60_000)
        #expect(sleep[0].payload["type"] == "asleep_deep" && sleep[0].payload["value"] == 90 && sleep[0].payload["unit"] == "min")

        let workout = HealthSample(uuid: "w", type: Mapping.workout, startMs: t0, endMs: t0 + 45 * 60_000, fields: [
            "uuid": "w", "harmonized": ["value": 50, "description": "Traditional Strength Training", "totalEnergyBurned": 210],
        ])
        let w = try Mapping.records(workout, capturedMs: t0)[0]
        #expect(w.kind == "health.workout" && w.payload["type"] == "traditional_strength_training" && w.payload["value"] == 45)
        #expect(w.payload["harmonized"]?["totalEnergyBurned"] == 210)
    }

    @Test func workoutRoutesAreChunkedLikeTracks() throws {
        let locations: [JSONValue] = (0..<1300).map {
            ["timestamp": .number(Double(t0) / 1000 + Double($0)), "latitude": 37.33, "longitude": -122.0, "altitude": 10,
             "horizontalAccuracy": 4, "verticalAccuracy": 3, "speed": 2.5, "course": 90, "speedAccuracy": 0.3]
        }
        let route = HealthSample(uuid: "r", type: Mapping.route, startMs: t0, endMs: t0 + 1_299_000, fields: [
            "uuid": "r", "harmonized": ["count": 1, "routes": [["locations": .array(locations), "done": true]]],
        ])
        let records = try Mapping.records(route, capturedMs: t0)
        #expect(records.map(\.extID) == ["r|\(t0)", "r|\(t0 + 600_000)", "r|\(t0 + 1_200_000)"])
        #expect(records.map { samples($0).count } == [600, 600, 100])
        #expect(records.allSatisfy { $0.kind == "health.route" && $0.payload["harmonized"]?["routes"] == nil })
        let p = samples(records[0])[0]
        #expect(p["t_ms"] == .number(Double(t0)) && p["lat"] == 37.33 && p["accuracy_m"] == 4 && p["speed_accuracy"] == 0.3)
    }
}

/// 读健康库时不碰 HealthKit 的那几处判断（iPhone 上由 `HealthKitSource` 接上真的查询）。
struct HealthReadingTests {
    struct Garbled: Error {}
    struct Broken: Error {}

    func sample(_ uuid: String) -> HealthSample { FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0, uuid: uuid) }

    /// 少读一半、再少一半，直到只剩坏的那一个，才跳过它。和样本没关系的错原样抛，不跳过谁。
    @Test func aPageShrinksUntilOnlyTheBadOneIsLeft() async throws {
        var tried: [Int] = []
        // 第 40 个（从 0 数）是坏的。
        let page = try await HealthReading.page(limit: 500, unreadable: { $0 is Garbled }, read: { n in
            tried.append(n)
            if n > 40 { throw Garbled() }
            return HealthPage(samples: (0..<n).map { sample("\($0)") }, deleted: [], anchor: Data(), done: false)
        }, skip: { _ in throw Broken() })
        #expect(tried == [500, 250, 125, 62, 31] && page.samples.count == 31)

        let skipped = try await HealthReading.page(limit: 3, unreadable: { $0 is Garbled }, read: { _ in throw Garbled() }, skip: { error in
            #expect(error is Garbled)
            return HealthPage(samples: [], deleted: [], anchor: Data("next".utf8), done: false, bad: [.init(uuid: "x", type: hr, reason: "")])
        })
        #expect(skipped.bad.map(\.uuid) == ["x"])

        for error in [CollectError.locked as any Error, Broken()] {
            await #expect(throws: (any Error).self) {
                _ = try await HealthReading.page(limit: 500, unreadable: { $0 is Garbled }, read: { _ in throw error }, skip: { _ in
                    Issue.record("不该跳过")
                    return HealthPage(samples: [], deleted: [], anchor: Data(), done: true)
                })
            }
        }
    }

    /// 写不成 JSON 的只丢它自己，原因里不带数值。
    @Test func samplesAreConvertedOneByOne() {
        let (good, bad) = HealthReading.convert([1, .nan, 3], type: hr, uuid: { "u\($0)" }) { v in
            HealthSample(uuid: "u\(v)", type: hr, startMs: t0, endMs: t0, fields: try JSONValue(encoding: ["value": v]))
        }
        #expect(good.map(\.uuid) == ["u1.0", "u3.0"])
        #expect(bad == [HealthPage.Bad(uuid: "unan", type: hr, reason: "里面有写不成 JSON 的值")])
    }

    /// 里面的点：查到了用查到的；查不到的（出错、没有这个样本）写明少了；锁屏、取消不算查不到。
    @Test func missingDetailsAreMarkedLockedIsNot() async throws {
        let s = sample("a")
        let found = try await HealthReading.detailed(s) { ["points": 3] }
        #expect(found.fields == ["points": 3] && !found.detailsMissing)
        let none = try await HealthReading.detailed(s) { nil }
        let failed = try await HealthReading.detailed(s) { throw Broken() }
        #expect(none.detailsMissing && failed.detailsMissing && none.fields == s.fields && failed.fields == s.fields)
        await #expect(throws: CollectError.locked) { try await HealthReading.detailed(s) { throw CollectError.locked } }
        await #expect(throws: CancellationError.self) { try await HealthReading.detailed(s) { throw CancellationError() } }
    }

    /// 心电图的电压只留一串数；没查到点的是空的一串。
    @Test func voltagesBecomeAListOfNumbers() {
        func ecg(_ measurements: JSONValue) -> JSONValue { ["uuid": "e", "harmonized": ["count": 2, "voltageMeasurements": measurements]] }
        let full = HealthReading.compactVoltages(ecg([["harmonized": ["value": 0.1, "unit": "mcV"]], ["harmonized": ["value": -0.2, "unit": "mcV"]]]))
        #expect(full == ["uuid": "e", "harmonized": ["count": 2, "voltages": [0.1, -0.2], "voltage_unit": "mcV"]])
        #expect(HealthReading.compactVoltages(ecg([])) == ["uuid": "e", "harmonized": ["count": 2, "voltages": [], "voltage_unit": .null]])
    }
}

/// 系统给的定位点里，标成无效（负数）的不写；连续定位和锻炼路线一个样。
struct InvalidPointTests {
    /// 同一个点的两条来路：Core Location 给的，和 HealthKitReporter 从锻炼路线里读出来的。
    func both(accuracy: Double = 5, vertical: Double = 4, course: Double = 90, courseAccuracy: Double = 8, speed: Double = 1.5,
              speedAccuracy: Double = 0.5) -> [LocationPoint?] {
        [LocationPoint(CLLocation(coordinate: CLLocationCoordinate2D(latitude: 51.5, longitude: -0.12), altitude: 20, horizontalAccuracy: accuracy,
                                  verticalAccuracy: vertical, course: course, courseAccuracy: courseAccuracy, speed: speed,
                                  speedAccuracy: speedAccuracy, timestamp: Date(ms: t0))),
         Mapping.routePoint(["timestamp": .number(Double(t0) / 1000), "latitude": 51.5, "longitude": -0.12, "altitude": 20,
                             "horizontalAccuracy": .number(accuracy), "verticalAccuracy": .number(vertical), "course": .number(course),
                             "courseAccuracy": .number(courseAccuracy), "speed": .number(speed), "speedAccuracy": .number(speedAccuracy)])]
    }

    @Test func invalidValuesAreLeftOut() throws {
        let full = LocationPoint(tMs: t0, lat: 51.5, lon: -0.12, accuracyM: 5, altitude: 20, verticalAccuracyM: 4, speed: 1.5,
                                 speedAccuracy: 0.5, course: 90, courseAccuracy: 8)
        #expect(both() == [full, full])
        var still = full
        (still.speed, still.speedAccuracy, still.course, still.courseAccuracy) = (nil, nil, nil, nil)
        #expect(both(course: -1, speed: -1) == [still, still])                          // 值是 -1，精度没说
        #expect(both(courseAccuracy: -1, speedAccuracy: -1) == [still, still])          // 精度是 -1
        var flat = full
        (flat.altitude, flat.verticalAccuracyM) = (nil, nil)
        #expect(both(vertical: -1) == [flat, flat])
        #expect(both(accuracy: -1) == [nil, nil])                                       // 位置本身无效：整个点不要
        #expect(both(course: 0, courseAccuracy: 0, speed: 0, speedAccuracy: 0).allSatisfy { $0?.speed == 0 && $0?.course == 0 })
    }

    /// 路线里全是无效的点：和没有点一样，还是一条。
    @Test func aRouteOfInvalidPointsStillGoesOut() throws {
        let route = HealthSample(uuid: "r", type: Mapping.route, startMs: t0, endMs: t0 + 1000, fields: [
            "uuid": "r", "harmonized": ["count": 1, "routes": [["locations": [[
                "timestamp": .number(Double(t0) / 1000), "latitude": 0, "longitude": 0, "altitude": 0, "horizontalAccuracy": -1,
                "verticalAccuracy": -1, "course": -1, "speed": -1,
            ]], "done": true]]],
        ])
        let records = try Mapping.records(route, capturedMs: t0)
        #expect(records.map(\.extID) == ["r|\(t0)"] && records[0].payload["samples"] == [] && records[0].payload["details_missing"] == nil)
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
