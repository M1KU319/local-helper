import Foundation
import Testing
@testable import SecretaryCore

/// 删过的编号：放一份给通知扩展；换了一本总账以后靠什么拦。数据是编的。
@MainActor
struct ErasedLatelyTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func question(_ id: String, _ turn: Int) -> Message {
        Message(id: id, conversationID: c, seq: turn * 10, role: .user, proactive: false, text: "问\(turn)", createdMs: turn * 10, deviceID: nil, turn: turn)
    }

    func answer(_ turn: Int) -> Message {
        Message(id: "\(c)/\(turn)", conversationID: c, seq: turn * 10 + 1, role: .assistant, proactive: false, text: "答\(turn)",
                createdMs: turn * 10 + 1, deviceID: nil, turn: turn)
    }

    func items(_ turn: Int, asked id: String) -> [SyncItem] {
        [.message(seq: turn * 10, question(id, turn)),
         .turn(seq: turn * 10 + 1, Turn(conversationID: c, turn: turn, questionMessageID: id, answerMessageID: "\(c)/\(turn)", status: .done,
                                        error: nil, startedMs: 1, endedMs: 2, model: "m")),
         .message(seq: turn * 10 + 1, answer(turn))]
    }

    func erased(_ e: Erased) -> SyncPage { SyncPage(items: [.erased(seq: 90, e)], cursor: "90", more: false, freshness: [:]) }

    // MARK: 给通知扩展的一份

    /// 删了就放过去：消息、对话的编号，别的不放。放不成的，下次存盘再放；没变的不重放。
    @Test func erasedIDsAreSharedUntilTheyArrive() async throws {
        let client = HeldClient([SyncPage(items: items(1, asked: "q1") + items(2, asked: "q2"), cursor: "50", more: false, freshness: [:])])
        let m = AppModel(client: client, device: me, store: tempStore(), pairing: .made)
        var shared: [Set<String>] = [], broken = true
        m.shareErased = { ids in
            if broken { throw SecretaryError.backendDown }
            shared.append(ids)
        }
        try await m.syncOnce(wait: 0)
        client.add(erased(Erased(reminders: ["r1"], turns: [TurnKey(conversationID: c, turn: 1)])))
        try await m.syncOnce(wait: 0)
        #expect(shared == [])
        broken = false
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        #expect(shared == [["q1", "\(c)/1"]])

        client.add(erased(Erased(conversations: [c])))
        try await m.syncOnce(wait: 0)
        #expect(shared.last == ["q1", "\(c)/1", c])
        // 忘掉配对：清空。
        try await m.forgetPairing()
        #expect(shared.last == [])
    }

    /// App 重开以后照样放过去；满 30 天的不放；钥匙、存的内容读不出来时不拿空的盖掉。
    @Test func sharedAgainAfterARestart() async throws {
        let store = tempStore()
        var cache = Cache()
        cache.erase(Erased(messages: ["m1"]))
        #expect(cache.erasedLately(now: Clock.nowMs + 29 * 86_400_000) == ["m1"])
        #expect(cache.erasedLately(now: Clock.nowMs + 31 * 86_400_000) == [])
        try store.save(cache)

        func shares(_ keys: KeysProblem?) -> [Set<String>] {
            let m = AppModel(client: HeldClient(), device: me, store: store, pairing: keys == nil ? .made : nil, keysProblem: keys)
            var shared: [Set<String>] = []
            m.shareErased = { shared.append($0) }
            m.setNotifications(true)
            m.setNotifications(false)
            return shared
        }
        #expect(shares(nil) == [["m1"]])
        #expect(shares(.locked) == [["m1"]])
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: store.directory.appending(path: "cache.json").path)
        #expect(shares(nil) == [])
    }

    // MARK: 换了一本总账

    /// 删过第 1 轮，Mac 换回旧库：新问的第 1 轮照常看得见；删掉的那一轮再来，靠提问的编号拦住，回答也不出来。
    @Test func turnNumbersOfANewLibraryAreNotErased() {
        var cache = Cache()
        for item in items(1, asked: "q-old") { cache.apply(item) }
        cache.erase(Erased(turns: [TurnKey(conversationID: c, turn: 1)]))
        #expect(cache.messages[c]?.isEmpty != false)

        var fresh = cache
        fresh.startOver(keepingUndelivered: true, owner: nil)
        for item in items(1, asked: "q-new") { fresh.apply(item) }
        #expect(fresh.messages[c]?.map(\.text) == ["问1", "答1"] && fresh.turns.count == 1)

        var restored = cache
        restored.startOver(keepingUndelivered: true, owner: nil)
        for item in items(1, asked: "q-old") + items(2, asked: "q2") { restored.apply(item) }
        #expect(restored.messages[c]?.map(\.text) == ["问2", "答2"] && restored.turns.count == 1)
    }

    // MARK: 认不出的时区

    /// Mac 说的时区名这台设备认不出：照样排，不崩。
    @Test func anUnknownTimeZoneDoesNotCrash() {
        var cache = Cache()
        for (id, tz) in [("a", "Mars/Olympus"), ("b", "Europe/London")] {
            cache.apply(.reminder(seq: 1, Reminder(id: id, conversationID: c, text: "量血压", dueMs: 1, tz: tz, status: .active, createdMs: 0,
                                                   turn: 1, repeats: .init(text: "每天 08:00", rule: "FREQ=DAILY"))))
        }
        #expect(cache.reminders(of: TurnKey(conversationID: c, turn: 1)).count == 2)
    }
}
