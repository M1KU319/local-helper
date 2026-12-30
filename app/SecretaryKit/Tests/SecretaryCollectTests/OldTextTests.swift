import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 旧版存在录音清单里的转写文字（那一行的 `text`）：可能只剩这一份。别的录音怎么传、怎么清，它都原样留在自己那一行，不送给 Mac；
/// 删哪一段，才没哪一段的。录音和文字都是编的。
struct OldTextTests {
    let dir = TempDir()
    let mac = FakeMac(maxChunkBytes: 100_000)

    var list: URL { dir.url.appending(path: "voice/memos.json") }

    func collector() throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: .iphone, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 录好第 `i` 段；不给编号就是 `h<i>`。
    func add(_ c: Collector, _ i: Int, id: String? = nil) async throws {
        let id = id ?? "h\(i)", url = c.voice.recordingURL(id)
        try Data(repeating: UInt8(i), count: 100 + i).write(to: url)
        try await c.addVoiceMemo(id: id, file: url, startMs: t0 + i, endMs: t0 + i + 1, durationS: 0.001)
    }

    /// 旧版转好了存的样子。`extID` 是 nil：更早的，没有 `ext_id`。
    func done(_ extID: String?, _ words: String) -> NSDictionary {
        let segments: [[String: Any]] = [["start": 0.1, "end": 3.25, "text": words], ["start": 3.25, "end": 14_399.875, "text": "第二句"]]
        var text: [String: Any] = ["status": "done", "text": words, "transcribed_ms": 1_799_748_065_123, "segments": segments]
        if let extID { text["ext_id"] = extID }
        return text as NSDictionary
    }

    func rows() throws -> [[String: Any]] {
        try #require(JSONSerialization.jsonObject(with: Data(contentsOf: list)) as? [[String: Any]])
    }

    /// 清单里现在存着的：编号 → 那一行的 `text`。
    func texts() throws -> [String: NSDictionary] {
        try rows().reduce(into: [:]) { if let id = $1["id"] as? String, let text = $1["text"] as? NSDictionary { $0[id] = text } }
    }

    /// 仿旧版：给清单里这几行存上文字。之后要重开。
    func plant(_ texts: [String: NSDictionary]) throws {
        var new = try rows()
        for i in new.indices {
            if let id = new[i]["id"] as? String, let text = texts[id] { new[i]["text"] = text }
        }
        try JSONSerialization.data(withJSONObject: new).write(to: list)
    }

    /// 别的录音录下、传上去、重开再传：旧的一样不少，还在自己那一行。送给 Mac 的里面没有。
    @Test func otherUploadsLeaveItAlone() async throws {
        do {
            let c = try collector()
            for i in 0..<3 { try await add(c, i) }
            await c.upload()
        }
        let old = ["h0": done("h0", "编的甲"), "h1": done(nil, "编的乙"), "h2": ["ext_id": "h2", "status": "waiting"] as NSDictionary]
        try plant(old)
        for i in 3..<5 {
            let c = try collector()
            #expect(await c.status().broken.isEmpty)
            #expect(try await c.recoverVoice() == VoiceRecovery())
            try await add(c, i)
            await c.upload()
            let s = await c.status()
            #expect(s.memos.count == i + 1 && s.memos.allSatisfy { $0.state == .uploaded } && s.uploadError == nil)
            #expect(try texts() == old)
        }
        let sent = await mac.received.map { String(decoding: $0, as: UTF8.self) }
        #expect(sent.count == 5 && sent.allSatisfy { !$0.contains("编的") && !$0.contains("第二句") })
    }

    /// 只留最近 50 条的时候，有文字的旧行另外留着，多清几次也在；只有状态、没有文字的照旧清掉，清单不会越来越长。
    @Test func trimmingKeepsTheRowsThatHoldIt() async throws {
        do {
            let c = try collector()
            for i in 0..<50 { try await add(c, i) }
            await c.upload()
        }
        let old = ["h0": done("h0", "编的甲"), "h3": done(nil, "编的乙")]
        try plant(old.merging(["h1": ["ext_id": "h1", "status": "failed"] as NSDictionary]) { $1 })
        let c = try collector()
        for (added, first) in [(50..<54, 4), (54..<56, 6)] {
            for i in added { try await add(c, i) }
            await c.upload()
            let ids = await c.status().memos.map(\.id)
            #expect(ids.count == 52 && Set(ids) == Set(["h0", "h3"] + (first..<added.upperBound).map { "h\($0)" }))
            #expect(try texts() == old)
        }
        #expect(try await collector().status().memos.count == 52)
    }

    /// 手机上删一行、在 Mac 上彻底删一段：各自那一行的文字没了，别的原样。确认框先说文字也会没；没有文字的不说。
    @Test func deletingTakesOnlyItsOwn() async throws {
        let ids = (0..<4).map { _ in UUID().uuidString.lowercased() }
        do {
            let c = try collector()
            for (i, id) in ids.enumerated() { try await add(c, i, id: id) }
            await c.upload()
        }
        let old = Dictionary(uniqueKeysWithValues: ids.prefix(3).map { ($0, done($0, "编的 \($0)")) })
        try plant(old)
        let c = try collector(), memos = await c.status().memos
        #expect(memos.filter { $0.deletingText.contains("旧版转写的文字") }.map(\.id) == Array(ids.prefix(3).reversed()))

        try await c.deleteVoiceMemo(ids[0])
        #expect(try texts() == old.filter { $0.key != ids[0] })
        await mac.erase(ids[1])
        await c.checkErased()
        #expect(try texts() == [ids[2]: done(ids[2], "编的 \(ids[2])")])
        let s = await c.status()
        #expect(s.memos.map(\.id) == [ids[3], ids[2]] && s.erasing == 0 && s.pending == 0)
        #expect(try !String(decoding: Data(contentsOf: list), as: UTF8.self).contains(ids[0]))
        #expect(await mac.current[key(.voice, "voice.memo", ids[0])]?.gone == nil)      // 只删了这一行，不叫 Mac 撤回
    }
}
