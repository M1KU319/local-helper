import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 假的 Mac 存哪几版、哪一版是现在的：同一条的身份是来源、种类、编号，内容是除了读到的时间以外的全部。
struct FakeMacTests {
    let mac = FakeMac()

    func record(_ title: String, at captured: Int, gone: Bool? = nil) -> CollectRecord {
        CollectRecord(.location, kind: "location.visit", extID: "e", tEventMs: 100, tEventEndMs: 200, tzOffsetMin: 60,
                      tCapturedMs: captured, gone: gone, payload: ["title": .string(title)])
    }

    func send(_ records: CollectRecord...) async throws {
        for r in records { _ = try await mac.upload([r.line()]) }
    }

    var now: CollectRecord? { get async { await mac.current.values.first } }

    /// 和总账同一份例子（tests/vectors/versions.json，后台那头是 tests/test_versions.py）：每条算不算新的、最后几版、现在是哪一版；
    /// 全部再送一遍，一版都不多。
    @Test func storesTheSameVersionsAsTheLedger() async throws {
        struct Case: Decodable {
            var name: String
            var records: [[String: JSONValue]]
            var new: [Bool]
            var versions: Int
            var current: Int
            var current_t_captured_ms: Int
        }
        struct Vectors: Decodable {
            var base: [String: JSONValue]
            var files: [String: String]
            var cases: [Case]
        }
        let file = URL(filePath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appending(path: "tests/vectors/versions.json")
        let v = try JSONDecoder().decode(Vectors.self, from: Data(contentsOf: file))
        #expect(v.cases.count >= 25)
        for c in v.cases {
            let mac = FakeMac()
            for (sha, text) in v.files {
                let data = Data(text.utf8)
                _ = try await mac.put(sha, BlobChunk(source: "iphone:files", offset: 0, size: data.count, mime: "application/pdf", data: data))
            }
            let records = c.records.map { JSONValue.object(v.base.merging($0) { $1 }) }
            for (r, new) in zip(records, c.new) {
                #expect(try await mac.upload([CollectRecord.encoder().encode(r)]).new == (new ? 1 : 0), "\(c.name)")
            }
            var want = try JSONDecoder().decode(CollectRecord.self, from: JSONEncoder().encode(records[c.current]))
            want.tCapturedMs = c.current_t_captured_ms
            #expect(await mac.current.values.first == want, "\(c.name)")
            #expect(await mac.versionCount == c.versions, "\(c.name)")
            for r in records { #expect(try await mac.upload([CollectRecord.encoder().encode(r)]).new == 0, "\(c.name)") }
            #expect(await mac.versionCount == c.versions, "\(c.name)")
        }
    }

    /// 改过去又改回来：三版都存，现在的是第三版。
    @Test func changedBackIsAThirdVersion() async throws {
        try await send(record("甲", at: 1), record("乙", at: 2), record("甲", at: 3))
        #expect(await mac.versionCount == 3)
        #expect(await now?.tCapturedMs == 3)
    }

    /// 回答丢了重送、照旧书签又读一遍：不存。
    @Test func repeatsAreNotKept() async throws {
        try await send(record("甲", at: 1), record("乙", at: 2))
        try await send(record("甲", at: 1), record("乙", at: 2), record("乙", at: 9))
        #expect(await mac.versionCount == 2)
        #expect(await now?.payload["title"] == "乙")
    }

    /// 晚到的旧版：存下来，但盖不了新版。
    @Test func lateOldVersionDoesNotWin() async throws {
        try await send(record("乙", at: 5), record("甲", at: 1))
        #expect(await mac.versionCount == 2)
        #expect(await now?.payload["title"] == "乙")
    }

    /// 删了又出现：活过来。
    @Test func comesBackAfterGone() async throws {
        try await send(record("甲", at: 1), record("甲", at: 2, gone: true), record("甲", at: 3))
        #expect(await mac.versionCount == 3)
        #expect(await now?.gone == nil)
    }

    /// 照真的：一行里有 `\u0000`，整批一条都不收，说是第几行。
    @Test func oneNulRefusesTheWholeBatch() async throws {
        var bad = record("乙\0", at: 2)
        bad.extID = "f"
        await #expect(throws: SecretaryError.api(status: 422, code: "bad_batch", detail: "第 2 行：字符串里有 \\u0000")) {
            _ = try await mac.upload([record("甲", at: 1).line(), bad.line()])
        }
        #expect(await mac.versionCount == 0)
    }

    /// 照真的：0 字节的块不收。
    @Test func emptyChunksAreRefused() async throws {
        await #expect(throws: SecretaryError.api(status: 400, code: "bad_request", detail: "data 是空的")) {
            _ = try await mac.put("s", BlobChunk(source: "iphone:voice", offset: 0, size: 5, mime: VoiceMemo.mime, data: Data()))
        }
    }

    /// 在 Mac 上彻底删过的：再送来就扔，回答里算“拒收”，不算新的也不算没变。
    @Test func erasedRecordsAreRefused() async throws {
        try await send(record("甲", at: 1))
        await mac.erase("e")
        #expect(await mac.versionCount == 0)
        let receipt = try await mac.upload([record("甲", at: 1).line()])
        #expect(receipt.refused == 1 && receipt.new == 0 && receipt.same == 0)
        #expect(await mac.versionCount == 0)
    }

    /// 手写的照约定查：多了字段、空的、太长、编号不是 UUID、标了 gone 的，整批不收。
    @Test func manualRecordsFollowTheContract() async throws {
        func manual(_ payload: JSONValue, kind: String = "owner.note", id: String = UUID().uuidString.lowercased(), gone: Bool? = nil) -> CollectRecord {
            CollectRecord(.manual, kind: kind, extID: id, tEventMs: 1, tCapturedMs: 1, gone: gone, payload: payload)
        }
        func correction(_ target: String) -> CollectRecord { manual(["text": "x", "target": .string(target)], kind: "owner.correction") }
        let longest = String(repeating: "长", count: 16_384), label = String(repeating: "签", count: 256)
        let note = manual(["text": .string(longest), "ref": .string(label)])
        try await send(note)
        for bad in [manual(["text": .string(longest + "长")]), manual(["text": " \n\t"]), manual(["text": 1]), manual([:]),
                    manual(["text": "x", "ref": .string(label + "签")]), manual(["text": "x", "title": "y"]),
                    manual(["text": "x"], id: "不是编号"), manual(["text": "x"], gone: true),
                    manual(["text": "x"], kind: "owner.correction"), correction("没有这一条"),
                    manual(["text": "x", "target": .string(note.extID), "ref": "y"], kind: "owner.correction")] {
            await #expect(throws: SecretaryError.self, "\(bad.kind) \(bad.payload)") { try await send(bad) }
        }
        #expect(await mac.versionCount == 1)

        // 更正：同一台设备、同一个来源送过的才行；同一批里在它前面的也行。
        try await send(correction(note.extID))
        var other = correction(note.extID)
        other.source = "mac:manual"
        let fromMac = other
        await #expect(throws: SecretaryError.self) { try await send(fromMac) }
        await mac.pairAgain()
        await #expect(throws: SecretaryError.self) { try await send(correction(note.extID)) }
        let next = manual(["text": "x"])
        _ = try await mac.upload([next.line(), correction(next.extID).line()])
        #expect(await mac.versionCount == 4)
    }

    /// 只有时间、时区、附件的名字这些变了，也是变了。
    @Test func everythingButTheReadTimeCounts() async throws {
        var r = record("甲", at: 1)
        try await send(r)
        for (i, change) in [{ $0.tEventMs = 101 }, { $0.tEventEndMs = 300 }, { $0.tzOffsetMin = 0 }].enumerated() as EnumeratedSequence<[(inout CollectRecord) -> Void]> {
            change(&r)
            r.tCapturedMs = i + 2
            try await send(r)
        }
        #expect(await mac.versionCount == 4)
    }
}
