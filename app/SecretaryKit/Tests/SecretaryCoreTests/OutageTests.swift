import Foundation
import Testing
@testable import SecretaryCore

/// 后台的毛病（`job_failed`，接口 3.1 的 `fixed_ms`）和第一次同步：好了的那一条留在原来的位置、不算未读、不弹通知；
/// 配对以前的消息不弹通知、不算未读。
@MainActor
struct OutageTests {
    /// 按给定的几页同步；哪一页是错误就在那里断。
    final class Pages: @unchecked Sendable {
        var list: [Result<SyncPage, SecretaryError>]
        var asked: [(after: String, wait: Int)] = []
        init(_ list: [Result<SyncPage, SecretaryError>]) { self.list = list }

        func next(_ after: String, _ wait: Int) throws -> SyncPage {
            asked.append((after, wait))
            return try list.removeFirst().get()
        }
    }

    func model(_ pages: Pages) throws -> (AppModel, () -> [String]) {
        let m = try AppModel(client: StubClient(pages: pages.next), device: me, store: nil, pairing: nil)
        return (m, arrivals(m))
    }

    /// 弹了哪几条（正文）。
    func arrivals(_ m: AppModel) -> () -> [String] {
        final class Box { var texts: [String] = [] }
        let box = Box()
        m.onArrival = { message, _ in box.texts.append(message.text) }
        return { box.texts }
    }

    func note(_ id: String, _ seq: Int, _ text: String, fixed: Int? = nil) -> SyncItem {
        .message(seq: seq, Message(id: id, conversationID: "c", seq: seq, role: .assistant, proactive: true, text: text,
                                   createdMs: 1, deviceID: nil, turn: nil, reason: "job_failed", fixedMs: fixed))
    }

    func page(_ items: [SyncItem], _ cursor: Int, more: Bool = false) -> Result<SyncPage, SecretaryError> {
        .success(SyncPage(items: items, cursor: String(cursor), more: more, freshness: [:]))
    }

    /// 第一次同步：以前的都不弹通知、不算未读。之后来的才弹。
    @Test func firstSyncIsSilent() async throws {
        let f = demoFake()
        let m = try AppModel(client: f, device: me, store: nil, pairing: nil)
        let arrived = arrivals(m)
        try await m.syncOnce(wait: 0)
        #expect(arrived() == [])
        #expect(m.conversations.allSatisfy { m.cache.unread(in: $0.id) == 0 })
        await f.postProactive(in: FakeDemo.trip, text: "周明回邮件了")
        try await m.syncOnce(wait: 0)
        #expect(arrived() == ["周明回邮件了"] && m.cache.unread(in: FakeDemo.trip) == 1)
    }

    /// 第一次同步取到一半断了：接着取的还是以前的，也不弹、不算未读。
    @Test func firstSyncCutHalfway() async throws {
        let pages = Pages([page([note("a", 1, "一")], 1, more: true), .failure(.macUnreachable),
                           page([note("b", 2, "二")], 2), page([note("d", 3, "三")], 3)])
        let (m, arrived) = try model(pages)
        await #expect(throws: SecretaryError.macUnreachable) { try await m.syncOnce(wait: 50) }
        try await m.syncOnce(wait: 50)
        #expect(arrived() == [] && m.cache.unread(in: "c") == 0)
        try await m.syncOnce(wait: 50)
        #expect(arrived() == ["三"] && m.cache.unread(in: "c") == 1)
        #expect(pages.asked.map(\.wait) == [0, 0, 0, 50])
    }

    /// 离线的时候断过又好了：一次同步里先来断着的那一版、后来（可以在下一页）好了的那一版，不弹。没好的照弹，弹最后的样子。
    @Test func fixedWhileAwayIsNotAnnounced() async throws {
        let (m, arrived) = try model(Pages([
            page([], 1), page([note("a", 2, "甲断着"), note("b", 3, "乙断着")], 3, more: true),
            page([note("a", 4, "甲好了", fixed: 9), note("b", 5, "乙还断着")], 5)]))
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        #expect(arrived() == ["乙还断着"] && m.cache.unread(in: "c") == 1)
    }

    /// 好了：同一条换成好了的，留在原来的位置，时刻不变，不算未读，不弹。同一天又断：还在那里，算未读，不弹。
    @Test func aFixedOneStaysInPlace() async throws {
        let f = demoFake()
        let m = try AppModel(client: f, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        await f.postProactive(in: FakeDemo.inbox, text: "快递到了")
        try await m.syncOnce(wait: 0)
        m.open(FakeDemo.inbox)
        m.close(FakeDemo.inbox)
        let arrived = arrivals(m)
        let before = m.messages(in: FakeDemo.inbox)
        let was = try #require(before.first { $0.id == "msg-job-failed" })
        #expect(was.fixedMs == nil && was.text.contains("起连不上"))

        await f.outage(from: was.createdMs - 1000, until: Clock.nowMs)
        try await m.syncOnce(wait: 0)
        var after = m.messages(in: FakeDemo.inbox)
        #expect(after.map(\.id) == before.map(\.id))
        let fixed = after.first { $0.id == was.id }!
        #expect(fixed.fixedMs != nil && fixed.text.hasSuffix("连不上，现在好了。") && fixed.createdMs == was.createdMs && fixed.seq! > was.seq!)
        #expect(m.cache.unread(in: FakeDemo.inbox) == 0)

        await f.outage(from: Clock.nowMs, until: nil)
        await f.postProactive(in: FakeDemo.inbox, text: "又一条")
        try await m.syncOnce(wait: 0)
        after = m.messages(in: FakeDemo.inbox)
        #expect(after.map(\.id).dropLast() == before.map(\.id)[...] && after.last?.text == "又一条")
        #expect(m.cache.unread(in: FakeDemo.inbox) == 2 && arrived() == ["又一条"])
        // 正看着的对话：新的一版也算看过了。
        m.open(FakeDemo.inbox)
        await f.outage(from: Clock.nowMs, until: nil)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.unread(in: FakeDemo.inbox) == 0)
    }

    /// 配对以前攒下的 14 条：第一次同步以后是一行，说的是同一次的只算一次；不弹、不算未读，先后不变。
    @Test func fourteenOldOnesAreOneRow() async throws {
        var options = FakeSecretaryClient.Options.instant
        options.oldOutages = true
        let store = try tempStore()
        let m = try AppModel(client: demoFake(options), device: me, store: store, pairing: nil)
        let arrived = arrivals(m)
        try await m.syncOnce(wait: 0)
        let messages = m.messages(in: FakeDemo.inbox)
        #expect(messages.map(\.id) == (0..<14).map { "old-\($0)" } && messages.allSatisfy { $0.fixedMs != nil })
        #expect(ChatRow.rows(messages) == [.fixed([messages[0]] + messages[11...])])
        #expect(ChatRow.rows(Array(messages[..<11])) == [.message(messages[0])])
        #expect(arrived() == [] && m.cache.unread(in: FakeDemo.inbox) == 0)
        // 位置跟着缓存存下来。
        #expect(store.loadCache() == m.cache)
    }

    /// 只收连着的、都好了的；单独一条不收，断着的、别的消息隔开。
    @Test func rowsGroupOnlyNeighbours() {
        func m(_ id: String, fixed: Bool) -> Message {
            Message(id: id, conversationID: "c", seq: 1, role: .assistant, proactive: true, text: id, createdMs: 1, deviceID: nil,
                    turn: nil, reason: "job_failed", fixedMs: fixed ? 9 : nil)
        }
        let list = [m("a", fixed: true), m("b", fixed: false), m("c", fixed: true), m("d", fixed: true), m("e", fixed: true), m("f", fixed: false)]
        #expect(ChatRow.rows(list) == [.message(list[0]), .message(list[1]), .fixed(Array(list[2...4])), .message(list[5])])
        #expect(ChatRow.rows(list).map(\.id) == ["a", "b", "fixed/c", "f"])
    }

    /// 后台给的样子（接口 3.1）。
    @Test func decodes() throws {
        let m = try JSONDecoder().decode(Message.self, from: Data("""
        {"id":"m","conversation_id":"c","seq":7,"role":"assistant","proactive":true,"text":"现在好了。","created_ms":1,"device_id":null,
         "turn":null,"reason":"job_failed","reminder_id":null,"memo":null,"learn_id":null,"fixed_ms":1797000000000}
        """.utf8))
        #expect(m.fixedMs == 1_797_000_000_000 && m.place == nil)
    }
}
