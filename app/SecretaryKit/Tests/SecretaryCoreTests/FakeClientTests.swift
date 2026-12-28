import Foundation
import Testing
@testable import SecretaryCore

let me = DeviceInfo(name: "测试用 iPhone", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")

func demoFake(_ options: FakeSecretaryClient.Options = .instant, paired: Bool = true) -> FakeSecretaryClient {
    .demo(device: me, deviceID: paired ? "dev_test0000000000" : nil, options: options)
}

func collect(_ stream: AsyncThrowingStream<TurnEvent, any Error>) async throws -> [TurnEvent] {
    var out: [TurnEvent] = []
    for try await e in stream { out.append(e) }
    return out
}

/// 假后台自己守接口第 3 节的规矩（App 的测试都靠它）。
struct FakeClientTests {
    @Test func fullSyncFromZero() async throws {
        let f = demoFake()
        let page = try await f.sync(after: "0", limit: 1000, wait: 0)
        #expect(!page.more)
        #expect(page.cursor == String(page.items.last!.seq))
        let conversations = page.items.compactMap { if case .conversation(_, let c) = $0 { c } else { nil } }
        #expect(Set(conversations.map(\.id)) == [FakeDemo.review, FakeDemo.trip, FakeDemo.vaccine, FakeDemo.inbox, FakeDemo.daily, FakeDemo.peanut])
        #expect(page.items.contains { if case .message(_, let m) = $0 { m.proactive } else { false } })
        #expect(page.freshness["secretary"]??.lastEvent != nil)

        let empty = try await f.sync(after: page.cursor, limit: 1000, wait: 0)
        #expect(empty.items.isEmpty && empty.cursor == page.cursor)

        await #expect(throws: SecretaryError.api(status: 409, code: "cursor_reset", detail: "游标比后台最新的还大。", turn: nil)) {
            try await f.sync(after: "999999", limit: 10, wait: 0)
        }
    }

    @Test func smallPagesKeepSameSeqTogether() async throws {
        let f = demoFake()
        var cursor = "0", all: [SyncItem] = [], more = true
        while more {
            let p = try await f.sync(after: cursor, limit: 1, wait: 0)
            all += p.items
            cursor = p.cursor
            more = p.more
        }
        #expect(all == (try await f.sync(after: "0", limit: 1000, wait: 0)).items)
    }

    @Test func oneTurnAndReplay() async throws {
        let f = demoFake()
        let request = SendRequest(conversationID: "c-new", messageID: "m1", text: "林晓雨要的预算表我改到哪了？")
        let events = try await collect(f.send(request))
        #expect(events.map(\.n) == Array(0..<events.count).map { $0 })

        guard case .accepted(1, let question, let created?) = events.first?.kind else { Issue.record("\(events)"); return }
        #expect(question.id == "m1" && question.seq != nil && created.title == "林晓雨要的预算表我改到哪了？")
        let stages = events.compactMap { if case .stage(let s, _) = $0.kind { s } else { nil } }
        #expect(stages == [.search, .pseudonymize, .cloud])
        let streamed = events.compactMap { if case .delta(let t) = $0.kind { t } else { nil } }.joined()
        guard case .done(let done) = events.last?.kind else { Issue.record("\(events)"); return }
        #expect(done.message.text == streamed)
        #expect(done.message.id == "c-new/1" && done.turn.status == .done)

        // 发给云端的只有代号，没有真名。
        let outgoing = try #require(done.outgoing).messages.map(\.content).joined()
        #expect(outgoing.contains("<人物1>") && !outgoing.contains("林晓雨"))

        // 同一个编号重发：从头回放；内容不同：冲突。
        #expect(try await collect(f.send(request)) == events)
        await #expect(throws: SecretaryError.api(status: 409, code: "id_conflict", detail: "编号用过，内容不同。", turn: nil)) {
            try await collect(f.send(SendRequest(conversationID: "c-new", messageID: "m1", text: "别的")))
        }

        // 同步里：提问、sent 版、done 版和回答（同一个 seq）。
        let page = try await f.sync(after: "0", limit: 1000, wait: 0)
        let mine = page.items.filter {
            switch $0 {
            case .message(_, let m): m.conversationID == "c-new"
            case .turn(_, let t): t.conversationID == "c-new"
            default: false
            }
        }
        #expect(mine.count == 4)
        #expect(mine[2].seq == mine[3].seq)
    }

    @Test func scriptedFailure() async throws {
        let events = try await collect(demoFake().send(SendRequest(conversationID: "c", messageID: "m", text: "这次会失败吗")))
        #expect(events.map(\.kind).dropFirst() == [.stage(.search, tMs: (events[1].kind.tMs)),
                                                   .error(code: "local_model", detail: "本地模型没有响应：连接超时（30 秒）")])
    }

    @Test func cancelResumeAndRunningConflict() async throws {
        let f = demoFake(.init(pace: .zero, deltaPace: .zero, holdAfter: 5))
        var original = f.send(SendRequest(conversationID: "c", messageID: "m", text: "问一句")).makeAsyncIterator()
        for n in 0...5 { #expect(try await original.next()?.n == n) }

        await #expect(throws: SecretaryError.api(status: 409, code: "turn_running", detail: "这个对话正在回答。", turn: 1)) {
            try await collect(f.send(SendRequest(conversationID: "c", messageID: "m2", text: "再问")))
        }

        // 另一条连接从第 3 个事件之后接着收。
        let resumed = f.events(in: "c", turn: 1, after: 3)
        try await f.cancel(in: "c", turn: 1)
        let rest = try await collect(resumed)
        #expect(rest.map(\.n) == [4, 5, 6])
        #expect(rest.last?.kind == .error(code: "cancelled", detail: "你停止了这一轮。"))
        #expect(try await original.next()?.kind == .error(code: "cancelled", detail: "你停止了这一轮。"))
        #expect(try await original.next() == nil)

        let detail = try await f.detail(in: "c", turn: 1)
        #expect(detail.turn.status == .failed && detail.turn.error == "cancelled")
    }

    /// 接口 3.9：替你定的事。按提醒、按主动消息、按对话这一轮筛；只看它自己定的；新的在前，翻页；跟着对话、备忘删。
    @Test func decisions() async throws {
        let f = demoFake()
        let pdf = try await f.decisions(DecisionQuery(reminderID: "rem-pdf")).decisions
        #expect(pdf.map(\.point) == ["time", "remind"] && pdf.map(\.basis) == [.said, .said])
        #expect(pdf[0].why == "你说“明天这个时候”" && pdf[0].chose.hasPrefix("定成 "))
        let fromMemo = try await f.decisions(DecisionQuery(messageID: "msg-memo")).decisions
        #expect(Set(fromMemo.compactMap(\.reminderID)) == ["rem-memo", "rem-weekly"])
        let heard = fromMemo.filter { $0.reminderID == "rem-memo" }
        #expect(heard.map(\.point) == ["time", "heard"] && heard[1].basis == .own && heard[1].memo?.atS == 3.5)
        let call = try await f.decisions(DecisionQuery(reminderID: "rem-call")).decisions
        #expect(call.map(\.point) == ["time", "followup"] && call.allSatisfy(\.isMine))

        let all = try await f.decisions(DecisionQuery())
        #expect(all.decisions.map(\.seq) == all.decisions.map(\.seq).sorted(by: >) && !all.more)
        let mine = try await f.decisions(DecisionQuery(mine: true)).decisions
        #expect(!mine.isEmpty && mine.allSatisfy(\.isMine) && mine.count < all.decisions.count)
        #expect(mine.contains { $0.point == "quiet" && $0.count == 5 })

        // 办的事一件一行、名字一共一行；点进去每一格，猜的在最前；每个名字一条。
        let errand = try #require(all.decisions.filter { $0.point == "errand" }.first)
        #expect(all.decisions.filter { $0.errandID != nil }.count == 1 && all.decisions.filter { ["names", "name"].contains($0.point) }.map(\.count) == [5])
        let its = try await f.decisions(DecisionQuery(errandID: errand.errandID))
        #expect(its.errand == errand.errand && its.decisions.filter { $0.point == "fill" }.count == errand.errand?.filled)
        #expect(its.decisions.prefix(2).allSatisfy { $0.basis == .own } && its.decisions.dropFirst(2).allSatisfy { $0.basis != .own })
        #expect(try await f.decisions(DecisionQuery(point: "name")).decisions.count == 5)
        // 演示办事从十二分钟前开始，周一刚过零点时可能属于上周。
        let fills = its.decisions.filter { $0.point == "fill" && $0.isMine }
        #expect(fills.count == 2)
        let thisWeek = fills.filter { $0.createdMs >= all.week.fromMs }
        #expect(all.week.mine["fill", default: 0] == thisWeek.count)
        let first = try await f.decisions(DecisionQuery(limit: 3))
        let next = try await f.decisions(DecisionQuery(limit: 3, before: first.decisions.last!.seq))
        #expect(first.more && first.decisions.count == 3 && next.decisions.first!.seq < first.decisions.last!.seq)

        // 问一句建了提醒：两条决定挂在这一轮上；答的过程里写着建了什么。
        await f.erase(conversation: FakeDemo.trip)
        #expect(try await f.decisions(DecisionQuery(reminderID: "rem-call")).decisions.isEmpty)
        await f.erase(memo: "5d0f8c2e-3b7a-4f1e-9c6d-8a2b4e6f1a3c")
        #expect(try await f.decisions(DecisionQuery(reminderID: "rem-memo")).decisions.isEmpty)
    }

    @Test func fillCountsAtWeekBoundary() throws {
        var cal = Calendar(identifier: .iso8601)
        cal.timeZone = .current
        let monday = try #require(cal.date(from: DateComponents(year: 2026, month: 12, day: 28)))
        let before = monday.addingTimeInterval(-1)
        let pastMidnight = monday.addingTimeInterval(180)
        let sameWeek = monday.addingTimeInterval(3600)
        let early = FakeWorld.demo(now: Int(pastMidnight.timeIntervalSince1970 * 1000), me: nil)
        #expect(early.week(now: before).mine["fill"] == 2)
        #expect(early.week(now: pastMidnight).mine["fill"] == nil)
        let later = FakeWorld.demo(now: Int(sameWeek.timeIntervalSince1970 * 1000), me: nil)
        #expect(later.week(now: sameWeek).mine["fill"] == 2)
    }

    @Test func turnDecisionsAndExplain() async throws {
        let f = demoFake()
        _ = try await collect(f.send(SendRequest(conversationID: "c", messageID: "m1", text: "明天提醒我给周明回电话")))
        let ds = try await f.decisions(DecisionQuery(conversationID: "c", turn: 1)).decisions
        #expect(ds.map(\.point) == ["time", "remind"] && ds[0].basis == .own && ds[0].why == "你说“明天”，没说几点，我定了上午 9:00")
        let detail = try await f.detail(in: "c", turn: 1)
        #expect(detail.explain.map(\.title) == ["查资料", "整理", "换代号", "提醒"])
        #expect(detail.explain[3].lines.contains { $0.hasPrefix("建了提醒：") })
    }

    @Test func revokedDeviceIsRejected() async throws {
        let f = demoFake()
        await f.revoke("dev_test0000000000")
        await #expect(throws: SecretaryError.rejected) { try await f.sync(after: "0", limit: 10, wait: 0) }
    }
}

extension TurnEvent.Kind {
    /// 测试用：阶段事件的时间。
    var tMs: Int {
        if case .stage(_, let t) = self { t } else { 0 }
    }
}
