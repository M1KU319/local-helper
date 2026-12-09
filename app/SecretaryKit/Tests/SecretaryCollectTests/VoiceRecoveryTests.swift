import AVFoundation
import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

// 录音不能丢：ADTS 被杀也读得出、启动时找回、收尾、打断、空间、隐私。录音都是编的（静音）。

/// 写一段 ADTS 的 AAC 静音，再截掉尾巴 `cut` 字节（像写到一半被杀）。
func adts(_ url: URL, seconds: Double, cut: Int = 0) throws {
    try FakeRecorderEngine.writeSilence(seconds: seconds, to: url)
    if cut > 0 {
        let d = try Data(contentsOf: url)
        try d.prefix(d.count - cut).write(to: url)
    }
}

struct VoiceRecoveryTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac(maxChunkBytes: 1000), sources: Collector.Sources = .init()) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, now: { t0 }, timeZone: TimeZone(identifier: "UTC")!)
    }

    @Test func adtsCutMidFrameStillReads() throws {
        let c = try collector()
        let url = c.voice.recordingURL("x")
        try adts(url, seconds: 3, cut: 77)
        let d = VoiceStore.duration(url)
        #expect(d > 2 && d <= 3.1)   // 静音的帧很小，截掉 77 字节少了几帧
        #expect(try Data(contentsOf: url).prefix(2) == Data([0xFF, 0xF9]) || Data(contentsOf: url).prefix(2) == Data([0xFF, 0xF1]))
    }

    /// 没收尾的录音（recording-…）、改了名但没进清单的、0 字节的：打开 App 时前两种找回、照传，0 字节的删掉。
    @Test func orphansAreRecoveredAndSent() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("r1"), seconds: 2, cut: 50)
        try adts(c.voice.fileURL("r2"), seconds: 1)
        FileManager.default.createFile(atPath: c.voice.recordingURL("r3").path, contents: Data())
        #expect(try await c.recoverVoice().found.count == 2)
        let memos = await c.status().memos
        #expect(Set(memos.map(\.id)) == ["r1", "r2"] && memos.allSatisfy { $0.stop == .recovered })
        #expect(memos.first { $0.id == "r1" }!.durationS > 1.8)
        #expect(!FileManager.default.fileExists(atPath: c.voice.recordingURL("r3").path))
        await c.upload()
        let r = try #require(await mac.current[key(.voice, "voice.memo", "r1")])
        #expect(r.payload["stop"] == "recovered" && r.blobs?.first?.name == "r1.aac" && r.blobs?.first?.mime == "audio/aac")
        #expect(try await c.recoverVoice() == VoiceRecovery())
    }

    /// 清单里待传、文件还在、发件箱里却没有它的记录（写清单和写发件箱之间被杀）：补上记录。
    @Test func pendingMemoWithoutRecordGetsOne() async throws {
        let c = try collector()
        try adts(c.voice.recordingURL("p1"), seconds: 1)
        try await c.addVoiceMemo(id: "p1", file: c.voice.recordingURL("p1"), startMs: t0, endMs: t0 + 1000)
        for e in try c.outbox.entries() { try FileManager.default.removeItem(at: e.url) }
        #expect(try await c.recoverVoice().found == ["p1"])
        #expect(try c.outbox.entries().count == 1)
    }

    /// 时长从文件里读；停下的原因进记录；0 字节的不收。
    @Test func durationFromFileStopInPayloadEmptyRefused() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("d1"), seconds: 2)
        let m = try await c.addVoiceMemo(id: "d1", file: c.voice.recordingURL("d1"), startMs: t0, endMs: t0 + 9000, stop: .interrupted)
        #expect(m.durationS > 1.9 && m.durationS < 2.2)
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "d1")]?.payload["stop"] == "interrupted")

        FileManager.default.createFile(atPath: c.voice.recordingURL("e1").path, contents: Data())
        await #expect(throws: CollectError.emptyRecording) {
            try await c.addVoiceMemo(id: "e1", file: c.voice.recordingURL("e1"), startMs: t0, endMs: t0 + 1)
        }
        #expect(try c.outbox.entries().isEmpty)
        #expect(!FileManager.default.fileExists(atPath: c.voice.fileURL("e1").path))
    }

    /// 录音一条一批、排在别的类前面送。
    @Test func voiceGoesFirstAndAlone() async throws {
        let health = FakeHealth(types: [hr], samples: (0..<5).map { FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0 - $0) })
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, sources: .init(health: health))
        await c.collect(.health)
        try adts(c.voice.recordingURL("v1"), seconds: 1)
        try await c.addVoiceMemo(id: "v1", file: c.voice.recordingURL("v1"), startMs: t0, endMs: t0 + 1000)
        await c.upload()
        let order = await mac.received.map { try! JSONDecoder().decode(CollectRecord.self, from: $0).kind }
        #expect(order.first == "voice.memo" && order.count == 6)
        #expect(await mac.batches.first == 1)
    }

    /// 录音的记录被 Mac 拒了（422）：只隔离这一条，别的照送；列表里写“没传上去”和原因。
    @Test func rejectedVoiceIsQuarantinedAloneOthersGoOn() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.reject(kind: "voice.memo")
        let c = try collector(mac, sources: .init(health: health))
        try adts(c.voice.recordingURL("q1"), seconds: 1)
        try await c.addVoiceMemo(id: "q1", file: c.voice.recordingURL("q1"), startMs: t0, endMs: t0 + 1000)
        await c.collect(.health)
        await c.upload()
        let s = await c.status()
        let q = try #require(s.memos.first)
        #expect(q.state == .quarantined && q.problem == "Mac 不收：第 1 行：编的格式不对")
        #expect(s.quarantined == 1 && s.categories[.health]?.pending == 0)
        #expect(await mac.current.values.contains { $0.kind == "health.sample" })
        #expect(await c.voiceFile("q1") != nil)
    }

    /// 传块回 400（比如 0 字节的块）：只隔离这一条，发件箱不卡住。
    @Test func badChunkIsQuarantined() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.refuseChunks(true)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("b1"), seconds: 1)
        try await c.addVoiceMemo(id: "b1", file: c.voice.recordingURL("b1"), startMs: t0, endMs: t0 + 1000)
        await c.upload()
        #expect(await c.status().memos.first?.state == .quarantined)
        #expect(try c.outbox.entries().isEmpty)
    }

    /// 正在传的时候删掉：记录不送出去；先记了“送出过”，补一条 gone，Mac 上最后是 gone。
    @Test func deletingWhileUploadingSendsGoneNotTheMemo() async throws {
        let mac = FakeMac(maxChunkBytes: 100)
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: TimeZone(identifier: "UTC")!,
                              chunkPause: .milliseconds(300))
        try adts(c.voice.recordingURL("x1"), seconds: 2)
        try await c.addVoiceMemo(id: "x1", file: c.voice.recordingURL("x1"), startMs: t0, endMs: t0 + 2000)
        let upload = Task { await c.upload() }
        while await mac.puts < 1 { try await Task.sleep(for: .milliseconds(10)) }
        try await c.deleteVoiceMemo("x1")
        await upload.value
        await c.upload()
        let r = try #require(await mac.current[key(.voice, "voice.memo", "x1")])
        #expect(r.gone == true && r.blobs == nil)
        #expect(await mac.versions[key(.voice, "voice.memo", "x1")]?.count == 1)   // 录音的记录没送出去
        #expect(await c.status().uploadError == nil)
    }

    /// 已经传到 Mac 的：删的只是列表里这一行，不送 gone。
    @Test func deletingAnUploadedRowOnlyRemovesTheRow() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("u1"), seconds: 1)
        try await c.addVoiceMemo(id: "u1", file: c.voice.recordingURL("u1"), startMs: t0, endMs: t0 + 1000)
        await c.upload()
        try await c.deleteVoiceMemo("u1")
        await c.upload()
        #expect(await c.status().memos.isEmpty)
        #expect(await mac.current[key(.voice, "voice.memo", "u1")]?.gone == nil)
        #expect(await mac.versionCount == 1)
    }

    /// 定位点的最后一行写到一半（被杀）：跳过这一行，打开、送都不出错。
    @Test func brokenLastTrackLineIsSkipped() async throws {
        let mac = FakeMac()
        do {
            let c = try collector(mac, sources: .init(location: FakeLocation()))
            _ = await c.record(.points([LocationPoint(tMs: t0, lat: 51.5, lon: -0.12, accuracyM: 5),
                                        LocationPoint(tMs: t0 + 1000, lat: 51.5, lon: -0.12, accuracyM: 5)]))
        }
        let track = dir.url.appending(path: "collect/track.jsonl")
        let handle = try FileHandle(forWritingTo: track)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data(#"{"accuracy_m":5,"lat":51.5"#.utf8))
        try handle.close()
        let c = try collector(mac, sources: .init(location: FakeLocation()))
        #expect(await c.status().trackPoints == 2)
        await c.upload()
        #expect(await c.status().uploadError == nil)
        #expect(samples(await mac.current.values.first { $0.kind == "location.track" }).count == 2)
    }

    /// 录音页刷新不问权限（不每秒问一遍健康库）。
    @Test @MainActor func refreshWithoutAskingAgain() async throws {
        let health = FakeHealth(types: [hr])
        let hub = CollectHub(collector: try collector(sources: .init(health: health)))
        await hub.refresh()
        let asked = await health.authCalls
        for _ in 0..<5 { await hub.refresh(auth: false) }
        #expect(await health.authCalls == asked)
        #expect(hub.status.categories[.health]?.auth == .asked)
    }
}

/// 找回、发件箱、轮着送、“送出去过”：第二轮复查的几条。
struct VoiceRoundTwoTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac(maxChunkBytes: 100_000), sources: Collector.Sources = .init()) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, now: { t0 }, timeZone: TimeZone(identifier: "UTC")!)
    }

    /// 录音器正在写的文件，找回时跳过；存进清单以后不再算“在写”。
    @Test func recoverySkipsTheFileBeingWritten() async throws {
        let c = try collector()
        c.voice.writing.insert("w1")
        try adts(c.voice.recordingURL("w1"), seconds: 1)
        #expect(try await c.recoverVoice() == VoiceRecovery())
        #expect(FileManager.default.fileExists(atPath: c.voice.recordingURL("w1").path))
        try await c.addVoiceMemo(id: "w1", file: c.voice.recordingURL("w1"), startMs: t0, endMs: t0 + 1000)
        #expect(!c.voice.writing.contains("w1"))
    }

    /// 一个文件出错不挡别的；`recording-X` 和 `X.aac` 都在的，两个都收下（换一个编号）。
    @Test func recoveryKeepsGoingPastABadFile() async throws {
        let c = try collector()
        let bad = c.voice.recordingURL("bad")
        try FileManager.default.createDirectory(at: bad, withIntermediateDirectories: false)
        try Data("x".utf8).write(to: bad.appending(path: "inside"))
        try adts(c.voice.recordingURL("x1"), seconds: 1)
        try adts(c.voice.fileURL("x1"), seconds: 2)
        let r = try await c.recoverVoice()
        #expect(r.found.count == 2 && r.found.contains("x1") && r.failed.count == 1 && r.failed[0].hasPrefix("recording-bad.aac："))
        #expect(await c.status().memos.count == 2)
    }

    /// “送出去过”写进清单：送了、回答丢了，重开 App 再删，照样补 gone。
    @Test func attemptedSurvivesARestart() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do {
            let c = try collector(mac)
            try adts(c.voice.recordingURL("s1"), seconds: 1)
            try await c.addVoiceMemo(id: "s1", file: c.voice.recordingURL("s1"), startMs: t0, endMs: t0 + 1000)
            await mac.set(.unreachable)
            await c.upload()
        }
        let c = try collector(mac)
        #expect(await c.status().memos.first?.attempted == true)
        try await c.deleteVoiceMemo("s1")
        await mac.set(.accept)
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "s1")]?.gone == true)
    }

    /// 录音和别的类轮着送：一条录音、一批别的、再一条录音。
    @Test func voiceAndOthersTakeTurns() async throws {
        let health = FakeHealth(types: [hr], samples: (0..<3).map { FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0 - $0) })
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, sources: .init(health: health))
        for id in ["v1", "v2"] {
            try adts(c.voice.recordingURL(id), seconds: 1)
            try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        }
        await c.collect(.health)
        await c.upload()
        let kinds = await mac.received.map { try! JSONDecoder().decode(CollectRecord.self, from: $0).kind }
        #expect(kinds == ["voice.memo", "health.sample", "health.sample", "health.sample", "voice.memo"])
        #expect(await mac.batches == [1, 3, 1])
    }

    /// 录音一直传不上去（Mac 回 500）：这一轮不再送录音，别的类照送；录音页看得到原因。
    @Test func aFailingVoiceDoesNotBlockOthers() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.breakChunks(true)
        let c = try collector(mac, sources: .init(health: health))
        try adts(c.voice.recordingURL("f1"), seconds: 1)
        try await c.addVoiceMemo(id: "f1", file: c.voice.recordingURL("f1"), startMs: t0, endMs: t0 + 1000)
        await c.collect(.health)
        await c.upload()
        let s = await c.status()
        #expect(s.categories[.health]?.pending == 0 && s.categories[.voice]?.pending == 1)
        #expect(s.memos.first?.state == .pending && s.uploadError == "编的：Mac 那边出错了")
        await mac.breakChunks(false)
        await c.upload()
        #expect(await c.status().memos.first?.state == .uploaded)
    }

    /// 发件箱先记序号、再写条目：崩在两步之间留下的是“号记了、条目没有”，下一条跳过这个号，不重用。
    @Test func outboxSkipsANumberThatWasRecordedButNotWritten() throws {
        let box = try Outbox(root: dir.url)
        let r = CollectRecord(.motion, kind: "motion.activity", extID: "1", tEventMs: 1, tCapturedMs: 1, payload: [:])
        try Data("1".utf8).write(to: box.seqURL)
        try box.add([r], .motion)
        #expect(try box.entries().map(\.seq) == [2] && box.lastSeq() == 2)
    }

    /// 列表里那一行：找回的、接着上一段录的标出来。
    @Test func rowsSayRecoveredAndContinued() {
        var m = VoiceMemo(id: "a", startMs: t0, endMs: t0, durationS: 1, tzOffsetMin: 0, sha256: "", size: 52_000, stop: .recovered)
        #expect(m.statusText() == "上次没录完，已找回 · 待传 · 52 KB")
        m.stop = .user
        m.continues = "z"
        m.state = .uploaded
        #expect(m.statusText() == "接着上一段 · 已传到 Mac")
        #expect(m.deletingText.hasPrefix("这里删的只是列表里这一行"))
    }
}

/// 第三轮复查：录音没送成以后先送别的类、传文件没成这一轮不再送录音、删除时先补 gone。
struct VoiceRoundThreeTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac, sources: Collector.Sources = .init(), pause: Duration? = nil) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, now: { t0 }, timeZone: TimeZone(identifier: "UTC")!,
                      chunkPause: pause)
    }

    func memo(_ c: Collector, _ id: String, seconds: Double = 1) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    func kinds(_ mac: FakeMac) async -> [String] {
        await mac.received.map { try! JSONDecoder().decode(CollectRecord.self, from: $0).kind }
    }

    /// M2：录音这一条上一轮出错了：下一轮先送别的类。
    @Test func afterAFailedVoiceOthersGoFirst() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, sources: .init(health: health))
        try await memo(c, "v1")
        await c.collect(.health)
        await mac.breakChunks(true)
        await c.upload()
        #expect(await kinds(mac) == ["health.sample"])
        await health.add([FakeHealth.quantity(hr, 61, unit: "count/min", atMs: t0 + 1)])
        await c.collect(.health)
        await mac.breakChunks(false)
        await c.upload()
        #expect(await kinds(mac) == ["health.sample", "health.sample", "voice.memo"])
    }

    /// M2：送的时候时间到了被取消，也算没送成：下一轮先送别的类。
    @Test func afterACancelledVoiceOthersGoFirst() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let mac = FakeMac(maxChunkBytes: 40)    // 静音的文件很小：一块 40 字节，好分成几块
        let c = try collector(mac, sources: .init(health: health), pause: .milliseconds(100))
        try await memo(c, "v1", seconds: 2)
        await c.collect(.health)
        let round = Task { await c.upload() }
        while await mac.puts < 1 { try await Task.sleep(for: .milliseconds(5)) }
        round.cancel()
        await round.value
        #expect(await kinds(mac).isEmpty)
        await c.upload()
        #expect(await kinds(mac) == ["health.sample", "voice.memo"])
    }

    /// M2：传文件那一步没成（这一条进了隔离区）：这一轮不再送录音，别的类照送；下一轮再送下一条录音。
    @Test func aVoiceThatCouldNotSendItsFileStopsVoiceForThisRound() async throws {
        let health = FakeHealth(types: [hr], samples: [FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0)])
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac, sources: .init(health: health))
        try await memo(c, "big", seconds: 3)
        try await memo(c, "small", seconds: 0.2)
        let small = try #require(await c.status().memos.first { $0.id == "small" })
        await mac.limitFiles(to: small.size)
        await c.collect(.health)
        await c.upload()
        var memos = await c.status().memos
        #expect(memos.first { $0.id == "big" }?.state == .quarantined && memos.first { $0.id == "small" }?.state == .pending)
        #expect(await kinds(mac) == ["health.sample"])
        await c.upload()
        memos = await c.status().memos
        #expect(memos.first { $0.id == "small" }?.state == .uploaded)
    }

    /// M4：删除时先补 gone 再写清单：写清单出错（像崩在两步之间），gone 已经在发件箱里，文件也删了。
    @Test func deleteWritesGoneBeforeTheList() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "d1")
        await mac.set(.unreachable)
        await c.upload()                       // 送出去过（回答没回来）
        let list = c.voice.directory.appending(path: "memos.json")
        try FileManager.default.removeItem(at: list)
        try FileManager.default.createDirectory(at: list.appending(path: "x"), withIntermediateDirectories: true)
        await #expect(throws: (any Error).self) { try await c.deleteVoiceMemo("d1") }
        let gone = try c.outbox.entries().flatMap { try c.outbox.records(in: $0) }
            .map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
        #expect(gone.map(\.extID) == ["d1"] && gone[0].gone == true)
        #expect(!FileManager.default.fileExists(atPath: c.voice.fileURL("d1").path))
    }
}

/// 录音页的录音器：用假的录音器、假的播放器测（不碰麦克风）。
@MainActor
struct VoiceRecorderTests {
    let dir = TempDir()
    let player = FakePlayerEngine()

    func hub(_ engine: FakeRecorderEngine, free: Int64 = 1_000_000_000, limit: TimeInterval = VoiceRecorder.limit,
             resumeWindow: Duration = VoiceRecorder.resumeWindow, mac: FakeMac = FakeMac(maxChunkBytes: 100_000)) throws -> CollectHub {
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: TimeZone(identifier: "UTC")!)
        return CollectHub(collector: c, recorder: VoiceRecorder(engine: engine, freeSpace: { free }, limit: limit,
                                                                resumeWindow: resumeWindow),
                          player: VoicePlayer(engine: player))
    }

    /// 等清单里有 n 条，按时间先后返回。
    func waitForMemos(_ hub: CollectHub, _ n: Int = 1) async throws -> [VoiceMemo] {
        for _ in 0..<300 {
            await hub.refresh(auth: false)
            if hub.status.memos.count >= n { return hub.status.memos.reversed() }
            try await Task.sleep(for: .milliseconds(10))
        }
        throw CancellationError()
    }

    func oldMemo(_ h: CollectHub) async throws {
        try adts(h.collector.voice.recordingURL("old"), seconds: 1)
        try await h.collector.addVoiceMemo(id: "old", file: h.collector.voice.recordingURL("old"), startMs: t0, endMs: t0 + 1000)
    }

    /// 连点两下开始，只起一个录音器。
    @Test func doubleStartStartsOnce() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        async let a: Void = h.recorder.start()
        async let b: Void = h.recorder.start()
        _ = await (a, b)
        #expect(engine.starts == 1 && h.recorder.phase == .recording)
    }

    /// 剩余空间不到 200 MB：不录，说明原因。
    @Test func lowDiskRefuses() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine, free: 150_000_000)
        await h.recorder.start()
        #expect(engine.starts == 0 && h.recorder.phase == .idle)
        #expect(h.recorder.failure == "手机剩余空间不到 200 MB，没开始录。先腾出点地方再录。")
    }

    /// 被打断：这一段马上存成一条（interrupted），等着；打断结束、系统让接着来：自动开新的一段，记录里带 continues。
    /// App 不在前台：停下发一条、又开始了再发一条；系统连发两次“开始”“结束”，各只算一次。
    @Test func interruptionSavesTheSegmentAndResumesAsANewMemo() async throws {
        let engine = FakeRecorderEngine()
        let mac = FakeMac(maxChunkBytes: 100_000)
        let h = try hub(engine, mac: mac)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.interrupt()
        engine.interrupt()
        #expect(h.recorder.phase == .interrupted && h.recorder.active)
        let first = try #require(try await waitForMemos(h).first)
        #expect(first.stop == .interrupted && first.continues == nil)
        engine.endInterruption(mayResume: true)
        engine.endInterruption(mayResume: true)
        #expect(h.recorder.phase == .recording && engine.starts == 2 && engine.closes == 0)
        #expect(told == ["录音停在第 1 分钟：被打断了。已录的部分存下了。", "打断结束，又开始录了（新的一段），麦克风开着。"])
        h.recorder.stop()
        let memos = try await waitForMemos(h, 2)
        #expect(memos[1].stop == .user && memos[1].continues == first.id && engine.closes == 1)
        await h.upload()
        #expect(await mac.current[key(.voice, "voice.memo", memos[1].id)]?.payload["continues"] == .string(first.id))
        #expect(await mac.current[key(.voice, "voice.memo", first.id)]?.payload["continues"] == nil)
    }

    /// 打断结束、系统不让接着来：停在那里（回到没在录，关会话）。
    @Test func interruptionEndWithoutResumeStopsThere() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        engine.interrupt()
        engine.endInterruption(mayResume: false)
        #expect(h.recorder.phase == .idle && engine.starts == 1 && engine.closes == 1 && h.recorder.lastStop == .interrupted)
        #expect(try await waitForMemos(h).count == 1)
    }

    /// 被打断着按停止：不再接着录，之后系统说可以了也不开。
    @Test func stopWhileInterruptedMeansNoResume() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        engine.interrupt()
        h.recorder.stop()
        engine.endInterruption(mayResume: true)
        #expect(h.recorder.phase == .idle && engine.starts == 1 && engine.closes == 1)
    }

    /// 系统说可以接着来，但开不了：回到没在录，说为什么（不在前台时发通知）。
    @Test func resumeRefusedSaysWhy() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.interrupt()
        engine.refuseNextStart = true
        engine.endInterruption(mayResume: true)
        #expect(h.recorder.phase == .idle && engine.closes == 1)
        #expect(told.count == 2 && told[1].hasPrefix("打断结束了，但没能接着录：") && h.recorder.failure == told[1])
    }

    /// 4 小时上限按每一段算：接着录的新一段也是录满上限自己停。
    @Test func limitCountsPerSegment() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine, limit: 0.3)
        await h.recorder.start()
        engine.interrupt()
        engine.endInterruption(mayResume: true)
        let memos = try await waitForMemos(h, 2)
        #expect(memos.map(\.stop) == [.interrupted, .limit] && h.recorder.phase == .idle && h.recorder.lastStop == .limit)
    }

    /// 录音器出错停了、App 在后台：通知说停在第几分钟、为什么；记录里原因是 failed。
    @Test func failureInBackgroundIsToldAndRecorded() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.fail()
        let m = try #require(try await waitForMemos(h).first)
        #expect(m.stop == .failed && told == ["录音停在第 1 分钟：录音器出错停了。已录的部分存下了。"])
        #expect(h.recorder.lastStop == .failed && h.recorder.phase == .idle)
    }

    /// 录音器不闲着时不能放旧录音（录着、被打断等着）；停了就能放。
    @Test func noPlaybackUnlessIdle() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        try await oldMemo(h)
        await h.recorder.start()
        #expect(await h.playable("old") == nil)
        engine.interrupt()
        #expect(await h.playable("old") == nil)
        try await h.togglePlay("old")
        #expect(h.player.playing == nil)
        h.recorder.stop()
        #expect(await h.playable("old") != nil)
    }

    /// N1：先放旧录音，放着的时候开始录：先停掉播放，而且不关会话（关了会把要开始的录音一起停掉）。
    @Test func startingToRecordStopsPlaybackWithoutClosingTheSession() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        try await oldMemo(h)
        try await h.togglePlay("old")
        #expect(h.player.playing == "old" && player.playingURL != nil)
        await h.recorder.start()
        #expect(h.player.playing == nil && player.playingURL == nil && player.releases == 0 && h.recorder.phase == .recording)
        player.finish()   // 晚到的“放完了”
        #expect(player.releases == 0)
    }

    /// 放完、点停、删掉正在放的这一条：录音器闲着，就关会话。
    @Test func stoppingPlaybackWhenIdleClosesTheSession() async throws {
        let h = try hub(FakeRecorderEngine())
        try await oldMemo(h)
        try await h.togglePlay("old")
        player.finish()
        #expect(h.player.playing == nil && player.releases == 1)
        try await h.togglePlay("old")
        try await h.deleteMemo("old")
        #expect(h.player.playing == nil && player.playingURL == nil && player.releases == 2)
    }

    /// App 在后台：时长、音量不再刷新；回到前台接着刷新。
    @Test func noTickingInBackground() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        try await Task.sleep(for: .milliseconds(250))
        h.recorder.setForeground(false)
        let frozen = h.recorder.elapsed
        try await Task.sleep(for: .milliseconds(350))
        #expect(h.recorder.elapsed == frozen)
        h.recorder.setForeground(true)
        try await Task.sleep(for: .milliseconds(250))
        #expect(h.recorder.elapsed > frozen)
    }

    /// M1：打断超过时限（真的是 5 分钟）才结束：不自动接着录，回到没在录，页面和通知都说一句。
    @Test func noAutoResumeAfterALongInterruption() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine, resumeWindow: .milliseconds(100))
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.interrupt()
        try await Task.sleep(for: .milliseconds(200))
        engine.endInterruption(mayResume: true)
        #expect(h.recorder.phase == .idle && engine.starts == 1 && engine.closes == 1)
        #expect(h.recorder.failure == "打断超过 5 分钟，没有自动接着录。" && told.last == "打断超过 5 分钟，没有自动接着录。")
        #expect(VoiceRecorder.resumeWindow == .seconds(300))
    }

    /// M3：刚点开始就被打断、一帧都没录上：不报错，不存；接着录的那一段不带 continues（前面没有存下的）。
    @Test func anEmptySegmentIsDroppedQuietly() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        engine.writeNothing = true
        engine.interrupt()
        engine.endInterruption(mayResume: true)
        h.recorder.stop()
        let memos = try await waitForMemos(h)
        try await Task.sleep(for: .milliseconds(100))
        await h.refresh(auth: false)
        #expect(h.status.memos.count == 1 && memos[0].continues == nil && h.recorder.failure == nil)
    }

    /// M3：中间那一段是空的：再下一段接的是再上一段。
    @Test func anEmptySegmentIsSkippedInTheChain() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        engine.interrupt()
        engine.endInterruption(mayResume: true)
        engine.writeNothing = true
        engine.interrupt()
        engine.endInterruption(mayResume: true)
        h.recorder.stop()
        let memos = try await waitForMemos(h, 2)
        try await Task.sleep(for: .milliseconds(100))
        await h.refresh(auth: false)
        #expect(h.status.memos.count == 2 && memos[1].continues == memos[0].id && h.recorder.failure == nil)
    }

    /// M5：放旧录音时被打断：播放停下，那一行回到“播放”（录音器闲着，会话也关了）。
    @Test func playbackInterruptedGoesBackToPlay() async throws {
        let h = try hub(FakeRecorderEngine())
        try await oldMemo(h)
        try await h.togglePlay("old")
        player.interrupt()
        #expect(h.player.playing == nil && player.playingURL == nil && player.releases == 1)
    }

    /// 通知的权限：按开始、有了麦克风以后、开始录之前问（真的钩子只在还没问过时弹框）；空间不够、没麦克风、
    /// 被打断后自动接着录的新一段，都不问。
    @Test func notificationsAreAskedWhenRecordingStarts() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        var asked: [Int] = []
        h.recorder.askNotifications = { asked.append(engine.starts) }
        await h.recorder.start()
        #expect(asked == [0] && engine.starts == 1)
        engine.interrupt()
        engine.endInterruption(mayResume: true)
        #expect(engine.starts == 2 && asked == [0])
        h.recorder.stop()

        let low = FakeRecorderEngine()
        let h2 = try hub(low, free: 1)
        h2.recorder.askNotifications = { asked.append(-1) }
        await h2.recorder.start()
        low.permission = false
        let h3 = try hub(low)
        h3.recorder.askNotifications = { asked.append(-2) }
        await h3.recorder.start()
        #expect(asked == [0] && low.starts == 0)
    }

    /// 没给麦克风：不录，说去哪里开。
    @Test func noPermission() async throws {
        let engine = FakeRecorderEngine()
        engine.permission = false
        let h = try hub(engine)
        await h.recorder.start()
        #expect(engine.starts == 0 && h.recorder.failure?.hasPrefix("没有麦克风的权限") == true)
    }
}
