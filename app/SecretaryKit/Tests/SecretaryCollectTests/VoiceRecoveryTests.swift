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

extension Collector {
    /// 照这一行现在的样子点删除（确认框一开就点）。
    @discardableResult
    func deleteVoiceMemo(_ id: String) throws -> Bool {
        try deleteVoiceMemo(#require(memos.first { $0.id == id }))
    }

    /// 同上，手写的。
    func deleteNote(_ id: String) throws {
        let shown = try #require(NoteRemoval(id, in: notes))
        let changed = try deleteNote(shown)
        #expect(changed == nil)
    }

    /// 从这时起，存开关和计数的那一步先做这件事（抛错就是存不下）；nil 是好了。
    func beforeSavingState(_ work: (@Sendable () throws -> Void)?) {
        writeState = { state, url in
            try work?()
            try JSONEncoder().encode(state).write(to: url, options: .atomic)
        }
    }
}

/// 送记录的那一刻（Mac 收下以前）先做一件事的 Mac：仿“刚好在这时出事”“卡在路上”。
actor HookMac: BatchUploader {
    let mac: FakeMac
    nonisolated let maxBatchBytes = 1_000_000
    nonisolated let maxChunkBytes = 100_000
    var onUpload: @Sendable () async throws -> Void = {}
    var onPut: @Sendable () async throws -> Void = {}
    /// 问有没有彻底删过时，拿 Mac 本来的回答改成什么、做什么。
    var onAsk: @Sendable ([String]) async throws -> [String] = { $0 }
    /// 来过几批（没让它送到的也算）。
    private(set) var tried = 0

    init(_ mac: FakeMac = FakeMac(maxChunkBytes: 100_000)) { self.mac = mac }

    func beforeUpload(_ work: @escaping @Sendable () async throws -> Void) { onUpload = work }

    /// 每传一块文件以前先做的事。
    func beforePut(_ work: @escaping @Sendable () async throws -> Void) { onPut = work }

    /// Mac 答完有没有彻底删过、回答还在路上时做的事；返回的才是 App 收到的。
    func afterAsk(_ work: @escaping @Sendable ([String]) async throws -> [String]) { onAsk = work }

    var deviceID: String? { get async { await mac.deviceID } }
    func upload(_ records: [Data]) async throws -> BatchReceipt {
        tried += 1
        try await onUpload()
        return try await mac.upload(records)
    }
    func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
    func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut {
        try await onPut()
        return try await mac.put(sha256, chunk)
    }
    func erased(kind: String, among ids: [String]) async throws -> [String] {
        try await onAsk(mac.erased(kind: kind, among: ids))
    }
}

/// 这个文件改不了、删不掉（仿盘出错）；`false` 是好了。
func freeze(_ url: URL, _ on: Bool) throws {
    try FileManager.default.setAttributes([.immutable: on], ofItemAtPath: url.path)
}

struct VoiceRecoveryTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac(maxChunkBytes: 1000)) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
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

    /// 录的时候钟往回拨了，结束比开始还早：结束照录了多久算，Mac 收得下。没往回拨的照原来的，不拿时长去改。
    @Test func aClockSetBackDoesNotEndBeforeItStarts() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("back"), seconds: 2)
        let back = try await c.addVoiceMemo(id: "back", file: c.voice.recordingURL("back"), startMs: t0, endMs: t0 - 3_600_000)
        #expect(back.durationS > 1.9 && back.endMs == t0 + Int((back.durationS * 1000).rounded()))
        try adts(c.voice.recordingURL("given"), seconds: 1)
        #expect(try await c.addVoiceMemo(id: "given", file: c.voice.recordingURL("given"), startMs: t0, endMs: t0 - 1, durationS: 7.25).endMs == t0 + 7250)
        try adts(c.voice.recordingURL("fine"), seconds: 1)
        #expect(try await c.addVoiceMemo(id: "fine", file: c.voice.recordingURL("fine"), startMs: t0, endMs: t0 + 9000).endMs == t0 + 9000)
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "back")]?.tEventEndMs == back.endMs)
    }

    /// 没收尾、找回来的也一样：文件写着的“最后改过”比“建好”还早。
    @Test func aRecoveredOneDoesNotEndBeforeItStarts() async throws {
        let c = try collector()
        let url = c.voice.recordingURL("killed")
        try adts(url, seconds: 2, cut: 30)
        // 有的文件系统会同步调整创建时间。直接把倒退的时间交给恢复流程使用的入队方法。
        let memo = try await c.addVoiceMemo(id: "killed", file: url, startMs: t0,
                                           endMs: t0 - 7_200_000, stop: .recovered)
        #expect(memo.stop == .recovered && memo.attempted == false)
        #expect(memo.startMs == t0 && memo.durationS > 1.5 && memo.endMs == t0 + Int((memo.durationS * 1000).rounded()))
    }

    /// 改过名、清单里却没有的：以前送没送过说不准，找回来算送过的；没收尾的一定没送过。
    @Test func whatMayHaveBeenSentIsMarkedSo() async throws {
        let c = try collector()
        try adts(c.voice.fileURL("renamed"), seconds: 1)
        try adts(c.voice.recordingURL("killed"), seconds: 1)
        try await c.recoverVoice()
        let memos = await c.status().memos
        #expect(memos.first { $0.id == "renamed" }?.attempted == true && memos.first { $0.id == "killed" }?.attempted == false)
    }

    /// 录音一条一批、排在别的类前面送。
    @Test func voiceGoesFirstAndAlone() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try c.outbox.addVisits(0..<5)
        try adts(c.voice.recordingURL("v1"), seconds: 1)
        try await c.addVoiceMemo(id: "v1", file: c.voice.recordingURL("v1"), startMs: t0, endMs: t0 + 1000)
        await c.upload()
        let order = await mac.kinds
        #expect(order.first == "voice.memo" && order.count == 6)
        #expect(await mac.batches.first == 1)
    }

    /// 录音的记录被 Mac 拒了（422）：只隔离这一条，别的照送；列表里写“没传上去”和原因。
    @Test func rejectedVoiceIsQuarantinedAloneOthersGoOn() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.reject(kind: "voice.memo")
        let c = try collector(mac)
        try adts(c.voice.recordingURL("q1"), seconds: 1)
        try await c.addVoiceMemo(id: "q1", file: c.voice.recordingURL("q1"), startMs: t0, endMs: t0 + 1000)
        try c.outbox.addVisits(0..<1)
        await c.upload()
        let s = await c.status()
        let q = try #require(s.memos.first)
        #expect(q.state == .quarantined && q.problem == "Mac 不收：第 1 行：编的格式不对")
        #expect(s.quarantined == 1 && s.categories[.location]?.pending == 0)
        #expect(await mac.kinds == ["location.visit"])
        #expect(await c.voiceFile("q1") != nil)
    }

    /// 传块时 Mac 看不懂这个请求（400，App 和 Mac 的版本不一样）、说 App 太旧（426）、没获准采集（403）：都不是录音的毛病。
    /// 录音留在手机上，不进隔离区，别的类照送；Mac 收得下以后接着传。
    @Test(arguments: [400, 426, 403]) func aRecordingWaitsWhenTheRequestIsAtFault(status: Int) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.refuseChunks(status)
        let c = try collector(mac)
        for id in ["b1", "b2"] {
            try adts(c.voice.recordingURL(id), seconds: 1)
            try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        }
        try c.outbox.addVisits(0..<1)
        await c.upload()
        var s = await c.status()
        #expect(s.memos.count == 2 && s.memos.allSatisfy(\.waiting) && s.quarantined == 0 && s.uploadError != nil)
        #expect(s.categories[.location]?.pending == 0 && s.categories[.voice]?.pending == 2)
        await mac.refuseChunks(nil)
        await c.upload()
        s = await c.status()
        #expect(s.memos.allSatisfy { $0.state == .uploaded } && s.pending == 0 && s.uploadError == nil)
    }

    /// 正在传的时候删掉：记录不送出去；先记了“送出过”，补一条 gone，Mac 上最后是 gone。
    @Test func deletingWhileUploadingSendsGoneNotTheMemo() async throws {
        let mac = FakeMac(maxChunkBytes: 100)
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! },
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

    /// 旧版的清单里还存着转写的文字：打得开，那一行照旧；这一段传上去以后文字还在那一行里，没有送给 Mac。
    @Test func theListOfAnOlderVersionIsRead() async throws {
        let c = try collector()
        try adts(c.voice.recordingURL("o"), seconds: 1)
        try await c.addVoiceMemo(id: "o", file: c.voice.recordingURL("o"), startMs: t0, endMs: t0 + 1000)
        let old = String(decoding: try Data(contentsOf: c.voice.listURL), as: UTF8.self)
            .replacingOccurrences(of: "[{", with: #"[{"text":{"status":"done","text":"编的一句话"},"textAskedMs":1,"#)
        try Data(old.utf8).write(to: c.voice.listURL)
        let mac = FakeMac(maxChunkBytes: 100_000)
        let again = try collector(mac), s = await again.status()
        #expect(s.broken.isEmpty && s.memos.map(\.id) == ["o"])
        await again.upload()
        #expect(await again.status().memos.first?.state == .uploaded)
        #expect(try String(decoding: Data(contentsOf: c.voice.listURL), as: UTF8.self).contains(#""text":"编的一句话""#))
        #expect(await mac.received.map { String(decoding: $0, as: UTF8.self) }.allSatisfy { !$0.contains("编的一句话") })
    }
}

/// 找回、发件箱、轮着送、“送出去过”：第二轮复查的几条。
struct VoiceRoundTwoTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac(maxChunkBytes: 100_000)) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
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
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        for id in ["v1", "v2"] {
            try adts(c.voice.recordingURL(id), seconds: 1)
            try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        }
        try c.outbox.addVisits(0..<3)
        await c.upload()
        #expect(await mac.kinds == ["voice.memo", "location.visit", "location.visit", "location.visit", "voice.memo"])
        #expect(await mac.batches == [1, 3, 1])
    }

    /// 录音一直传不上去（Mac 回 500）：这一轮不再送录音，别的类照送；录音页看得到原因。
    @Test func aFailingVoiceDoesNotBlockOthers() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.breakChunks(true)
        let c = try collector(mac)
        try adts(c.voice.recordingURL("f1"), seconds: 1)
        try await c.addVoiceMemo(id: "f1", file: c.voice.recordingURL("f1"), startMs: t0, endMs: t0 + 1000)
        try c.outbox.addVisits(0..<1)
        await c.upload()
        let s = await c.status()
        #expect(s.categories[.location]?.pending == 0 && s.categories[.voice]?.pending == 1)
        #expect(s.memos.first?.state == .pending && s.uploadError == "编的：Mac 那边出错了")
        await mac.breakChunks(false)
        await c.upload()
        #expect(await c.status().memos.first?.state == .uploaded)
    }

    /// 列表里那一行：找回的、接着上一段录的标出来。
    @Test func rowsSayRecoveredAndContinued() {
        var m = VoiceMemo(id: "a", startMs: t0, endMs: t0, durationS: 1, tzOffsetMin: 0, sha256: "", size: 52_000, stop: .recovered)
        #expect(m.statusText() == "上次没录完，已找回 · 待传 · 52 KB")
        m.stop = .user
        m.continues = "z"
        m.state = .uploaded
        #expect(m.statusText() == "接着上一段 · 已传到 Mac")
        #expect(m.rowOnly && m.deletingText.hasPrefix("这里删的只是列表里这一行"))
        m.deleting = true
        #expect(!m.rowOnly && m.statusText() == "正在删" && m.deletingText == "上次没删完，接着删。")
    }

    /// 确认框、删完以后那句：可能到过 Mac 的，说清楚只是告诉 Mac 手机上删了，原件还在 Mac 上；没送过的不多说。
    @Test func theBoxDoesNotCallItErased() {
        var m = VoiceMemo(id: "a", startMs: t0, endMs: t0, durationS: 1, tzOffsetMin: 0, sha256: "", size: 1)
        #expect(m.deletingText == "删了就不再传，手机上的也没了。")
        m.state = .quarantined
        #expect(m.deletingText == "Mac 没有收这段。删了就不再传，手机上的也没了。")
        m.attempted = true
        for state in [VoiceMemo.State.pending, .quarantined] {
            m.state = state
            for part in ["会告诉 Mac 手机上删了", "要彻底删在 Mac 上做", "重新配对以前送的，Mac 不认"] { #expect(m.deletingText.contains(part)) }
        }
        for part in ["手机上的删了", "在发件箱里", "原件还在 Mac 上", "要彻底删在 Mac 上做"] { #expect(VoiceMemo.retiredText.contains(part)) }
        for part in ["不会整份删", "认不出来的原样留着", "可能还有这一段的编号和旧版转写的文字"] { #expect(VoiceMemo.asideText.contains(part)) }
    }
}

/// 删和收下做到一半断了，重开以后接得上。
struct VoiceHalfwayTests {
    let dir = TempDir()

    func collector(_ mac: any BatchUploader) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func memo(_ c: Collector, _ id: String, seconds: Double = 1) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    /// Mac 收下了，清单还没存下：录音文件还在。重开以后再送一遍（Mac 上不多一条），那一行是“已传到 Mac”；
    /// 再删它只删这一行，Mac 上的不动。
    @Test func theFileStaysUntilTheListSaysUploaded() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        try await memo(c, "a")
        let list = c.voice.listURL, file = c.voice.fileURL("a")
        await mac.beforeUpload { try freeze(list, true) }
        await c.upload()
        #expect(await mac.mac.current.count == 1 && FileManager.default.fileExists(atPath: file.path))
        try freeze(list, false)
        await mac.beforeUpload {}

        let again = try collector(mac)
        #expect(await again.status().memos.first?.state == .pending)
        try await again.recoverVoice()
        await again.upload()
        #expect(await again.status().memos.first?.state == .uploaded)
        #expect(!FileManager.default.fileExists(atPath: file.path))
        try await again.deleteVoiceMemo("a")
        await again.upload()
        let versions = await mac.mac.versions[key(.voice, "voice.memo", "a")]
        #expect(versions?.count == 1 && versions?.first?.gone == nil)
    }

    /// 清单存好了、录音文件还没删就被杀：重开时删掉文件，不当成没存过的找回来，也不再传。
    @Test func aLeftoverFileOfAnUploadedMemoIsRemoved() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "a")
        let file = c.voice.fileURL("a"), audio = try Data(contentsOf: file)
        await c.upload()
        try audio.write(to: file)
        let puts = await mac.puts

        let again = try collector(mac)
        #expect(try await again.recoverVoice() == VoiceRecovery())
        await again.upload()
        #expect(!FileManager.default.fileExists(atPath: file.path))
        #expect(await again.status().memos.map(\.state) == [.uploaded])
        #expect(await mac.puts == puts)
        #expect(await mac.versionCount == 1)

        // 没重开就删这一行：文件也一起删，下次不会又冒出来。
        try audio.write(to: file)
        try await again.deleteVoiceMemo("a")
        #expect(try await collector(mac).recoverVoice().found.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: file.path))
    }

    /// 文件还没删掉的那一行不会被挤出最近 50 条：不然它的文件会被当成没存过的，重新传一遍。
    @Test func aRowWithALeftoverFileIsNotDropped() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        func add(_ i: Int) async throws {
            let url = c.voice.recordingURL("h\(i)")
            try Data(repeating: UInt8(i), count: 100 + i).write(to: url)
            try await c.addVoiceMemo(id: "h\(i)", file: url, startMs: t0 + i, endMs: t0 + i + 1, durationS: 0.001)
        }
        for i in 0..<50 { try await add(i) }
        await c.upload()
        try Data(repeating: 0, count: 100).write(to: c.voice.fileURL("h0"))
        try await add(50)
        await c.upload()
        #expect(await c.status().memos.count == 51)
        #expect(try await c.recoverVoice().found.isEmpty)
        try await add(51)
        await c.upload()
        let rows = await c.status().memos
        #expect(rows.count == 50 && !rows.contains { $0.id == "h0" || $0.id == "h1" })
    }

    /// 删到一半断了（文件删不掉）：那一行写“正在删”，不传、不能放；重开以后接着删，做完那一行才没。
    /// 送出去过的，Mac 上最后是 gone；没送出去过的，Mac 什么都收不到。
    @Test(arguments: [false, true]) func deletingGoesOnAfterRestart(sent: Bool) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "a")
        if sent {
            await mac.set(.noEndpoint)
            await c.upload()
            await mac.set(.accept)
        }
        let file = c.voice.fileURL("a")
        try freeze(file, true)
        await #expect(throws: (any Error).self) { try await c.deleteVoiceMemo("a") }

        let again = try collector(mac)
        #expect(try await again.recoverVoice().undeleted.count == 1)
        await again.upload()
        let row = try #require(await again.status().memos.first)
        #expect(row.statusText() == "正在删" && !row.rowOnly)
        #expect(await again.voiceFile("a") == nil)
        #expect(await mac.current.values.allSatisfy { $0.gone == true })

        try freeze(file, false)
        let last = try collector(mac)
        #expect(try await last.recoverVoice() == VoiceRecovery())
        #expect(try await last.status().memos.isEmpty && last.voice.audioFiles().isEmpty)
        await last.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "a")]?.gone == (sent ? true : nil))
        #expect(await mac.versionCount == (sent ? 1 : 0))
    }
}

/// 放进隔离区做到一半断了。
struct VoiceQuarantineTests {
    let dir = TempDir()

    func collector(_ mac: any BatchUploader) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func refused(_ mac: FakeMac, _ c: Collector) async throws {
        try adts(c.voice.recordingURL("a"), seconds: 1)
        try await c.addVoiceMemo(id: "a", file: c.voice.recordingURL("a"), startMs: t0, endMs: t0 + 1000)
        await mac.poison("a", status: 422)
    }

    /// 清单里写了，记录还没挪过去：那一行已经写着“没传上去”和原因；重开以后把记录挪过去，不再问 Mac。
    @Test func theRowSaysWhyEvenWhenTheRecordWasNotMoved() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await refused(mac, c)
        try freeze(c.outbox.quarantineDirectory, true)
        await c.upload()
        let tries = await mac.uploads
        #expect(try c.outbox.quarantined().isEmpty && c.outbox.entries().count == 1)
        try freeze(c.outbox.quarantineDirectory, false)

        let again = try collector(mac)
        try await again.recoverVoice()
        let row = try #require(await again.status().memos.first)
        #expect(row.state == .quarantined && row.problem == "Mac 不收：第 1 行：编的格式不对")
        await again.upload()
        #expect(try again.outbox.quarantined().count == 1 && again.outbox.entries().isEmpty)
        #expect(await mac.uploads == tries)
        #expect(await again.status().memos.first?.problem == row.problem)
    }

    /// 清单里还是待传、记录却只在隔离区：不会永远停在“待传”，补一条记录再问 Mac 一次，照它这次答的写。
    @Test(arguments: [false, true]) func aPendingRowWithoutAWaitingRecordIsAskedAgain(refusedAgain: Bool) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await refused(mac, c)
        let before = try Data(contentsOf: c.voice.listURL)
        await c.upload()
        try before.write(to: c.voice.listURL)
        if !refusedAgain { await mac.poison("a", status: nil) }
        let again = try collector(mac)
        try await again.recoverVoice()
        await again.upload()
        #expect(await again.status().memos.first?.state == (refusedAgain ? .quarantined : .uploaded))
    }
}

/// 第三轮复查：录音没送成以后先送别的类、一条不行不挡下一条、清单存不下就什么都不删。
struct VoiceRoundThreeTests {
    let dir = TempDir()

    func collector(_ mac: any BatchUploader, pause: Duration? = nil) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! },
                      chunkPause: pause)
    }

    func memo(_ c: Collector, _ id: String, seconds: Double = 1) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }


    /// M2：录音这一条上一轮出错了：下一轮先送别的类。
    @Test func afterAFailedVoiceOthersGoFirst() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "v1")
        try c.outbox.addVisits(0..<1)
        await mac.breakChunks(true)
        await c.upload()
        #expect(await mac.kinds == ["location.visit"])
        try c.outbox.addVisits(1..<2)
        await mac.breakChunks(false)
        await c.upload()
        #expect(await mac.kinds == ["location.visit", "location.visit", "voice.memo"])
    }

    /// M2：送的时候时间到了被取消，也算没送成：下一轮先送别的类。
    @Test func afterACancelledVoiceOthersGoFirst() async throws {
        let mac = FakeMac(maxChunkBytes: 40)    // 静音的文件很小：一块 40 字节，好分成几块
        let c = try collector(mac, pause: .milliseconds(100))
        try await memo(c, "v1", seconds: 2)
        try c.outbox.addVisits(0..<1)
        let round = Task { await c.upload() }
        while await mac.puts < 1 { try await Task.sleep(for: .milliseconds(5)) }
        round.cancel()
        await round.value
        #expect(await mac.kinds.isEmpty)
        await c.upload()
        #expect(await mac.kinds == ["location.visit", "voice.memo"])
    }

    /// 传文件那一步没成是这一条自己的事（太大，进了隔离区）：同一轮接着送下一条录音，别的类照送。
    @Test func aVoiceThatCannotSendItsFileDoesNotHoldTheNext() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "big", seconds: 3)
        try await memo(c, "small", seconds: 0.2)
        let small = try #require(await c.status().memos.first { $0.id == "small" })
        await mac.limitFiles(to: small.size)
        try c.outbox.addVisits(0..<1)
        await c.upload()
        let memos = await c.status().memos
        #expect(memos.first { $0.id == "big" }?.state == .quarantined && memos.first { $0.id == "small" }?.state == .uploaded)
        #expect(await Set(mac.kinds) == ["location.visit", "voice.memo"])
    }

    /// 传到一半在手机上删了这一条：也是它自己的事，同一轮接着送下一条。
    @Test func deletingTheOneOnItsWayDoesNotHoldTheNext() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        try await memo(c, "a", seconds: 1)
        try await memo(c, "b", seconds: 0.5)
        await mac.beforePut {
            await mac.beforePut {}
            try await c.deleteVoiceMemo("a")
        }
        await c.upload()
        let rows = await c.status().memos
        #expect(rows.map(\.id) == ["b"] && rows[0].state == .uploaded)
        #expect(await c.status().uploadError == nil)
    }

    /// 发件箱里有一条记录、清单里没有它（清单坏过、还没认回来）：这一条先不送、不删，同一轮接着送下一条。
    @Test func aRecordWithoutARowDoesNotHoldTheNext() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "a", seconds: 1)
        try await memo(c, "b", seconds: 0.5)
        let rows = try JSONDecoder().decode([VoiceMemo].self, from: Data(contentsOf: c.voice.listURL))
        try JSONEncoder().encode(rows.filter { $0.id != "a" }).write(to: c.voice.listURL)
        let again = try collector(mac)
        await again.upload()
        #expect(await again.status().memos.map(\.state) == [.uploaded])
        #expect(try again.outbox.entries().count == 1)
        #expect(await again.status().uploadError == CollectError.notListed.message)
    }

    /// Mac 一直说没有它的文件（重传了也说没有）：这一条留着下次再试，不来回重传；下一条照试。
    @Test func filesThatKeepDisappearingAreTriedTwice() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        try await memo(c, "a", seconds: 1)
        try await memo(c, "b", seconds: 0.5)
        await mac.beforeUpload { await mac.mac.dropFilesBeforeNextBatch(true) }
        await c.upload()
        #expect(await mac.mac.uploads == 4)
        #expect(await c.status().memos.allSatisfy { $0.state == .pending })
        #expect(await c.status().uploadError != nil)
        await mac.beforeUpload {}
        await c.upload()
        #expect(await c.status().memos.allSatisfy { $0.state == .uploaded })
        #expect(await c.status().uploadError == nil)
    }

    /// 连不上：和哪一条没关系，这一轮不再试下一条。
    @Test func aCutConnectionStopsTheRoundAndSaysSo() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        try await memo(c, "a", seconds: 1)
        try await memo(c, "b", seconds: 0.5)
        await mac.beforeUpload { throw SecretaryError.incomplete }
        await c.upload()
        #expect(await mac.tried == 1)
        #expect(await c.status().uploadError == "连接断了，没送完，下次接着送。")
        #expect(await c.status().memos.allSatisfy { $0.state == .pending })
        // 不是录音的一样。
        try c.outbox.addVisits(0..<1)
        try await c.deleteVoiceMemo("a")
        try await c.deleteVoiceMemo("b")
        await c.upload()
        #expect(await c.status().uploadError == "连接断了，没送完，下次接着送。")
    }

    /// 清单存不下：第一步就停，什么都没动，说没删成；存得下了再删，Mac 上是 gone。
    @Test func nothingIsDeletedWhenTheListCannotBeSaved() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "d1")
        await mac.set(.unreachable)
        await c.upload()                       // 送出去过（回答没回来）
        try freeze(c.voice.listURL, true)
        await #expect(throws: (any Error).self) { try await c.deleteVoiceMemo("d1") }
        let row = try #require(await c.status().memos.first)
        #expect(row.deleting != true && FileManager.default.fileExists(atPath: c.voice.fileURL("d1").path))
        try freeze(c.voice.listURL, false)
        await mac.set(.accept)
        try await c.deleteVoiceMemo("d1")
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "d1")]?.gone == true)
        #expect(try await c.status().memos.isEmpty && c.voice.audioFiles().isEmpty)
    }
}

/// 录音页的录音器：用假的录音器、假的播放器测（不碰麦克风）。
@MainActor
struct VoiceRecorderTests {
    let dir = TempDir()
    let player = FakePlayerEngine()

    func hub(_ engine: FakeRecorderEngine, free: Int64 = 1_000_000_000, limit: TimeInterval = VoiceRecorder.limit,
             resumeWindow: Duration = VoiceRecorder.resumeWindow, mac: FakeMac = FakeMac(maxChunkBytes: 100_000)) throws -> CollectHub {
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        return CollectHub(collector: c, recorder: VoiceRecorder(engine: engine, freeSpace: { free }, limit: limit,
                                                                resumeWindow: resumeWindow),
                          player: VoicePlayer(engine: player))
    }

    /// 等清单里有 n 条，按时间先后返回。
    func waitForMemos(_ hub: CollectHub, _ n: Int = 1) async throws -> [VoiceMemo] {
        for _ in 0..<300 {
            await hub.refresh()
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
        await h.recorder.saving?.value
        #expect(told == ["录音停在第 1 分钟：被打断了。已录的部分存下了。", "打断结束，又开始录了（新的一段），麦克风开着。"])
        h.recorder.stop()
        let memos = try await waitForMemos(h, 2)
        #expect(memos[1].stop == .user && memos[1].continues == first.id && engine.closes == 1)
        while await h.collector.uploading { await Task.yield() }      // 录完那一下自己也送一次：同时只送一遍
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
        #expect(h.recorder.phase == .idle && engine.starts == 1 && engine.closes == 1)
        await h.recorder.saving?.value
        #expect(h.recorder.lastStop?.text == "上一段：被打断了，已录的部分存下了。")
        #expect(h.status.memos.count == 1)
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
        await h.recorder.saving?.value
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
        await h.recorder.saving?.value
        #expect(memos.map(\.stop) == [.interrupted, .limit] && h.recorder.phase == .idle)
        #expect(h.recorder.lastStop == .init(stop: .limit, kept: .saved))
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
        #expect(told.isEmpty)                      // 还没存完，不能先说存下了
        await h.recorder.saving?.value
        let m = try #require(h.status.memos.first)
        #expect(m.stop == .failed && told == ["录音停在第 1 分钟：录音器出错停了。已录的部分存下了。"])
        #expect(h.recorder.lastStop?.text == "上一段：录音器出错停了，已录的部分存下了。" && h.recorder.phase == .idle)
    }

    /// 没存下（清单写不进）：页面、通知都说没存下和原因，不说存下了；接着录的那一段存下了，前面那句也还在。
    @Test func aSegmentThatWasNotSavedIsNotCalledSaved() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        try await oldMemo(h)
        var told: [String] = []
        h.recorder.notify = { told.append($0) }
        await h.recorder.start()
        h.recorder.setForeground(false)
        engine.interrupt()                                      // 录音器写完了，存进清单还没开始
        try freeze(h.collector.voice.directory, true)
        await h.recorder.saving?.value
        try freeze(h.collector.voice.directory, false)
        #expect(told == ["录音停在第 1 分钟：被打断了。已录的部分没存下。"])
        #expect(h.recorder.lastStop?.text == "上一段：被打断了，已录的部分没存下。")
        let why = try #require(h.recorder.failure)
        #expect(why.hasPrefix("保存不了这段录音："))
        engine.endInterruption(mayResume: true)
        h.recorder.stop()
        await h.recorder.saving?.value
        #expect(h.recorder.failure == why && h.recorder.lastStop?.text == nil)
        #expect(h.status.memos.count == 2)
    }

    /// 按了停止、什么都没录上：照实说没有存。出错停下的空段说没录上声音。
    @Test func anEmptyRecordingIsToldWhenYouPressStop() async throws {
        let engine = FakeRecorderEngine()
        let h = try hub(engine)
        await h.recorder.start()
        engine.writeNothing = true
        h.recorder.stop()
        await h.recorder.saving?.value
        #expect(h.recorder.failure == "这段录音是空的（0 字节），没有存。" && h.recorder.lastStop?.text == nil)
        await h.recorder.start()
        #expect(h.recorder.failure == nil && h.recorder.lastStop == nil)
        engine.writeNothing = true
        engine.fail()
        await h.recorder.saving?.value
        #expect(h.recorder.lastStop?.text == "上一段：录音器出错停了，没录上声音。" && h.recorder.failure == nil)
        #expect(h.status.memos.isEmpty)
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
        await h.refresh()
        try await h.deleteMemo(#require(h.status.memos.first))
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
        await h.recorder.saving?.value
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
        await h.recorder.saving?.value
        let memos = h.status.memos
        #expect(memos.count == 1 && memos[0].continues == nil && h.recorder.failure == nil)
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
        await h.recorder.saving?.value
        let memos = Array(h.status.memos.reversed())
        #expect(memos.count == 2 && memos[1].continues == memos[0].id && h.recorder.failure == nil)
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
