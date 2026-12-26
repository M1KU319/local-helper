import Foundation
import SwiftUI
import XCTest
import SecretaryCore
@testable import SecretaryUI

/// 同一句话，不同的服务端条款。页面、同步和缓存恢复都按结构化结果显示。
@MainActor
final class BanTests: XCTestCase {
    private func row(_ ban: [String: Any]?, status: String = "active") -> [String: Any] {
        var item: [String: Any] = ["id": "h1", "kind": "habit", "line": "禁止创建提醒",
                                  "origin": "written", "status": status, "created_ms": 1, "changed_ms": 2]
        item["ban"] = ban
        return item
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
