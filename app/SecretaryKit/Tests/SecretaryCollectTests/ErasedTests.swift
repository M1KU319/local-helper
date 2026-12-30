import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 你在 Mac 上彻底删了的，送过它的这台设备上留着的也删：早就送到了的也问得出来。只信 Mac 明确说删了的、正好问的那一种、那几条；
/// 别的回答、没问成，什么都不动，也不挡着送。字和录音都是编的。
struct ErasedTests {
    let dir = TempDir()

    /// 照真的（`ingest.py` 的 `_again`）：同一台设备把同一批原样再送，回第一次的回答，不看后来删没删。只记一批，那一次的回答丢了。
    actor ReplayMac: BatchUploader {
        let mac = FakeMac()
        var first: (records: [Data], receipt: BatchReceipt)?
        nonisolated let maxBatchBytes = 1_000_000, maxChunkBytes = 100_000
        var deviceID: String? { get async { await mac.deviceID } }
        func upload(_ records: [Data]) async throws -> BatchReceipt {
            if let first, first.records == records { return first.receipt }
            let receipt = try await mac.upload(records)
            first = (records, receipt)
            throw SecretaryError.macUnreachable
        }
        func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
        func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
        func erased(kind: String, among ids: [String]) async throws -> [String] { try await mac.erased(kind: kind, among: ids) }
    }

    func collector(_ mac: any BatchUploader, on platform: CollectPlatform = .iphone) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: platform, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 录好一条，编号是真的 UUID（别的编号不问）。
    func memo(_ c: Collector, seconds: Double = 1) async throws -> String {
        let id = UUID().uuidString.lowercased()
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        return id
    }

    /// 这个编号、这段字，这台设备上还有哪些文件里有。
    func onDisk(_ text: String) throws -> [String] {
        try FileManager.default.subpathsOfDirectory(atPath: dir.url.path).filter { path in
            guard let data = try? Data(contentsOf: dir.url.appending(path: path)) else { return false }
            return path.contains(text) || data.range(of: Data(text.utf8)) != nil
        }
    }

    // MARK: 删了的

    /// 早就送到了的，在 Mac 上彻底删了：送完一轮问一遍，记录、更正它的（送到了的、还没送的）、录音那一行都没了，一个字不剩。别的不动。
    @Test @MainActor func whatWasAcceptedIsErasedHereToo() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac), hub = CollectHub(collector: c)
        let a = try await c.addNote("编的：要删的"), sent = try await c.addCorrection("编的：要删的更正", of: a.id)
        let b = try await c.addNote("编的：留着的")
        let voice = try await memo(c), kept = try await memo(c, seconds: 1.5)
        await hub.sync()
        #expect(hub.status.notes.count == 3 && hub.status.memos.count == 2 && hub.status.pending == 0)

        let late = try await c.addCorrection("编的：还没送的更正", of: a.id)
        await mac.erase(a.id)
        await mac.erase(voice)
        await hub.sync()
        #expect(hub.status.notes.map(\.id) == [b.id] && hub.status.memos.map(\.id) == [kept])
        #expect(hub.status.pending == 0 && hub.status.quarantined == 0 && hub.status.unchecked.isEmpty)
        for text in ["要删的", "还没送的更正", a.id, sent.id, late.id, voice] { #expect(try onDisk(text).isEmpty, "\(text)") }
        // 重开以后也不回来；没删的还问得到，照样在。
        let again = try collector(mac)
        try await again.recoverNotes()
        #expect(try await again.recoverVoice() == VoiceRecovery())
        await again.checkErased()
        #expect(await again.status().notes.map(\.id) == [b.id])
    }

    /// 只删了一条更正：原来那一条不动。
    @Test func erasingACorrectionLeavesTheNote() async throws {
        let mac = FakeMac(), c = try collector(mac, on: .mac)
        let a = try await c.addNote("编的"), fix = try await c.addCorrection("编的更正", of: a.id)
        await c.upload()
        await mac.erase(fix.id)
        await c.checkErased()
        #expect(await c.status().notes.map(\.id) == [a.id])
        #expect(await mac.questions.map(\.kind) == ["owner.note", "owner.correction"])      // Mac 上写的，不问录音
    }

    /// 原来那一行早就从列表里删了，更正还留着：那一条在 Mac 上彻底删了，更正也跟着没。
    @Test func theNoteIsAskedEvenWithoutItsRow() async throws {
        let mac = FakeMac(), c = try collector(mac)
        let a = try await c.addNote("编的")
        await c.upload()
        let fix = try await c.addCorrection("编的更正", of: a.id)
        try await c.deleteNote(a.id)
        await c.upload()
        await mac.erase(a.id)
        await c.checkErased()
        #expect(await c.status().notes.isEmpty)
        #expect(try onDisk(fix.id).isEmpty)
    }

    /// 重新配对以后：以前那次配对送的也问得出来，删了的照删。
    @Test func anEarlierPairingIsAskedToo() async throws {
        let mac = FakeMac(), c = try collector(mac)
        let a = try await c.addNote("编的甲"), b = try await c.addNote("编的乙")
        await c.upload()
        await mac.pairAgain()
        await mac.erase(a.id)
        await c.checkErased()
        #expect(await c.status().notes.map(\.id) == [b.id])
    }

    /// 坏了放在旁边的那份清单里也有它和它的更正：认得出的一起去掉。
    @Test func theOldCopyIsClearedToo() async throws {
        let mac = FakeMac(), list = dir.url.appending(path: "manual/notes.json"), copy = dir.url.appending(path: "manual/notes.broken.json")
        var c = try collector(mac)
        let a = try await c.addNote("编的：要删的"), fix = try await c.addCorrection("编的：要删的更正", of: a.id), b = try await c.addNote("编的：留着的")
        try FileManager.default.copyItem(at: list, to: copy)
        c = try collector(mac)
        await c.upload()
        await mac.erase(a.id)
        await c.checkErased()
        let left = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: copy)) as? [[String: Any]])
        #expect(left.map { $0["id"] as? String } == [b.id])
        #expect(try onDisk("要删的").isEmpty && onDisk(fix.id).isEmpty)
        #expect(await c.status().notesAside)        // 还有留着的那条：说它还在
    }

    /// 录音那一行、文件一时删不掉：说还没删干净，编号记着，下一轮接着删。
    @Test func whatCannotBeRemovedYetIsRemembered() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        let id = try await memo(c), file = c.voice.fileURL(id), audio = try Data(contentsOf: file)
        await c.upload()
        try audio.write(to: file)                   // 断在收下和删文件中间
        try freeze(file, true)
        await mac.erase(id)
        await c.checkErased()
        var s = await c.status()
        #expect(s.memos.isEmpty && s.erasing == 1 && s.unchecked[.voice]?.contains("还没删干净") == true)
        try freeze(file, false)
        await c.upload()
        await c.checkErased()
        s = await c.status()
        #expect(s.erasing == 0 && s.unchecked.isEmpty)
        #expect(try onDisk(id).isEmpty)
    }

    /// 回答丢了，你又在 Mac 上彻底删了它：原样再送，Mac 回的是第一次的回答，“拒收”是 0。照它算送到了，接着一问就知道删了，这里的也删。
    @Test func aReplayedReceiptDoesNotKeepIt() async throws {
        let mac = ReplayMac(), c = try collector(mac)
        let a = try await c.addNote("编的：要删的")
        await c.upload()
        #expect(await c.status().notes.map(\.state) == [.pending])
        await mac.mac.erase(a.id)
        await c.upload()
        var s = await c.status()
        #expect(s.notes.map(\.state) == [.uploaded] && s.refused == nil && s.uploadError == nil)
        #expect(await mac.mac.uploads == 1)         // 第二次没有再收，是第一次的回答
        await c.checkErased()
        s = await c.status()
        #expect(s.notes.isEmpty && s.pending == 0 && s.unchecked.isEmpty)
        #expect(try onDisk("要删的").isEmpty && onDisk(a.id).isEmpty)
    }

    /// 采集、保留都收回了，查看还在：新的送不了，留着；以前送到的照样问得出来，删了的照删。
    @Test func storageWithdrawnStillAnswers() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        let a = try await c.addNote("编的：要删的"), voice = try await memo(c)
        await c.upload()
        for category in [CollectCategory.manual, .voice] { await mac.deny(category) }
        for id in [a.id, voice] { await mac.erase(id) }
        let waiting = try await c.addNote("编的：还没送的")
        await c.upload()
        await c.checkErased()
        let s = await c.status()
        #expect(s.notes.map(\.id) == [waiting.id] && s.notes.map(\.state) == [.pending] && s.memos.isEmpty)
        #expect(s.uploadError == "手写没有获准采集、保留，留在这台设备上，允许以后接着送。" && s.unchecked.isEmpty)
        #expect(try onDisk("要删的").isEmpty && onDisk(voice).isEmpty)
    }

    // MARK: 问什么

    /// 只问送出去过的，编号要是小写的 UUID；没送过的、Mac 没收下的不问。问的里面只有种类和编号。
    @Test func onlyWhatWasSentIsAsked() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        let a = try await c.addNote("编的甲"), refused = try await c.addNote("编的：不收的")
        await mac.poison(refused.id, status: 422)
        let voice = try await memo(c)
        try adts(c.voice.recordingURL("旧的编号"), seconds: 1.5)
        try await c.addVoiceMemo(id: "旧的编号", file: c.voice.recordingURL("旧的编号"), startMs: t0, endMs: t0 + 1)
        await c.upload()
        try await c.addNote("编的：还没送")
        await c.checkErased()
        let asked = await mac.questions
        #expect(asked.map(\.kind) == ["owner.note", "voice.memo"])
        #expect(asked.map(\.ids) == [[a.id], [voice]])
    }

    /// 什么都没送过：一次都不问。
    @Test func nothingSentNothingAsked() async throws {
        let mac = FakeMac(), c = try collector(mac)
        try await c.addNote("编的")
        await c.checkErased()
        #expect(await mac.questions.isEmpty)
        #expect(await c.status().unchecked.isEmpty)
    }

    /// 一次最多问 100 条，分几次问，不重不漏。
    @Test func aHundredAtATime() async throws {
        let mac = FakeMac(), c = try collector(mac)
        var ids: [String] = []
        for i in 0..<130 { ids.append(try await c.addNote("编的 \(i)").id) }
        await c.upload()
        await mac.erase(ids[129])
        await c.checkErased()
        #expect(await mac.questions.map(\.ids.count) == [100, 30])
        #expect(await mac.questions.flatMap(\.ids) == ids)
        #expect(await c.status().notes.count == 129)
    }

    // MARK: 不能信的、没问成的

    /// Mac 的回答丢了：什么都不动，说没问成；送得照送。下次问到了再删。
    @Test func aLostReplyChangesNothing() async throws {
        let mac = HookMac(), c = try collector(mac)
        let a = try await c.addNote("编的甲")
        await c.upload()
        await mac.mac.erase(a.id)
        await mac.afterAsk { _ in throw SecretaryError.incomplete }
        let b = try await c.addNote("编的乙")
        await c.upload()
        await c.checkErased()
        var s = await c.status()
        #expect(s.notes.map(\.id) == [b.id, a.id] && s.notes.map(\.state) == [.uploaded, .uploaded] && s.uploadError == nil)
        #expect(s.unchecked[.manual] == "没问成 Mac 上有没有彻底删过送去的手写：连接断了，没收到 Mac 的回答。这台设备上的先留着。")
        await mac.afterAsk { $0 }
        await c.checkErased()
        s = await c.status()
        #expect(s.notes.map(\.id) == [b.id] && s.unchecked.isEmpty)
    }

    /// 回答里有没问的编号（别的种类的、还没送的、认不出的）、一个编号说了几遍：只看问的那几条。
    @Test func onlyWhatWasAskedCounts() async throws {
        let mac = HookMac(), c = try collector(mac)
        let a = try await c.addNote("编的甲"), fix = try await c.addCorrection("编的更正", of: a.id), voice = try await memo(c)
        await c.upload()
        let waiting = try await c.addNote("编的：还没送")
        await mac.afterAsk { _ in [waiting.id, "", "没有这一条", a.id.uppercased()] }
        await c.checkErased()
        #expect(await c.status().notes.count == 3)
        await mac.afterAsk { _ in [fix.id, fix.id, voice.uppercased(), waiting.id] }
        await c.checkErased()
        let s = await c.status()
        #expect(s.notes.map(\.id) == [waiting.id, a.id] && s.memos.map(\.id) == [voice] && s.unchecked.isEmpty)
        #expect(try c.outbox.entries().count == 1)
    }

    /// 没允许这台设备查看（403）：照样送得到，但问不出删没删，字原样留着，说清楚要允许的是哪个来源的查看；别的来源照问。允许以后再问，删了的照删。
    @Test(arguments: [CollectCategory.manual, .voice]) func withoutAccessNothingIsKnown(denied: CollectCategory) async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        await mac.denyAccess(denied)
        let a = try await c.addNote("编的：写过的字"), voice = try await memo(c)
        await c.upload()
        var s = await c.status()
        #expect(s.notes.map(\.state) == [.uploaded] && s.memos.map(\.state) == [.uploaded] && s.uploadError == nil)
        for id in [a.id, voice] { await mac.erase(id) }
        await c.checkErased()
        s = await c.status()
        #expect(s.unchecked == [denied: "没问成 Mac 上有没有彻底删过送去的\(denied.title)：没有允许这台设备“查看”（access）\(denied.source())。在 Mac 上允许以后才问得到，设备编号在设置里；采集、保留是另外两项。这台设备上的先留着。"])
        #expect(s.notes.isEmpty == (denied != .manual) && s.memos.isEmpty == (denied != .voice))
        #expect(try onDisk("写过的字") == (denied == .manual ? ["manual/notes.json"] : []))
        await mac.denyAccess(denied, false)
        await c.checkErased()
        #expect(await c.status().unchecked.isEmpty)
        #expect(await c.status().notes.isEmpty)
        #expect(await c.status().memos.isEmpty)
    }

    /// Mac 上写的，说的是 `mac:manual`，不是 iPhone 的那个来源。
    @Test func theMacNamesItsOwnSource() async throws {
        let mac = FakeMac(), c = try collector(mac, on: .mac)
        let a = try await c.addNote("编的")
        await c.upload()
        await mac.denyAccess(.manual)
        await c.checkErased()
        let s = await c.status()
        #expect(s.notes.map(\.id) == [a.id] && s.unchecked[.manual]?.contains("（access）mac:manual。") == true)
    }

    /// 设备被吊销、连不上、Mac 上还没有这个接口：都不说明删没删，什么都不动，各说各的原因。
    @Test func unavailableIsNotErased() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), c = try collector(mac)
        let a = try await c.addNote("编的"), voice = try await memo(c)
        await c.upload()
        for id in [a.id, voice] { await mac.erase(id) }
        let cases: [(FakeMac.Mode, String)] = [(.revoked, "可能已被吊销"), (.unreachable, "连不上家里的 Mac"), (.noEndpoint, "没有这个接口")]
        for (mode, why) in cases {
            await mac.set(mode)
            await c.checkErased()
            let s = await c.status()
            #expect(s.notes.map(\.id) == [a.id] && s.memos.map(\.id) == [voice])
            for category in [CollectCategory.manual, .voice] { #expect(s.unchecked[category]?.contains(why) == true, "\(why)") }
        }
        await mac.set(.accept)
        await c.checkErased()
        let s = await c.status()
        #expect(s.notes.isEmpty && s.memos.isEmpty && s.unchecked.isEmpty)
    }

    /// 没配对：不问，也不说没问成。
    @Test func unpairedDoesNotAsk() async throws {
        let mac = FakeMac(), c = try collector(mac)
        let a = try await c.addNote("编的")
        await c.upload()
        await mac.erase(a.id)
        await mac.setPaired(false)
        await c.checkErased()
        #expect(await mac.questions.isEmpty)
        #expect(await c.status().notes.map(\.id) == [a.id])
        #expect(await c.status().unchecked.isEmpty)
    }

    /// 等回答的时候换了配对：那个回答不算，下次再问。
    @Test func anAnswerForAnotherPairingIsDropped() async throws {
        let mac = HookMac(), c = try collector(mac)
        let a = try await c.addNote("编的")
        await c.upload()
        await mac.mac.erase(a.id)
        await mac.afterAsk { answer in
            await mac.mac.pairAgain()
            return answer
        }
        await c.checkErased()
        #expect(await c.status().notes.map(\.id) == [a.id])
        await mac.afterAsk { $0 }
        await c.checkErased()
        #expect(await c.status().notes.isEmpty)
    }

    /// 问不成不挡着送：打开的那一轮，没送的照样送到。
    @Test @MainActor func aFailedCheckDoesNotStopSending() async throws {
        let mac = HookMac(), hub = CollectHub(collector: try collector(mac))
        await mac.afterAsk { _ in throw SecretaryError.rejected }
        for i in 0..<3 {
            try await hub.collector.addNote("编的 \(i)")
            await hub.run()
            #expect(hub.status.pending == 0 && hub.status.uploadError == nil && hub.status.notes.count == i + 1)
            #expect(hub.status.unchecked[.manual]?.contains("可能已被吊销") == true)
        }
        #expect(await mac.mac.current.count == 3)
    }
}
