import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 开关、手写的清单、录音的清单坏了、读不了：打得开，坏的留着，没送过的一条不少。数据和录音都是编的。
struct BrokenFilesTests {
    let dir = TempDir()
    let garbage = Data(#"[{"id":"坏在一半"#.utf8)

    func collector(_ mac: any BatchUploader = FakeMac(maxChunkBytes: 100_000), _ sources: Collector.Sources = .init()) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, platform: .iphone, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func file(_ path: String) -> URL { dir.url.appending(path: path) }

    func chmod(_ path: String, _ mode: Int) throws {
        try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: file(path).path)
    }

    func memo(_ c: Collector, _ id: String, seconds: Double, stop: VoiceMemo.Stop = .user, continues: String? = nil) async throws {
        try adts(c.voice.recordingURL(id), seconds: seconds)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0 + Int(seconds * 1000), endMs: t0 + 60_000,
                                 durationS: seconds, stop: stop, continues: continues)
    }

    /// 开关那一份坏了：打得开，坏的原样留在旁边；到访回到关着，要你再打开；已经记下的照样送，Mac 上不多出来。
    /// 说过以前（多半是系统在后台叫醒时发现的）重开几次都还说，说过了就不说了。
    @Test func theSwitchGoesBackToOff() async throws {
        let mac = FakeMac(), sources = Collector.Sources(location: FakeLocation())
        do {
            let c = try collector(mac, sources)
            try await c.setVisits(true)
            #expect(await c.record(visit(0)))
        }
        try garbage.write(to: file("collect/state.json"))
        do {
            let c = try collector(mac, sources), s = await c.status()
            #expect(s.broken == ["state.broken.json"] && !s.visitsOn && s.pending == 1)
            #expect(try Data(contentsOf: file("collect/state.broken.json")) == garbage)
            #expect(await !c.record(visit(1)))
            await c.upload()
            #expect(await mac.ids == [visitID(0)])
        }
        let c = try collector(mac, sources)
        #expect(await c.status().broken == ["state.broken.json"])
        try await c.dismissBroken()
        #expect(await c.status().broken.isEmpty)
        #expect(try await collector(mac, sources).status().broken.isEmpty)
    }

    /// 在后台打开、什么都没做就被系统收走了：下次打开还说得出哪个坏过。
    @Test func brokenIsRememberedAtOnce() async throws {
        _ = try collector()
        try garbage.write(to: file("manual/notes.json"))
        _ = try collector()
        #expect(try await collector().status().broken == ["notes.broken.json"])
    }

    /// 有一个这时读不了（锁着）：打不开，坏的那个也先不动；能读了再打开，坏的照样说。
    @Test func unreadableIsNotBroken() async throws {
        let note = try await collector().addNote("编的")
        let good = try Data(contentsOf: file("manual/notes.json"))
        try garbage.write(to: file("collect/state.json"))
        try chmod("manual/notes.json", 0o000)
        #expect(throws: (any Error).self) { try collector() }
        #expect(try Data(contentsOf: file("collect/state.json")) == garbage)
        try chmod("manual/notes.json", 0o600)
        let s = try await collector().status()
        #expect(s.broken == ["state.broken.json"] && s.notes.map(\.id) == [note.id])
        #expect(try Data(contentsOf: file("manual/notes.json")) == good)
    }

    /// 手写的清单坏了：没送到 Mac 的照发件箱认回来，字、标签、更正的是哪条都在，接着送；送到了的不在列表里了，Mac 上还在。
    /// 送没送出去过不知道了：删的时候说“可能已经到了 Mac”。
    @Test func theListOfNotesIsRebuilt() async throws {
        let mac = FakeMac()
        var note: ManualNote, fix: ManualNote
        do {
            let c = try collector(mac)
            try await c.addNote("编的：送到了的")
            await c.upload()
            note = try await c.addNote("编的：水表 0382.6", ref: "家里/水表")
            fix = try await c.addCorrection("编的：是 0328.6", of: note.id)
        }
        try garbage.write(to: file("manual/notes.json"))
        let c = try collector(mac)
        #expect(await c.status().broken == ["notes.broken.json"])
        try await c.recoverNotes()
        (note.attempted, fix.attempted) = (true, true)
        #expect(await c.status().notes == [fix, note])
        #expect(NoteRemoval(note.id, in: [note, fix])?.text.contains("可能已经到了 Mac") == true)
        try await c.recoverNotes()
        #expect(await c.status().notes.count == 2)
        await c.upload()
        #expect(await c.status().notes.allSatisfy { $0.state == .uploaded })
        #expect(await mac.versionCount == 3)
        #expect(await mac.current[key(.manual, "owner.correction", fix.id)]?.payload == ["text": "编的：是 0328.6", "target": .string(note.id)])
        #expect(try Data(contentsOf: file("manual/notes.broken.json")) == garbage)
    }

    /// 坏了放在旁边的那份认得出一条条的（只有一条少了东西）：删哪条就去掉哪条，别的一条不动；都删了，那份也没了。它还在，就一直说。
    @Test func deletingAlsoClearsTheOldCopy() async throws {
        let mac = FakeMac(), copy = file("manual/notes.broken.json")
        var ids: [String] = []
        do {
            let c = try collector(mac)
            for text in ["编的：要删的字", "编的：留着的字", "编的：第三条"] { ids.append(try await c.addNote(text).id) }
        }
        var rows = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file("manual/notes.json"))) as? [[String: Any]])
        rows[2]["writtenMs"] = nil
        try JSONSerialization.data(withJSONObject: rows).write(to: file("manual/notes.json"))
        let c = try collector(mac)
        #expect(await c.status().broken == ["notes.broken.json"])
        try await c.recoverNotes()
        #expect(await c.status().notes.count == 3)
        try await c.deleteNote(ids[0])
        let left = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: copy)) as? [[String: Any]])
        #expect(left.map { $0["id"] as? String } == [ids[1], ids[2]] && left[0]["text"] as? String == "编的：留着的字")
        #expect(await c.status().notesAside)
        for id in ids.dropFirst() { try await c.deleteNote(id) }
        #expect(!FileManager.default.fileExists(atPath: copy.path))
        #expect(await !c.status().notesAside)
    }

    /// 坏了的那份认得出一条条的，早就送到了的只剩在它里面：列表里没有，也不再问 Mac 删没删。一直说它还在，点了才整份删；
    /// 等着送的不动，照样送到。
    @Test func whatIsOnlyInTheOldCopyIsSaid() async throws {
        let mac = FakeMac(), copy = file("manual/notes.broken.json")
        let sent: ManualNote, waiting: ManualNote
        do {
            let c = try collector(mac)
            sent = try await c.addNote("编的：早就送到了的")
            await c.upload()
            waiting = try await c.addNote("编的：还没送的")
        }
        var rows = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file("manual/notes.json"))) as? [[String: Any]])
        rows[1]["writtenMs"] = nil
        try JSONSerialization.data(withJSONObject: rows).write(to: file("manual/notes.json"))
        await mac.erase(sent.id)

        var c = try collector(mac)
        try await c.recoverNotes()
        await c.checkErased()
        #expect(await mac.questions.flatMap(\.ids) == [waiting.id])
        try await c.dismissBroken()
        c = try collector(mac)                      // 那句“坏了”说过了，重开以后照样说它还在
        var s = await c.status()
        #expect(s.broken.isEmpty && s.notesAside && s.notes.map(\.id) == [waiting.id])
        #expect(try String(decoding: Data(contentsOf: copy), as: UTF8.self).contains("早就送到了的"))

        try await c.dropBrokenNotes()
        s = await c.status()
        #expect(!s.notesAside && s.notes.map(\.id) == [waiting.id] && s.pending == 1)
        #expect(!FileManager.default.fileExists(atPath: copy.path))
        await c.upload()
        #expect(await c.status().notes.map(\.state) == [.uploaded])
    }

    /// 录音的清单也一样：坏了的那份里可能有旧版转写的文字，重开以后也说它还在。还没找回录音就点了删，等着传的照样认回来、传到。
    @Test func theOldVoiceCopyIsSaidToo() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), copy = file("voice/memos.broken.json")
        do { try await memo(try collector(mac), "w", seconds: 1) }
        let old = Data(#"[{"id":"早就传过的","text":{"text":"编的一句话"}}]"#.utf8)
        try old.write(to: file("voice/memos.json"))
        try await collector(mac).dismissBroken()
        let c = try collector(mac)
        var s = await c.status()
        #expect(s.broken.isEmpty && s.memosAside && !s.notesAside)
        #expect(try Data(contentsOf: copy) == old)

        try await c.dropBrokenMemos()
        #expect(!FileManager.default.fileExists(atPath: copy.path))
        #expect(try await c.recoverVoice().found == ["w"])
        await c.upload()
        s = await c.status()
        #expect(!s.memosAside && s.memos.map(\.id) == ["w"] && s.memos.map(\.state) == [.uploaded])
    }

    /// 那一份认不出来：删了手写的也不说删干净了，一直写着里面可能还有；它一个字节不动，点了才整份删。
    @Test func anUnreadableCopyIsLeftAndSaid() async throws {
        let copy = file("manual/notes.broken.json")
        var id = ""
        do { id = try await collector().addNote("编的：要删的字").id }
        let bad = Data(#"[{"id":"\#(id)","text":"编的：要删的字"},{"id":"别的","text":"只剩这一份的话"#.utf8)
        try bad.write(to: file("manual/notes.json"))
        let c = try collector()
        try await c.recoverNotes()
        #expect(await c.status().notesAside)
        try await c.deleteNote(id)
        #expect(await c.status().notes.isEmpty)
        #expect(await c.status().notesAside)
        #expect(try Data(contentsOf: copy) == bad)
        #expect(try await collector().status().notesAside)      // 重开以后也说
        try await c.dropBrokenNotes()
        #expect(await !c.status().notesAside)
        #expect(!FileManager.default.fileExists(atPath: copy.path))
    }

    /// 在 Mac 上删过、送的时候才知道：说的那句也说清楚坏了的那份没有动。
    @Test func theRefusalMentionsTheUnreadableCopy() async throws {
        let mac = FakeMac()
        let id = try await collector(mac).addNote("编的").id
        try garbage.write(to: file("manual/notes.json"))
        let c = try collector(mac)
        try await c.recoverNotes()
        await mac.erase(id)
        await c.upload()
        let s = await c.status()
        #expect(s.notes.isEmpty && s.refused == "手写 1 条：你在 Mac 上删过，这台设备上的也删了；坏了放在旁边的那份清单认不出来，里面可能还有，没有动")
        #expect(try Data(contentsOf: file("manual/notes.broken.json")) == garbage)
    }

    /// 坏了两次：第一次那份不会被第二次盖掉，删的时候两份都看。
    @Test func theFirstBrokenCopyIsNotOverwritten() async throws {
        let first = Data("[{第一次".utf8)
        _ = try collector()
        try first.write(to: file("manual/notes.json"))
        _ = try collector()
        try garbage.write(to: file("manual/notes.json"))
        let c = try collector()
        #expect(await c.status().broken == ["notes.broken.json", "notes.broken.2.json"])
        #expect(try Data(contentsOf: file("manual/notes.broken.json")) == first)
        #expect(try Data(contentsOf: file("manual/notes.broken.2.json")) == garbage)
        try await c.dropBrokenNotes()
        #expect(try JSONFile.brokenCopies(file("manual/notes.json")).isEmpty)
    }

    /// Mac 不收的那条在隔离区里，清单坏了也认得回来：看得见、删得掉，不会没有主。
    @Test func aRefusedNoteIsFoundAgain() async throws {
        let mac = FakeMac()
        var id = ""
        do {
            let c = try collector(mac)
            id = try await c.addNote("编的：不收的").id
            await mac.poison(id, status: 422)
            await c.upload()
        }
        try garbage.write(to: file("manual/notes.json"))
        let c = try collector(mac)
        try await c.recoverNotes()
        let row = try #require(await c.status().notes.first)
        #expect(row.id == id && row.state == .quarantined && row.text == "编的：不收的" && row.problem == "Mac 不收，原因没留下（清单坏过）")
        #expect(try c.outbox.entries().isEmpty)
        try await c.deleteNote(id)
        #expect(try c.outbox.quarantined().isEmpty)
    }

    /// 录音的清单坏了：等着传的、Mac 不收的、没收尾的都认回来；等着传的接着传，记录和坏以前一字不差；传过的不再传。
    @Test func voiceListIsRebuilt() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do {
            let c = try collector(mac)
            try await memo(c, "sent", seconds: 1)
            await c.upload()
            try await memo(c, "refused", seconds: 1.5)
            await mac.poison("refused", status: 422)
            await c.upload()
            await mac.set(.unreachable)
            try await memo(c, "waiting", seconds: 2, stop: .interrupted, continues: "sent")
            await c.upload()
            try adts(c.voice.recordingURL("killed"), seconds: 2.5)
        }
        let record = try collector(mac).outbox.records(in: collector(mac).outbox.entries()[0])
        try garbage.write(to: file("voice/memos.json"))

        let c = try collector(mac)
        #expect(await c.status().broken == ["memos.broken.json"])
        // 还没认回来就送：一条都不送、不删。
        await mac.set(.accept)
        await c.upload()
        #expect(await mac.current.count == 1)
        #expect(try c.outbox.entries().count == 1)

        let r = try await c.recoverVoice()
        #expect(Set(r.found) == ["refused", "waiting", "killed"] && r.failed.isEmpty)
        var memos = await c.status().memos.reduce(into: [:]) { $0[$1.id] = $1 }
        #expect(memos["waiting"]?.state == .pending && memos["waiting"]?.stop == .interrupted && memos["waiting"]?.continues == "sent")
        #expect(memos["refused"]?.state == .quarantined && memos["killed"]?.stop == .recovered && memos["sent"] == nil)
        #expect(try await c.recoverVoice() == VoiceRecovery())
        await c.upload()
        memos = await c.status().memos.reduce(into: [:]) { $0[$1.id] = $1 }
        #expect(memos["waiting"]?.state == .uploaded && memos["killed"]?.state == .uploaded && memos["refused"]?.state == .quarantined)
        #expect(await mac.received.contains(record[0]))
        #expect(await mac.versionCount == 3)
        #expect(await c.status().uploadError == nil)
        #expect(try c.outbox.entries().isEmpty && c.outbox.quarantined().count == 1)
    }

    /// 文件已经在 Mac 上、记录还没送到时清单坏了：认回来以前不送（送了的话手机上的文件就没人管，会被当成新录的再传一条）。
    @Test func rebuiltAfterItsFileArrived() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do {
            let c = try collector(mac)
            try await memo(c, "half", seconds: 0.2)
            await mac.limitBody(to: try VoiceStore.fingerprint(c.voice.fileURL("half")).size)
            await c.upload()
        }
        #expect(await mac.files.count == 1)
        #expect(await mac.current.isEmpty)
        try garbage.write(to: file("voice/memos.json"))
        await mac.limitBody(to: 1_000_000)
        let c = try collector(mac)
        await c.upload()
        #expect(await mac.current.isEmpty)
        #expect(await c.status().uploadError == CollectError.notListed.message)
        try await c.recoverVoice()
        await c.upload()
        #expect(await mac.versionCount == 1)
        let s = await c.status()
        #expect(s.memos.map(\.id) == ["half"] && s.memos[0].state == .uploaded && s.uploadError == nil)
        #expect(try c.voice.audioFiles().isEmpty)
    }

    /// 清单坏了，发件箱里有一条的录音文件也没了：它传不成，放进隔离区说一句，不挡后面的。
    @Test func recordWithoutItsFile() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do {
            let c = try collector(mac)
            try await memo(c, "lost", seconds: 1)
            try await memo(c, "fine", seconds: 2)
        }
        try FileManager.default.removeItem(at: file("voice/lost.aac"))
        try garbage.write(to: file("voice/memos.json"))
        let c = try collector(mac)
        #expect(try await c.recoverVoice().found == ["fine"])
        await c.upload()
        let s = await c.status()
        #expect(s.memos.map(\.id) == ["fine"] && s.memos[0].state == .uploaded)
        #expect(s.quarantined == 1 && s.refused == "口述备忘 1 条：录音的文件没了" && s.uploadError == nil)
    }

    /// 认回来的在手机上删掉：送没送出去过不知道，补一条 gone。坏了的那份清单认不出来，里面可能有别的录音的旧文字：一个字节不动，一直说它还在。
    @Test func deletingARebuiltOne() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do { try await memo(try collector(mac), "d", seconds: 1) }
        try garbage.write(to: file("voice/memos.json"))
        let c = try collector(mac)
        try await c.recoverVoice()
        try await c.deleteVoiceMemo("d")
        #expect(try Data(contentsOf: file("voice/memos.broken.json")) == garbage)
        #expect(await c.status().memosAside)
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "d")]?.gone == true)
        #expect(await mac.versionCount == 1)
    }

    /// 清单坏了以后，Mac 上彻底删了一条：录音、记录都删，认回来以前先删的也不会再回来。坏了的那份只剩半截，认不出来：原样留着，一直说。
    @Test func erasingAfterTheListBroke() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do { try await memo(try collector(mac), "e", seconds: 1) }
        let half = Data(#"[{"id":"e","text":{"text":"编的一句话"}"#.utf8)
        try half.write(to: file("voice/memos.json"))
        let c = try collector(mac)
        try await c.eraseMemos(["e"])
        #expect(try Data(contentsOf: file("voice/memos.broken.json")) == half)
        var s = await c.status()
        #expect(s.erasing == 0 && s.memosAside)
        #expect(try await c.recoverVoice() == VoiceRecovery())
        await c.upload()
        s = await c.status()
        #expect(s.memos.isEmpty && s.memosAside)
        #expect(await mac.current.isEmpty)
        #expect(try c.voice.audioFiles().isEmpty)
    }

    /// 坏了两次，两份都认不出来：手机上删一段、Mac 上彻底删一段，那两段都没了，别的照传，两份坏的一个字节不动，说里面可能还有。
    /// 不照它们找回、不送。你点了，两份才一起删，列表不动。
    @Test func unreadableVoiceCopiesOutliveADeletion() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), copies = [file("voice/memos.broken.json"), file("voice/memos.broken.2.json")]
        let bad = [garbage, Data(#"[{"id":"erased","text":{"text":"编的一句话"}},{"id":"只在这里","text":{"text":"只剩这一份"#.utf8)]
        do {
            let c = try collector(mac)
            for (i, id) in ["mine", "erased", "keep"].enumerated() { try await memo(c, id, seconds: Double(i) + 1) }
        }
        for data in bad {
            try data.write(to: file("voice/memos.json"))
            _ = try collector(mac)
        }
        let c = try collector(mac)
        #expect(await c.status().broken == ["memos.broken.json", "memos.broken.2.json"])
        #expect(try await Set(c.recoverVoice().found) == ["mine", "erased", "keep"])

        try await c.deleteVoiceMemo("mine")
        await mac.erase("erased")
        await c.upload()
        var s = await c.status()
        #expect(s.memos.map(\.id) == ["keep"] && s.memos.map(\.state) == [.uploaded])
        #expect(s.memosAside && s.erasing == 0 && s.pending == 0 && s.uploadError == nil)
        #expect(s.refused == "口述备忘 1 条：你在 Mac 上删过，手机上的也删了；坏了放在旁边的那份清单认不出来，里面可能还有，没有动")
        #expect(try copies.map { try Data(contentsOf: $0) } == bad)
        #expect(try c.voice.audioFiles().isEmpty)
        #expect(await Set(mac.current.keys.map(\.extID)) == ["mine", "keep"])
        #expect(await mac.current[key(.voice, "voice.memo", "mine")]?.gone == true)

        let again = try collector(mac)
        #expect(try await again.recoverVoice() == VoiceRecovery())
        #expect(await again.status().memosAside)
        try await again.dropBrokenMemos()
        s = await again.status()
        #expect(!s.memosAside && s.memos.map(\.id) == ["keep"])
        #expect(try JSONFile.brokenCopies(file("voice/memos.json")).isEmpty)
    }

    /// 坏了的那份认得出一条条的：删哪段只去掉哪段的，别的原样。认得出、却一时改不了的不算删干净，录音照样先删掉，改得了了接着去。
    @Test func aReadableVoiceCopyLosesOnlyWhatWasDeleted() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000), copy = file("voice/memos.broken.json")
        do {
            let c = try collector(mac)
            try await memo(c, "mine", seconds: 1)
            try await memo(c, "erased", seconds: 2)
        }
        let old = Data((#"[{"id":"mine","text":{"status":"done","text":"编的甲"}},{"id":"erased","text":{"status":"done","text":"编的乙"}},"#
            + #"{"id":"只在这里","text":{"status":"done","text":"编的丙","segments":[{"start":0.5,"end":2.25,"text":"编的丙"}]}}]"#).utf8)
        try old.write(to: file("voice/memos.json"))
        func rows(_ data: Data) throws -> [NSDictionary] { try #require(JSONSerialization.jsonObject(with: data) as? [NSDictionary]) }
        let all = try rows(old), c = try collector(mac)
        #expect(try await Set(c.recoverVoice().found) == ["mine", "erased"])
        try await c.deleteVoiceMemo("mine")
        #expect(try rows(Data(contentsOf: copy)) == Array(all[1...]))

        try freeze(copy, true)
        await #expect(throws: (any Error).self) { try await c.eraseMemos(["erased"]) }
        var s = await c.status()
        #expect(s.erasing == 1 && s.memos.isEmpty)
        #expect(try c.voice.audioFiles().isEmpty)
        try freeze(copy, false)
        await c.upload()
        s = await c.status()
        #expect(s.erasing == 0 && s.uploadError == nil && s.memosAside)
        #expect(try rows(Data(contentsOf: copy)) == [all[2]])
    }

    /// 坏了的那份这时读不了：里面有没有说不准，留着、一直说，不挡着删录音。
    @Test func aVoiceCopyThatCannotBeOpenedDoesNotHoldADeletion() async throws {
        let c = try collector(), copy = file("voice/memos.broken.json")
        try await memo(c, "mine", seconds: 1)
        try await memo(c, "erased", seconds: 2)
        try garbage.write(to: copy)
        try chmod("voice/memos.broken.json", 0o000)
        try await c.deleteVoiceMemo("mine")
        try await c.eraseMemos(["erased"])
        let s = await c.status()
        #expect(s.memos.isEmpty && s.pending == 0 && s.erasing == 0 && s.memosAside)
        #expect(try c.voice.audioFiles().isEmpty)
        try chmod("voice/memos.broken.json", 0o600)
        #expect(try Data(contentsOf: copy) == garbage)
    }
}
