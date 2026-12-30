import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 回执对不上送去的条数：不算送到，也不算拒收。录音、记录、更正、编号都留着，Mac 好了接着送。数据是编的。
struct ReceiptTests {
    let dir = TempDir()

    /// 回执可以换成编的那一份。`stores` 是 false：连收都没收，只回了这一份。
    actor MiscountingMac: BatchUploader {
        let mac = FakeMac(maxChunkBytes: 100_000)
        var wrong: BatchReceipt?, stores = true
        nonisolated let maxBatchBytes = 1_000_000, maxChunkBytes = 100_000
        var deviceID: String? { get async { await mac.deviceID } }
        func answer(_ receipt: BatchReceipt?, stores: Bool = true) { (wrong, self.stores) = (receipt, stores) }
        func upload(_ records: [Data]) async throws -> BatchReceipt {
            if let wrong, !stores { return wrong }
            let real = try await mac.upload(records)
            return wrong ?? real
        }
        func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
        func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
        func erased(kind: String, among ids: [String]) async throws -> [String] { try await mac.erased(kind: kind, among: ids) }
    }

    /// 送了 `n` 条，这些回执都对不上。
    static func wrong(_ n: Int) -> [BatchReceipt] {
        [
            .init(records: n, new: 0),                                      // 哪一条都没说下落
            .init(records: 0, new: 0),
            .init(records: n + 1, new: n + 1),                              // 自己加得起来，不是这一批的条数
            .init(records: n + 1, new: n, refused: 1),
            .init(records: n, new: n, same: 1),                             // 加起来多了
            .init(records: n, new: n, refused: 1),
            .init(records: n, new: n + 1, same: -1),                        // 加起来正好，里面有负的
            .init(records: n, new: -1, same: n, refused: 1),
            .init(records: n, new: n + 1, refused: -1),
            .init(records: -n, new: -n),
            .init(records: .max, new: .max),
            .init(records: .min, new: .min),
            .init(records: n, new: .max, same: .max, refused: n + 2),       // 溢出绕一圈正好是 n
            .init(records: n, new: .min, same: .min, refused: n),
            .init(records: n, new: .max, same: n + 1, refused: .min),
        ]
    }

    func collector(_ mac: any BatchUploader) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: .iphone, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 发件箱里每个文件的名字和原文。
    func queue(_ c: Collector) throws -> [String: Data] {
        try Dictionary(uniqueKeysWithValues: c.outbox.entries().map { ($0.url.lastPathComponent, try Data(contentsOf: $0.url)) })
    }

    /// 录好一条，返回录音文件的原文。
    func memo(_ c: Collector, _ id: String) async throws -> Data {
        try adts(c.voice.recordingURL(id), seconds: 1)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
        return try Data(contentsOf: c.voice.fileURL(id))
    }

    // MARK: 手写的

    /// Mac 其实没存：记录和等着更正它的都原样留着，记着送出去过；重开以后接着送，还是原来的编号。
    @Test(arguments: ReceiptTests.wrong(1)) func aNoteAndItsCorrectionStay(receipt: BatchReceipt) async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        let a = try await c.addNote("编的：水表 0382.6"), fix = try await c.addCorrection("编的：是 0328.6", of: a.id)
        let before = try queue(c)
        await mac.answer(receipt, stores: false)
        await c.upload()
        #expect(try queue(c) == before && c.outbox.quarantined().isEmpty)
        let s = await c.status()
        #expect(Set(s.notes.map(\.id)) == [a.id, fix.id] && s.notes.allSatisfy { $0.state == .pending })
        #expect(s.notes.first { $0.id == a.id }?.attempted == true && s.notes.first { $0.id == fix.id }?.attempted == false)
        #expect(s.uploadError == CollectError.badReceipt.message && s.refused == nil)

        await mac.answer(nil)
        let again = try collector(mac)
        await again.upload()
        #expect(await mac.mac.ids == [a.id, fix.id])
        let after = await again.status()
        #expect(after.pending == 0 && after.uploadError == nil && after.notes.allSatisfy { $0.state == .uploaded })
    }

    /// Mac 其实存了：再送一次是“内容没变”，不多出一条。后来在 Mac 上删了的，再送一次是“拒收”，这里的和更正它的也删。
    @Test(arguments: [false, true]) func theNextAnswerSettlesANote(erased: Bool) async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        let a = try await c.addNote("编的甲")
        await mac.answer(.init(records: 1, new: 0))
        await c.upload()
        #expect(await mac.mac.ids == [a.id])
        #expect(await c.status().notes.first?.state == .pending)
        try await c.addCorrection("编的更正", of: a.id)
        if erased { await mac.mac.erase(a.id) }

        await mac.answer(nil)
        await c.upload()
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 0 && s.uploadError == nil)
        #expect(s.notes.count == (erased ? 0 : 2) && s.notes.allSatisfy { $0.state == .uploaded } && (s.refused != nil) == erased)
        #expect(await mac.mac.versionCount == (erased ? 0 : 2))
    }

    // MARK: 录音

    /// 录音只有手机上这一份：文件、清单、记录都留着。`reupload`：Mac 先说文件没了，重传以后再送的那一次对不上。
    @Test(arguments: ReceiptTests.wrong(1), [false, true]) func aRecordingStays(receipt: BatchReceipt, reupload: Bool) async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        let sound = try await memo(c, "r"), before = try queue(c)
        await mac.mac.dropFilesBeforeNextBatch(reupload)
        await mac.answer(receipt, stores: reupload)
        await c.upload()
        #expect(await mac.mac.uploads == (reupload ? 2 : 0))
        #expect(try Data(contentsOf: c.voice.fileURL("r")) == sound)
        #expect(try queue(c) == before && c.outbox.quarantined().isEmpty)
        let s = await c.status()
        #expect(s.memos.map(\.id) == ["r"] && s.memos.first?.state == .pending && s.memos.first?.attempted == true)
        #expect(s.erasing == 0 && s.uploadError == CollectError.badReceipt.message && s.refused == nil)

        await mac.answer(nil)
        let again = try collector(mac)
        await again.upload()
        let after = await again.status()
        #expect(after.pending == 0 && after.uploadError == nil && after.memos.first?.state == .uploaded)
        #expect(!FileManager.default.fileExists(atPath: again.voice.fileURL("r").path))
        #expect(await mac.mac.files[VoiceStore.sha256(sound)] == sound)
        #expect(await mac.mac.versionCount == 1)
    }

    /// 真的拒收还是照办：在 Mac 上删过的录音，再送一次说拒收，手机上的才删。
    @Test func aRealRefusalStillErasesTheRecording() async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        let sound = try await memo(c, "r")
        await mac.answer(.init(records: 1, new: 1, refused: 1))
        await c.upload()
        #expect(try Data(contentsOf: c.voice.fileURL("r")) == sound)
        await mac.mac.erase("r")
        await mac.answer(nil)
        await c.upload()
        let s = await c.status()
        #expect(s.memos.isEmpty && s.pending == 0 && s.erasing == 0 && s.refused == "口述备忘 1 条：你在 Mac 上删过，手机上的也删了")
        #expect(!FileManager.default.fileExists(atPath: c.voice.fileURL("r").path))
    }

    // MARK: 到访

    /// 几个文件合成一批的、只有一个文件的：哪个文件都不删。
    @Test(arguments: [[0..<5], [0..<2, 2..<5]]) func visitsStay(files: [Range<Int>]) async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        for visits in files { try c.outbox.addVisits(visits) }
        let before = try queue(c)
        for receipt in Self.wrong(5) + [.init(records: 5, new: 4)] {
            await mac.answer(receipt, stores: false)
            await c.upload()
            #expect(try queue(c) == before && c.outbox.quarantined().isEmpty, "\(receipt)")
            #expect(await c.status().uploadError == CollectError.badReceipt.message, "\(receipt)")
        }
        await mac.answer(nil)
        await c.upload()
        #expect(await Set(mac.mac.ids) == Set((0..<5).map(visitID)))
        #expect(try c.outbox.pending() == 0)
        #expect(await c.status().uploadError == nil)
    }

    /// 到访排在前面，只有它的回执对不上（回执总说 1 条：到访是两条，手写的一条正好）：手写的照送到；到访原样留着，说为什么，
    /// 这一轮只送一次。好了再送，Mac 上不多出来。
    @Test func badVisitsDoNotHoldUpANote() async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        try c.outbox.addVisits(0..<2)
        let visits = try queue(c)
        let note = try await c.addNote("编的：排在到访后面")
        await mac.answer(.init(records: 1, new: 1))
        await c.upload()
        #expect(await mac.mac.batches == [2, 1])
        #expect(try queue(c) == visits && c.outbox.quarantined().isEmpty)
        let s = await c.status()
        #expect(s.notes.map(\.id) == [note.id] && s.notes.map(\.state) == [.uploaded])
        #expect(s.uploadError == CollectError.badReceipt.message && s.refused == nil)

        await mac.answer(nil)
        await c.upload()
        #expect(await mac.mac.batches == [2, 1, 2])
        #expect(await mac.mac.versionCount == 3)
        let after = await c.status()
        #expect(after.pending == 0 && after.uploadError == nil)
    }

    /// 有一条收不了、对半拆开送：拆出来的一半对不上，整个文件原样留着，收不了的那条也还没挪走；好了以后各归各的。
    @Test func aSplitHalfStays() async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        try c.outbox.addVisits(0..<4)
        let before = try queue(c)
        await mac.mac.poison(visitID(0), status: 422)
        await mac.answer(.init(records: 1, new: 0))
        await c.upload()
        #expect(await mac.mac.ids == [visitID(1)])                          // 四条、前两条、第一条都是 422，第二条收下了、回执不对
        #expect(try queue(c) == before && c.outbox.quarantined().isEmpty)

        await mac.answer(nil)
        await c.upload()
        #expect(await Set(mac.mac.current.keys.map(\.extID)) == Set((1..<4).map(visitID)))
        #expect(await mac.mac.versionCount == 3)
        #expect(try c.outbox.pending() == 0 && c.outbox.decoded(c.outbox.quarantined()[0]).map(\.extID) == [visitID(0)])
    }

    /// 一批里新的、没变的、拒收的都有，加起来正好：照常算送到了。
    @Test func aMixedReceiptCounts() async throws {
        let mac = MiscountingMac(), c = try collector(mac)
        try c.outbox.addVisits(0..<2)
        await c.upload()
        await mac.mac.erase(visitID(4))
        try c.outbox.addVisits(0..<5)
        await c.upload()
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 0 && s.uploadError == nil)
        #expect(await mac.mac.batches == [2, 5])
        #expect(await mac.mac.current.count == 4)
    }
}
