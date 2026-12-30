import Foundation
import Synchronization
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 手写的记录和更正：写下就在这台设备上，照约定的样子送，只送一次，坏一条不挡别的。字都是编的。
struct NotesTests {
    let dir = TempDir()

    func collector(_ mac: any BatchUploader = FakeMac(), on platform: CollectPlatform = .iphone) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: platform, now: { t0 }, timeZone: { TimeZone(identifier: "Asia/Shanghai")! })
    }

    func note(_ c: Collector, _ id: String) async -> ManualNote? { await c.status().notes.first { $0.id == id } }

    /// 收下了、回答丢了的 Mac。
    actor ForgetfulMac: BatchUploader {
        let mac = FakeMac()
        var lose = true
        nonisolated let maxBatchBytes = 1_000_000, maxChunkBytes = 100_000
        var deviceID: String? { get async { await mac.deviceID } }
        func upload(_ records: [Data]) async throws -> BatchReceipt {
            let receipt = try await mac.upload(records)
            if lose {
                lose = false
                throw SecretaryError.macUnreachable
            }
            return receipt
        }
        func held(_ sha256: [String]) async throws -> BlobsHeld { try await mac.held(sha256) }
        func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut { try await mac.put(sha256, chunk) }
        func erased(kind: String, among ids: [String]) async throws -> [String] { try await mac.erased(kind: kind, among: ids) }
        func forgetNext() { lose = true }
    }

    /// 确认框里写什么（照这一刻的样子）。
    func box(_ c: Collector, _ id: String) async throws -> NoteRemoval {
        let notes = await c.status().notes
        return try #require(NoteRemoval(id, in: notes))
    }

    // MARK: 写

    /// iPhone、Mac 上写的，来源不一样，别的都一样：编号是新的小写 UUID，字原样，更正另是一条，原来的不动。
    @Test(arguments: [CollectPlatform.iphone, .mac]) func aNoteAndItsCorrection(platform: CollectPlatform) async throws {
        let mac = FakeMac()
        let c = try collector(mac, on: platform)
        let a = try await c.addNote("  编的：水表 0382.6\n第二行 ", ref: "家里/水表")
        let b = try await c.addNote("编的：没有标签", ref: "  ")
        let fix = try await c.addCorrection("编的：是 0328.6", of: a.id)
        #expect(Set([a.id, b.id, fix.id]).count == 3)
        for id in [a.id, b.id, fix.id] { #expect(UUID(uuidString: id) != nil && id == id.lowercased()) }
        await c.upload()
        let current = await mac.current
        #expect(current.count == 3)
        let first = try #require(current[key(.manual, "owner.note", a.id, on: platform)])
        #expect(first.source == "\(platform.rawValue):manual" && first.payload == ["text": "  编的：水表 0382.6\n第二行 ", "ref": "家里/水表"])
        #expect(first.tEventMs == t0 && first.tEventEndMs == nil && first.tzOffsetMin == 480 && first.gone == nil && first.blobs == nil)
        #expect(current[key(.manual, "owner.note", b.id, on: platform)]?.payload == ["text": "编的：没有标签"])
        #expect(current[key(.manual, "owner.correction", fix.id, on: platform)]?.payload == ["text": "编的：是 0328.6", "target": .string(a.id)])
        let s = await c.status()
        #expect(s.notes.map(\.id) == [fix.id, b.id, a.id] && s.notes.allSatisfy { $0.state == .uploaded && $0.device == "dev_1" })
        #expect(await mac.batches == [1, 1, 1])
        #expect(await mac.ids == [a.id, b.id, fix.id])
    }

    /// 空的、太长的、带空字符的不存，说得出为什么。长度照 Unicode 码位数，正好到头的行。
    @Test func whatCannotBeWritten() async throws {
        let c = try collector()
        let longest = String(repeating: "长", count: 16_384), label = String(repeating: "签", count: 256)
        let family = "👨‍👩‍👧"       // 一个字，5 个码位
        for (text, ref) in [("", nil), (" \n\t\u{3000}", nil), (longest + "长", nil), (String(repeating: family, count: 3277), nil),
                            ("编的", label + "签"), ("编\0的", nil), ("编的", "\0")] as [(String, String?)] {
            #expect(ManualNote.problem(text: text, ref: ref) != nil)
            await #expect(throws: CollectError.self) { try await c.addNote(text, ref: ref) }
        }
        #expect(try await c.status().notes.isEmpty && c.outbox.entries().isEmpty)
        try await c.addNote(longest, ref: label)
        try await c.addNote(String(repeating: family, count: 3276))
        await c.upload()
        #expect(await c.status().notes.allSatisfy { $0.state == .uploaded })
    }

    /// 只能更正这台设备列表里的一条记录：没有的、更正本身都不行。
    @Test func onlyANoteCanBeCorrected() async throws {
        let c = try collector()
        let a = try await c.addNote("编的"), fix = try await c.addCorrection("编的更正", of: a.id)
        for target in ["没有这一条", fix.id] {
            await #expect(throws: CollectError.self) { try await c.addCorrection("编的", of: target) }
        }
        await #expect(throws: CollectError.badNote("还没写字。")) { try await c.addCorrection(" ", of: a.id) }
        #expect(await c.status().notes.count == 2)
    }

    // MARK: 送

    /// 回答丢了：再送一遍，Mac 上还是一条、一版。
    @Test func aLostAnswerDoesNotDoubleIt() async throws {
        let forgetful = ForgetfulMac()
        let c = try collector(forgetful)
        let a = try await c.addNote("编的")
        await c.upload()
        var row = try #require(await note(c, a.id))
        #expect(row.state == .pending && row.attempted)
        #expect(try await box(c, a.id).text.contains("可能已经到了 Mac"))
        await c.upload()
        row = try #require(await note(c, a.id))
        #expect(row.state == .uploaded)
        #expect(await forgetful.mac.versionCount == 1)
        #expect(try c.outbox.entries().isEmpty)
    }

    /// 回答丢了，你又在 Mac 上彻底删了它：再送时 Mac 答“拒收”，这里的也删，不留一份。
    @Test func whatYouErasedOnTheMacIsErasedHere() async throws {
        let forgetful = ForgetfulMac()
        let c = try collector(forgetful)
        let a = try await c.addNote("编的：要删的"), b = try await c.addNote("编的：留着的")
        await c.upload()
        await forgetful.mac.erase(a.id)
        await c.upload()
        let s = await c.status()
        #expect(s.notes.map(\.id) == [b.id] && s.pending == 0 && s.quarantined == 0)
        #expect(s.refused == "手写 1 条：你在 Mac 上删过，这台设备上的也删了")
        for path in ["manual/notes.json", "collect/state.json"] {
            #expect(try !String(decoding: Data(contentsOf: dir.url.appending(path: path)), as: UTF8.self).contains("要删的"))
        }
        #expect(await forgetful.mac.current.keys.map(\.extID) == [b.id])
    }

    /// 要更正的那一条让 Mac 出错、还没送到：更正跟着等，不先送；别的照送。好了以后先送记录、再送更正。
    @Test func aCorrectionWaitsForItsNote() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), fix = try await c.addCorrection("编的更正", of: a.id), b = try await c.addNote("编的乙")
        await mac.poison(a.id, status: 500)
        await c.upload()
        #expect(await mac.ids == [b.id])
        #expect(await mac.uploads == 2)
        let waiting = try #require(await note(c, fix.id))
        #expect(waiting.state == .pending && !waiting.attempted && waiting.statusText(paired: true) == "等着送")
        await mac.poison(a.id, status: nil)
        await c.upload()
        #expect(await mac.ids == [b.id, a.id, fix.id])
        #expect(await c.status().uploadError == nil)
    }

    /// Mac 不收一条：只隔离它和更正它的，写着为什么；别的照送。它不能再更正。
    @Test func aRefusedNoteDoesNotBlockTheRest() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), fix = try await c.addCorrection("编的更正", of: a.id), b = try await c.addNote("编的乙")
        await mac.poison(a.id, status: 422)
        await c.upload()
        #expect(await mac.ids == [b.id])
        #expect(await note(c, a.id)?.statusText(paired: true) == "没送上去：第 1 行：编的格式不对")
        #expect(await note(c, fix.id)?.statusText(paired: true) == "没送上去：它更正的那一条 Mac 没有收")
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 2 && s.uploadError == nil)
        await #expect(throws: CollectError.self) { try await c.addCorrection("编的", of: a.id) }

        // 看过了删掉：隔离区里的也没了；更正它的那一条也没送到，一起没。
        try await c.deleteNote(a.id)
        #expect(await c.status().notes.map(\.id) == [b.id])
        #expect(try c.outbox.quarantined().isEmpty)
    }

    /// 这台设备上有一条的文件这时读不了：它留着，说一句，后面的照送；读得了了再送。
    @Test func aFileThatCannotBeReadDoesNotBlockTheRest() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), file = try c.outbox.entries()[0].url.path
        let b = try await c.addNote("编的乙")
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: file)
        await c.upload()
        #expect(await mac.ids == [b.id])
        #expect(await note(c, a.id)?.state == .pending)
        #expect(await c.status().uploadError != nil)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file)
        await c.upload()
        #expect(await mac.ids == [b.id, a.id])
        #expect(await c.status().uploadError == nil)
    }

    /// Mac 整个坏了：手写的攒了很多也不一条条去撞，都留着；好了以后照写的先后送。
    @Test func aBrokenMacIsNotAskedForEveryNote() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        var ids: [String] = []
        for i in 0..<60 { ids.append(try await c.addNote("编的 \(i)").id) }
        for id in ids { await mac.poison(id, status: 500) }
        await c.upload()
        #expect(await mac.uploads == Collector.maxMisses)
        #expect(try c.outbox.pending() == 60 && c.outbox.quarantined().isEmpty)
        for id in ids { await mac.poison(id, status: nil) }
        await c.upload()
        #expect(await mac.ids == ids)
    }

    /// 忘掉配对、重新配了一次：以前送到的，Mac 不认是这台设备送的，不能再更正；攒着没送的更正进隔离区，写着为什么。新写的照常。
    @Test func afterPairingAgain() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲")
        await c.upload()
        let fix = try await c.addCorrection("编的更正", of: a.id), waiting = try await c.addNote("编的乙")
        let late = try await c.addCorrection("编的乙的更正", of: waiting.id)
        await mac.pairAgain()
        await #expect(throws: CollectError.self) { try await c.addCorrection("编的", of: a.id) }
        await c.upload()
        #expect(await note(c, fix.id)?.problem == "它更正的那一条是以前那次配对送的，Mac 不认是这台设备的")
        #expect(await mac.ids == [a.id, waiting.id, late.id])
        #expect(await note(c, waiting.id)?.device == "dev_2")
        try await c.addCorrection("编的", of: waiting.id)
        await mac.setPaired(false)
        await #expect(throws: CollectError.self) { try await c.addCorrection("编的", of: waiting.id) }
    }

    // MARK: 删

    /// 没送的：删了就没了，等着更正它的也跟着没。送到了的：只去掉这一行，Mac 上的不动，也不告诉 Mac。
    @Test func deleting() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let sent = try await c.addNote("编的：送到了的")
        await c.upload()
        let fix = try await c.addCorrection("编的：它的更正", of: sent.id)
        let a = try await c.addNote("编的：不要了")
        try await c.addCorrection("编的：不要了的更正", of: a.id)
        let shown = try await box(c, a.id)
        #expect(shown.text == "它还没送到 Mac，删了就没有了。更正它的 1 条也没送到，跟着一起删。" && shown.button == "连更正一起删")
        #expect(try await c.deleteNote(shown) == nil)
        #expect(await c.status().notes.map(\.id) == [fix.id, sent.id])
        #expect(try c.outbox.pending() == 1)
        #expect(try await box(c, sent.id).text == "这里删的只是列表里这一行。Mac 上的还在，要彻底删在 Mac 上做。更正它的 1 条留着，照样送。")
        try await c.deleteNote(sent.id)
        await c.upload()
        #expect(await mac.ids == [sent.id, fix.id])       // 更正的那条不在列表里了，Mac 上还在：照送
        #expect(await mac.current.values.allSatisfy { $0.gone == nil })
        #expect(await c.status().notes.map(\.id) == [fix.id])
    }

    /// 原来那一条送了、回答丢了，又写了更正，再把原来那一行删掉：更正不跟着删，照样送到——Mac 上有那一条。
    @Test func aLostAnswerKeepsTheCorrection() async throws {
        let forgetful = ForgetfulMac()
        let c = try collector(forgetful)
        let a = try await c.addNote("编的：水表 0382.6")
        await c.upload()
        let fix = try await c.addCorrection("编的：是 0328.6", of: a.id)
        let shown = try await box(c, a.id)
        #expect(shown.reach == .maybe && shown.dropped.isEmpty && shown.kept == 1 && shown.button == "删掉")
        #expect(shown.text == "删了就不再送。它可能已经到了 Mac，要彻底删在 Mac 上做。更正它的 1 条留着，照样送。")
        #expect(try await c.deleteNote(shown) == nil)
        #expect(await c.status().notes.map(\.id) == [fix.id])
        #expect(await note(c, fix.id)?.targetDevice == "dev_1")
        let again = try collector(forgetful)            // 重开以后也一样
        try await again.recoverNotes()
        await again.upload()
        #expect(await forgetful.mac.ids == [a.id, fix.id])
        #expect(await note(again, fix.id)?.state == .uploaded)
        #expect(await again.status().quarantined == 0)
    }

    /// 送出去、其实没到，删了原来那一行：更正送去 Mac 不收，它进隔离区、写着为什么，字还在这台设备上。
    @Test func aCorrectionWhoseNoteNeverArrivedIsKept() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), fix = try await c.addCorrection("编的更正", of: a.id)
        await mac.set(.unreachable)
        await c.upload()
        try await c.deleteNote(a.id)
        await mac.set(.accept)
        await c.upload()
        let left = try #require(await note(c, fix.id))
        #expect(left.state == .quarantined && left.text == "编的更正" && left.problem?.contains("target") == true)
        #expect(await mac.current.isEmpty)
    }

    /// 框开着的时候送到了、又写了一条更正：框里说的已经不对了，什么都不删，拿新的再问；照新的点才删。
    @Test func whatChangedWhileTheBoxIsOpenIsAskedAgain() async throws {
        let c = try collector()
        let a = try await c.addNote("编的甲")
        let first = try await box(c, a.id)
        #expect(first.text == "它还没送到 Mac，删了就没有了。" && first.button == "删掉")
        let fix = try await c.addCorrection("编的更正", of: a.id)
        let second = try #require(try await c.deleteNote(first))
        #expect(second.dropped == [fix.id])
        #expect(await c.status().notes.count == 2)
        #expect(try c.outbox.pending() == 2)
        await c.upload()
        let third = try #require(try await c.deleteNote(second))
        #expect(third.reach == .onMac && third.button == "只删这一行")
        #expect(await c.status().notes.count == 2)
        #expect(try await c.deleteNote(third) == nil)
        #expect(await c.status().notes.map(\.id) == [fix.id])
        #expect(try await c.deleteNote(third) == nil)           // 又点了一次：早就没有了
    }

    /// 正在送、还没等到回答的时候点了框里的“没送到过”：也要再问。
    @Test func theBoxSaysNeverButItIsOnItsWay() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), shown = try await box(c, a.id)
        let asked = Mutex<NoteRemoval?>(nil)
        await mac.beforeUpload {
            let again = try await c.deleteNote(shown)
            asked.withLock { $0 = again }
        }
        await c.upload()
        let answer = asked.withLock { $0 }
        #expect(answer?.reach == .maybe)
        #expect(await note(c, a.id)?.state == .uploaded)
    }

    /// 换了一次配对以后：原来那一行删掉了，更正也记得那一条是哪台设备送的，不送、写着为什么；说不准是哪台的，照送，由 Mac 认。
    @Test func theOldPairingIsRememberedWithoutTheRow() async throws {
        let forgetful = ForgetfulMac(), mac = forgetful.mac
        let c = try collector(forgetful)
        let a = try await c.addNote("编的甲")
        await c.upload()                                        // 到了，回答丢了
        let fix = try await c.addCorrection("编的更正", of: a.id)
        try await c.deleteNote(a.id)
        await mac.pairAgain()
        await c.upload()
        #expect(await note(c, fix.id)?.problem == "它更正的那一条是以前那次配对送的，Mac 不认是这台设备的")
        #expect(await mac.ids == [a.id])

        // 两次配对都送过、都没等到回答：说不准是哪台。
        let b = try await c.addNote("编的乙")
        await mac.set(.unreachable)
        await c.upload()
        #expect(await note(c, b.id)?.device == "dev_2")
        await mac.pairAgain()
        await c.upload()
        let row = try #require(await note(c, b.id))
        #expect(row.device == nil && row.attempted)
        await mac.set(.accept)
        await c.upload()
        #expect(await note(c, b.id)?.device == "dev_3")         // Mac 收了，就是现在这台送的
    }

    /// 回答丢了，换了配对再送：Mac 说这个编号是别的设备先用的。那一行写着可能已经在 Mac 上，不说 Mac 没有。
    @Test func sentAgainByAnotherPairing() async throws {
        let forgetful = ForgetfulMac(), c = try collector(forgetful)
        let a = try await c.addNote("编的甲")
        await c.upload()
        await forgetful.mac.pairAgain()
        await c.upload()
        let row = try #require(await note(c, a.id))
        #expect(row.state == .quarantined && row.attempted && row.problem?.contains("可能已经在 Mac 上") == true)
        #expect(try await box(c, a.id).text.contains("它可能已经到了 Mac，要彻底删在 Mac 上做"))
        #expect(await forgetful.mac.versionCount == 1)
    }

    /// 收据丢了、清单坏了，换了配对后先送、还来不及 recoverNotes：仍要问原件是否已在 Mac 上彻底删除。
    @Test func sendingBeforeRecoveryKeepsTheMissingReceiptUncertain() async throws {
        let first = ForgetfulMac(), c = try collector(first)
        let a = try await c.addNote("编的甲")
        await c.upload()
        #expect(await first.mac.ids == [a.id])
        try Data("[".utf8).write(to: dir.url.appending(path: "manual/notes.json"))
        await first.mac.pairAgain()
        let again = try collector(first.mac)
        await again.upload()
        let row = try #require(await note(again, a.id))
        #expect(row.state == .quarantined && row.attempted && row.device == nil)
        #expect(try await box(again, a.id).text.contains("它可能已经到了 Mac，要彻底删在 Mac 上做"))
        await first.mac.erase(a.id)
        await again.checkErased()
        #expect(await note(again, a.id) == nil)
    }

    /// 没获准采集：Mac 明确说一条都没存，不算送到过；删了就真没了，更正跟着删。
    @Test func aDeniedNoteNeverArrived() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), fix = try await c.addCorrection("编的更正", of: a.id)
        await mac.deny(.manual)
        await c.upload()
        let shown = try await box(c, a.id)
        #expect(shown.reach == .never && shown.dropped == [fix.id])
        #expect(try await c.deleteNote(shown) == nil)
        #expect(try await c.status().notes.isEmpty && c.outbox.entries().isEmpty)
    }

    /// 正在路上时删了：那一行不会又冒出来，记录也不再留。
    @Test func deletingTheOneOnItsWay() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), b = try await c.addNote("编的乙")
        await mac.beforeUpload {
            await mac.beforeUpload {}
            try await c.deleteNote(a.id)
        }
        await c.upload()
        #expect(await c.status().notes.map(\.id) == [b.id])
        #expect(try c.outbox.entries().isEmpty)
        #expect(await c.status().uploadError == nil)
    }

    /// 删到一半断了（记录的文件删不掉）：那一行写“正在删”，不送，别的照送；重开以后接着删。
    @Test func deletingGoesOnAfterARestart() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), file = try c.outbox.entries()[0].url
        let b = try await c.addNote("编的乙")
        try freeze(file, true)
        await #expect(throws: (any Error).self) { try await c.deleteNote(a.id) }
        await c.upload()
        #expect(await mac.ids == [b.id])
        #expect(await note(c, a.id)?.statusText(paired: true) == "正在删")
        try freeze(file, false)
        let again = try collector(mac)
        try await again.recoverNotes()
        #expect(await again.status().notes.map(\.id) == [b.id])
        await again.upload()
        #expect(await mac.ids == [b.id])
    }

    // MARK: 存

    /// 写进了清单、还没写进发件箱就被杀：重开以后补上，照送。
    @Test func aNoteWithoutARecordGetsOne() async throws {
        let mac = FakeMac()
        let a = try await collector(mac).addNote("编的", ref: "标签")
        for e in try Outbox(root: dir.url).entries() { try FileManager.default.removeItem(at: e.url) }
        let c = try collector(mac)
        try await c.recoverNotes()
        try await c.recoverNotes()
        #expect(try c.outbox.pending() == 1)
        await c.upload()
        #expect(await mac.current[key(.manual, "owner.note", a.id)]?.payload == ["text": "编的", "ref": "标签"])
    }

    /// 写不进发件箱：说没存下，清单里也不留。
    @Test func aNoteThatCannotBeSavedIsNotListed() async throws {
        let c = try collector()
        try freeze(c.outbox.directory, true)
        await #expect(throws: (any Error).self) { try await c.addNote("编的") }
        try freeze(c.outbox.directory, false)
        #expect(await c.status().notes.isEmpty)
        #expect(try await collector().status().notes.isEmpty)
    }

    /// 清单、发件箱都写好了，只是条数没存下：就是存下了，不报错——报了你会再写一条，Mac 上就成了两条。
    @Test func aCounterThatCannotBeSavedDoesNotUndoTheNote() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let saves = Mutex(0)
        await c.beforeSavingState {
            // 第一次是先存时间（没存下就什么都不写），后面才是条数。
            if saves.withLock({ $0 += 1; return $0 }) > 1 { throw CocoaError(.fileWriteOutOfSpace) }
        }
        let a = try await c.addNote("编的"), tried = saves.withLock { $0 }
        #expect(tried == 2)
        #expect(await c.status().notes.map(\.id) == [a.id])
        await c.beforeSavingState(nil)
        let again = try collector(mac)
        try await again.recoverNotes()
        await again.upload()
        #expect(await mac.ids == [a.id])
    }

    /// 连时间都没存下：什么都没写，说没存下。
    @Test func nothingIsWrittenWhenTheTimeCannotBeSaved() async throws {
        let c = try collector()
        await c.beforeSavingState { throw CocoaError(.fileWriteOutOfSpace) }
        await #expect(throws: (any Error).self) { try await c.addNote("编的") }
        #expect(try await c.status().notes.isEmpty && c.outbox.entries().isEmpty)
    }

    /// Mac 收下了，条数没存下：那一条写着“已送到”，说清楚记录不受影响，不用重写；后面的照送。
    @Test func aCounterThatCannotBeSavedDoesNotStopTheRound() async throws {
        let mac = HookMac()
        let c = try collector(mac)
        let a = try await c.addNote("编的甲"), b = try await c.addNote("编的乙")
        await c.beforeSavingState { throw CocoaError(.fileWriteOutOfSpace) }
        await c.upload()
        let s = await c.status()
        #expect(await mac.mac.ids == [a.id, b.id])
        #expect(s.notes.map(\.state) == [.uploaded, .uploaded] && s.pending == 0)
        #expect(s.uploadError?.hasPrefix("条数和上次送到的时间没存下，记录不受影响，不用重写：") == true)
        await c.beforeSavingState(nil)
        await c.upload()
        #expect(await c.status().uploadError == nil)
        #expect(await mac.mac.versionCount == 2)
    }

    /// Mac 收下了，清单没存下：不说没送到。下一轮再对一遍，重开了再送一遍，Mac 上都还是一条。
    @Test(arguments: [false, true]) func aListThatCannotBeSavedAfterTheMacSaidYes(reopened: Bool) async throws {
        let mac = HookMac()
        let c = try collector(mac), list = dir.url.appending(path: "manual/notes.json")
        let a = try await c.addNote("编的甲")
        await mac.beforeUpload { try freeze(list, true) }
        await c.upload()
        var s = await c.status()
        #expect(s.notes[0].state == .uploaded && s.uploadError?.hasPrefix("有一条已经送到 Mac，这台设备上没记下来") == true)
        #expect(try await box(c, a.id).reach == .onMac)
        try freeze(list, false)
        await mac.beforeUpload {}
        let next = reopened ? try collector(mac) : c
        try await next.recoverNotes()
        await next.upload()
        s = await next.status()
        #expect(s.notes.map(\.state) == [.uploaded] && s.pending == 0 && s.uploadError == nil)
        #expect(await mac.mac.versionCount == 1)
    }

    /// 送到了的只留最近 200 条；还有更正等着送的那一条不去掉。
    @Test func keepsTheLast200Sent() async throws {
        let mac = FakeMac()
        let c = try collector(mac)
        let first = try await c.addNote("编的：第一条"), fix = try await c.addCorrection("编的更正", of: first.id)
        for i in 0..<204 { try await c.addNote("编的 \(i)") }
        await mac.poison(fix.id, status: 500)
        await c.upload()
        var notes = await c.status().notes
        #expect(notes.filter { $0.state == .uploaded }.count == 201 && notes.contains { $0.id == first.id })
        await mac.poison(fix.id, status: nil)
        await c.upload()
        notes = await c.status().notes
        #expect(notes.count == Collector.keepNotes && !notes.contains { $0.id == first.id })
        #expect(await mac.current.count == 206)
    }

    // MARK: 界面接的那一层

    /// Mac 版：只有手写的；写了就送，不用再点。连不上时说为什么，存着。
    @Test @MainActor func theMacHubOnlyWrites() async throws {
        let mac = FakeMac()
        await mac.set(.unreachable)
        let hub = try CollectHub.mac(root: dir.url, uploader: mac)
        hub.start()
        try await hub.addNote("编的", ref: "标签")
        #expect(hub.status.notes.count == 1)
        #expect(hub.status.categories[.location]?.auth == .unavailable && hub.status.categories[.voice]?.auth == .unavailable)
        for _ in 0..<500 where hub.notesProblem == nil { try await Task.sleep(for: .milliseconds(10)) }
        #expect(hub.notesProblem == "还没送上去：连不上家里的 Mac，稍后再试。")
        while await hub.collector.uploading { await Task.yield() }
        await mac.set(.accept)
        try await hub.addCorrection("编的更正", of: hub.status.notes[0].id)
        for _ in 0..<500 where hub.status.pending > 0 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(hub.status.pending == 0 && hub.notesProblem == nil)
        #expect(await mac.current.values.allSatisfy { $0.source == "mac:manual" })
        let shown = try #require(NoteRemoval(hub.status.notes[0].id, in: hub.status.notes))
        #expect(try await hub.deleteNote(shown) == nil)
        #expect(hub.status.notes.count == 1)
        await #expect(throws: CollectError.self) { try await hub.addNote("  ") }
    }
}
