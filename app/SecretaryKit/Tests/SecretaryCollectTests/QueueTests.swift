import Foundation
import Synchronization
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 一条送不出去的记录，不挡住后面的；同一条不重复送。数据是编的。
struct QueueTests {
    let dir = TempDir()
    let clock = TestClock()

    func collector(_ mac: any BatchUploader, _ sources: Collector.Sources = .init()) throws -> Collector {
        let clock = clock
        return try Collector(root: dir.url, sources: sources, uploader: mac, now: { clock.now }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func huge(_ id: String, bytes: Int = 1_100_000) -> HealthSample {
        HealthSample(uuid: id, type: hr, startMs: t0, endMs: t0, fields: ["uuid": .string(id), "note": .string(String(repeating: "x", count: bytes))])
    }

    func runs(_ n: Int, from: Int = 0) -> [MotionActivity] {
        (from..<from + n).map { MotionActivity(startMs: t0 - $0 * 60_000, confidence: 2, running: true) }
    }

    func dentist() async -> FakeCalendar {
        let calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("b", "看牙", atMs: t0 + 3_600_000))
        return calendar
    }

    func pending(_ c: Collector) throws -> Int { try c.outbox.entries().reduce(0) { $0 + $1.count } }

    // MARK: 太大的

    /// 一条太大、切不开的：放进隔离区，说得清是什么、为什么；后面的日历照送。之后送成了别的，那句话也还在。
    @Test func tooBigDoesNotBlockTheRest() async throws {
        let mac = FakeMac()
        let motion = FakeMotion()
        let c = try collector(mac, .init(health: FakeHealth(types: [hr], samples: [huge("big")]), motion: motion, calendar: await dentist()))
        await c.collectAll()
        await c.upload()
        #expect(await mac.current.keys.map(\.extID) == ["b"])
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 1 && s.uploadError == nil)
        #expect(s.refused == "健康 1 条太大（1.1 MB，最多 524 KB），切不开")

        await motion.add(runs(1))
        await c.collectAll()
        await c.upload()
        #expect(await mac.current.count == 2)
        #expect(await c.status().refused == s.refused)
        #expect(try await collector(mac).status().refused == s.refused)        // 重开以后也在
    }

    /// 已经在发件箱里的一条太大的：一样不挡后面的。
    @Test func tooBigAlreadyWaiting() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(calendar: await dentist()))
        for (id, bytes) in [("big", 1_100_000), ("payload", 600_000)] {
            let r = try Mapping.records(huge(id, bytes: bytes), capturedMs: t0)
            try c.outbox.add(r, .health)
        }
        await c.collect(.calendar)
        await c.upload()
        #expect(await mac.current.keys.map(\.extID) == ["b"])
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 2 && s.refused != nil)
    }

    /// 外层说正文太大（413，没有里面的错误）：拆开再送。
    @Test func outer413SplitsTheBatch() async throws {
        let mac = FakeMac()
        await mac.limitBody(to: 700)
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(20))))
        await c.collect(.motion)
        await c.upload()
        #expect(await mac.current.count == 20)
        #expect(try pending(c) == 0 && c.outbox.quarantined().isEmpty)
    }

    /// 外层什么都说太大（外层没加密，谁都能伪造）：记录和录音都留着、不进隔离区，说一句；不会一直拆下去。好了以后都送到。
    @Test func outer413IsNotARefusal() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(3000)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        for (i, id) in ["r1", "r2"].enumerated() {
            try adts(c.voice.recordingURL(id), seconds: 1 + Double(i) / 4)
            try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        }
        let before = try pending(c)
        await mac.limitBody(to: 10)
        await c.upload()
        #expect(await mac.uploads < 50)
        #expect(try pending(c) == before && c.outbox.quarantined().isEmpty)
        var s = await c.status()
        #expect(s.memos.allSatisfy { $0.state == .pending } && s.refused == nil)
        #expect(s.uploadError?.contains("太大") == true)

        await mac.limitBody(to: 1_000_000)
        await c.upload()
        s = await c.status()
        #expect(s.pending == 0 && s.uploadError == nil && s.memos.allSatisfy { $0.state == .uploaded })
        #expect(await mac.current.count == before)
    }

    /// 只有一条单独送也被外层说太大：它留着，别的都送到；录音的文件传上去了、记录被说太大，也留着。
    @Test func oneThatTheOuterLayerCallsTooBig() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(20))))
        try c.outbox.add([CollectRecord(.motion, kind: "motion.activity", extID: "long", tEventMs: t0, tCapturedMs: t0,
                                        payload: ["note": .string(String(repeating: "字", count: 1000))])], .motion)
        await c.collect(.motion)
        await mac.limitBody(to: 2000)
        await c.upload()
        #expect(await mac.current.count == 20)
        #expect(try pending(c) == 1 && c.outbox.quarantined().isEmpty)
        #expect(await c.status().uploadError?.contains("太大") == true)

        let other = TempDir(), mac2 = FakeMac(maxChunkBytes: 100_000)
        let v = try Collector(root: other.url, sources: .init(), uploader: mac2, now: { t0 })
        try adts(v.voice.recordingURL("r"), seconds: 0.2)
        let size = try VoiceStore.fingerprint(v.voice.recordingURL("r")).size
        try await v.addVoiceMemo(id: "r", file: v.voice.recordingURL("r"), startMs: t0, endMs: t0 + 1000)
        let record = try v.outbox.entries()[0].bytes
        try #require(size < record - 1)
        await mac2.limitBody(to: size)
        await v.upload()
        #expect(await mac2.files.count == 1)
        #expect(await mac2.current.isEmpty)
        #expect(await v.status().memos.first?.state == .pending)
        #expect(try v.outbox.entries().count == 1 && v.outbox.quarantined().isEmpty)
    }

    /// 配对的钥匙这时读不出来：不送、不算没配对，说得出原因；读得出来了照常送。
    @Test func unreadableKeysAreSaid() async throws {
        actor Locked: BatchUploader {
            let mac = FakeMac(maxChunkBytes: 100_000)
            var problem: KeysProblem? = .locked
            nonisolated let maxBatchBytes = 1_000_000, maxChunkBytes = 100_000
            var paired: Bool { get throws { if let problem { throw SecretaryError.keysUnreadable(problem) }; return true } }
            func unlock() { problem = nil }
            func upload(_ records: [Data]) async throws -> BatchReceipt { try await mac.upload(records) }
            func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
            func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
            func memos(_ extIDs: [String]) async throws -> [MemoText] { try await mac.memos(extIDs) }
        }
        let locked = Locked()
        let c = try collector(locked)
        try adts(c.voice.recordingURL("r"), seconds: 1)
        try await c.addVoiceMemo(id: "r", file: c.voice.recordingURL("r"), startMs: t0, endMs: t0 + 1000)
        await c.upload()
        await #expect(throws: SecretaryError.keysUnreadable(.locked)) { try await c.fetchTexts(opening: true) }
        let s = await c.status()
        #expect(s.paired && s.memos[0].state == .pending && !s.memos[0].attempted)
        #expect(s.uploadError == SecretaryError.keysUnreadable(.locked).message)
        #expect(await locked.mac.uploads == 0)
        await locked.unlock()
        await c.upload()
        let sent = await c.status()
        #expect(sent.memos[0].state == .uploaded && sent.uploadError == nil)
    }

    /// 十分钟里点特别多的一段定位：切成几条，每条装得下、编号是自己第一个点的时间，一个点都不少；重装一遍不多出来。
    @Test func bigTrackIsCut() async throws {
        let points = (0..<9000).map {
            LocationPoint(tMs: t0 + $0 * 60, lat: 51.507351 + Double($0) * 1e-6, lon: -0.127758, accuracyM: 4.5, altitude: 11.25,
                          verticalAccuracyM: 3.5, speed: 1.4, speedAccuracy: 0.3, course: 87.5, courseAccuracy: 5)
        }
        let mac = FakeMac()
        let c = try collector(mac, .init(location: FakeLocation()))
        _ = await c.record(.points(points))
        let track = dir.url.appending(path: "collect/track.jsonl"), journal = try Data(contentsOf: track)
        await c.upload()
        let tracks = await mac.current.values.filter { $0.kind == "location.track" }.sorted { $0.tEventMs < $1.tEventMs }
        #expect(tracks.count > 1)
        #expect(tracks.flatMap { samples($0) }.compactMap { $0["t_ms"]?.number.map { Int($0) } } == points.map(\.tMs))
        for t in tracks {
            #expect(t.extID == String(t.tEventMs) && samples(t).first?["t_ms"]?.number == Double(t.tEventMs))
            #expect(samples(t).last?["t_ms"]?.number.map { Int($0) } == t.tEventEndMs)
        }
        #expect(await c.status().quarantined == 0)
        // 装好了、书签没挪就被杀：再装一遍。
        try journal.write(to: track)
        let again = try collector(mac, .init(location: FakeLocation()))
        await again.upload()
        #expect(await mac.versionCount == tracks.count)
    }

    /// 一串特别长的心跳：切成几条；在手机上删了它，每一条都送 gone。
    @Test func longHeartbeatSeriesIsCut() async throws {
        let beats: [JSONValue] = (0..<40_000).map { ["timeSinceSeriesStart": .number(Double($0) * 0.8125), "precededByGap": false, "done": false] }
        let type = "HKDataTypeIdentifierHeartbeatSeries"
        let series = HealthSample(uuid: "s", type: type, startMs: t0, endMs: t0 + 32_500_000,
                                  fields: ["uuid": "s", "harmonized": ["count": 40_000, "measurements": .array(beats)]])
        let short = HealthSample(uuid: "short", type: type, startMs: t0, endMs: t0 + 60_000,
                                 fields: ["uuid": "short", "harmonized": ["count": 2, "measurements": .array(Array(beats[..<2]))]])
        let health = FakeHealth(types: [type], samples: [series, short])
        let mac = FakeMac()
        let c = try collector(mac, .init(health: health))
        await c.collect(.health)
        await c.upload()
        func parts() async -> [CollectRecord] {
            await mac.current.values.filter { $0.extID.hasPrefix("s|") }.sorted { ($0.payload["from"]?.number ?? 0) < ($1.payload["from"]?.number ?? 0) }
        }
        let sent = await parts()
        #expect(sent.count > 1 && sent.allSatisfy { $0.payload["series"] == "s" })
        let all = sent.flatMap { r -> [JSONValue] in if case .array(let a)? = r.payload["harmonized"]?["measurements"] { a } else { [] } }
        #expect(all == beats)
        #expect(await mac.current.values.contains { $0.extID == "short" })

        clock.advance(1000)
        await health.delete("s", type: type)
        await health.delete("short", type: type)
        await c.collect(.health)
        await c.upload()
        #expect(await parts().count == sent.count)
        #expect(await mac.current.values.allSatisfy { $0.gone == true })
        #expect(await c.status().quarantined == 0)
    }

    // MARK: 一批里有一条不行的

    /// 一批里有一条 Mac 永远收不了：只隔离这一条，同一个文件里的、后面文件里的都送到。
    @Test func oneRefusedAmongMany() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(40)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        await mac.poison(String(t0 - 7 * 60_000), status: 422)
        await c.upload()
        #expect(await mac.current.count == 40)
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 1 && s.refused == "运动 1 条：第 1 行：编的格式不对")
        let kept = try c.outbox.records(in: c.outbox.quarantined()[0]).map { try JSONDecoder().decode(CollectRecord.self, from: $0).extID }
        #expect(kept == [String(t0 - 7 * 60_000)])
    }

    /// 有一类没获准采集（403）：它留在手机上，不进隔离区，别的类照送。哪一类先写进发件箱都一样。允许以后接着送，一条不少、不重。
    @Test(arguments: [CollectCategory.motion, .calendar]) func oneRefusedSourceDoesNotBlockTheOthers(denied: CollectCategory) async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(40)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        await mac.deny(denied)
        await c.upload()
        let allowed: CollectCategory = denied == .motion ? .calendar : .motion
        #expect(Set(await mac.current.keys.map(\.source)) == [allowed.source])
        var s = await c.status()
        #expect(s.categories[allowed]?.pending == 0 && s.categories[denied]?.pending == (denied == .motion ? 40 : 1))
        #expect(s.quarantined == 0 && s.refused == nil && s.uploadError?.contains(denied.title) == true)

        await mac.deny(denied, false)
        await c.upload()
        s = await c.status()
        let received = await mac.received.count, current = await mac.current.count
        #expect(received == 41 && current == 41)
        #expect(s.pending == 0 && s.uploadError == nil)
    }

    /// 没获准的那一类攒了很多个文件：一轮只问一次，不一个文件一个文件地试。
    @Test func aRefusedSourceIsAskedOncePerRound() async throws {
        let mac = FakeMac()
        let motion = FakeMotion()
        let c = try collector(mac, .init(motion: motion, calendar: await dentist()))
        for i in 0..<20 {
            await motion.add(runs(1, from: i))
            await c.collect(.motion)
        }
        await c.collect(.calendar)
        #expect(try c.outbox.entries().count == 21)
        await mac.deny(.motion)
        await c.upload()
        let current = await mac.current.count, uploads = await mac.uploads
        #expect(current == 1 && uploads <= 3)
        #expect(try pending(c) == 20)
    }

    /// 一条让 Mac 出错（500）的：它留着下次再试，别的都送到；好了以后它也送到。
    @Test func oneThatBreaksTheMac() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(40)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        let bad = [String(t0 - 7 * 60_000), String(t0 - 8 * 60_000), String(t0 - 30 * 60_000)]
        for id in bad { await mac.poison(id, status: 500) }
        await c.upload()
        #expect(await mac.current.count == 38)
        var s = await c.status()
        #expect(s.pending == 3 && s.quarantined == 0 && s.uploadError?.contains("编的：Mac 收这一批时出错了") == true)
        for id in bad { await mac.poison(id, status: nil) }
        await c.upload()
        s = await c.status()
        #expect(await mac.current.count == 41 && s.pending == 0 && s.uploadError == nil)
    }

    /// Mac 整个坏了（什么都回 500）：试一阵就停，不把发件箱拆碎，好了以后照送。
    @Test func brokenMacStopsTheRound() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(3000)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        let files = try c.outbox.entries().map(\.url.lastPathComponent)
        for i in 0..<3000 { await mac.poison(String(t0 - i * 60_000), status: 500) }
        await mac.poison("b", status: 500)
        await c.upload()
        #expect(await mac.uploads < 50)
        #expect(try c.outbox.entries().map(\.url.lastPathComponent) == files)
        #expect(await c.status().uploadError == "编的：Mac 收这一批时出错了")
        for i in 0..<3000 { await mac.poison(String(t0 - i * 60_000), status: nil) }
        await mac.poison("b", status: nil)
        await c.upload()
        #expect(try pending(c) == 0)
    }

    /// 一个文件里连着很多条都让 Mac 出错：不拆完，但后面的文件、同一个文件里后面的都送到。
    @Test func manyThatBreakTheMac() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(400)), calendar: await dentist()))
        await c.collect(.motion)
        await c.collect(.calendar)
        let order = try c.outbox.records(in: c.outbox.entries()[0]).map { try JSONDecoder().decode(CollectRecord.self, from: $0).extID }
        for id in order[..<100] { await mac.poison(id, status: 500) }
        await c.upload()
        #expect(await mac.current.keys.contains { $0.extID == "b" })
        for _ in 0..<8 { await c.upload() }
        #expect(await mac.current.count == 301)
        #expect(await c.status().pending == 100)
    }

    /// 发件箱里有一个文件读不成记录：隔离它，别的照送。
    @Test func unreadableEntryDoesNotBlock() async throws {
        let mac = FakeMac()
        let c = try collector(mac, .init(motion: FakeMotion(activities: runs(1)), calendar: await dentist()))
        await c.collect(.motion)
        try Data("{不是 JSON\n".utf8).write(to: c.outbox.entries()[0].url)
        await c.collect(.calendar)
        await c.upload()
        let s = await c.status()
        #expect(await mac.current.keys.map(\.extID) == ["b"])
        #expect(s.pending == 0 && s.quarantined == 1 && s.refused != nil)
    }

    /// 定位的那一行写到一半被杀，接着又记了点：半行不算，别的点照装，采集照样打得开。
    @Test func halfALineInTheMiddleOfTheTrack() async throws {
        let mac = FakeMac()
        func points(_ from: Int) -> LocationEvent { .points((0..<2).map { LocationPoint(tMs: t0 + (from + $0) * 1000, lat: 51.5, lon: -0.12, accuracyM: 5) }) }
        _ = try await collector(mac).record(points(0))
        let track = dir.url.appending(path: "collect/track.jsonl")
        try (Data(contentsOf: track) + Data(#"{"accuracy_m":5,"lat":51.5"#.utf8)).write(to: track)
        _ = try await collector(mac).record(points(10))
        let c = try collector(mac, .init(calendar: await dentist()))
        #expect(await c.status().trackPoints == 4)
        await c.collect(.calendar)
        await c.upload()
        #expect(await samples(mac.current.values.first { $0.kind == "location.track" }).count == 4)
        #expect(await mac.current.count == 2)
    }

    /// 前一条录音一直传不上去（Mac 回 500、手机上的文件没了）：后面录的照传。
    @Test func aStuckRecordingDoesNotBlockLaterOnes() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        for (i, id) in ["r1", "r2", "r3"].enumerated() {
            try adts(c.voice.recordingURL(id), seconds: 1 + Double(i) / 4)
            try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        }
        try FileManager.default.removeItem(at: c.voice.fileURL("r1"))
        await mac.poison("r2", status: 500)
        await c.upload()
        let memos = await c.status().memos
        #expect(memos.first { $0.id == "r3" }?.state == .uploaded)
        #expect(memos.first { $0.id == "r2" }?.state == .pending)
        #expect(await c.status().uploadError != nil)
    }

    // MARK: 同时送两次（B22）

    /// 停在“配对了没有”那一问上的 Mac。
    actor SlowMac: BatchUploader {
        let mac = FakeMac(maxChunkBytes: 100_000)
        var held: [CheckedContinuation<Void, Never>] = []
        var isPaired = true, open = false
        nonisolated let maxBatchBytes = 1_000_000
        nonisolated let maxChunkBytes = 100_000

        var paired: Bool {
            get async {
                if !open { await withCheckedContinuation { held.append($0) } }
                return isPaired
            }
        }
        var asked: Int { held.count }
        func answer(_ paired: Bool) {
            isPaired = paired
            open = true
            held.forEach { $0.resume() }
            held = []
        }
        func hold() { open = false }

        func upload(_ records: [Data]) async throws -> BatchReceipt { await Task.yield(); return try await mac.upload(records) }
        func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
        func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
        func memos(_ extIDs: [String]) async throws -> [MemoText] { try await mac.memos(extIDs) }
    }

    /// 问配没配对还没回来时又起了一次：只送一遍。没配对、取消了、出错了以后都还能再送。
    @Test func twoUploadsAtOnceSendOnce() async throws {
        let slow = SlowMac()
        let motion = FakeMotion(activities: runs(5))
        let c = try collector(slow, .init(motion: motion))
        await c.collect(.motion)
        func both(_ paired: Bool) async {
            async let one: Void = c.upload()
            async let two: Void = c.upload()
            for _ in 0..<200 where await slow.asked < 2 { await Task.yield() }
            await slow.answer(paired)
            _ = await (one, two)
            await slow.hold()
        }
        await both(false)
        #expect(await slow.mac.uploads == 0)
        await both(true)
        #expect(await slow.mac.uploads == 1)
        #expect(await slow.mac.current.count == 5)

        await motion.add(runs(1, from: -1))
        clock.advance(120_000)
        await c.collect(.motion)
        let cancelled = Task { await c.upload() }
        while await slow.asked == 0 { await Task.yield() }
        cancelled.cancel()
        await slow.answer(true)
        await cancelled.value
        #expect(await slow.mac.uploads == 1)
        await slow.mac.set(.unreachable)
        await c.upload()
        await slow.mac.set(.accept)
        await c.upload()
        #expect(await slow.mac.current.count == 6)
    }

    /// 上一趟还卡在路上时又来了一次到访：马上写进发件箱，不在内存里等（这时 App 被杀就没了）；卡着的那一趟通了，把它也带上。
    @Test @MainActor func anEventIsWrittenWhileTheLastUploadIsStuck() async throws {
        let slow = SlowMac(), location = FakeLocation()
        let hub = CollectHub(collector: try collector(slow, .init(location: location)))
        func visit(_ i: Int) { location.send(.visit(Visit(arrivalMs: t0 + i, departureMs: nil, lat: 1, lon: 2, accuracyM: 5))) }
        func until(_ done: () async throws -> Bool) async throws {
            for _ in 0..<500 where try await !done() { try await Task.sleep(for: .milliseconds(10)) }
        }
        hub.listen()
        visit(1)
        try await until { await slow.asked == 1 }
        visit(2)
        try await until { try pending(hub.collector) == 2 }
        #expect(try pending(hub.collector) == 2)
        #expect(await slow.mac.uploads == 0)
        await slow.answer(true)
        try await until { await slow.mac.current.count == 2 }
        #expect(await slow.mac.current.count == 2)
    }

    // MARK: 文件名（B25）

    /// 正在送的那一批删的时候，不会删掉后来写的：文件名不会撞，序号重新用了也一样。
    @Test func namesNeverCollide() throws {
        let box = try Outbox(root: dir.url)
        let r = CollectRecord(.motion, kind: "motion.activity", extID: "1", tEventMs: 1, tCapturedMs: 1, payload: [:])
        try box.add([r], .motion)
        let sending = try box.entries()
        try box.remove(sending)
        try box.add([r], .motion)
        #expect(try box.entries()[0].url.lastPathComponent != sending[0].url.lastPathComponent)
        try box.remove(sending)
        try box.quarantine(sending)
        #expect(try box.entries().count == 1 && box.quarantined().isEmpty)
        // 先后照序号；序号从现有文件里最大的往上加，没有别的文件要记。
        try box.add([r], .health)
        #expect(try box.entries().map(\.category) == [.motion, .health])
        #expect(try FileManager.default.contentsOfDirectory(atPath: box.directory.path).count == 2)
    }
}
