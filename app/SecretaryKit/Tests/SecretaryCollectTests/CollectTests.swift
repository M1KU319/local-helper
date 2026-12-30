import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

// 采集：编的到访、编的手写 → 发件箱 → 假的 Mac（照 ingest.py 的规矩收）。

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

func key(_ category: CollectCategory, _ kind: String, _ extID: String, on platform: CollectPlatform = .iphone) -> FakeMac.Key {
    FakeMac.Key(source: category.source(on: platform), kind: kind, extID: extID)
}

/// 编的第 `i` 次到访：每次早一分钟；到达时间就是它的编号（`visitID`）。
func visit(_ i: Int, leftAfter: Int? = nil) -> Visit {
    Visit(arrivalMs: t0 - i * 60_000, departureMs: leftAfter.map { t0 - i * 60_000 + $0 }, lat: 51.5, lon: -0.12, accuracyM: 20)
}

func visitID(_ i: Int) -> String { String(t0 - i * 60_000) }

extension Outbox {
    /// 这几次到访写成发件箱里的一个文件。
    func addVisits(_ range: Range<Int>) throws {
        try add(range.map { Mapping.visit(visit($0), capturedMs: t0, tz: TimeZone(identifier: "UTC")!)! }, .location)
    }

    func pending() throws -> Int { try entries().reduce(0) { $0 + $1.count } }

    func decoded(_ entry: Entry) throws -> [CollectRecord] {
        try records(in: entry).map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
    }
}

extension FakeMac {
    /// 收到的每一条的种类，按收到的顺序。
    var kinds: [String] { received.map { try! JSONDecoder().decode(CollectRecord.self, from: $0).kind } }
    /// 收到的每一条的编号，按收到的顺序。
    var ids: [String] { received.map { try! JSONDecoder().decode(CollectRecord.self, from: $0).extID } }
}

struct CollectTests {
    let dir = TempDir()
    let clock = TestClock()

    func collector(_ sources: Collector.Sources = .init(), _ mac: FakeMac = FakeMac()) throws -> Collector {
        let clock = clock
        return try Collector(root: dir.url, sources: sources, uploader: mac, now: { clock.now }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    @Test func outboxKeepsEverythingUntilTheMacTakesIt() async throws {
        let mac = FakeMac()
        await mac.set(.unreachable)
        do {
            let c = try collector(.init(), mac)
            try c.outbox.addVisits(0..<50)
            await c.upload()
            #expect(try c.outbox.pending() == 50)
            #expect(await c.status().uploadError == "连不上家里的 Mac，稍后再试。")
        }
        // App 被杀、重开（读同一个目录）；Mac 上还没有这个接口：照样留着。
        await mac.set(.noEndpoint)
        let c = try collector(.init(), mac)
        await c.upload()
        #expect(try c.outbox.pending() == 50)
        #expect(await c.status().uploadError == "没有这个接口。")
        await mac.set(.accept)
        clock.advance(1000)
        await c.upload()
        #expect(try c.outbox.pending() == 0)
        #expect(await mac.current.count == 50)
        let status = await c.status()
        #expect(status.categories[.location]?.uploadedMs == t0 + 1000 && status.uploadError == nil)
    }

    // MARK: 到访的开关

    /// 装好以后关着：旧版问到过系统权限也不算你同意。不盯、不弹框，系统推来的也不记。
    @Test @MainActor func visitsAreOffUntilYouTurnThemOn() async throws {
        let location = FakeLocation(auth: .allowed)
        let hub = CollectHub(collector: try collector(.init(location: location)))
        await hub.run()
        var started = await location.started, requests = await location.requests
        #expect(!hub.status.visitsOn && !started && requests == 0)
        #expect(await !hub.collector.record(visit(0)))
        #expect(try hub.collector.outbox.entries().isEmpty)

        try await hub.setVisits(true)
        (started, requests) = (await location.started, await location.requests)
        #expect(hub.status.visitsOn && started && requests == 1)
        #expect(await hub.collector.record(visit(0)))
    }

    /// 打开了的重开以后还开着；关上就叫系统停下、之后到的不记，已经记下的照样送。
    @Test func turningVisitsOffStopsThem() async throws {
        let mac = FakeMac(), first = FakeLocation(auth: .notAsked)
        try await collector(.init(location: first), mac).setVisits(true)
        #expect(await first.started)

        let location = FakeLocation()
        let c = try collector(.init(location: location), mac)
        await c.followSwitch()
        #expect(await location.started)
        #expect(await c.record(visit(1)))
        try await c.setVisits(false)
        var started = await location.started
        let stops = await location.stops
        #expect(!started && stops == 1)
        #expect(await !c.record(visit(2)))
        await c.upload()
        #expect(await mac.ids == [visitID(1)])

        let last = FakeLocation(), again = try collector(.init(location: last), mac)
        await again.followSwitch()
        started = await last.started
        let on = await again.status().visitsOn
        #expect(!started && !on)
    }

    /// 你打开了、系统没给权限：不盯，也不算错；状态里说得出是拒绝。
    @Test func noPermissionMeansNoRecordsAndNoError() async throws {
        let location = FakeLocation(auth: .denied)
        let c = try collector(.init(location: location))
        try await c.setVisits(true)
        await c.upload()
        let s = await c.status(), started = await location.started
        #expect(s.visitsOn && !started && s.categories[.location]?.auth == .denied)
        #expect(s.categories.values.allSatisfy { $0.recorded == 0 && $0.error == nil && $0.pending == 0 })
        #expect(s.uploadError == nil && s.summary == "都送到 Mac 了")
    }

    /// 旧版的开关文件：打得开，到访关着，计数接着用，用过的最大“读到的时间”也接着用；旧书签下次存就没了。
    @Test func theStateOfAnOlderVersionIsRead() async throws {
        let state = dir.url.appending(path: "collect/state.json")
        try FileManager.default.createDirectory(at: state.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("""
            {"healthAnchors":{"HKQuantityTypeIdentifierHeartRate":"YQ=="},"parts":{},"motionStarts":[1],"recentPointMs":[2],
             "lastCapturedMs":\(t0 + 5000),"recorded":{"health":9,"location":3},"uploadedMs":{"location":7},"errors":{}}
            """.utf8).write(to: state)
        let mac = FakeMac()
        let c = try collector(.init(location: FakeLocation()), mac)
        let s = await c.status()
        #expect(s.broken.isEmpty && !s.visitsOn && s.categories[.location]?.recorded == 3 && s.categories[.location]?.uploadedMs == 7)
        try await c.setVisits(true)
        #expect(await c.record(visit(0)))
        await c.upload()
        #expect(await mac.current[key(.location, "location.visit", visitID(0))]?.tCapturedMs == t0 + 5001)
        #expect(try !String(decoding: Data(contentsOf: state), as: UTF8.self).contains("healthAnchors"))
    }

    // MARK: 到访的记录

    @Test func aVisitIsSentAgainWhenTheDepartureIsKnown() async throws {
        let mac = FakeMac()
        let c = try collector(.init(location: FakeLocation()), mac)
        try await c.setVisits(true)
        #expect(await c.record(visit(0)))
        await c.upload()
        _ = await c.record(visit(0, leftAfter: 3_600_000))
        await c.upload()
        let k = key(.location, "location.visit", visitID(0))
        #expect(await mac.versions[k]?.map(\.payload) == [
            ["lat": 51.5, "lon": -0.12, "accuracy_m": 20, "arrival_ms": .number(Double(t0))],
            ["lat": 51.5, "lon": -0.12, "accuracy_m": 20, "arrival_ms": .number(Double(t0)), "departure_ms": .number(Double(t0 + 3_600_000))],
        ])
        #expect(await mac.current[k]?.tEventEndMs == t0 + 3_600_000)
    }

    /// 到达、离开两个时间系统都没给：跳过这一次，后面的照记。只有离开时间的，编号前面加 `d`。
    @Test func aVisitWithoutAnyTimeIsSkipped() async throws {
        let c = try collector(.init(location: FakeLocation()))
        try await c.setVisits(true)
        #expect(await !c.record(Visit(arrivalMs: nil, departureMs: nil, lat: 51.5, lon: -0.12, accuracyM: 20)))
        #expect(try c.outbox.pending() == 0)
        #expect(await c.record(Visit(arrivalMs: nil, departureMs: t0, lat: 51.5, lon: -0.12, accuracyM: 20)))
        let r = try c.outbox.decoded(#require(c.outbox.entries().first))[0]
        #expect(r.extID == "d\(t0)" && r.tEventMs == t0 && r.tEventEndMs == nil && r.payload["arrival_ms"] == nil)
    }

    /// 手机的钟往回拨了 20 分钟：离开了的那一版还是比到达的新（不会因为“读到的时间”变早被当成旧的），重开过也一样。
    @Test func theClockIsSetBack() async throws {
        let mac = FakeMac()
        do {
            let c = try collector(.init(location: FakeLocation()), mac)
            try await c.setVisits(true)
            _ = await c.record(visit(0))
            await c.upload()
        }
        clock.advance(-1_200_000)
        let c = try collector(.init(location: FakeLocation()), mac)
        _ = await c.record(visit(0, leftAfter: 60_000))
        await c.upload()
        #expect(await mac.current[key(.location, "location.visit", visitID(0))]?.tEventEndMs == t0 + 60_000)
    }

    // MARK: 送

    /// 设置页那一行：真的读过、两处都是 0，才说“都送到 Mac 了”。
    @Test @MainActor func theSummaryOnlySaysAllSentWhenItIs() async throws {
        let mac = FakeMac()
        let c = try collector(.init(), mac)
        let hub = CollectHub(collector: c)
        #expect(hub.status.summary == "还没读")
        try c.outbox.addVisits(0..<2)
        await hub.refresh()
        #expect(hub.status.summary == "2 条没送")
        await mac.reject(kind: "location.visit")
        await hub.upload()
        #expect(hub.status.summary == "2 条 Mac 不收")
        for e in try c.outbox.quarantined() { try FileManager.default.removeItem(at: e.url) }
        await hub.refresh()
        #expect(hub.status.summary == "都送到 Mac 了")
        try FileManager.default.removeItem(at: c.outbox.directory)
        await hub.refresh()
        #expect(hub.status.summary.hasPrefix("读不出还剩多少："))
    }

    @Test func rejectedBatchesGoToQuarantineRevokedOnesStay() async throws {
        let mac = FakeMac()
        let c = try collector(.init(), mac)
        try c.outbox.addVisits(0..<5)
        await mac.set(.revoked)
        await c.upload()
        #expect(try c.outbox.pending() == 5)
        #expect(await c.status().uploadError == "被 Mac 拒了，这台设备可能已被吊销。")

        await mac.set(.reject)
        await c.upload()
        #expect(try c.outbox.pending() == 0)
        let s = await c.status()
        #expect(s.quarantined == 5 && s.uploadError == nil && s.refused == "到访 5 条：第 1 行：kind 不合法")

        await mac.set(.accept)
        try c.outbox.addVisits(5..<6)
        await c.upload()
        #expect(await mac.ids == [visitID(5)])
        #expect(await c.status().quarantined == 5)
    }

    @Test func batchesStayUnderTheSizeLimit() async throws {
        let mac = FakeMac()
        let c = try collector(.init(), mac)
        try c.outbox.addVisits(0..<9000)
        let entries = try c.outbox.entries()
        #expect(entries.count > 1 && entries.allSatisfy { $0.bytes <= Outbox.maxEntryBytes })
        await c.upload()
        #expect(try c.outbox.pending() == 0)
        #expect(await mac.current.count == 9000)
        #expect(await mac.batches.count >= 2)       // 每批不超过 1,000,000 字节（假 Mac 会拒）
    }

    @Test func eachLineIsWhatTheProtocolSays() throws {
        let r = CollectRecord(.location, kind: "location.visit", extID: "1", tEventMs: 5, tCapturedMs: 9,
                              payload: ["lat": 51.5, "lon": -0.12, "url": "https://example.org/a"])
        #expect(String(decoding: try r.line(), as: UTF8.self) ==
                #"{"ext_id":"1","kind":"location.visit","payload":{"lat":51.5,"lon":-0.12,"url":"https://example.org/a"},"source":"iphone:location","t_captured_ms":9,"t_event_ms":5}"#)
    }

    /// 能离开这台设备的只有这几对来源和种类。
    @Test func onlyTheseMayLeave() {
        func allowed(_ source: String, _ kind: String) -> Bool {
            var r = CollectRecord(.location, kind: kind, extID: "1", tEventMs: 1, tCapturedMs: 1, payload: [:])
            r.source = source
            return r.isAllowed
        }
        let good = [("iphone:location", "location.visit"), ("iphone:voice", "voice.memo"), ("iphone:manual", "owner.note"),
                    ("iphone:manual", "owner.correction"), ("mac:manual", "owner.note"), ("mac:manual", "owner.correction")]
        for (source, kind) in good { #expect(allowed(source, kind)) }
        for (source, kind) in [("iphone:location", "location.track"), ("iphone:health", "health.sample"), ("iphone:motion", "motion.activity"),
                               ("iphone:calendar", "calendar.event"), ("mac:location", "location.visit"), ("mac:voice", "voice.memo"),
                               ("iphone:voice", "owner.note"), ("iphone:manual", "voice.memo"), ("mac:manual", "owner.memory")] {
            #expect(!allowed(source, kind), "\(source) \(kind)")
        }
        #expect(CollectCategory.allCases.map { $0.source(on: .mac) } == ["iphone:location", "iphone:voice", "mac:manual"])
    }
}

struct CollectVectorTests {
    /// 仓库根的 `tests/vectors/collect-swift.json`。
    static let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "tests/vectors/collect-swift.json")

    struct Vectors: Decodable {
        struct Case: Decodable { var name, line: String }
        var cases: [Case]
        var upload_body, mac_upload_body: String
    }

    /// 同样的代码每次生成的字节一样；几种记录都有；两台设备各自的一批，就是各自那几行。
    @Test func vectorsAreStable() async throws {
        let a = try await CollectVectors.make(), b = try await CollectVectors.make()
        #expect(a == b)
        let v = try JSONDecoder().decode(Vectors.self, from: a)
        let records = try v.cases.map { try JSONDecoder().decode(CollectRecord.self, from: Data($0.line.utf8)) }
        #expect(records.allSatisfy { $0.isAllowed })
        #expect(Set(records.map { "\($0.source) \($0.kind)" }) == [
            "iphone:location location.visit", "iphone:voice voice.memo", "iphone:manual owner.note", "iphone:manual owner.correction",
            "mac:manual owner.note", "mac:manual owner.correction",
        ])
        func body(_ platform: CollectPlatform) -> String {
            let lines = zip(v.cases, records).filter { $0.1.source.hasPrefix("\(platform.rawValue):") }.map { Data($0.0.line.utf8) }
            return String(decoding: BatchBody.json(lines), as: UTF8.self)
        }
        #expect(v.upload_body == body(.iphone) && v.mac_upload_body == body(.mac))
    }

    /// 和提交的那份一样（改了拼记录的代码要重新 make vectors）。
    @Test func vectorsAreCommitted() async throws {
        #expect(try await CollectVectors.make() == Data(contentsOf: Self.file))
    }
}
