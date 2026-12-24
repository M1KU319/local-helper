import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 录音页的文字（接口 3.8）：问谁、什么时候问、存在哪、删了怎么办。录音和文字都是编的。
struct MemoTextTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func memo(_ c: Collector, _ id: String) async throws {
        try adts(c.voice.recordingURL(id), seconds: 1)
        try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: t0, endMs: t0 + 1000)
    }

    func row(_ c: Collector, _ id: String) async -> VoiceMemo? {
        await c.status().memos.first { $0.id == id }
    }

    /// 页打开：已经传到 Mac 的全都问；页开着：只问还在等的和没问过的，转好的、没转成的不再问。还没传上去的不问。
    @Test func whoIsAskedWhen() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "a")
        try await memo(c, "b")
        await c.upload()
        await mac.set(.unreachable)
        try await memo(c, "p")
        await mac.set(.accept)
        await mac.transcribe("a", segments: [.init(start: 0.5, end: 3, text: "明天下午三点给编的同事回电话")])
        try await c.fetchTexts(opening: true)
        #expect(await mac.memoAsks == [["a", "b"]])
        let a = await row(c, "a"), b = await row(c, "b")
        #expect(a?.textPreview == "明天下午三点给编的同事回电话" && b?.textPreview == "等着转成文字")
        #expect(await row(c, "p")?.text == nil)
        try await c.fetchTexts(opening: false)
        #expect(await mac.memoAsks.last == ["b"])
        await mac.failTranscript("b")
        try await c.fetchTexts(opening: false)
        #expect(await row(c, "b")?.textPreview == "没转成文字")
        try await c.fetchTexts(opening: false)
        #expect(await mac.memoAsks.count == 3)
        try await c.fetchTexts(opening: true)
        #expect(await mac.memoAsks.last == ["a", "b"])
    }

    /// 页打开时转好的也再问：Mac 换模型重转后文字更新；Mac 上彻底删了（这台没收到删除通知）的删掉。
    @Test func openingRefreshesDoneTextsAndDropsErased() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "r")
        try await memo(c, "x")
        await c.upload()
        await mac.transcribe("r", segments: [.init(start: 0, end: 2, text: "编的旧文字")])
        await mac.transcribe("x", segments: [.init(start: 0, end: 2, text: "编的另一句")])
        try await c.fetchTexts(opening: true)
        await mac.transcribe("r", segments: [.init(start: 0, end: 2, text: "编的新文字")])
        await mac.eraseMemo("x")
        try await c.fetchTexts(opening: false)
        #expect(await row(c, "r")?.textPreview == "编的旧文字")
        try await c.fetchTexts(opening: true)
        let r = await row(c, "r"), x = await row(c, "x")
        #expect(r?.textPreview == "编的新文字" && x == nil)
    }

    /// 离线时“还没传上去”和“取不到文字”并成一行，说一个原因。
    @Test @MainActor func oneLineForBothProblems() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "up")
        await c.upload()
        let hub = CollectHub(collector: c)
        await mac.set(.unreachable)
        try await memo(c, "wait")
        await hub.upload()
        #expect(hub.voiceProblem == "还没传上去：\(SecretaryError.message(SecretaryError.macUnreachable))")
        await hub.fetchTexts(opening: true)
        #expect(hub.voiceProblem == "还没传上去，也取不到转出的文字：\(SecretaryError.message(SecretaryError.macUnreachable))")
        await mac.set(.accept)
        await hub.upload()
        #expect(hub.voiceProblem == "取不到转出的文字：\(SecretaryError.message(SecretaryError.macUnreachable))")
        await hub.fetchTexts(opening: true)
        #expect(hub.voiceProblem == nil)
    }

    /// Mac 不认识的：页打开时再问，页开着时不问。
    @Test func unknownIsAskedAgainOnlyWhenThePageOpens() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "u")
        await c.upload()
        // 编的：换一台什么都没收到过的 Mac（比如联调库重建过）。
        let other = FakeMac(maxChunkBytes: 100_000)
        let c2 = try Collector(root: dir.url, sources: .init(), uploader: other, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
        try await c2.fetchTexts(opening: true)
        let u = await row(c2, "u")
        #expect(u?.text?.status == .unknown && u?.textPreview == nil)
        try await c2.fetchTexts(opening: false)
        #expect(await other.memoAsks.count == 1)
        try await c2.fetchTexts(opening: true)
        #expect(await other.memoAsks.count == 2)
    }

    /// 重新配对以后，Mac 只认新的这台设备送的，以前送的都答不认识：手机上已经有的全文不能丢。真的在 Mac 上彻底删了的照样去掉。
    @Test func fullTextSurvivesPairingAgain() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "a")
        try await memo(c, "b")
        await c.upload()
        await mac.transcribe("a", segments: [.init(start: 0, end: 1, text: "编的一句话")])
        try await c.fetchTexts(opening: true)
        await mac.pairAgain()
        try await c.fetchTexts(opening: true)
        #expect(await row(c, "a")?.text?.text == "编的一句话")
        #expect(await row(c, "b")?.text?.status == .unknown)
        try await c.fetchTexts(opening: true)
        #expect(await row(c, "a")?.text?.status == .done)
        try await c.eraseMemos(["a"])           // 同步里的删除通知
        #expect(await row(c, "a") == nil)
    }

    /// 文字和清单存在一起：重开 App 还在；转好了、没人说话的写“录音里没听到说话”。
    @Test func textIsKeptWithTheList() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        do {
            let c = try collector(mac)
            try await memo(c, "a")
            try await memo(c, "s")
            await c.upload()
            await mac.transcribe("a", segments: [.init(start: 1, end: 4, text: "周五之前交编的报告"), .init(start: 6, end: 9, text: "下周一面试")])
            await mac.transcribe("s", segments: [])
            try await c.fetchTexts(opening: true)
        }
        let c = try collector(mac)
        let a = try #require(await row(c, "a"))
        #expect(a.text?.segments?.count == 2 && a.textPreview == "周五之前交编的报告\n下周一面试")
        #expect(await row(c, "s")?.textPreview == "录音里没听到说话")
    }

    /// Mac 回 erased：这一行连文字删掉（清单文件里也没了）。
    @Test func erasedAnswerRemovesTheRow() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "e")
        await c.upload()
        try await c.fetchTexts(opening: true)
        await mac.eraseMemo("e")
        try await c.fetchTexts(opening: false)
        #expect(await row(c, "e") == nil)
    }

    /// 删除通知里的备忘、手机上删掉一条：那一行和缓存的文字都没了。
    @Test func eraseNoticeAndDeleteDropTheText() async throws {
        let mac = FakeMac(maxChunkBytes: 100_000)
        let c = try collector(mac)
        try await memo(c, "n")
        try await memo(c, "d")
        await c.upload()
        await mac.transcribe("n", segments: [.init(start: 0, end: 2, text: "编的第一句")])
        await mac.transcribe("d", segments: [.init(start: 0, end: 2, text: "编的第二句")])
        try await c.fetchTexts(opening: true)
        try await c.eraseMemos(["n", "not-here"])
        try await c.deleteVoiceMemo("d")
        let list = String(decoding: try Data(contentsOf: c.voice.directory.appending(path: "memos.json")), as: UTF8.self)
        let left = await c.status().memos
        #expect(left.isEmpty && !list.contains("编的"))
    }
}
