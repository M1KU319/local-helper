import Foundation
import Testing
@testable import SecretaryCore

/// 秘书记下的事（接口 3.10）：同步里的 `memory` 条目、撤销、跟着删除通知删。编的数据。
@MainActor
struct MemoryTests {
    @Test func delegatedMemoryKeepsItsAttribution() throws {
        let bytes = Data(#"""
            {"seq":3,"type":"memory","memory":{"id":"f1","kind":"fact","line":"合成样例",
              "status":"active","origin":"tool","conversation_id":null,"turn":null,
              "created_ms":5,"changed_ms":5}}
            """#.utf8)
        let item = try JSONDecoder().decode(SyncItem.self, from: bytes)
        var cache = Cache()
        cache.apply(item)
        #expect(cache.memory["f1"]?.originText == "本机授权工具记录的")
        #expect(cache.memory["f1"]?.turn == nil)
    }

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
        #expect(c.memory.isEmpty)                                // 删了的那一轮里的，再来也不收
        var later = habit
        later.turn = 3
        c.apply(.memory(seq: 44, later))
        #expect(c.memory.count == 1)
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
        return (AppModel(client: fake, device: me, store: nil, pairing: nil), fake)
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
        #expect(e.line == "妈妈叫王芳" && e.kind == .fact && e.status == .active)
        let ds = try await fake.decisions(DecisionQuery(conversationID: "c-mom", turn: 1)).decisions
        #expect(ds.map(\.point) == ["remember"] && ds[0].memoryID == e.id && ds[0].basis == .said)

        try await m.undo(e)
        #expect(m.cache.memory[e.id]?.status == .removed && m.cache.memory[e.id]?.statusText == "已撤销")
        try await m.undo(m.cache.memory[e.id]!)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.memory[e.id]?.removedBy == "undo")

        await fake.erase(conversation: "c-mom")
        try await m.syncOnce(wait: 0)
        #expect(m.cache.memory[e.id] == nil)
        await #expect(throws: SecretaryError.erased("这一条")) { try await m.undo(e) }
    }

    /// “记住的事”那一页：在用的每一条，两类都有；改一句、去掉、撤回、加一条都当场换在原处；对话里又记下一条，同步到了就该重取。
    @Test func thePageEditsDropsPutsBackAndAdds() async throws {
        let (m, fake) = try model()
        #expect(m.memory == nil)
        try await m.syncOnce(wait: 0)
        try await m.loadMemory()
        #expect(m.memory!.map(\.id) == ["f1", "f2", "f3", "f4", "f5", "h3", "h4", "h2"])      // 撤销了的 h1 不在
        #expect(m.memory!.map(\.originText) == ["你改的", "你说的", "你写的", "你写的", "你写的", "学来的", "你写的", "你说的"])

        let e = m.memory![1], news = m.memoryNews
        try await m.rewrite(e, "对花生和腰果过敏")
        #expect(m.memory![1].line == "对花生和腰果过敏" && m.memory![1].origin == "edited")
        #expect(m.cache.memory["f2"]?.line == "对花生和腰果过敏")                              // 说它的那一轮下面也是新的
        let d = try await fake.decisions(DecisionQuery(memoryID: "f2")).decisions
        #expect(d.count == 1 && d[0].corrections.map(\.line) == ["你改了：在 App 里把「\(e.line)」改成「对花生和腰果过敏」"])

        try await m.drop(m.memory![1])
        #expect(m.memory![1].status == .removed && m.memory![1].statusText == "已去掉")
        try await m.syncOnce(wait: 0)
        #expect(m.memoryNews == news + 1)                                                    // 说过的那条变了：同步带来
        try await m.loadMemory(keepDropped: true)
        #expect(m.memory!.map(\.id) == ["f1", "f2", "f3", "f4", "f5", "h3", "h4", "h2"])      // 还在原处，好撤回
        try await m.putBack(m.memory![1])
        #expect(m.memory![1].status == .active && m.memory![1].line == "对花生和腰果过敏")

        let id = try await m.remember(.habit, "周末不谈工作")
        #expect(id == "h5" && m.memory!.last?.id == "h5" && m.memory!.last?.origin == "written")
        #expect(try await m.remember(.habit, "周末不谈工作") == "h5" && m.memory!.count == 9)
        await #expect(throws: SecretaryError.api(status: 409, code: "duplicate", detail: "已经记着一样的一句了", turn: nil)) {
            try await m.rewrite(m.memory![5], "周末不谈工作")
        }
        try await m.drop(m.memory!.last!)
        try await m.loadMemory()                                                             // 重新进这一页：去掉的不留
        #expect(m.memory!.map(\.id) == ["f1", "f2", "f3", "f4", "f5", "h3", "h4", "h2"])

        m.send("记住，我妈叫赵敏", in: "c-mom")
        await eventually { m.live["c-mom"] == nil }
        let before = m.memoryNews
        try await m.syncOnce(wait: 0)
        #expect(m.memoryNews == before + 1)
        try await m.loadMemory(keepDropped: true)
        #expect(m.memory!.contains { $0.line == "妈妈叫赵敏" })
        await fake.erase(conversation: "c-mom")
        let gone = m.memory!.first { $0.line == "妈妈叫赵敏" }!
        await #expect(throws: SecretaryError.erased("这一条")) { try await m.rewrite(gone, "x") }
        #expect(!m.memory!.contains { $0.id == gone.id })

        m.send("记住，我妈叫李梅", in: "c-again")
        await eventually { m.live["c-again"] == nil }
        try await m.syncOnce(wait: 0)
        try await m.loadMemory(keepDropped: true)
        let again = m.memory!.first { $0.line == "妈妈叫李梅" }!
        try await m.drop(again)
        await fake.erase(conversation: "c-again")                                             // 刚去掉、还划着，又彻底删了
        try await m.syncOnce(wait: 0)
        try await m.loadMemory(keepDropped: true)
        #expect(!m.memory!.contains { $0.id == again.id })
    }

    /// 页停在旧的一句上：改、去掉、撤回、撤销都不写，带回现在的那一句，页上换成它；照现在的再点一次就成。
    @Test func aStalePageNeverWritesOverAChange() async throws {
        let (m, fake) = try model()
        try await m.syncOnce(wait: 0)
        try await m.loadMemory()
        let old = m.memory![1]
        var now = try await fake.rewrite(memory: old.id, "对花生和腰果过敏", seen: old.line)                 // 在 Mac 的文件里改的
        await #expect(throws: SecretaryError.memoryChanged(now)) { try await m.rewrite(old, "对花生不过敏了") }
        #expect(m.memory![1] == now && m.cache.memory[old.id]?.line == now.line)
        await #expect(throws: SecretaryError.memoryChanged(now)) { try await m.drop(old) }
        await #expect(throws: SecretaryError.memoryChanged(now)) { try await m.undo(old) }
        #expect(try await fake.memory().memory[1] == now)
        #expect(SecretaryError.memoryChanged(now).message.contains("「对花生和腰果过敏」"))

        try await m.rewrite(old, now.line)                                                                  // 已经是要改成的样子
        try await m.rewrite(m.memory![1], "只对花生过敏")
        #expect(m.memory![1].line == "只对花生过敏")
        try await m.drop(m.memory![1])
        let gone = m.memory![1]
        now = try await fake.rewrite(memory: old.id, "对虾过敏", seen: gone.line)
        await #expect(throws: SecretaryError.memoryChanged(now)) { try await m.putBack(gone) }
        #expect(m.memory![1] == now && now.status == .active)
    }

    /// 刚去掉的几条留在原来的位置：跟在原来排在它前面、还在的那条后面；前面没有的放在这一类的最前。
    @Test func droppedOnesStayWhereTheyWere() {
        func e(_ id: String, _ section: String? = nil, dropped: Bool = false) -> MemoryEntry {
            MemoryEntry(id: id, kind: id.hasPrefix("f") ? .fact : .habit, line: id, section: section, status: dropped ? .removed : .active,
                        removedBy: dropped ? "app" : nil, conversationID: nil, turn: nil, createdMs: 1)
        }
        let old = [e("f1", "健康", dropped: true), e("f2", "健康"), e("f3", "健康", dropped: true), e("f4", "健康", dropped: true),
                   e("f5", "其他", dropped: true), e("h1"), e("h2", dropped: true)]
        let new = [e("f2", "健康"), e("f6", "健康"), e("h1"), e("h3")]
        #expect(AppModel.keeping(old, in: new).map(\.id) == ["f1", "f2", "f3", "f4", "f5", "f6", "h1", "h2", "h3"])
        #expect(AppModel.keeping(old, in: [e("h2")]).map(\.id) == ["f1", "f3", "f4", "f5", "h2"])     // 在别处写回来了：用新的
        #expect(AppModel.keeping([], in: new) == new)
    }
}
