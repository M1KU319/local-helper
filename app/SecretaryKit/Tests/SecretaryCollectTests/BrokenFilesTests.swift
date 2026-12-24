import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 采集的三个文件坏了、读不了：打得开，坏的留着，没传过的一条不少。数据和录音都是编的。
struct BrokenFilesTests {
    let dir = TempDir()
    let garbage = Data(#"[{"id":"坏在一半"#.utf8)

    func collector(_ mac: any BatchUploader = FakeMac(maxChunkBytes: 100_000), _ sources: Collector.Sources = .init()) throws -> Collector {
        try Collector(root: dir.url, sources: sources, uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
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

    /// 书签、日历那一份坏了：打得开，坏的原样留在旁边；从头读一遍，Mac 上不多出来。
    /// 说过以前（多半是系统在后台叫醒时发现的）重开几次都还说，说过了就不说了。
    @Test func bookmarksAndCalendar() async throws {
        let mac = FakeMac()
        let calendar = FakeCalendar()
        await calendar.put(FakeCalendar.event("b", "看牙", atMs: t0 + 3_600_000))
        let health = FakeHealth(types: [hr], samples: (0..<7).map { FakeHealth.quantity(hr, 60, unit: "count/min", atMs: t0 - $0, uuid: "s\($0)") })
        let sources = Collector.Sources(health: health, calendar: calendar)
        do {
            let c = try collector(mac, sources)
            await c.collectAll()
            await c.upload()
        }
        let versions = await mac.versionCount
        #expect(versions == 8)
        for name in ["state", "calendar"] { try garbage.write(to: file("collect/\(name).json")) }

        #expect(try await collector(mac, sources).status().broken == ["state.broken.json", "calendar.broken.json"])
        for name in ["state", "calendar"] { #expect(try Data(contentsOf: file("collect/\(name).broken.json")) == garbage) }
        do {
            // 第二次打开：坏的已经挪开了，上一次没人看见的还要说。
            try garbage.write(to: file("collect/state.json"))
            let c = try collector(mac, sources)
            await c.collectAll()
            await c.upload()
            #expect(await mac.versionCount == versions)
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
        try garbage.write(to: file("collect/calendar.json"))
        _ = try collector()
        #expect(try await collector().status().broken == ["calendar.broken.json"])
    }

    /// 有一个这时读不了（锁着）：打不开，坏的那个也先不动；能读了再打开，坏的照样说。
    @Test func unreadableIsNotBroken() async throws {
        _ = try collector()
        let good = try JSONEncoder().encode([String: CalendarSeen]())
        try good.write(to: file("collect/calendar.json"))
        try garbage.write(to: file("collect/state.json"))
        try chmod("collect/calendar.json", 0o000)
        #expect(throws: (any Error).self) { try collector() }
        #expect(try Data(contentsOf: file("collect/state.json")) == garbage)
        try chmod("collect/calendar.json", 0o600)
        #expect(try await collector().status().broken == ["state.broken.json"])
        #expect(try Data(contentsOf: file("collect/calendar.json")) == good)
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

    /// 认回来的在手机上删掉：送没送出去过不知道，补一条 gone；坏了的那份清单里有转出的文字，一起扔掉。
    @Test func deletingARebuiltOne() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do { try await memo(try collector(mac), "d", seconds: 1) }
        try garbage.write(to: file("voice/memos.json"))
        let c = try collector(mac)
        try await c.recoverVoice()
        try await c.deleteVoiceMemo("d")
        #expect(!FileManager.default.fileExists(atPath: file("voice/memos.broken.json").path))
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "d")]?.gone == true)
        #expect(await mac.versionCount == 1)
    }

    /// 清单坏了以后，Mac 上彻底删了一条已经传过的：坏了的那份里有它的文字，不留。认回来以前先删的，也不会再回来。
    @Test func erasingAfterTheListBroke() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do { try await memo(try collector(mac), "e", seconds: 1) }
        try Data(#"[{"id":"e","text":{"text":"编的一句话"}"#.utf8).write(to: file("voice/memos.json"))
        let c = try collector(mac)
        try await c.eraseMemos(["e"])
        #expect(!FileManager.default.fileExists(atPath: file("voice/memos.broken.json").path))
        #expect(try await c.recoverVoice() == VoiceRecovery())
        await c.upload()
        #expect(await c.status().memos.isEmpty)
        #expect(await mac.current.isEmpty)
        #expect(try c.voice.audioFiles().isEmpty)
    }
}
