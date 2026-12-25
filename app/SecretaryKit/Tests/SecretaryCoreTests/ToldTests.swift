import Foundation
import Testing
@testable import SecretaryCore

/// 一轮没答完、点了发以后有了结果：这台设备同步到了，后台就不推送了，由它自己告诉他（接口第 5 节）。和平常的回答一条路：弹一次、算未读，
/// 正看着那个对话的不弹。数据是编的。
@MainActor
struct ToldTests {
    let c = "0c000000-0000-4000-8000-000000000001"
    let q = "0a000000-0000-4000-8000-000000000001"
    let k = "0a000000-0000-4000-8000-000000000002"
    let l = "0e000000-0000-4000-8000-000000000001"
    var id: String { "\(c)/1" }

    static let asks = "这个问题要把你的健康信息发给云端的大模型（名字换成代号），它答得更好。发吗？"
    static let lost = "\n上次点了“这次发”，没做成：出错了，没发出去。这一轮现在是本机的回答，要发再点一次。"

    func page(_ cursor: Int, _ items: SyncItem...) -> SyncPage {
        SyncPage(items: items, cursor: String(cursor), more: false, freshness: [:])
    }

    var question: Message {
        Message(id: q, conversationID: c, seq: 2, role: .user, proactive: false, text: "降压药还剩几天", createdMs: 2, deviceID: nil, turn: 1,
                place: 2)
    }

    func turn(_ seq: Int, _ status: Turn.Status, code: String? = nil, by: String? = nil) -> SyncItem {
        .turn(seq: seq, Turn(conversationID: c, turn: 1, questionMessageID: q, answerMessageID: status == .done ? id : nil, status: status,
                             error: code, errorCode: code, startedMs: 2, endedMs: seq, model: nil, answeredBy: by))
    }

    func answer(_ seq: Int, _ text: String) -> SyncItem {
        .message(seq: seq, Message(id: id, conversationID: c, seq: seq, role: .assistant, proactive: false, text: text, createdMs: 3, deviceID: nil,
                                   turn: 1, place: 5))
    }

    func card(_ seq: Int, _ note: String = "") -> SyncItem {
        .message(seq: seq, Message(id: k, conversationID: c, seq: seq, role: .assistant, proactive: true, text: Self.asks + note, createdMs: 6,
                                   deviceID: nil, turn: nil, reason: "cloud", learnID: l, place: 7))
    }

    func learn(_ seq: Int, _ status: Learn.Status) -> SyncItem {
        .learn(seq: seq, Learn(id: l, about: .cloud, line: "健康", status: status, messageID: k, createdMs: 6))
    }

    /// 第一次同步带来 `pages` 里的第一页的 App，和弹了哪几条（编号）。
    func model(_ first: SyncPage, _ client: HeldClient = HeldClient(), store: FileStore? = nil) async throws
        -> (AppModel, HeldClient, @MainActor () -> [String]) {
        final class Box { var ids: [String] = [] }
        let m = AppModel(client: client, device: me, store: store, pairing: .made), box = Box()
        m.onArrival = { box.ids.append($0.id) }
        client.add(first)
        try await m.syncOnce(wait: 0)
        #expect(box.ids == [] && m.cache.unread(in: c) == 0)
        return (m, client, { box.ids })
    }

    var asked: SyncPage { page(3, .conversation(seq: 1, Conversation(id: c, title: "编的", createdMs: 1)), .message(seq: 2, question)) }
    var answeredHere: SyncPage {
        page(8, .conversation(seq: 1, Conversation(id: c, title: "编的", createdMs: 1)), .message(seq: 2, question),
             turn(5, .done, by: "local"), answer(5, "还剩三天"), card(7), learn(8, .asked))
    }

    /// 没答完（出错、入口重启断了、用到的资料删了）：弹一条、算一条未读，这一轮以后再来新的一版也不再弹。看过了就不算；存着，重开也认得。
    @Test(arguments: ["cloud", "interrupted", "material_erased"]) func aTurnThatWasNotAnswered(code: String) async throws {
        let store = tempStore()
        let (m, client, told) = try await model(asked, store: store)
        client.add(page(9, turn(9, .failed, code: code)))
        try await m.syncOnce(wait: 0)
        #expect(told() == [id] && m.cache.unread(in: c) == 1)
        #expect(m.shows(notificationFor: id, in: c))
        let again = AppModel(client: client, device: me, store: store, pairing: .made)
        again.onArrival = { _ in Issue.record("又弹了一次") }
        client.add(page(12, turn(12, .failed, code: code)))
        try await again.syncOnce(wait: 0)
        #expect(again.cache.unread(in: c) == 1)
        again.setInView(true)
        again.open(c)
        #expect(again.cache.unread(in: c) == 0 && !again.shows(notificationFor: id, in: c))
        #expect(try store.load().cache.unread(in: c) == 0)
    }

    /// 同一件事两条：没答完的一轮和它办了什么；没重答成的卡片和“秘书”对话里出了什么错。只弹前面那一条，另一条照样算未读。
    @Test(arguments: [false, true]) func oneThingRingsOnce(resent: Bool) async throws {
        let (m, client, told) = try await model(resent ? answeredHere : asked)
        func also(_ seq: Int, _ quiet: String) throws -> SyncItem {
            let line = #"{"type":"message","seq":\#(seq),"message":{"id":"0a000000-0000-4000-8000-0000000000\#(seq)","conversation_id":"\#(resent ? Conversation.inboxID : c)","seq":\#(seq),"#
                + #""place":\#(seq),"role":"assistant","proactive":true,"text":"编的：已经办了","created_ms":9,"device_id":null,"turn":null,"#
                + #""reason":"\#(resent ? "job_failed" : "made")","reminder_id":null,"memo":null,"learn_id":null,"fixed_ms":null,"quiet":\#(quiet)}}"#
            return try JSONDecoder().decode(SyncItem.self, from: Data(line.utf8))
        }
        client.add(resent ? page(12, learn(9, .once), try also(10, "true"), card(11, Self.lost), learn(12, .asked))
                   : page(11, turn(9, .failed, code: "cloud"), try also(10, "true")))
        try await m.syncOnce(wait: 0)
        #expect(told() == [resent ? k : id] && m.cache.unread(in: c) + m.cache.unread(in: Conversation.inboxID) == 2)
        client.add(page(13, try also(13, "false")))
        try await m.syncOnce(wait: 0)
        #expect(told().count == 2)
    }

    /// 他自己点了停止的：没什么要告诉他。第一次同步带来的、正看着的：不弹、不算未读。
    @Test func whatIsNoNews() async throws {
        let (m, client, told) = try await model(asked)
        client.add(page(9, turn(9, .failed, code: "cancelled")))
        try await m.syncOnce(wait: 0)
        #expect(told() == [] && m.cache.unread(in: c) == 0)

        _ = try await model(page(9, .message(seq: 2, question), turn(9, .failed, code: "cloud")))

        let (seen, other, shown) = try await model(asked)
        seen.setInView(true)
        seen.open(c)
        other.add(page(9, turn(9, .failed, code: "cloud")))
        try await seen.syncOnce(wait: 0)
        #expect(shown() == [] && seen.cache.unread(in: c) == 0 && !seen.shows(notificationFor: id, in: c))
    }

    /// 在这台上问的，流里先说出错了：当时就弹，正看着的不弹。同步随后带来的旧的一版、出错的那一版都不再弹。
    @Test(arguments: [false, true]) func theStreamSaysItFirst(looking: Bool) async throws {
        let (m, client, told) = try await model(page(1))
        m.open(c)
        m.setInView(true)
        m.send("降压药还剩几天", in: c)
        var mine = question
        mine.id = m.messages(in: c)[0].id
        client.push(.accepted(turn: 1, message: mine, conversation: Conversation(id: c, title: "编的", createdMs: 1)), n: 0)
        await eventually { m.live[c]?.turn == 1 }
        m.setInView(looking)
        client.push(.error(code: "cloud", detail: "编的"), n: 1)
        await eventually { m.live[c] == nil }
        #expect(told() == (looking ? [] : [id]) && m.cache.unread(in: c) == (looking ? 0 : 1))
        for item in [turn(6, .sent), turn(9, .failed, code: "cloud")] {
            client.add(page(9, item))
            try await m.syncOnce(wait: 0)
        }
        #expect(told() == (looking ? [] : [id]) && m.cache.unread(in: c) == (looking ? 0 : 1))
    }

    /// Mac 上答的他看过了，点了发走开；云端重答了，编号还是那一条：弹一次、算未读，一字不差的也是。后来只是擦掉了几个字的一版不弹。正看着的不弹。
    @Test(arguments: ["还剩两天，周六前去拿", "还剩三天"], [false, true]) func theCloudAnsweredItAgain(text: String, looking: Bool) async throws {
        let (m, client, told) = try await model(answeredHere)
        m.setInView(true)
        m.open(c)
        m.setInView(looking)
        client.add(page(12, learn(10, .once), turn(12, .done, by: "cloud"), answer(12, text)))
        try await m.syncOnce(wait: 0)
        #expect(told() == (looking ? [] : [id]) && m.cache.unread(in: c) == (looking ? 0 : 1) && m.messages(in: c)[1].text == text)
        client.add(page(15, turn(15, .done, by: "cloud"), answer(15, "还剩")))
        try await m.syncOnce(wait: 0)
        #expect(told() == (looking ? [] : [id]))
    }

    /// 关着的时候答了、又重答了，一趟同步都带来：弹一次。
    @Test func bothAnswersInOneSync() async throws {
        let (m, client, told) = try await model(asked)
        client.add(page(12, turn(5, .done, by: "local"), answer(5, "还剩三天"), turn(12, .done, by: "cloud"), answer(12, "还剩两天")))
        try await m.syncOnce(wait: 0)
        #expect(told() == [id] && m.cache.unread(in: c) == 1)
    }

    /// 点了发、没重答成：卡片上写着为什么，弹那一条。能再点的（问的回到没答）、用到的东西删了不会再发的（问的还是点过的样子）都是。
    /// 再点一次，上次写的去掉了：不弹；又没成，再弹。
    @Test(arguments: [true, false]) func theCloudDidNotAnswerItAgain(canPressAgain: Bool) async throws {
        let (m, client, told) = try await model(answeredHere)
        client.add(page(10, learn(10, .once)))
        client.add(canPressAgain ? page(12, card(11, Self.lost), learn(12, .asked)) : page(11, card(11, "\n没有重答：用到的一条已经彻底删了。")))
        try await m.syncOnce(wait: 0)
        #expect(told() == [])
        try await m.syncOnce(wait: 0)
        #expect(told() == [k] && m.cache.unread(in: c) == 1)
        guard canPressAgain else { return }
        m.setInView(true)
        m.open(c)
        m.setInView(false)
        client.add(page(14, card(13), learn(14, .once)))
        try await m.syncOnce(wait: 0)
        #expect(told() == [k])
        client.add(page(16, card(15, Self.lost), learn(16, .asked)))
        try await m.syncOnce(wait: 0)
        #expect(told() == [k, k])
    }

    /// 问写什么的时候他看过了、这一轮彻底删了：不弹。还是新的，照 Mac 给的写。
    @Test(arguments: ["还是新的", "看过了", "删了"]) func stillNewsWhenItIsShown(then: String) async throws {
        let (m, client, _) = try await model(asked)
        var got: Message?
        m.onArrival = { got = $0 }
        client.add(page(9, turn(9, .failed, code: "cloud")))
        try await m.syncOnce(wait: 0)
        let banner = Banner(title: "秘书", body: "你刚说的那句没答完，要办的可能也没办。打开看看，再说一遍。")
        client.banners.withLock { $0[id] = .success(banner) }
        client.beforeBanner.withLock { [c, id] in
            $0 = { @MainActor in
                if then == "看过了" {
                    m.setInView(true)
                    m.open(c)
                } else if then == "删了" {
                    client.add(SyncPage(items: [.erased(seq: 10, Erased(messages: [id], turns: [TurnKey(conversationID: c, turn: 1)]))], cursor: "10",
                                        more: false, freshness: [:]))
                    try! await m.syncOnce(wait: 0)
                }
            }
        }
        #expect(await m.banner(for: try #require(got)) == (then == "还是新的" ? banner : nil))
        #expect(m.cache.unread(in: c) == (then == "还是新的" ? 1 : 0))
    }
}
