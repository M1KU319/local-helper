import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 在 Mac 上彻底删了的录音：手机上的文件、清单里那一行、发件箱里的记录都要没；有一样没删成就不算做完，再来一次接着删。
struct EraseMemoTests {
    let dir = TempDir()

    func collector() throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: FakeMac(maxChunkBytes: 100_000), now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 录好一条，还在手机上（Mac 收下了、回答丢了的也是这样）。
    func memo(_ c: Collector, _ id: String) async throws {
        try adts(c.voice.recordingURL(id), seconds: 1)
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

    /// 正在放的那条在 Mac 上删了：停下，也放不了了。
    @Test @MainActor func playingStops() async throws {
        let c = try collector()
        let hub = CollectHub(collector: c)
        try await memo(c, "memo-x")
        await hub.refresh()
        try await hub.togglePlay("memo-x")
        #expect(hub.player.playing == "memo-x")
        try await hub.eraseMemos(["memo-x"])
        #expect(hub.player.playing == nil && hub.status.memos.isEmpty)
        #expect(await hub.playable("memo-x") == nil)
    }
}
