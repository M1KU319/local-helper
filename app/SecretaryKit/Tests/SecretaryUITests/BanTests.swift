import Foundation
import SwiftUI
import XCTest
import SecretaryCore
@testable import SecretaryUI

/// 同一句话，不同的服务端条款。页面、同步和缓存恢复都按结构化结果显示。
@MainActor
final class BanTests: XCTestCase {
    private func snapshot(_ now: Date, today: Bool = true, inside: Bool = true, daily: Int = 3) -> [String: Any] {
        let ms = Int(now.timeIntervalSince1970 * 1000)
        return ["checked_ms": ms, "valid_until_ms": ms + 120_000, "zone": "Asia/Tokyo",
                "local_date": today ? "2030-01-07" : "2030-01-08", "today": today, "limit_today": today,
                "daily": daily, "window": ["start": 9, "end": 21], "in_window": inside]
    }

    private func row(_ ban: [String: Any]?, status: String = "active") -> [String: Any] {
        var item: [String: Any] = ["id": "h1", "kind": "habit", "line": "禁止创建提醒",
                                  "origin": "written", "status": status, "created_ms": 1, "changed_ms": 2]
        item["ban"] = ban
        if ban != nil { item["ban_state"] = snapshot(.now, daily: ban?["daily"] as? Int ?? 3) }
        return item
    }

    func testWeekdayQuotaAfterSyncRestartAndExpiry() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ban: [String: Any] = ["enforcement": "enforced", "applicability": "active", "daily": 0, "weekdays": [0]]
        var cache = Cache(), images = Set<Data>()
        for (seq, applies) in [(1, true), (2, false)] {
            var item = row(ban)
            item["ban_state"] = snapshot(.now, today: applies, daily: applies ? 0 : 3)
            let data = try JSONSerialization.data(withJSONObject: ["seq": seq, "type": "memory", "memory": item])
            cache.apply(try JSONDecoder().decode(SyncItem.self, from: data))
            try FileStore(directory: dir).save(cache)
            cache = try FileStore(directory: dir).load().cache
            let entry = try XCTUnwrap(cache.memory["h1"])
            let text = MemoryRow.caption(entry)
            for fragment in ["仅周一", "Asia/Tokyo", applies ? "今天适用" : "今天不适用", applies ? "执行中" : "已设执行范围",
                             applies ? "今天上限 0 条" : "今天上限 3 条"] {
                XCTAssertTrue(text.contains(fragment), text)
            }
            XCTAssertEqual(text.contains("执行中"), applies)
            let view = MemoryRow(entry: entry, edit: {}, drop: {}, putBack: {}, why: {})
            let image = try XCTUnwrap(ImageRenderer(content: view.frame(width: 380, height: 240)).cgImage)
            images.insert(try XCTUnwrap(image.dataProvider?.data) as Data)
            for now in [Date.now.addingTimeInterval(121), Date.now.addingTimeInterval(-5)] {
                let stale = MemoryRow.caption(entry, now: now)
                XCTAssertTrue(stale.contains("未确认"), stale)
                XCTAssertFalse(stale.contains("执行中") || stale.contains("今天适用") || stale.contains("今天不适用"))
            }
        }
        XCTAssertEqual(images.count, 2)
    }

    func testLegacyAndPartialStatusCannotClaimActiveWindow() async throws {
        var item = row(["enforcement": "enforced", "applicability": "active", "hours": ["start": 22, "end": 6]])
        func text(_ state: [String: Any]?) throws -> String {
            item["ban_state"] = state
            let data = try JSONSerialization.data(withJSONObject: item)
            return MemoryRow.caption(try JSONDecoder().decode(MemoryEntry.self, from: data))
        }
        var state = snapshot(.now, inside: false)
        state["window"] = ["start": 23, "end": 4]
        let outside = try text(state)
        for fragment in ["今天适用", "当前在时窗外", "23:00 至 次日 04:00", "22:00 至 次日 06:00"] {
            XCTAssertTrue(outside.contains(fragment), outside)
        }
        XCTAssertFalse(outside.contains("执行中"))
        state["in_window"] = true
        XCTAssertTrue(try text(state).contains("当前在时窗内"))
        XCTAssertTrue(try text(state).contains("执行中"))
        state["window"] = ["start": 0, "end": 0]
        state["in_window"] = false
        XCTAssertTrue(try text(state).contains("全天没有可用时窗"))
        XCTAssertFalse(try text(state).contains("执行中"))
        state["in_window"] = nil
        for caption in try [text(nil), text([:]), text(state)] {
            XCTAssertTrue(caption.contains("未确认"), caption)
            XCTAssertFalse(caption.contains("执行中"))
        }
    }

    private func read(_ ban: [String: Any]?, status: String = "active") throws -> MemoryEntry {
        let data = try JSONSerialization.data(withJSONObject: ["memory": [row(ban, status: status)], "freshness": [:]])
        let page = try JSONDecoder().decode(MemoryPage.self, from: data)
        return try XCTUnwrap(page.memory.first)
    }

    func testCacheRestartRetainsScopeAndLaterRevocation() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        var cache = Cache()
        for (seq, state) in [(1, "active"), (2, "revoked")] {
            let ban: [String: Any] = ["enforcement": "enforced", "applicability": state, "deny": ["remind"]]
            let data = try JSONSerialization.data(withJSONObject: [
                "seq": seq, "type": "memory", "memory": row(ban, status: seq == 1 ? "active" : "removed")
            ])
            cache.apply(try JSONDecoder().decode(SyncItem.self, from: data))
            try FileStore(directory: dir).save(cache)
            cache = try FileStore(directory: dir).load().cache
            let entry = try XCTUnwrap(cache.memory["h1"])
            let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(entry)) as? [String: Any]
            let saved = try XCTUnwrap(json?["ban"] as? [String: Any])
            XCTAssertEqual(saved["applicability"] as? String, state)
            XCTAssertEqual(saved["deny"] as? [String], ["remind"])
            XCTAssertTrue(MemoryRow.caption(entry).contains(seq == 1 ? "执行中" : "已撤销"))
        }
    }

    func testThreeStatesRenderDifferentlyForTheSameText() async throws {
        var images = Set<Data>()
        for (state, label) in [("enforced", "执行中"), ("recorded", "仅保存原文"), ("clarify", "待澄清")] {
            let entry = try read(["enforcement": state, "applicability": "active", "deny": state == "enforced" ? ["remind"] : []])
            let text = MemoryRow.caption(entry)
            XCTAssertTrue(text.contains(label))
            XCTAssertEqual(text.contains("执行中"), state == "enforced")
            XCTAssertEqual(text.contains("创建提醒"), state == "enforced")
            let row = MemoryRow(entry: entry, edit: {}, drop: {}, putBack: {}, why: {})
            let renderer = ImageRenderer(content: row.frame(width: 360, height: 130))
            let image = try XCTUnwrap(renderer.cgImage)
            images.insert(try XCTUnwrap(image.dataProvider?.data) as Data)
        }
        XCTAssertEqual(images.count, 3)
    }

    func testApplicabilityAndHistory() async throws {
        for (state, label) in [("pending", "尚未开始"), ("active", "执行中"), ("expired", "已到期"), ("revoked", "已撤销")] {
            let entry = try read(["enforcement": "enforced", "applicability": state, "deny": ["move", "cancel"],
                                  "starts": "2038-01-01", "ends": "2040-02-03"], status: state == "revoked" ? "removed" : "active")
            let text = MemoryRow.caption(entry)
            for fragment in [label, "调整提醒时间", "取消提醒", "2038-01-01", "2040-02-03（不含）"] {
                XCTAssertTrue(text.contains(fragment), fragment)
            }
            XCTAssertEqual(text.contains("执行中"), state == "active")
            let groups = MemoryView.groups([entry]).filter { !$0.entries.isEmpty }
            XCTAssertEqual(groups.map(\.title), [state == "expired" || state == "revoked" ? "以前的" : "你的习惯"])
        }
    }

    func testQuotaHoursAndWeekdays() async throws {
        let base = ["enforcement": "enforced", "applicability": "active"] as [String: Any]
        for (scope, fragments): ([String: Any], [String]) in [
            (["daily": 0, "weekdays": [0, 6]], ["每天最多 0 条", "周一", "周日"]),
            (["hours": ["start": 22, "end": 2]], ["22:00", "次日 02:00"]),
            (["hours": ["start": 9]], ["09:00", "结束沿用默认"]),
            (["hours": ["end": 17]], ["17:00", "开始沿用默认"])
        ] {
            let text = MemoryRow.caption(try read(base.merging(scope) { _, b in b }))
            for part in ["执行中"] + fragments { XCTAssertTrue(text.contains(part), part) }
        }
    }

    func testNoUnsupportedOrUnknownStateClaimsEnforcement() async throws {
        let entries: [[String: Any]] = [
            [:], ["enforcement": "future", "applicability": "active", "deny": ["remind"]],
            ["enforcement": "enforced", "applicability": "future", "deny": ["remind"]],
            ["enforcement": "enforced", "applicability": "active", "deny": ["future"]],
            ["enforcement": "enforced", "applicability": "active", "hours": [:]],
            ["enforcement": "enforced", "applicability": "active", "daily": -1],
            ["enforcement": "enforced", "applicability": "active", "daily": 3, "weekdays": [8]],
            ["enforcement": "enforced", "applicability": "active", "weekdays": [0]],
            ["enforcement": "enforced", "applicability": "active"]
        ]
        for ban in entries {
            let text = MemoryRow.caption(try read(ban))
            XCTAssertFalse(text.contains("执行中"))
            XCTAssertTrue(text.contains("未知") || text.contains("未确认"))
        }
        let removed = try read(["enforcement": "enforced", "applicability": "active", "deny": ["remind"]], status: "removed")
        XCTAssertFalse(MemoryRow.caption(removed).contains("执行中"))
        XCTAssertEqual(MemoryView.groups([removed]).last?.title, "以前的")
        let old = try read(nil)
        XCTAssertFalse(MemoryRow.caption(old).contains("禁令"))
        XCTAssertFalse(MemoryRow.caption(old).contains("执行中"))
        XCTAssertEqual(MemoryView.groups([old]).filter { !$0.entries.isEmpty }.map(\.title), ["你的习惯"])
    }
}
