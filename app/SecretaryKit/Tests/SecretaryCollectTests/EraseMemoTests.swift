import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 在 Mac 上彻底删了的录音：手机上的文件、清单里那一行、发件箱里的记录都要没；有一样没删成就不算做完，再来一次接着删。
struct EraseMemoTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac(maxChunkBytes: 100_000), platform: CollectPlatform = .current) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: platform, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 录好一条，还在手机上（Mac 收下了、回答丢了的也是这样）。
    func memo(_ c: Collector, _ id: String, seconds: Double = 1) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    func onDisk(_ c: Collector, _ id: String) throws -> [String] {
        try FileManager.default.subpathsOfDirectory(atPath: dir.url.path).filter { path in
            guard let data = try? Data(contentsOf: dir.url.appending(path: path)) else { return false }
            return path.contains(id) || data.range(of: Data(id.utf8)) != nil
        }
    }

    func allow(_ url: URL, _ writable: Bool) throws {
        try FileManager.default.setAttributes([.posixPermissions: writable ? 0o755 : 0o555], ofItemAtPath: url.path)
    }

    /// 录音那个文件夹写不了：抛错。不把它当成没收尾的录音找回来；能写了再来一次，什么都不剩。
    @Test func theFileCannotBeRemoved() async throws {
        let c = try collector()
        try await memo(c, "memo-x")
        try allow(c.voice.directory, false)
        await #expect(throws: (any Error).self) { try await c.eraseMemos(["memo-x"]) }
        #expect(await c.status().memos.isEmpty)
        try allow(c.voice.directory, true)
        #expect(try await c.recoverVoice().found.isEmpty)
        #expect(await c.status().memos.isEmpty)

        let again = try collector()
        try await again.eraseMemos(["memo-x"])
        #expect(try await again.recoverVoice().found.isEmpty)
        #expect(try onDisk(again, "memo-x").isEmpty)
        #expect(try again.outbox.entries().isEmpty)
    }

    /// 文件删了、清单没存下，进程就没了：重开以后清单里还有它；再来一次就都没了。
    @Test func theListCannotBeSaved() async throws {
        let c = try collector()
        try await memo(c, "memo-x")
        try await memo(c, "keep")
        let list = c.voice.directory.appending(path: "memos.json")
        try FileManager.default.setAttributes([.immutable: true], ofItemAtPath: list.path)
        await #expect(throws: (any Error).self) { try await c.eraseMemos(["memo-x"]) }
        try FileManager.default.setAttributes([.immutable: false], ofItemAtPath: list.path)

        let again = try collector()
        #expect(await again.status().memos.count == 2)
        try await again.eraseMemos(["memo-x"])
        #expect(await again.status().memos.map(\.id) == ["keep"])
        #expect(try onDisk(again, "memo-x").isEmpty)
        #expect(try await collector().status().memos.map(\.id) == ["keep"])
    }

    /// 清单先没了它、文件还在（清到一半）：列表里没有也照样把文件和发件箱里的记录删掉。
    @Test func onlyTheFileIsLeft() async throws {
        let c = try collector()
        try await memo(c, "memo-x")
        try Data("[]".utf8).write(to: c.voice.directory.appending(path: "memos.json"))
        let again = try collector()
        try await again.eraseMemos(["memo-x"])
        #expect(try onDisk(again, "memo-x").isEmpty)
        #expect(try await again.recoverVoice().found.isEmpty)
    }

    /// 有一样删不掉，别的照删。
    @Test func oneFailureDoesNotStopTheRest() async throws {
        let c = try collector()
        try await memo(c, "memo-x")
        try allow(c.voice.directory, false)
        await #expect(throws: (any Error).self) { try await c.eraseMemos(["memo-x"]) }
        try allow(c.voice.directory, true)
        #expect(try c.outbox.entries().isEmpty)
    }

    /// 问状态停在“配对了没有”那一步时录音删了：晚回来的状态里没有它，列表上也不会又出来。
    @Test @MainActor func aSlowRefreshDoesNotBringItBack() async throws {
        let slow = QueueTests.SlowMac()
        let c = try Collector(root: dir.url, sources: .init(), uploader: slow, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        let hub = CollectHub(collector: c)
        try await memo(c, "memo-x")
        try await memo(c, "mine")
        let late = Task { await hub.refresh() }
        while await slow.asked == 0 { await Task.yield() }
        try await c.eraseMemos(["memo-x"])
        try await c.deleteVoiceMemo("mine")
        await slow.answer(true)
        await late.value
        #expect(hub.status.memos.isEmpty)
    }

    /// Mac 收过、回答丢了，你又在 Mac 上彻底删了：再送时 Mac 答“拒收”，手机上的录音、那一行、记录都删，不补 gone；正在放的停下。
    /// 别的录音照送。
    @Test @MainActor func aRefusedReceiptErasesItHere() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        let hub = CollectHub(collector: c)
        try await memo(c, "memo-x")
        try await memo(c, "keep")
        await hub.refresh()
        try await hub.togglePlay("memo-x")
        #expect(hub.player.playing == "memo-x")
        await mac.erase("memo-x")
        await hub.upload()
        #expect(hub.player.playing == nil && hub.status.memos.map(\.id) == ["keep"] && hub.status.memos[0].state == .uploaded)
        #expect(await hub.playable("memo-x") == nil)
        #expect(hub.status.pending == 0 && hub.status.quarantined == 0 && hub.status.uploadError == nil)
        #expect(hub.status.refused == "口述备忘 1 条：你在 Mac 上删过，手机上的也删了")
        #expect(try onDisk(c, "memo-x").isEmpty)
        #expect(await mac.current.keys.map(\.extID) == ["keep"])
        #expect(try await collector().recoverVoice().found.isEmpty)
    }

    /// 答了“拒收”、手机上的文件一时删不掉：说一句，那一行不再出现。重开以后也记得要删它：不当成没收尾的找回来，不再传、不能放，接着删干净。
    @Test func aRefusedOneThatCannotBeRemovedYet() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        try await memo(c, "memo-x")
        await mac.erase("memo-x")
        try freeze(c.voice.fileURL("memo-x"), true)
        await c.upload()
        var s = await c.status()
        #expect(s.uploadError?.hasPrefix("你在 Mac 上删过的，这台设备上还没删干净，下次接着删：") == true)
        #expect(s.memos.isEmpty && s.erasing == 1)
        let uploads = await mac.uploads, puts = await mac.puts

        // 重开，还是删不掉，文件的时间也变了：照样认得是要删的那一个。
        try freeze(c.voice.fileURL("memo-x"), false)
        try FileManager.default.setAttributes([.modificationDate: Date(ms: t0 + 86_400_000), .creationDate: Date(ms: t0 - 86_400_000)],
                                              ofItemAtPath: c.voice.fileURL("memo-x").path)
        try freeze(c.voice.fileURL("memo-x"), true)
        let again = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        let r = try await again.recoverVoice()
        #expect(r.found.isEmpty && r.undeleted.count == 1)
        #expect(await again.voiceFile("memo-x") == nil)
        await again.upload()
        s = await again.status()
        #expect(s.memos.isEmpty && s.erasing == 1 && s.pending == 0)

        // 删得掉了：下一轮就删干净，不用重开。
        try freeze(c.voice.fileURL("memo-x"), false)
        await again.upload()
        s = await again.status()
        #expect(s.erasing == 0 && s.uploadError == nil)
        #expect(try onDisk(again, "memo-x").isEmpty)
        let after = await mac.uploads, putsAfter = await mac.puts
        #expect(after == uploads && putsAfter == puts)
        #expect(await mac.current.isEmpty)
    }

    /// 没配对的时候也接着删：删自己这里的，不用问 Mac。
    @Test func erasingGoesOnWhileUnpaired() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        try await memo(c, "memo-x")
        try freeze(c.voice.fileURL("memo-x"), true)
        await #expect(throws: (any Error).self) { try await c.eraseMemos(["memo-x"]) }
        try freeze(c.voice.fileURL("memo-x"), false)
        await mac.setPaired(false)
        await c.upload()
        #expect(await c.status().erasing == 0)
        #expect(try onDisk(c, "memo-x").isEmpty)
    }

    /// 你在手机上删，文件一时删不掉；接着清单又坏了，“正在删”的记号没了：发件箱里还有“手机上删了”那一条，照它把文件删掉，不当成新录的找回来。
    @Test func aDeletedOneIsNotFoundAgainWhenTheListBreaks() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        func open() throws -> Collector {
            try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        }
        let c = try open(), file = c.voice.fileURL("memo-x")
        try await memo(c, "memo-x")
        await mac.set(.noEndpoint)
        await c.upload()
        await mac.set(.accept)
        try freeze(file, true)
        await #expect(throws: (any Error).self) { try await c.deleteVoiceMemo("memo-x") }
        try freeze(file, false)
        try Data("[{坏了".utf8).write(to: c.voice.listURL)
        let again = try open()
        #expect(try await again.recoverVoice().found.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: file.path))
        await again.upload()
        #expect(await again.status().memos.isEmpty)
        #expect(await mac.current[key(.voice, "voice.memo", "memo-x")]?.gone == true)
        #expect(await mac.versionCount == 1)
    }

    // MARK: 旧版没删干净的（`cache.json` 的 `erasedMemos`）

    var cacheURL: URL { dir.url.appending(path: "cache.json") }

    /// `voice/` 里的录音文件，清单不算。
    func recordings() throws -> Set<String> {
        Set(try FileManager.default.contentsOfDirectory(atPath: dir.url.appending(path: "voice").path)).subtracting(["memos.json"])
    }

    /// 照打开 App 时那样跑一遍，等到送完一轮。`left`：发件箱里该剩几条。
    @MainActor func opened(_ mac: FakeMac, left: Int = 0) async throws -> CollectHub {
        let hub = CollectHub(collector: try collector(mac, platform: .iphone))
        hub.start()
        for _ in 0..<500 where hub.status.reading == .notYet || hub.status.pending > left { try await Task.sleep(for: .milliseconds(10)) }
        return hub
    }

    /// 旧版记着“在 Mac 上彻底删了、手机上还没删干净”的录音：清单里的、只剩文件的、没收尾的都删，不找回、不传。
    /// 这份编号只说录音：手写的、更正、到访是同一个编号也不动，照样送到。旁边那份 `erased` 是删过的消息、对话，编号一样也不算数。
    /// 旧文件一个字节不变。
    @Test @MainActor func whatTheOlderVersionStillHadToErase() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        let note = try await c.addNote("编的：和删过的录音同一个编号"), other = try await c.addNote("编的：和删过的消息同一个编号")
        let fix = try await c.addCorrection("编的：更正，也是同一个编号", of: note.id)
        try c.outbox.addVisits(0..<1)
        try await memo(c, note.id)
        try await memo(c, visitID(0))
        try await memo(c, "keep")
        try adts(c.voice.fileURL(fix.id), seconds: 1)               // 清单里没有，只剩文件
        try adts(c.voice.recordingURL("old-cut"), seconds: 1)       // 没收尾的
        try adts(c.voice.recordingURL("cut"), seconds: 2)           // 没收尾的，没删过
        let cache = Data(#"""
            {"erased":["\#(other.id)","keep","cut"],"erasedMemos":["\#(note.id)","\#(fix.id)","\#(visitID(0))","old-cut","没有这一段"],"messages":[]}
            """#.utf8)
        try cache.write(to: cacheURL)

        let hub = try await opened(mac)
        #expect(Set(hub.status.memos.map(\.id)) == ["keep", "cut"] && hub.status.memos.allSatisfy { $0.state == .uploaded })
        #expect(hub.status.notes.map(\.id) == [fix.id, other.id, note.id] && hub.status.notes.allSatisfy { $0.state == .uploaded })
        #expect(hub.status.erasing == 0 && hub.recorder.failure == nil)
        #expect(await Set(mac.current.keys) == [key(.manual, "owner.note", note.id), key(.manual, "owner.note", other.id),
                                                key(.manual, "owner.correction", fix.id), key(.location, "location.visit", visitID(0)),
                                                key(.voice, "voice.memo", "keep"), key(.voice, "voice.memo", "cut")])
        #expect(try recordings().isEmpty)
        #expect(try Data(contentsOf: cacheURL) == cache)
    }

    /// 旧版记着删过的，只剩在坏了的录音清单里：认得出是它的去掉，别的录音的旧文字留着。
    @Test func whatIsOnlyInTheBrokenListIsErasedToo() async throws {
        let c = try collector(platform: .iphone), copy = dir.url.appending(path: "voice/memos.broken.json")
        try Data(#"[{"id":"old-1","text":{"text":"编的，删过的"}},{"id":"别的","text":{"text":"编的，留着的"}}]"#.utf8).write(to: copy)
        try Data(#"{"erasedMemos":["old-1"]}"#.utf8).write(to: cacheURL)
        #expect(try await c.recoverVoice() == VoiceRecovery())
        let left = try String(decoding: Data(contentsOf: copy), as: UTF8.self)
        #expect(!left.contains("old-1") && !left.contains("删过的") && left.contains("留着的"))
        #expect(await c.status().erasing == 0)
    }

    /// 这次又有删不掉的：说一句，不找回、不传，没删过的照样找回、照传。下次打开删得掉了，就都没了。
    @Test @MainActor func theOlderOnesThatCannotBeRemovedYet() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        try await memo(c, "old-1")
        try adts(c.voice.recordingURL("old-cut"), seconds: 1)
        try adts(c.voice.recordingURL("cut"), seconds: 2)
        let cache = Data(#"{"erasedMemos":["old-1","old-cut"]}"#.utf8)
        try cache.write(to: cacheURL)
        let stuck = [c.voice.fileURL("old-1"), c.voice.recordingURL("old-cut")]
        for url in stuck { try freeze(url, true) }

        let hub = try await opened(mac)
        #expect(hub.status.memos.map(\.id) == ["cut"] && hub.status.memos.map(\.state) == [.uploaded])
        #expect(hub.status.erasing == 2 && hub.recorder.failure?.contains("要删的录音还是没删完") == true)
        #expect(try recordings() == ["old-1.aac", "recording-old-cut.aac"])

        for url in stuck { try freeze(url, false) }
        let again = try await opened(mac)
        #expect(again.status.memos.map(\.id) == ["cut"] && again.status.erasing == 0 && again.recorder.failure == nil)
        #expect(try recordings().isEmpty)
        #expect(await mac.ids == ["cut"])
        #expect(try Data(contentsOf: cacheURL) == cache)
    }

    /// `cache.json` 在、这时却读不了：不知道哪些是删过的，一段都不找回，说一句，文件都还在；手写的照送。能读了再打开，删过的删，别的找回来。
    @Test @MainActor func theOlderFileCannotBeReadYet() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        let note = try await c.addNote("编的")
        try adts(c.voice.recordingURL("old-cut"), seconds: 1)
        try adts(c.voice.recordingURL("cut"), seconds: 2)
        try Data(#"{"erasedMemos":["old-cut"]}"#.utf8).write(to: cacheURL)
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: cacheURL.path)

        let hub = try await opened(mac)
        #expect(hub.status.memos.isEmpty && hub.recorder.failure?.hasPrefix("找回上次的录音时出错：") == true)
        #expect(await mac.ids == [note.id])
        #expect(try recordings() == ["recording-old-cut.aac", "recording-cut.aac"])

        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: cacheURL.path)
        let again = try await opened(mac)
        #expect(again.status.memos.map(\.id) == ["cut"] && again.recorder.failure == nil)
        #expect(await mac.ids == [note.id, "cut"])
        #expect(try recordings().isEmpty)
    }

    /// 送比打开时的找回还早（`start` 以前就送了一轮）：旧版记着删过的，文件一块都不出去，别的录音照传。
    /// 这时删不掉的也一样不出去，删得掉了下一轮就删。
    @Test(arguments: [false, true]) @MainActor
    func sendingBeforeOpeningErasesFirst(_ stuck: Bool) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone), file = c.voice.fileURL("old-1")
        try await memo(c, "old-1", seconds: 3)
        try await memo(c, "keep")
        let keep = try VoiceStore.fingerprint(c.voice.fileURL("keep")).sha256
        try #require(try VoiceStore.fingerprint(file).sha256 != keep)
        try Data(#"{"erasedMemos":["old-1"]}"#.utf8).write(to: cacheURL)
        if stuck { try freeze(file, true) }

        let hub = CollectHub(collector: c)
        await hub.upload()
        #expect(await Set(mac.chunks.map(\.sha256)) == [keep])
        #expect(await mac.ids == ["keep"])
        #expect(hub.status.memos.map(\.id) == ["keep"] && hub.status.memos.map(\.state) == [.uploaded])
        #expect(hub.status.erasing == (stuck ? 1 : 0) && hub.status.pending == 0)
        let left: Set<String> = stuck ? ["old-1.aac"] : []
        #expect(try recordings() == left)

        if stuck { try freeze(file, false) }
        await hub.upload()
        #expect(hub.status.erasing == 0 && hub.status.uploadError == nil)
        let again = try await opened(mac)
        #expect(again.status.memos.map(\.id) == ["keep"] && again.recorder.failure == nil)
        #expect(try recordings().isEmpty)
        #expect(await mac.ids == ["keep"])
    }

    /// 送的时候 `cache.json` 读不了：录音都留着，写着为什么；手写的照送。读得了了，下一轮就照着删、接着传，不用重开。
    @Test func sendingWaitsUntilTheOlderFileCanBeRead() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        try await memo(c, "old-1", seconds: 3)
        try await memo(c, "keep")
        let note = try await c.addNote("编的")
        try Data(#"{"erasedMemos":["old-1"]}"#.utf8).write(to: cacheURL)
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: cacheURL.path)
        await c.upload()
        var s = await c.status()
        #expect(s.uploadError?.hasPrefix("旧版留下的 cache.json 这时读不了") == true)
        #expect(Set(s.memos.map(\.id)) == ["old-1", "keep"] && s.memos.allSatisfy { $0.state == .pending && !$0.attempted })
        #expect(await mac.ids == [note.id])
        #expect(await mac.puts == 0)
        #expect(try recordings() == ["old-1.aac", "keep.aac"])

        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: cacheURL.path)
        await c.upload()
        s = await c.status()
        #expect(s.memos.map(\.id) == ["keep"] && s.memos.map(\.state) == [.uploaded] && s.uploadError == nil)
        #expect(await mac.files.count == 1)
        #expect(await Set(mac.ids) == [note.id, "keep"])
        #expect(try recordings().isEmpty)
    }

    /// 文件名和内容。
    static let brokenOlderFiles: [[String: String]] = [
        ["cache.json": #"{"erasedMemos":["old-1","old-c"#],
        ["cache.json": ""],
        ["cache.json": "[]"],
        ["cache.json": #"{"erasedMemos":null}"#],
        ["cache.json": #"{"erasedMemos":"old-1"}"#],
        ["cache.json": #"{"erasedMemos":["old-1",2]}"#],
        ["cache.broken.json": #"{"erasedMemos":["keep"]}"#],
        ["cache.broken.json": #"{"erasedMemos":["keep"]}"#, "cache.json": "{}"],
        ["cache.broken.json": #"{"erasedMemos":["keep"]}"#, "cache.json": #"{"erasedMemos":["old-1","old-cut"]}"#],
    ]

    /// 旧文件坏了、认不出哪些是删过的：`start` 以前送、打开时找回，录音都不动、不传，两处都写着为什么；手写的、到访照送，坏的那份不碰。
    /// 旧版改了名的那份（`cache.broken.json`）还在也一样，有没有新的 `cache.json`、新的完不完好都不算数；那份里写着 keep，也不照它删。
    /// 换成好的、改了名的移到别处，再打开：删过的删，别的照传。
    @Test(arguments: EraseMemoTests.brokenOlderFiles) @MainActor
    func aBrokenOlderFileKeepsTheRecordingsHere(_ files: [String: String]) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        try await memo(c, "old-1", seconds: 3)
        try await memo(c, "keep")
        try adts(c.voice.recordingURL("old-cut"), seconds: 2)
        let note = try await c.addNote("编的")
        try c.outbox.addVisits(0..<1)
        for (name, text) in files { try Data(text.utf8).write(to: dir.url.appending(path: name)) }
        let before = try recordings(), why = CollectError.oldBroken.message

        let hub = CollectHub(collector: c)
        await hub.upload()
        #expect(hub.voiceProblem == "还没传上去：\(why)" && hub.notesProblem == nil)
        let again = try await opened(mac, left: 2)
        #expect(again.recorder.failure == "找回上次的录音时出错：\(why)" && again.voiceProblem == "还没传上去：\(why)")
        #expect(Set(again.status.memos.map(\.id)) == ["old-1", "keep"])
        #expect(again.status.memos.allSatisfy { $0.state == .pending && !$0.attempted })
        #expect(await Set(mac.ids) == [note.id, visitID(0)])
        #expect(await mac.puts == 0)
        #expect(try recordings() == before)
        for (name, text) in files { #expect(try Data(contentsOf: dir.url.appending(path: name)) == Data(text.utf8)) }
        #expect(FileManager.default.fileExists(atPath: cacheURL.path) == (files["cache.json"] != nil))

        try Data(#"{"erasedMemos":["old-1","old-cut"]}"#.utf8).write(to: cacheURL)
        let elsewhere = TempDir(), copy = "cache.broken.json"
        if files[copy] != nil {
            try FileManager.default.createDirectory(at: elsewhere.url, withIntermediateDirectories: true)
            try FileManager.default.moveItem(at: dir.url.appending(path: copy), to: elsewhere.url.appending(path: copy))
        }
        let fixed = try await opened(mac)
        #expect(fixed.status.memos.map(\.id) == ["keep"] && fixed.status.memos.map(\.state) == [.uploaded])
        #expect(fixed.recorder.failure == nil && fixed.status.uploadError == nil)
        #expect(await Set(mac.ids) == [note.id, visitID(0), "keep"])
        #expect(await mac.files.count == 1)
        #expect(try recordings().isEmpty)
    }

    /// 旧文件坏着、或者改了名的那份还在的时候，你在手机上删了一段以前送过的：“手机上删了”那一条里没有录音，照样告诉 Mac。
    @Test(arguments: ["cache.json", "cache.broken.json"])
    func aBrokenOlderFileDoesNotHoldBackADeletion(_ name: String) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        try await memo(c, "mine")
        await mac.set(.noEndpoint)
        await c.upload()
        let before = await mac.puts
        try #require(before > 0)  // 已经试过传文件。接下来只送删除，不再传文件
        await mac.set(.accept)
        try Data(#"{"erasedMemos":["#.utf8).write(to: dir.url.appending(path: name))
        let again = try collector(mac)
        try await again.deleteVoiceMemo("mine")
        await again.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "mine")]?.gone == true)
        #expect(await mac.puts == before)
        #expect(await again.status().pending == 0)
    }

    /// 旧文件是好的，里面没有删过的录音（只有删过的消息、对话，或者什么都没有）：一段都不删，照样找回、照传。
    @Test(arguments: [#"{"erased":["keep","cut"],"messages":[]}"#, "{}"]) @MainActor
    func nothingIsGuessedFromTheOlderFile(_ text: String) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac, platform: .iphone)
        try await memo(c, "keep")
        try adts(c.voice.recordingURL("cut"), seconds: 2)
        try Data(text.utf8).write(to: cacheURL)
        let hub = try await opened(mac)
        #expect(Set(hub.status.memos.map(\.id)) == ["keep", "cut"] && hub.status.memos.allSatisfy { $0.state == .uploaded })
        #expect(await Set(mac.ids) == ["keep", "cut"])
        #expect(hub.recorder.failure == nil)
        #expect(try Data(contentsOf: cacheURL) == Data(text.utf8))
    }
}
