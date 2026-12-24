import Foundation
import Testing
@testable import SecretaryCore

/// 发不发云端（接口 3.13）。数据是编的。
@MainActor
struct ConsentTests {
    func decode(_ send: String?) throws -> Consent {
        let field = send.map { #""send":\#($0),"# } ?? ""
        return try JSONDecoder().decode(Consent.self, from: Data(#"{"topic":"health","name":"健康",\#(field)"changed_ms":null,"why":null}"#.utf8))
    }

    /// 正好是 true 才算可以发，正好是 false 才算不发；别的写法、没写，都是先问我。
    @Test func onlyAnExactTrueMeansSend() throws {
        #expect(try decode("true").choice == .send)
        #expect(try decode("false").choice == .stay)
        for odd in ["null", "1", "0", #""true""#, #""yes""#, #""always""#, "{}", #"{"send":true}"#, "[true]", nil] {
            #expect(try decode(odd).choice == .ask, "\(odd ?? "没写")")
        }
    }

    /// 先问我写成 null，不是不写。
    @Test func changesAreSpelledOut() throws {
        func body(_ c: Consent.Choice) throws -> String { String(decoding: try JSONEncoder().encode(ConsentChange(c)), as: UTF8.self) }
        #expect(try body(.send) == #"{"send":true}"#)
        #expect(try body(.stay) == #"{"send":false}"#)
        #expect(try body(.ask) == #"{"send":null}"#)
    }

    func model(_ fake: FakeSecretaryClient) async throws -> AppModel {
        let m = AppModel(client: fake, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        return m
    }

    /// 五类都在；改一类只动这一类；别的设备改的、卡片上点的，同步一到就要重新取。
    @Test func thePage() async throws {
        let fake = demoFake()
        let m = try await model(fake)
        try await m.loadConsents()
        #expect(m.consents?.map(\.topic) == ["health", "money", "status", "legal", "belief"])
        let before = try #require(m.consents)
        try await m.choose(.stay, for: "legal")
        #expect(m.consents?.first { $0.topic == "legal" }?.choice == .stay && m.choosing.isEmpty)
        #expect(m.consents?.filter { $0.topic != "legal" } == before.filter { $0.topic != "legal" })

        let news = m.consentNews
        _ = try await fake.choose(.send, consent: "money")
        try await m.syncOnce(wait: 0)
        #expect(m.consentNews > news)
        try await m.loadConsents()
        #expect(m.consents?.first { $0.topic == "money" }?.choice == .send)
    }

    /// 卡片上点“这类不发”：没有习惯编号照样显示答了什么，那一页上这一类跟着变。
    @Test func theCard() async throws {
        let fake = demoFake()
        let m = try await model(fake)
        await fake.ask(cloud: ["健康", "钱"], id: "learn-cloud")
        try await m.syncOnce(wait: 0)
        let learn = try #require(m.cache.learns["learn-cloud"])
        try await m.answer(learn, .never(seen: learn.line))
        let answered = try #require(m.cache.learns["learn-cloud"])
        #expect(answered.habitID == nil && answered.answerText == "定下了：健康、钱的事不发给云端，只在本机答。在“发不发云端”里能改")
        try await m.loadConsents()
        #expect(m.consents?.filter { $0.choice == .stay }.map(\.topic).starts(with: ["health", "money"]) == true)
    }

    /// 屏幕上的卡片只问「钱」，Mac 上已经改成「健康、钱」一起问：点哪一样都不算，那一问和那条消息都换成现在的，授权不动；
    /// 看着新的那张再点才算数。
    @Test(arguments: [Learn.Status.once, .always, .never]) func aCardThatHasChanged(_ how: Learn.Status) async throws {
        func tap(_ l: Learn) -> LearnAnswer { how == .once ? .once(seen: l.line) : how == .always ? .always(seen: l.line) : .never(seen: l.line) }
        let fake = demoFake()
        let m = try await model(fake)
        await fake.ask(cloud: ["钱"], id: "learn-cloud")
        try await m.syncOnce(wait: 0)
        let old = try #require(m.cache.learns["learn-cloud"])
        #expect(old.asks == "这次问的是：钱")
        await fake.ask(cloud: ["健康", "钱"], id: "learn-cloud")
        let before = try await fake.consents()

        do {
            try await m.answer(old, tap(old))
            Issue.record("该说这张卡片换过了")
        } catch let error as SecretaryError {
            #expect(error.message == "这张卡片刚换过：现在问的是健康、钱。看一眼再点。")
        }
        let now = try #require(m.cache.learns["learn-cloud"])
        #expect(now.asks == "这次问的是：健康、钱" && now.status == .asked)
        #expect(m.messages(in: FakeDemo.inbox).first { $0.learnID == "learn-cloud" }?.text.contains("健康、钱") == true)
        #expect(try await fake.consents() == before)

        try await m.answer(now, tap(now))
        #expect(m.cache.learns["learn-cloud"]?.status == how)
        let choice = try await fake.consents().filter { ["health", "money"].contains($0.topic) }.map(\.choice)
        #expect(choice == (how == .once ? before.filter { ["health", "money"].contains($0.topic) }.map(\.choice) : how == .always ? [.send, .send] : [.stay, .stay]))
    }

    /// 等回答的时候，同步带来了更新的卡片（别的设备已经点了）：以同步的为准，不拿晚到的回答盖它。
    @Test func aLateAnswerDoesNotBringTheOldCardBack() async throws {
        func card(_ line: String, _ status: Learn.Status = .asked) -> Learn { Learn(id: "l1", about: .cloud, line: line, status: status, messageID: "p1", createdMs: 1) }
        func said(_ text: String, seq: Int) -> Message {
            Message(id: "p1", conversationID: "inbox", seq: seq, role: .assistant, proactive: true, text: text, createdMs: 1, deviceID: nil, turn: nil,
                    reason: "cloud", learnID: "l1")
        }
        let client = HeldClient([SyncPage(items: [.learn(seq: 5, card("钱")), .message(seq: 4, said("问钱", seq: 4))], cursor: "5", more: false, freshness: [:])],
                                .init(learn: card("健康、钱"), card: said("问健康、钱", seq: 8)))
        let m = AppModel(client: client, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        let tapping = Task { try await m.answer(card("钱"), .always(seen: "钱")) }
        await client.gate.arrived()
        client.add(SyncPage(items: [.message(seq: 12, said("问健康、钱", seq: 12)), .learn(seq: 13, card("健康、钱", .once))], cursor: "13", more: false, freshness: [:]))
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        await #expect(throws: SecretaryError.cardChanged(card("健康、钱"), said("问健康、钱", seq: 8))) { try await tapping.value }
        #expect(m.cache.learns["l1"]?.status == .once && m.messages(in: "inbox").map(\.seq) == [12])
    }

    func consent(_ choice: Consent.Choice, why: String? = nil) -> Consent {
        Consent(topic: "health", name: "健康", choice: choice, changedMs: 1, why: why)
    }

    /// 取的时候变了：先回来的那份不算，再取一次。
    @Test func aStalePageIsFetchedAgain() async throws {
        let client = HeldClient([], .init(consents: [[consent(.send)], [consent(.ask)]]))
        let m = AppModel(client: client, device: me, store: nil, pairing: nil)
        let late = Task { try await m.loadConsents() }
        await client.gate.arrived()
        client.add(SyncPage(items: [.consent(seq: 5)], cursor: "5", more: false, freshness: [:]))
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        try await late.value
        #expect(m.consents == [consent(.ask)])
    }

    /// 同一类点得很快：前一下没等到回答，后一下不送（不然先点的可能后到）。
    @Test func oneChangeAtATime() async throws {
        let client = HeldClient([], .init(consents: [[consent(.ask)]], consent: consent(.stay)))
        let m = AppModel(client: client, device: me, store: nil, pairing: nil)
        let first = Task { try await m.choose(.stay, for: "health") }
        await client.gate.arrived()
        #expect(m.choosing == ["health"])
        try await m.choose(.send, for: "health")        // 马上回来，什么都没送
        #expect(m.choosing == ["health"])
        await client.gate.open()
        try await first.value
        #expect(m.choosing.isEmpty)
    }

    /// 取不到：不拿上一次的当现在的。
    @Test func unreachableShowsNothing() async throws {
        let fake = demoFake()
        let m = try await model(fake)
        try await m.loadConsents()
        #expect(m.consents != nil)
        await fake.setOffline(true)
        await #expect(throws: (any Error).self) { try await m.loadConsents() }
        #expect(m.consents == nil)
    }

    /// “为什么”里可能引着你写的一句：那一句彻底删了，这一页上的、在路上的都不留它。
    @Test func erasedWordsLeaveTheWhy() async throws {
        let secret = consent(.ask, why: "你写了「秘密的事」，所以先停了")
        let client = HeldClient([], .init(consents: [[secret], [secret], [consent(.ask)]], consent: secret))
        let m = AppModel(client: client, device: me, store: nil, pairing: nil)
        let notice = SyncPage(items: [.erased(seq: 9, Erased(memory: ["f7"]))], cursor: "9", more: false, freshness: [:])
        let changing = Task { try await m.choose(.ask, for: "health") }
        await client.gate.arrived()
        client.add(notice)
        try await m.syncOnce(wait: 0)
        await client.gate.open()
        try await changing.value
        try await m.loadConsents()
        #expect(m.consents == [secret])
        client.add(SyncPage(items: [.erased(seq: 10, Erased(memory: ["f8"]))], cursor: "10", more: false, freshness: [:]))
        let news = m.consentNews
        try await m.syncOnce(wait: 0)
        #expect(m.consents == [consent(.ask)] && m.consentNews > news)
    }
}
