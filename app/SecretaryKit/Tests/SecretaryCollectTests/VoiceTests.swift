import Foundation
import Synchronization
import Testing
import SecretaryCore
@testable import SecretaryCollect

// 口述备忘：录音文件分块传（接口 3.7），再送 voice.memo 记录。录音是编的字节。

struct VoiceTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac, now: @escaping @Sendable () -> Int = { t0 }) throws -> Collector {
        try Collector(root: dir.url, sources: .init(microphone: FakeMicrophone()), uploader: mac, now: now,
                      timeZone: { TimeZone(identifier: "UTC")! })
    }

    /// 编一个“录完的”文件，放进录音器写的地方。
    func recording(_ c: Collector, _ id: String, bytes: Int) throws -> URL {
        let url = c.voice.recordingURL(id)
        try Data((0..<bytes).map { UInt8(truncatingIfNeeded: $0 &* 31 &+ 7) }).write(to: url)
        return url
    }

    func memo(_ c: Collector, _ id: String) async -> VoiceMemo? {
        await c.status().memos.first { $0.id == id }
    }

    @Test func smallMemoGoesUpThenItsFileIsDeleted() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        let m = try await c.addVoiceMemo(id: "a1", file: try recording(c, "a1", bytes: 2500), startMs: t0, endMs: t0 + 4000,
                                         durationS: 4)
        let bytes = try Data(contentsOf: c.voice.fileURL("a1"))
        #expect(m.size == 2500 && m.sha256 == VoiceStore.sha256(bytes))
        #expect(await c.status().categories[.voice]?.pending == 1)
        await c.upload()
        #expect(await mac.chunks.map(\.offset) == [0, 1000, 2000])
        #expect(await mac.files[m.sha256]?.count == 2500)
        let r = try #require(await mac.current[key(.voice, "voice.memo", "a1")])
        #expect(r.blobs == [BlobRef(sha256: m.sha256, mime: "audio/aac", name: "a1.aac")])
        #expect(r.payload == ["duration_s": 4, "stop": "user"] && r.tEventEndMs == t0 + 4000 && r.tzOffsetMin == 0)
        let after = try #require(await memo(c, "a1"))
        #expect(after.state == .uploaded && after.sentBytes == 2500)
        #expect(!FileManager.default.fileExists(atPath: c.voice.fileURL("a1").path))
        #expect(await c.voiceFile("a1") == nil)
        #expect(await c.status().categories[.voice]?.pending == 0)
    }

    /// 传到一半断了，App 重开：问 held，从 Mac 收到的地方接着传，不从头来。
    @Test func resumesWhereTheMacStopped() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        do {
            let c = try collector(mac)
            try await c.addVoiceMemo(id: "b1", file: try recording(c, "b1", bytes: 4500), startMs: t0, endMs: t0 + 9000, durationS: 9)
            await mac.goOffline(afterPuts: 2)
            await c.upload()
            #expect(await memo(c, "b1")?.sentBytes == 2000)
            #expect(await memo(c, "b1")?.state == .pending)
            #expect(await c.status().uploadError == "连不上家里的 Mac，稍后再试。")
        }
        await mac.set(.accept)
        let c = try collector(mac)
        #expect(await memo(c, "b1")?.sentBytes == 2000)
        await c.upload()
        #expect(await mac.chunks.map(\.offset) == [0, 1000, 2000, 3000, 4000])
        #expect(await memo(c, "b1")?.state == .uploaded)
    }

    /// 一块的回答丢了：原样重发这一块，Mac 回 409 和它收到的字节数，从那里接着传。
    @Test func lostAnswerResendsTheSameChunk() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "c1", file: try recording(c, "c1", bytes: 2213), startMs: t0, endMs: t0 + 600, durationS: 0.6)
        await mac.loseAnswer(ofPut: 2)
        await c.upload()
        #expect(await mac.chunks.map(\.offset) == [0, 1000, 2000])
        #expect(await mac.puts == 4)   // 第 2 块发了两次，第二次回 409
        #expect(await memo(c, "c1")?.state == .uploaded)
    }

    /// 传完了指纹对不上：从头重传一次；两次都对不上，录音和记录进隔离区，不再传。
    @Test func hashMismatchRetriesOnceThenQuarantines() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "d1", file: try recording(c, "d1", bytes: 1500), startMs: t0, endMs: t0 + 2000, durationS: 2)
        await mac.corrupt(1)
        await c.upload()
        #expect(await mac.chunks.map(\.offset) == [0, 1000, 0, 1000])
        #expect(await memo(c, "d1")?.state == .uploaded)

        try await c.addVoiceMemo(id: "d2", file: try recording(c, "d2", bytes: 1600), startMs: t0, endMs: t0 + 2000, durationS: 2)
        await mac.corrupt(2)
        await c.upload()
        let s = await c.status()
        #expect(s.memos.first { $0.id == "d2" }?.state == .quarantined && s.quarantined == 1)
        #expect(s.categories[.voice]?.pending == 0)
        #expect(await c.voiceFile("d2") != nil)   // 文件留着，等人看
        #expect(await mac.current[key(.voice, "voice.memo", "d2")] == nil)
    }

    /// 文件太大（413）：进隔离区。
    @Test func tooLargeGoesToQuarantine() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        await mac.limitFiles(to: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "e1", file: try recording(c, "e1", bytes: 1500), startMs: t0, endMs: t0 + 2000, durationS: 2)
        await c.upload()
        #expect(await memo(c, "e1")?.state == .quarantined)
    }

    /// 送记录时 Mac 说文件没有（409 missing_blobs）：重传这个文件，再送这一批。
    @Test func missingBlobsAreSentAgain() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "f1", file: try recording(c, "f1", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        await mac.dropFilesBeforeNextBatch(true)
        await c.upload()
        #expect(await mac.chunks.map(\.offset) == [0, 1000, 0, 1000])
        let sent = await mac.current[key(.voice, "voice.memo", "f1")]
        #expect(sent != nil)
        #expect(await memo(c, "f1")?.state == .uploaded)
    }

    /// 删一条还没传的：文件、清单、发件箱里的记录都没了，不再传。记录送出去过的，补一条 gone。
    @Test func deletingAPendingMemo() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "g1", file: try recording(c, "g1", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        try await c.deleteVoiceMemo("g1")
        await c.upload()
        #expect(await mac.puts == 0)
        #expect(await mac.current.isEmpty)
        #expect(await memo(c, "g1") == nil)
        #expect(!FileManager.default.fileExists(atPath: c.voice.fileURL("g1").path))

        // 记录送出去过（Mac 那边没有接口，回答丢了一样）：删了补一条 gone。
        try await c.addVoiceMemo(id: "g2", file: try recording(c, "g2", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        await mac.set(.noEndpoint)
        await c.upload()
        #expect(await memo(c, "g2")?.attempted == true)
        try await c.deleteVoiceMemo("g2")
        await mac.set(.accept)
        await c.upload()
        let gone = try #require(await mac.current[key(.voice, "voice.memo", "g2")])
        #expect(gone.gone == true && gone.blobs == nil && gone.payload == [:])
    }

    /// 换了时区（坐了飞机、没重开 App）：之后录的照新的时区记。
    @Test func aRecordingUsesTheTimeZoneOfTheMoment() async throws {
        let zone = Mutex(TimeZone(identifier: "Europe/London")!)
        let c = try Collector(root: dir.url, sources: .init(), uploader: FakeMac(maxChunkBytes: 1000), now: { t0 },
                              timeZone: { zone.withLock { $0 } })
        #expect(try await c.addVoiceMemo(id: "z1", file: recording(c, "z1", bytes: 100), startMs: t0, endMs: t0 + 1, durationS: 1).tzOffsetMin == 0)
        zone.withLock { $0 = TimeZone(identifier: "Asia/Shanghai")! }
        #expect(try await c.addVoiceMemo(id: "z2", file: recording(c, "z2", bytes: 101), startMs: t0, endMs: t0 + 1, durationS: 1).tzOffsetMin == 480)
        _ = await c.record(.visit(Visit(arrivalMs: t0, departureMs: nil, lat: 1, lon: 2, accuracyM: 5)))
        let visit = try c.outbox.records(in: #require(c.outbox.entries().last))[0]
        #expect(try JSONDecoder().decode(CollectRecord.self, from: visit).tzOffsetMin == 480)
    }

    /// 确认框开着的时候传完了：照框里写的“不再传”办，Mac 上最后是 gone，并且说得出“已经传到了”。
    @Test func uploadedWhileTheBoxIsOpen() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "o1", file: try recording(c, "o1", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        let shown = try #require(await memo(c, "o1"))
        #expect(shown.deletingText.hasPrefix("删了就不再传"))
        await c.upload()
        #expect(await memo(c, "o1")?.state == .uploaded)
        #expect(try await c.deleteVoiceMemo(shown))
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "o1")]?.gone == true)
        #expect(await memo(c, "o1") == nil)
        // 又点了一次（框还没收起来）：什么都不多做。
        #expect(try await !c.deleteVoiceMemo(shown))
        #expect(try c.outbox.entries().isEmpty)
    }

    /// 框开着的时候传完了，还被后来传完的挤出了列表：照样补 gone。
    @Test func uploadedAndDroppedWhileTheBoxIsOpen() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        func add(_ i: Int) async throws {
            try await c.addVoiceMemo(id: "p\(i)", file: try recording(c, "p\(i)", bytes: 100 + i), startMs: t0 + i, endMs: t0 + i + 1,
                                     durationS: 0.001)
        }
        try await add(0)
        let shown = try #require(await memo(c, "p0"))
        for i in 1..<52 { try await add(i) }
        await c.upload()
        #expect(await memo(c, "p0") == nil)
        #expect(try await c.deleteVoiceMemo(shown))
        await c.upload()
        #expect(await mac.current[key(.voice, "voice.memo", "p0")]?.gone == true)
    }

    /// 框开着的时候在 Mac 上彻底删了：点下去什么都不送。
    @Test func erasedOnTheMacWhileTheBoxIsOpen() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "q1", file: try recording(c, "q1", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        let shown = try #require(await memo(c, "q1"))
        await c.upload()
        try await c.eraseMemos(["q1"])
        #expect(try await !c.deleteVoiceMemo(shown))
        #expect(try c.outbox.entries().isEmpty)
    }

    /// 点了删，要告诉 Mac 的马上送，不等下一次叫醒。
    @Test @MainActor func deletingIsToldToTheMacRightAway() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        try await c.addVoiceMemo(id: "r1", file: try recording(c, "r1", bytes: 1200), startMs: t0, endMs: t0 + 2000, durationS: 2)
        let hub = CollectHub(collector: c)
        await hub.refresh()
        let shown = try #require(hub.status.memos.first)
        await hub.upload()
        #expect(try await hub.deleteMemo(shown) && hub.status.memos.isEmpty)
        for _ in 0..<500 where await mac.versionCount < 2 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(await mac.current[key(.voice, "voice.memo", "r1")]?.gone == true)
    }

    /// 传到 Mac 的只留最近 50 条。
    @Test func keepsTheLast50Uploaded() async throws {
        let mac = FakeMac(maxChunkBytes: 1000)
        let c = try collector(mac)
        for i in 0..<52 {
            try await c.addVoiceMemo(id: "h\(i)", file: try recording(c, "h\(i)", bytes: 100 + i), startMs: t0 + i, endMs: t0 + i + 1,
                                     durationS: 0.001)
        }
        await c.upload()
        let memos = await c.status().memos
        #expect(memos.count == 50 && memos.first?.id == "h51" && memos.allSatisfy { $0.state == .uploaded })
    }
}

/// 照 tests/vectors/upload-python.json 走一遍：App 发出的每个请求和例子里的一样，按例子里的回答接着走。
struct UploadVectorTests {
    let dir = TempDir()
    static let file = CollectVectorTests.file.deletingLastPathComponent().appending(path: "upload-python.json")

    /// 按顺序吐例子里的回答，并核对 App 发的请求（method、path、正文）。
    actor Scripted: BatchUploader {
        nonisolated let maxBatchBytes = 1_000_000
        nonisolated let maxChunkBytes: Int
        var steps: [[String: Any]]
        var issues: [String] = []

        /// 例子里 App 平常不走的几步跳过：重启后再问一次、传完再问一次、传过的再 PUT。
        init(vector: Data) throws {
            let v = try JSONSerialization.jsonObject(with: vector) as! [String: Any]
            steps = (v["steps"] as! [[String: Any]]).filter { step in
                !["（或者", "再问：", "已经有了的文件"].contains { (step["note"] as! String).hasPrefix($0) }
            }
            maxChunkBytes = v["chunk"] as! Int
        }

        var paired: Bool { true }

        func memos(_ extIDs: [String]) async throws -> [MemoText] {
            issues.append("例子里没有取文字这一步：\(extIDs)")
            return []
        }

        func next(_ method: String, _ path: String, _ body: Any) throws -> [String: Any]? {
            let step = steps.removeFirst()
            let request = step["request"] as! [String: Any]
            if request["method"] as! String != method || request["path"] as! String != path
                || !(request["body"] as! NSObject).isEqual(body) {
                issues.append("\(step["note"]!)：发的是 \(method) \(path) \(body)")
            }
            return step["response"] as? [String: Any]
        }

        func remaining() -> Int { steps.count }

        func held(_ sha256: [String]) async throws -> BlobsHeld {
            let r = try next("POST", "/v1/blobs/held", ["sha256": sha256])!["body"] as! [String: Any]
            return BlobsHeld(held: r["held"] as! [String], missing: r["missing"] as! [String], partial: r["partial"] as! [String: Int])
        }

        func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut {
            let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(chunk))
            guard let r = try next("PUT", "/v1/blobs/sha256:\(sha256)", body) else { throw SecretaryError.macUnreachable }
            let b = r["body"] as! [String: Any]
            if r["status"] as! Int == 409 { throw SecretaryError.offsetMismatch(received: b["received"] as! Int) }
            switch b["status"] as! String {
            case "partial": return .partial(received: b["received"] as! Int)
            case "stored": return .stored
            default: return .exists
            }
        }

        func upload(_ records: [Data]) async throws -> BatchReceipt {
            let r = try next("POST", "/v1/batches", JSONSerialization.jsonObject(with: BatchBody.json(records)))!["body"] as! [String: Any]
            return BatchReceipt(records: r["records"] as! Int, new: r["new"] as! Int, same: r["same"] as! Int, refused: r["refused"] as! Int)
        }
    }

    @Test(.enabled(if: FileManager.default.fileExists(atPath: file.path)))
    func appSendsWhatTheExampleSays() async throws {
        let data = try Data(contentsOf: Self.file)
        let v = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        let f = v["file"] as! [String: Any]
        let batch = (v["steps"] as! [[String: Any]]).first { ($0["request"] as! [String: Any])["path"] as! String == "/v1/batches" }!
        let r = (((batch["request"] as! [String: Any])["body"] as! [String: Any])["records"] as! [[String: Any]])[0]
        let captured = r["t_captured_ms"] as! Int
        let uploader = try Scripted(vector: data)
        let c = try Collector(root: dir.url, sources: .init(), uploader: uploader, now: { captured },
                              timeZone: { TimeZone(identifier: "UTC")! })
        let id = r["ext_id"] as! String
        try Data(base64Encoded: f["base64"] as! String)!.write(to: c.voice.recordingURL(id))
        let memo = try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: r["t_event_ms"] as! Int,
                                            endMs: r["t_event_end_ms"] as! Int, durationS: (r["payload"] as! [String: Any])["duration_s"] as! Double)
        #expect(memo.sha256 == f["sha256"] as! String && memo.size == f["size"] as! Int)
        await c.upload()
        #expect(await uploader.issues == [])
        #expect(await uploader.remaining() == 0)
        #expect(await c.status().memos.first?.state == .uploaded)
    }
}
