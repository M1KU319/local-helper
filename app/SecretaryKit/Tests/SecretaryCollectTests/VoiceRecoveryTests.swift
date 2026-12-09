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
        #expect(try await c.recoverVoice() == 2)
        let memos = await c.status().memos
        #expect(Set(memos.map(\.id)) == ["r1", "r2"] && memos.allSatisfy { $0.stop == .recovered })
        #expect(memos.first { $0.id == "r1" }!.durationS > 1.8)
        #expect(!FileManager.default.fileExists(atPath: c.voice.recordingURL("r3").path))
        await c.upload()
        let r = try #require(await mac.current[key(.voice, "voice.memo", "r1")])
        #expect(r.payload["stop"] == "recovered" && r.blobs?.first?.name == "r1.aac" && r.blobs?.first?.mime == "audio/aac")
        #expect(try await c.recoverVoice() == 0)
    }

    /// 清单里待传、文件还在、发件箱里却没有它的记录（写清单和写发件箱之间被杀）：补上记录。
    @Test func pendingMemoWithoutRecordGetsOne() async throws {
        let c = try collector()
        try adts(c.voice.recordingURL("p1"), seconds: 1)
        try await c.addVoiceMemo(id: "p1", file: c.voice.recordingURL("p1"), startMs: t0, endMs: t0 + 1000)
        for e in try c.outbox.entries() { try FileManager.default.removeItem(at: e.url) }
        #expect(try await c.recoverVoice() == 1)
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

/// 录音页的录音器：用假的录音器测（不碰麦克风）。
@MainActor
struct VoiceRecorderTests {
    let dir = TempDir()

    func hub(_ engine: FakeRecorderEngine, free: Int64 = 1_000_000_000) throws -> CollectHub {
        let c = try Collector(root: dir.url, sources: .init(), uploader: FakeMac(maxChunkBytes: 100_000), now: { t0 },
                              timeZone: TimeZone(identifier: "UTC")!)
        return CollectHub(collector: c, recorder: VoiceRecorder(engine: engine, freeSpace: { free }))
    }

    func waitForMemo(_ hub: CollectHub) async throws -> VoiceMemo {
        for _ in 0..<200 {
            await hub.refresh(auth: false)
            if let m = hub.status.memos.first { return m }
            try await Task.sleep(for: .milliseconds(10))
        }
        throw CancellationError()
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

    /// 被打断：暂停；打断结束接着录进同一个文件；App 不在前台时发通知。按停止：存进清单，原因是“用户停的”。
    @Test func interruptionPausesResumesAndNotifies() async throws {
        let engine = FakeRecorderEngine(startAt: 125)
        let h = try hub(engine)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.interrupt()
        #expect(h.recorder.phase == .paused && told == ["录音在第 2 分钟被打断，暂停了；打断结束后接着录。"])
        engine.resume()
        #expect(h.recorder.phase == .recording)
        h.recorder.setForeground(true)
        h.recorder.stop()
        let m = try await waitForMemo(h)
        #expect(m.stop == .user && m.durationS > 120 && told.count == 1)
        #expect(h.recorder.lastStop == nil)
    }

    /// 录音器出错停了、App 在后台：通知说停在第几分钟、为什么；记录里原因是 failed。
    @Test func failureInBackgroundIsToldAndRecorded() async throws {
        let engine = FakeRecorderEngine(startAt: 61)
        let h = try hub(engine)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.fail()
        let m = try await waitForMemo(h)
        #expect(m.stop == .failed && told == ["录音停在第 1 分钟：录音器出错停了。已录的部分存下了。"])
        #expect(h.recorder.lastStop == .failed)
    }

    /// 录音的时候不能放旧录音；停了就能放。
    @Test func noPlaybackWhileRecording() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        try adts(h.collector.voice.recordingURL("old"), seconds: 1)
        try await h.collector.addVoiceMemo(id: "old", file: h.collector.voice.recordingURL("old"), startMs: t0, endMs: t0 + 1000)
        await h.recorder.start()
        #expect(await h.playable("old") == nil)
        h.recorder.stop()
        _ = try await waitForMemo(h)
        #expect(await h.playable("old") != nil)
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

    /// 没给麦克风：不录，说去哪里开。
    @Test func noPermission() async throws {
        let engine = FakeRecorderEngine()
        engine.permission = false
        let h = try hub(engine)
        await h.recorder.start()
        #expect(engine.starts == 0 && h.recorder.failure?.hasPrefix("没有麦克风的权限") == true)
    }
}
