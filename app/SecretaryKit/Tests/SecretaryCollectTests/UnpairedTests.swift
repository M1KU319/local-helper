import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 没配对也能录：录好的留在手机上的发件箱里，配对以后照常送。录音都是编的（静音）。
struct UnpairedTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func memo(_ c: Collector, _ id: String) async throws {
        try adts(c.voice.recordingURL(id), seconds: 1)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    /// 没配对时录的：不送、不算“送出去过”，那一行写“配对以后才传”；配对以后照常送上去，记录和配对后录的一样。
    @Test func recordedBeforePairingGoesUpAfterPairing() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.setPaired(false)
        let c = try collector(mac)
        try await memo(c, "before")
        await c.upload()
        let s = await c.status()
        let m = try #require(s.memos.first)
        #expect(!s.paired && m.state == .pending && !m.attempted && s.uploadError == nil)
        #expect(m.statusText(paired: s.paired) == "配对以后才传 · \(VoiceMemo.bytes(m.size))")
        let received = await mac.received, puts = await mac.puts
        #expect(received.isEmpty && puts == 0)

        await mac.setPaired(true)
        try await memo(c, "after")
        await c.upload()
        let memos = await c.status().memos
        #expect(memos.allSatisfy { $0.state == .uploaded })
        let before = try #require(await mac.current[key(.voice, "voice.memo", "before")])
        let after = try #require(await mac.current[key(.voice, "voice.memo", "after")])
        #expect(before.source == "iphone:voice" && before.source == after.source && before.payload == after.payload)
        #expect(before.blobs?.map(\.mime) == after.blobs?.map(\.mime) && before.blobs?.first?.name == "before.aac")
    }

    /// 没配对时删掉的：手机上什么都不留，配对以后 Mac 也什么都收不到（不补 gone）。
    @Test func deletedBeforePairingLeavesNothing() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.setPaired(false)
        let c = try collector(mac)
        try await memo(c, "gone")
        await c.upload()
        try await c.deleteVoiceMemo("gone")
        #expect(try c.outbox.entries().isEmpty && c.outbox.quarantined().isEmpty)
        #expect(try c.voice.audioFiles().isEmpty)
        #expect(await c.status().memos.isEmpty)
        await mac.setPaired(true)
        await c.upload()
        let received = await mac.received, versions = await mac.versionCount
        #expect(received.isEmpty && versions == 0)
    }

    /// 没配对时被杀掉（录音没收尾）：再启动找回来，留在手机上；配对以后传上去，原因是“找回的”。
    @Test func recoveredBeforePairingGoesUpAfterPairing() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.setPaired(false)
        do {
            let c = try collector(mac)
            try adts(c.voice.recordingURL("killed"), seconds: 2, cut: 30)
        }
        let c = try collector(mac)
        #expect(try await c.recoverVoice().found == ["killed"])
        await c.upload()
        let pending = await c.status().memos.first
        #expect(pending?.state == .pending && pending?.attempted == false)
        await mac.setPaired(true)
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "killed")]?.payload["stop"] == "recovered")
    }

    /// 没配对时录音页不多说一行错：每一行写着“配对以后才传”。
    @Test @MainActor func noProblemLineWhileUnpaired() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        await mac.setPaired(false)
        let c = try collector(mac)
        try await memo(c, "w")
        let hub = CollectHub(collector: c)
        await hub.upload()
        #expect(!hub.status.paired && hub.voiceProblem == nil)
        await mac.setPaired(true)
        await hub.upload()
        #expect(hub.status.paired && hub.status.memos.first?.state == .uploaded && hub.voiceProblem == nil)
    }

    /// 没配对时手写的、记下的到访：留着；忘掉配对也不删。配对以后照写的先后送。
    @Test func whatYouWroteWaitsForPairing() async throws {
        let mac = FakeMac()
        await mac.setPaired(false)
        do {
            let c = try collector(mac)
            let note = try await c.addNote("编的一条")
            try await c.addCorrection("编的更正", of: note.id)
            try c.outbox.addVisits(0..<1)
            await c.upload()
        }
        let c = try collector(mac)
        try await c.recoverNotes()
        var s = await c.status()
        #expect(!s.paired && s.pending == 3 && s.uploadError == nil && s.notes.allSatisfy { !$0.attempted })
        #expect(s.notes.map { $0.statusText(paired: s.paired) } == ["配对以后才送", "配对以后才送"])
        #expect(await mac.uploads == 0)
        await mac.setPaired(true)
        await c.upload()
        s = await c.status()
        #expect(s.pending == 0 && s.quarantined == 0 && s.notes.allSatisfy { $0.state == .uploaded })
        #expect(await mac.kinds == ["owner.note", "owner.correction", "location.visit"])
    }
}
