import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 一条记录和一条更正碰巧是同一个编号（少见，恢复、认回来的里头可能有）。Mac 照来源、种类、编号三样认，这台设备上也一样：
/// 删、送、认回来都只动说的那一条；分不清的不动，说出来。字都是编的。
struct SameIDTests {
    let dir = TempDir()
    let mac = FakeMac()

    func collector(on platform: CollectPlatform = .iphone) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: platform, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func file(_ path: String) -> URL { dir.url.appending(path: path) }

    /// 四条：甲；乙；更正甲的，编号和乙一样；更正乙的。
    struct Four {
        var other, note, twin, fix: ManualNote.Key
        var all: Set<ManualNote.Key> { [other, note, twin, fix] }
    }

    func writeFour(_ c: Collector) async throws -> Four {
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        let fix = try await c.addCorrection("编的：乙的更正", of: note.id)
        return Four(other: other.key, note: note.key, twin: twin.key, fix: fix.key)
    }

    func listed(_ c: Collector) async -> Set<ManualNote.Key> { Set(await c.notes.map(\.key)) }

    func row(_ c: Collector, _ key: ManualNote.Key) async -> ManualNote? { await c.notes.first { $0.key == key } }

    /// 这几个文件里的记录说的是哪几条。
    func keys(_ c: Collector, _ entries: [Outbox.Entry]) throws -> Set<ManualNote.Key> {
        Set(try entries.flatMap { try c.outbox.decoded($0) }.compactMap { ManualNote.Key($0, on: .iphone) })
    }

    /// 坏了放在旁边的那份清单，一行一条。
    func aside() throws -> [[String: Any]] {
        try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file("manual/notes.broken.json"))) as? [[String: Any]])
    }

    // MARK: 在 Mac 上彻底删了一种

    /// 问到删了的是记录：它和更正它的都去掉，编号一样的更正、它更正的那条留着。删了的是更正：只去掉那一条。
    /// 列表、发件箱、坏了放在旁边的那份都一样；重开以后也一样。
    @Test(arguments: [ManualNote.Kind.note, .correction]) func erasingOneKindLeavesTheOther(kind: ManualNote.Kind) async throws {
        var c = try collector()
        let four = try await writeFour(c)
        await c.upload()
        try FileManager.default.copyItem(at: file("manual/notes.json"), to: file("manual/notes.broken.json"))
        c = try collector()
        let late = try await c.addCorrection("编的：乙的又一条更正，还没送", of: four.note.id).key
        await mac.erase(four.note.id, kind: kind.rawValue)
        await c.checkErased()

        let gone: Set<ManualNote.Key> = kind == .note ? [four.note, four.fix, late] : [four.twin]
        let left = four.all.union([late]).subtracting(gone), waiting = Set([late]).subtracting(gone)
        #expect(await listed(c) == left)
        #expect(try keys(c, c.outbox.entries()) == waiting)
        let copy = Set(try aside().map { "\($0["kind"] as? String ?? "") \($0["id"] as? String ?? "")" })
        #expect(copy == Set(four.all.subtracting(gone).map { "\($0.kind.rawValue) \($0.id)" }))

        let again = try collector()
        try await again.recoverNotes()
        await again.checkErased()
        #expect(await listed(again) == left)
    }

    /// 送的时候才知道删过（Mac 答“拒收”）：也只去掉那一种的，别的照送到。
    @Test(arguments: [ManualNote.Kind.note, .correction]) func aRefusalDropsOnlyThatKind(kind: ManualNote.Kind) async throws {
        let c = try collector(), four = try await writeFour(c)
        await mac.erase(four.note.id, kind: kind.rawValue)
        await c.upload()
        let gone: Set<ManualNote.Key> = kind == .note ? [four.note, four.fix] : [four.twin], left = four.all.subtracting(gone)
        #expect(await listed(c) == left)
        #expect(await c.notes.allSatisfy { $0.state == .uploaded })
        #expect(await Set(mac.current.keys) == Set(left.map { key(.manual, $0.kind.rawValue, $0.id) }))
        let s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 0 && s.refused == "手写 1 条：你在 Mac 上删过，这台设备上的也删了")
    }

    /// 原来那一条早就从列表里去掉了，编号又被另一条更正用着：更正它的照送，不等那一条；它在 Mac 上彻底删了也照样问得到，
    /// 只带走更正它的。
    @Test func aCorrectionDoesNotStandInForTheMissingNote() async throws {
        let c = try collector()
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        await c.upload()
        let fix = try await c.addCorrection("编的：乙的更正", of: note.id)
        try await c.deleteNote(note.id)
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        await c.upload()
        #expect(await row(c, fix.key)?.state == .uploaded)
        #expect(await row(c, twin.key)?.state == .uploaded)

        await mac.erase(note.id, kind: "owner.note")
        await c.checkErased()
        #expect(await mac.questions.first?.ids == [other.id, note.id])
        #expect(await listed(c) == [other.key, twin.key])
    }

    /// 旁边那份里有一行丢了种类，编号对得上：不猜，不删，说里面可能还有。
    @Test func aRowWithoutItsKindIsLeftAndSaid() async throws {
        let note: ManualNote, erased: ManualNote
        do {
            let c = try collector()
            note = try await c.addNote("编的：甲")
            erased = try await c.addNote("编的：乙")
        }
        var rows = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file("manual/notes.json"))) as? [[String: Any]])
        rows[1]["kind"] = nil
        try JSONSerialization.data(withJSONObject: rows).write(to: file("manual/notes.json"))
        let c = try collector()
        try await c.recoverNotes()
        await mac.erase(erased.id, kind: "owner.note")
        await c.upload()
        #expect(await listed(c) == [note.key])
        #expect(try aside().map { $0["id"] as? String } == [note.id, erased.id])
        let s = await c.status()
        #expect(s.notesAside && s.refused?.contains("里面可能还有") == true)
    }

    // MARK: 送、认回来

    /// Mac 收了记录、不收编号一样的更正：各记各的，记录不会写成“没送上去”。
    @Test func eachIsMarkedForItself() async throws {
        let c = try collector(), four = try await writeFour(c)
        await mac.reject(kind: "owner.correction")
        await c.upload()
        for key in [four.other, four.note] { #expect(await row(c, key)?.state == .uploaded) }
        for key in [four.twin, four.fix] { #expect(await row(c, key)?.state == .quarantined) }
        #expect(try c.outbox.entries().isEmpty && keys(c, c.outbox.quarantined()) == [four.twin, four.fix])
    }

    /// 清单坏了：两条都照发件箱认回来，一条不少，都送到。
    @Test func bothAreFoundAgain() async throws {
        let four = try await writeFour(collector())
        try Data("[".utf8).write(to: file("manual/notes.json"))
        let c = try collector()
        try await c.recoverNotes()
        try await c.recoverNotes()
        #expect(await c.notes.count == 4)
        #expect(await listed(c) == four.all)
        #expect(try c.outbox.pending() == 4)
        await c.upload()
        #expect(await c.notes.allSatisfy { $0.state == .uploaded })
        #expect(await mac.current.count == 4)
    }

    /// 写进了清单、没写进发件箱就被杀的是更正：编号一样的记录在发件箱里，不能当成它也在。
    @Test func theMissingRecordIsPutBack() async throws {
        let four: Four
        do {
            let c = try collector()
            four = try await writeFour(c)
            for entry in try c.outbox.entries() {
                if try keys(c, [entry]) == [four.twin] { try c.outbox.remove([entry]) }
            }
            #expect(try c.outbox.pending() == 3)
        }
        let c = try collector()
        try await c.recoverNotes()
        #expect(try c.outbox.pending() == 4 && keys(c, c.outbox.entries()) == four.all)
    }

    // MARK: 在这台设备上删

    /// 列表里两种都有这个编号，还没配对：点哪一行就删哪一条。点的是记录：更正它的、还没送的跟着删；点的是更正：只删它自己。
    /// 同一个框再点一次，算早就没有了，编号一样的另一条不动。重开、配好对以后，留着的都送到。
    @Test(arguments: [ManualNote.Kind.note, .correction]) func deletingByHandTakesOnlyTheTappedRow(kind: ManualNote.Kind) async throws {
        await mac.setPaired(false)
        let c = try collector(), four = try await writeFour(c), notes = await c.notes
        #expect(NoteRemoval(four.note.id, in: notes) == nil)       // 只凭编号分不清
        let shown = try #require(NoteRemoval(kind == .note ? four.note : four.twin, in: notes))
        let along: Set<String> = kind == .note ? [four.fix.id] : []
        #expect(shown.dropped == along && shown.kept == 0)
        let gone: Set<ManualNote.Key> = kind == .note ? [four.note, four.fix] : [four.twin], left = four.all.subtracting(gone)
        for _ in 0..<2 {
            #expect(try await c.deleteNote(shown) == nil)
            #expect(await listed(c) == left)
            #expect(try keys(c, c.outbox.entries()) == left)
        }

        let again = try collector()
        try await again.recoverNotes()
        await mac.setPaired(true)
        await again.upload()
        #expect(await listed(again) == left)
        #expect(await Set(mac.current.keys) == Set(left.map { key(.manual, $0.kind.rawValue, $0.id) }))
    }

    /// 框开着的时候，撞上一条编号一样的更正，又写了一条更正它的：先什么都不删，拿新的再问，问的还是点的那一条；再点才删。
    @Test func aChangedBoxStillAsksAboutTheTappedRow() async throws {
        let c = try collector()
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        let notes = await c.notes, shown = try #require(NoteRemoval(note.key, in: notes))
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        let fix = try await c.addCorrection("编的：乙的更正", of: note.id)
        let changed = try #require(try await c.deleteNote(shown))
        #expect(changed.key == note.key && changed.dropped == [fix.id])
        #expect(await listed(c) == [other.key, note.key, twin.key, fix.key])
        #expect(await c.notes.allSatisfy { $0.deleting != true })
        #expect(try c.outbox.pending() == 4)
        #expect(try await c.deleteNote(changed) == nil)
        #expect(await listed(c) == [other.key, twin.key])
        #expect(try keys(c, c.outbox.entries()) == [other.key, twin.key])
    }

    /// 框开着的时候要删的记录没了，只剩编号一样的更正：算早就没有了，不拿更正来问，也不删它。
    @Test func aGoneNoteIsNotSwappedForItsTwin() async throws {
        let c = try collector()
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        let notes = await c.notes, shown = try #require(NoteRemoval(note.key, in: notes))
        try await c.deleteNote(note.id)
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        #expect(try await c.deleteNote(shown) == nil)
        #expect(await listed(c) == [other.key, twin.key])
        #expect(await c.notes.allSatisfy { $0.deleting != true })
        #expect(try keys(c, c.outbox.entries()) == [other.key, twin.key])
    }

    /// 删掉一条没送的更正，它的编号和早就去掉那一行的记录一样：更正那条记录的不跟着删，记着的设备编号也不改。
    @Test func deletingACorrectionTakesNothingAlong() async throws {
        let c = try collector()
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        await c.upload()
        let fix = try await c.addCorrection("编的：乙的更正", of: note.id)
        try await c.deleteNote(note.id)
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        let notes = await c.notes, shown = try #require(NoteRemoval(twin.key, in: notes))
        #expect(shown.key == twin.key && shown.dropped.isEmpty && shown.kept == 0)
        #expect(try await c.deleteNote(shown) == nil)
        #expect(await listed(c) == [other.key, fix.key])
        #expect(await row(c, fix.key)?.targetDevice == "dev_1")
        #expect(try keys(c, c.outbox.entries()) == [fix.key])
    }

    /// 删到一半断了，后来有了一条编号一样的更正：重开以后只删完标着要删的那条记录，更正还在，照样送到。
    @Test func finishingADeletionLeavesTheOther() async throws {
        let c = try collector()
        let other = try await c.addNote("编的：甲"), note = try await c.addNote("编的：乙")
        let record = try #require(c.outbox.entries().last).url
        try freeze(record, true)
        await #expect(throws: (any Error).self) { try await c.deleteNote(note.id) }
        let twin = try await c.addCorrection("编的：甲的更正", of: other.id, id: note.id)
        try freeze(record, false)
        let again = try collector()
        try await again.recoverNotes()
        #expect(await listed(again) == [other.key, twin.key])
        #expect(try keys(again, again.outbox.entries()) == [other.key, twin.key])
        await again.upload()
        #expect(await again.notes.allSatisfy { $0.state == .uploaded })
        #expect(await mac.current.count == 2)
    }

    // MARK: 来源

    /// 发件箱里混进了别的来源的一条，种类、编号都一样：不认、不送，放进隔离区说一句；这台设备上那一条删了，它也不跟着删。
    @Test func anotherSourceIsNotOurs() async throws {
        let c = try collector(on: .mac)
        let ours = try await c.addNote("编的：这台写的")
        let foreign = ManualNote(id: ours.id, kind: .note, text: "编的：别的来源的", writtenMs: t0, tzOffsetMin: 0).record(on: .iphone, capturedMs: t0)
        try c.outbox.add([foreign], .manual)
        try await c.recoverNotes()
        await c.upload()
        let s = await c.status()
        #expect(s.notes.map(\.text) == ["编的：这台写的"] && s.notes.map(\.state) == [.uploaded])
        #expect(s.pending == 0 && s.quarantined == 1 && s.refused?.contains("来源不是这台设备") == true)
        #expect(await Set(mac.current.keys) == [key(.manual, "owner.note", ours.id, on: .mac)])

        await mac.erase(ours.id)
        await c.checkErased()
        let again = try collector(on: .mac)
        try await again.recoverNotes()
        #expect(await again.notes.isEmpty)
        let kept = try again.outbox.quarantined().flatMap { try again.outbox.decoded($0) }
        #expect(kept == [foreign])
    }
}
