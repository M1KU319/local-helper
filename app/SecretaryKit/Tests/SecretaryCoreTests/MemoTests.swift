import Foundation
import Testing
@testable import SecretaryCore

/// 从口述备忘来的提醒、消息（接口 3.1 的 `memo`、`reason: "memo"`）和删除通知里的 `memos`：照 tests/vectors/memos-python.json。
@MainActor
struct MemoTests {
    nonisolated static let vector = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "tests/vectors/memos-python.json")
    let memo = "6b2f0c1e-4d3a-4e5b-9c7d-1a2b3c4d5e6f"
    let utc: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()

    /// 例子里会变的值是占位：seq 依次编号，created_ms 换成一个编的数。
    func items(_ key: String) throws -> [SyncItem] {
        var text = try String(contentsOf: Self.vector, encoding: .utf8)
            .replacingOccurrences(of: "\"<created_ms>\"", with: "1799748070000")
        var n = 100
        while let r = text.range(of: "\"<seq>\"") {
            text.replaceSubrange(r, with: String(n))
            n += 1
        }
        let v = try JSONSerialization.jsonObject(with: Data(text.utf8)) as! [String: Any]
        return try JSONDecoder().decode([SyncItem].self, from: JSONSerialization.data(withJSONObject: v[key]!))
    }

    @Test(.enabled(if: FileManager.default.fileExists(atPath: vector.path)))
    func syncItemsCarryTheMemo() throws {
        let items = try items("sync_items")
        guard case .message(_, let m) = items[0], case .reminder(_, let heard) = items[1], case .reminder(_, let inferred) = items[2]
        else { Issue.record("\(items)"); return }
        #expect(m.reason == "memo" && m.proactive && m.reminderID == nil && m.memo == MemoOrigin(extID: memo, tMs: 1_799_748_000_000))
        // 备忘里没说“提醒我”：听出来的。说时间的原话和入口的换算一起到。
        #expect(heard.memo == MemoOrigin(extID: memo, tMs: 1_799_748_000_000, atS: 1) && heard.turn == nil && heard.isHeard)
        guard case .object(let how)? = heard.how else { Issue.record("how"); return }
        #expect(heard.when == "明天下午三点" && how["rule"] == .string("取开始的时刻"))
        #expect(inferred.memo?.extID == memo && inferred.isInferred && inferred.when == "一周后")
        let sameDay = Date(timeIntervalSince1970: 1_799_748_000 + 3600), later = Date(timeIntervalSince1970: 1_799_748_000 + 86_400 * 2)
        #expect(heard.memo!.label(now: sameDay, calendar: utc) == "来自 10:00 的口述备忘")
        #expect(heard.memo!.label(now: later, calendar: utc) == "来自 1 月 12 日 10:00 的口述备忘")
    }

    /// 删除通知：五个数组，`memos` 里是这条备忘；从它来的消息和提醒在本机删掉。
    @Test(.enabled(if: FileManager.default.fileExists(atPath: vector.path)))
    func erasedNoticeListsTheMemo() throws {
        var cache = Cache()
        for item in try items("sync_items") { cache.apply(item) }
        #expect(cache.reminders.count == 2 && cache.messages.values.joined().count == 1)
        let erased = try items("erased")
        guard case .erased(_, let e) = erased[0] else { Issue.record("\(erased)"); return }
        #expect(e.memos == [memo] && e.reminders == ["<id-2>", "<id-3>"])
        cache.apply(erased[0])
        #expect(cache.reminders.isEmpty && cache.messages.values.joined().isEmpty)
    }

    /// 同步收到删除通知里的备忘：交给录音页那一层（`onErasedMemos`），等它做完。
    @Test func syncHandsErasedMemosOver() async throws {
        let fake = FakeSecretaryClient.demo(device: me, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .milliseconds(50), deltaPace: .zero))
        let m = AppModel(client: fake, device: me, store: nil, pairing: nil)
        var handed: [[String]] = []
        m.onErasedMemos = { handed.append($0) }
        try await m.syncOnce(wait: 0)
        #expect(handed.isEmpty)
        await fake.erase(memo: memo)
        try await m.syncOnce(wait: 0)
        #expect(handed == [[memo]])
    }

    /// 手机上没删干净：编号留着，下次同步接着删。开始删的时候编号和游标已经一起在磁盘上了：删到一半 App 没了也接得上。
    @Test func uncleanedMemosAreKept() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "lh-memos-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let fake = FakeSecretaryClient.demo(device: me, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .zero, deltaPace: .zero))
        let store = FileStore(directory: dir)
        let m = AppModel(client: fake, device: me, store: store, pairing: nil)
        try await m.syncOnce(wait: 0)
        await fake.erase(memo: memo)
        var asked = 0, broken = true
        m.onErasedMemos = { ids in
            let onDisk = AppModel(client: fake, device: me, store: store, pairing: nil)
            #expect(onDisk.cache.erasedMemos == [memo] && ids == [memo] && onDisk.cache.cursor == m.cache.cursor)
            asked += 1
            if broken { throw CancellationError() }
        }
        try await m.syncOnce(wait: 0)
        #expect(asked == 1 && m.cache.erasedMemos == [memo])
        broken = false
        try await m.syncOnce(wait: 0)
        #expect(asked == 2 && m.cache.erasedMemos.isEmpty)
        #expect(AppModel(client: fake, device: me, store: store, pairing: nil).cache.erasedMemos.isEmpty)
        try await m.syncOnce(wait: 0)
        #expect(asked == 2)
    }
}
