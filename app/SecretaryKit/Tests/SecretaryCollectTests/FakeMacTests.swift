import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 假的 Mac 存哪几版、哪一版是现在的：同一条的身份是来源、种类、编号，内容是除了读到的时间以外的全部。
struct FakeMacTests {
    let mac = FakeMac()

    func record(_ title: String, at captured: Int, gone: Bool? = nil) -> CollectRecord {
        CollectRecord(.calendar, kind: "calendar.event", extID: "e", tEventMs: 100, tEventEndMs: 200, tzOffsetMin: 60,
                      tCapturedMs: captured, gone: gone, payload: ["title": .string(title)],
                      blobs: nil)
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
        await #expect(throws: SecretaryError.api(status: 422, code: "bad_batch", detail: "第 2 行：字符串里有 \\u0000", turn: nil)) {
            _ = try await mac.upload([record("甲", at: 1).line(), bad.line()])
        }
        #expect(await mac.versionCount == 0)
    }

    /// 照真的：0 字节的块不收；文字只答这台设备自己送的。
    @Test func emptyChunksAndOtherDevices() async throws {
        await #expect(throws: SecretaryError.api(status: 400, code: "bad_request", detail: "编的：这个文件格式不对", turn: nil)) {
            _ = try await mac.put("s", BlobChunk(source: "iphone:voice", offset: 0, size: 5, mime: VoiceMemo.mime, data: Data()))
        }
        _ = try await mac.upload([CollectRecord(.voice, kind: "voice.memo", extID: "v", tEventMs: 1, tCapturedMs: 1, payload: [:]).line()])
        #expect(try await mac.memos(["v"]).map(\.status) == [.waiting])
        await mac.pairAgain()
        #expect(try await mac.memos(["v"]).map(\.status) == [.unknown])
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
