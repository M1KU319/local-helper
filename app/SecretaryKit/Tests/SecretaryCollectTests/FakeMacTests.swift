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
