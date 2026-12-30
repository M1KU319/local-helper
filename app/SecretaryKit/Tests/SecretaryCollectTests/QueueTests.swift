import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 一条送不出去的记录，不挡住后面的；同一条不重复送。数据是编的。
struct QueueTests {
    let dir = TempDir()

    func collector(_ mac: any BatchUploader, _ sources: Collector.Sources = .init()) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, platform: .iphone, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 一条带着很长一段字的到访：格式照旧，就是大。
    func huge(_ id: String, _ text: String) -> CollectRecord {
        CollectRecord(.location, kind: "location.visit", extID: id, tEventMs: t0, tCapturedMs: t0, payload: ["note": .string(text)])
    }

    func memo(_ c: Collector, _ id: String, seconds: Double) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    // MARK: 太大的

    /// 有几条太大、切不开：放进隔离区，说得清是什么、为什么；同一个文件里的、后面的照送。之后送成了别的，那句话也还在。
    @Test func tooBigDoesNotBlockTheRest() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.add([huge("big", String(repeating: "x", count: 600_000))], .location)
        try c.outbox.addVisits(0..<3)
        let note = try await c.addNote("编的")
        await c.upload()
        #expect(await Set(mac.ids) == [visitID(0), visitID(1), visitID(2), note.id])
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 1 && s.uploadError == nil && s.refused?.contains("payload 太大") == true)

        try c.outbox.addVisits(3..<4)
        await c.upload()
        #expect(await mac.current.count == 5)
        #expect(await c.status().refused == s.refused)
        #expect(try await collector(mac).status().refused == s.refused)        // 重开以后也在
    }

    /// 外层说正文太大（413，没有里面的错误）：拆开再送。
    @Test func outer413SplitsTheBatch() async throws {
        let mac = FakeMac()
        await mac.limitBody(to: 700)
        let c = try collector(mac)
        try c.outbox.addVisits(0..<20)
        await c.upload()
        #expect(await mac.current.count == 20)
        #expect(try c.outbox.pending() == 0 && c.outbox.quarantined().isEmpty)
    }

    /// 外层什么都说太大（外层没加密，谁都能伪造）：记录和录音都留着、不进隔离区，说一句；不会一直拆下去。好了以后都送到。
    @Test func outer413IsNotARefusal() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try c.outbox.addVisits(0..<3000)
        for i in 0..<60 { try await c.addNote("编的 \(i)") }
        for (i, id) in ["r1", "r2"].enumerated() { try await memo(c, id, seconds: 1 + Double(i) / 4) }
        let before = try c.outbox.pending()
        await mac.limitBody(to: 10)
        await c.upload()
        #expect(await mac.uploads < 100)
        #expect(try c.outbox.pending() == before && c.outbox.quarantined().isEmpty)
        var s = await c.status()
        #expect(s.memos.allSatisfy { $0.state == .pending } && s.notes.allSatisfy { $0.state == .pending } && s.refused == nil)
        #expect(s.uploadError?.contains("太大") == true)

        await mac.limitBody(to: 1_000_000)
        await c.upload()
        s = await c.status()
        #expect(s.pending == 0 && s.uploadError == nil && s.memos.allSatisfy { $0.state == .uploaded } && s.notes.allSatisfy { $0.state == .uploaded })
        #expect(await mac.current.count == before)
    }

    /// 只有一条单独送也被外层说太大：它留着，别的都送到；录音的文件传上去了、记录被说太大，也留着。
    @Test func oneThatTheOuterLayerCallsTooBig() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try c.outbox.add([huge("long", String(repeating: "字", count: 1000))], .location)
        try c.outbox.addVisits(0..<20)
        await mac.limitBody(to: 2000)
        await c.upload()
        #expect(await mac.current.count == 20)
        #expect(try c.outbox.pending() == 1 && c.outbox.quarantined().isEmpty)
        #expect(await c.status().uploadError?.contains("太大") == true)

        let other = TempDir(), mac2 = FakeMac(maxChunkBytes: 100_000)
        let v = try Collector(root: other.url, sources: .init(), uploader: mac2, now: { t0 })
        try await memo(v, "r", seconds: 0.2)
        let size = try VoiceStore.fingerprint(v.voice.fileURL("r")).size, record = try v.outbox.entries()[0].bytes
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
            var deviceID: String? { get async throws { if let problem { throw SecretaryError.keysUnreadable(problem) }; return await mac.deviceID } }
            func unlock() { problem = nil }
            func upload(_ records: [Data]) async throws -> BatchReceipt { try await mac.upload(records) }
            func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
            func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
            func erased(kind: String, among ids: [String]) async throws -> [String] { try await mac.erased(kind: kind, among: ids) }
        }
        let locked = Locked()
        let c = try collector(locked)
        try await memo(c, "r", seconds: 1)
        let note = try await c.addNote("编的")
        await c.upload()
        let s = await c.status()
        #expect(s.paired && s.device == nil && s.memos[0].state == .pending && !s.memos[0].attempted && !s.notes[0].attempted)
        #expect(s.uploadError == SecretaryError.keysUnreadable(.locked).message)
        #expect(await locked.mac.uploads == 0)
        // 更正要知道现在是哪台设备：读不出来就说原因，不存。
        await #expect(throws: SecretaryError.keysUnreadable(.locked)) { try await c.addCorrection("编的", of: note.id) }
        #expect(await c.status().notes.count == 1)
        await locked.unlock()
        await c.upload()
        let sent = await c.status()
        #expect(sent.memos[0].state == .uploaded && sent.notes[0].state == .uploaded && sent.uploadError == nil)
    }

    // MARK: 一批里有一条不行的

    /// 一批里有一条 Mac 永远收不了：只隔离这一条，同一个文件里的、后面文件里的都送到。
    @Test func oneRefusedAmongMany() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<40)
        try c.outbox.addVisits(40..<41)
        await mac.poison(visitID(7), status: 422)
        await c.upload()
        #expect(await mac.current.count == 40)
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 1 && s.refused == "到访 1 条：第 1 行：编的格式不对")
        #expect(try c.outbox.decoded(c.outbox.quarantined()[0]).map(\.extID) == [visitID(7)])
    }

    /// 有一类没获准采集（403）：它留在手机上，不进隔离区，别的类照送。哪一类先写进发件箱都一样。允许以后接着送，一条不少、不重。
    @Test(arguments: CollectCategory.allCases) func oneRefusedSourceDoesNotBlockTheOthers(denied: CollectCategory) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try c.outbox.addVisits(0..<4)
        try await memo(c, "r", seconds: 1)
        for i in 0..<4 { try await c.addNote("编的 \(i)") }
        await mac.deny(denied)
        await c.upload()
        #expect(Set(await mac.current.keys.map(\.source)) == Set(CollectCategory.allCases.filter { $0 != denied }.map { $0.source() }))
        var s = await c.status()
        for category in CollectCategory.allCases {
            #expect(s.categories[category]?.pending == (category != denied ? 0 : category == .voice ? 1 : 4))
        }
        #expect(s.quarantined == 0 && s.refused == nil && s.uploadError != nil)
        if denied != .voice { #expect(s.uploadError == "\(denied.title)没有获准采集、保留，留在这台设备上，允许以后接着送。") }

        await mac.deny(denied, false)
        await c.upload()
        s = await c.status()
        let received = await mac.received.count, current = await mac.current.count
        #expect(received == 9 && current == 9)
        #expect(s.pending == 0 && s.uploadError == nil)
    }

    /// 没获准的那一类攒了很多个文件：一轮只问一次，不一个文件一个文件地试。
    @Test(arguments: [CollectCategory.location, .manual]) func aRefusedSourceIsAskedOncePerRound(denied: CollectCategory) async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        for i in 0..<20 {
            try c.outbox.addVisits(i..<i + 1)
            try await c.addNote("编的 \(i)")
        }
        await mac.deny(denied)
        await c.upload()
        let current = await mac.current.count, uploads = await mac.uploads
        #expect(current == 20 && uploads == (denied == .location ? 21 : 2))
        #expect(try c.outbox.pending() == 20)
    }

    /// 一条让 Mac 出错（500）的：它留着下次再试，别的都送到；好了以后它也送到。
    @Test func oneThatBreaksTheMac() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<40)
        try c.outbox.addVisits(40..<41)
        let bad = [7, 8, 30].map(visitID)
        for id in bad { await mac.poison(id, status: 500) }
        await c.upload()
        #expect(await mac.current.count == 38)
        var s = await c.status()
        #expect(s.pending == 3 && s.quarantined == 0 && s.uploadError == "编的：Mac 收这一批时出错了")
        for id in bad { await mac.poison(id, status: nil) }
        await c.upload()
        s = await c.status()
        #expect(await mac.current.count == 41 && s.pending == 0 && s.uploadError == nil)
    }

    /// Mac 整个坏了（什么都回 500）：试一阵就停，不把发件箱拆碎，好了以后照送。
    @Test func brokenMacStopsTheRound() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<3000)
        try c.outbox.addVisits(3000..<3001)
        let files = try c.outbox.entries().map(\.url.lastPathComponent)
        for i in 0..<3001 { await mac.poison(visitID(i), status: 500) }
        await c.upload()
        #expect(await mac.uploads < 50)
        #expect(try c.outbox.entries().map(\.url.lastPathComponent) == files)
        #expect(await c.status().uploadError == "编的：Mac 收这一批时出错了")
        for i in 0..<3001 { await mac.poison(visitID(i), status: nil) }
        await c.upload()
        #expect(try c.outbox.pending() == 0)
    }

    /// 一个文件里连着很多条都让 Mac 出错：不拆完，但后面的文件、同一个文件里后面的都送到。
    @Test func manyThatBreakTheMac() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<400)
        try c.outbox.addVisits(400..<401)
        for i in 0..<100 { await mac.poison(visitID(i), status: 500) }
        await c.upload()
        #expect(await mac.ids.contains(visitID(400)))
        for _ in 0..<8 { await c.upload() }
        #expect(await mac.current.count == 301)
        #expect(await c.status().pending == 100)
    }

    /// 发件箱里有文件读不成记录（到访的、手写的）：隔离它，别的照送。
    @Test func unreadableEntryDoesNotBlock() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<1)
        try await c.addNote("编的：写坏了的")
        for e in try c.outbox.entries() { try Data("{不是 JSON\n".utf8).write(to: e.url) }
        try c.outbox.addVisits(1..<2)
        let good = try await c.addNote("编的")
        await c.upload()
        let s = await c.status()
        #expect(await Set(mac.ids) == [visitID(1), good.id])
        #expect(s.pending == 0 && s.quarantined == 2 && s.refused?.hasSuffix("这台设备上存坏了，读不出来") == true)
    }

    /// 前一条录音一直传不上去（Mac 回 500、手机上的文件没了）：后面录的照传。
    @Test func aStuckRecordingDoesNotBlockLaterOnes() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        for (i, id) in ["r1", "r2", "r3"].enumerated() { try await memo(c, id, seconds: 1 + Double(i) / 4) }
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

        var deviceID: String? {
            get async {
                if !open { await withCheckedContinuation { held.append($0) } }
                return isPaired ? "dev_1" : nil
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
        func erased(kind: String, among ids: [String]) async throws -> [String] { try await mac.erased(kind: kind, among: ids) }
    }

    /// 问配没配对还没回来时又起了一次：只送一遍。没配对、取消了、出错了以后都还能再送。
    @Test func twoUploadsAtOnceSendOnce() async throws {
        let slow = SlowMac()
        let c = try collector(slow)
        try c.outbox.addVisits(0..<5)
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

        try c.outbox.addVisits(5..<6)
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
        try await hub.collector.setVisits(true)
        func until(_ done: () async throws -> Bool) async throws {
            for _ in 0..<500 where try await !done() { try await Task.sleep(for: .milliseconds(10)) }
        }
        hub.listen()
        location.send(visit(1))
        try await until { await slow.asked == 1 }
        location.send(visit(2))
        try await until { try hub.collector.outbox.pending() == 2 }
        #expect(try hub.collector.outbox.pending() == 2)
        #expect(await slow.mac.uploads == 0)
        await slow.answer(true)
        try await until { await slow.mac.current.count == 2 }
        #expect(await slow.mac.current.count == 2)
    }

    // MARK: 文件名（B25）

    /// 正在送的那一批删的时候，不会删掉后来写的：文件名不会撞，序号重新用了也一样。
    @Test func namesNeverCollide() throws {
        let box = try Outbox(root: dir.url)
        try box.addVisits(0..<1)
        let sending = try box.entries()
        try box.remove(sending)
        try box.addVisits(0..<1)
        #expect(try box.entries()[0].url.lastPathComponent != sending[0].url.lastPathComponent)
        try box.remove(sending)
        try box.quarantine(sending)
        #expect(try box.entries().count == 1 && box.quarantined().isEmpty)
        // 先后照序号；序号从现有文件里最大的往上加，没有别的文件要记。
        let note = ManualNote(kind: .note, text: "编的", writtenMs: 1, tzOffsetMin: 0)
        try box.add([note.record(on: .mac, capturedMs: 1)], .manual)
        #expect(try box.entries().map(\.category) == [.location, .manual])
        #expect(try FileManager.default.contentsOfDirectory(atPath: box.directory.path).count == 2)
    }
}
