import Foundation
import Testing
@testable import SecretaryCore

/// 秘书记下的事（接口 3.10）：同步里的 `memory` 条目、撤销、跟着删除通知删。编的数据。
@MainActor
struct MemoryTests {
    @Test func decodesMergesAndErases() throws {
        let json = #"""
            {"seq":40,"type":"memory","memory":{"id":"f12","kind":"fact","line":"妈妈叫王芳","status":"active",
             "replaced_by":null,"removed_by":null,"origin":"said","conversation_id":"c1","turn":2,"created_ms":5,
             "changed_ms":5}}
            """#
        let item = try JSONDecoder().decode(SyncItem.self, from: Data(json.utf8))
        guard case .memory(40, let e) = item else { Issue.record("\(item)"); return }
        #expect(e.kind == .fact && e.label == "关于你" && e.statusText == nil && e.turn == 2)

        var c = Cache()
        c.apply(item)
        var removed = e
        removed.status = .removed
        removed.removedBy = "undo"
        c.apply(.memory(seq: 39, removed))                   // 旧的不覆盖新的
        #expect(c.memory["f12"]?.status == .active)
        c.apply(.memory(seq: 41, removed))
        #expect(c.memory["f12"]?.statusText == "已撤销")
        let habit = MemoryEntry(id: "h3", kind: .habit, line: "邮件都用英文回", conversationID: "c1", turn: 2, createdMs: 6)
        c.apply(.memory(seq: 42, habit))
        #expect(c.memory(of: TurnKey(conversationID: "c1", turn: 2)).map(\.id) == ["f12", "h3"])
        #expect(c.memory(of: TurnKey(conversationID: "c1", turn: 1)).isEmpty)

        c.erase(Erased(memory: ["f12"]))
        #expect(c.memory.keys.sorted() == ["h3"])
        c.eraseTurn(TurnKey(conversationID: "c1", turn: 2))      // 那一轮删了：在那一轮记下的跟着删
        #expect(c.memory.isEmpty)
        c.apply(.memory(seq: 43, habit))
        c.eraseConversation("c1")
        #expect(c.memory.isEmpty)

        let d = try JSONDecoder().decode(Decision.self, from: Data(#"""
            {"id":"d1","seq":9,"created_ms":1,"point":"remember","chose":"记下了（关于你）：妈妈叫王芳","basis":"said",
             "why":"你 14:20 说的那句话里告诉我的","by":"model","model":null,"prompt":"remember-2","conversation_id":"c1",
             "turn":2,"reminder_id":null,"message_id":null,"memo":null,"check_id":null,"memory_id":"f12","refs":[],
             "detail":{},"count":1,"corrections":[]}
            """#.utf8))
        #expect(d.memoryID == "f12" && d.basis == .said)
    }

    func model() throws -> (AppModel, FakeSecretaryClient) {
        let fake = FakeSecretaryClient.demo(device: me, deviceID: "dev_3fa109bc77de0a1b",
                                            options: .init(pace: .milliseconds(5), deltaPace: .zero))
        return (try AppModel(client: fake, device: me, store: nil, pairing: nil), fake)
    }

    /// 说了一件要记的事：那一轮下面有“记下了”，“它替你定的”里有一条；撤销：标成不用了，再点一次原样；
    /// 对话被删：本机那一份跟着删，再撤销说“已经彻底删了”。
    @Test func rememberUndoAndErase() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        let demo = m.cache.memory(of: TurnKey(conversationID: FakeDemo.trip, turn: 3))
        #expect(demo.map(\.line) == ["工作邮件都用英文回"] && demo[0].kind == .habit)
        #expect(m.cache.memory(of: TurnKey(conversationID: FakeDemo.trip, turn: 2)).map(\.statusText) == ["已撤销"])
        #expect(m.cache.corrections(of: TurnKey(conversationID: FakeDemo.trip, turn: 3)).map(\.line) == ["撤销了记下的「邮件都用英文回」"])

        m.send("记住，我妈叫王芳", in: "c-mom")
        await eventually { m.live["c-mom"] == nil }
        try await m.syncOnce(wait: 0)
        let key = TurnKey(conversationID: "c-mom", turn: 1)
        let e = try #require(m.cache.memory(of: key).first)
        #expect(e.id == "f1" && e.line == "妈妈叫王芳" && e.kind == .fact && e.status == .active)
        let ds = try await fake.decisions(DecisionQuery(conversationID: "c-mom", turn: 1)).decisions
        #expect(ds.map(\.point) == ["remember"] && ds[0].memoryID == "f1" && ds[0].basis == .said)

        try await m.undo(e)
        #expect(m.cache.memory["f1"]?.status == .removed && m.cache.memory["f1"]?.statusText == "已撤销")
        try await m.undo(m.cache.memory["f1"]!)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.memory["f1"]?.removedBy == "undo")

        await fake.erase(conversation: "c-mom")
        try await m.syncOnce(wait: 0)
        #expect(m.cache.memory["f1"] == nil)
        await #expect(throws: SecretaryError.erased("这一条")) { try await m.undo(e) }
    }
}
