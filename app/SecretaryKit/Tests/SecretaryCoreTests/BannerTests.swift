import Foundation
import Testing
@testable import SecretaryCore

/// Mac 上弹的通知写什么（接口 3.14）：别人看得到，截图也录得到，所以照 Mac 给的写；没问到只写“有一件事要跟你说”。
/// 消息的字、对话的标题哪条路都不上通知。数据是编的。
@MainActor
struct BannerTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func said(_ id: String, _ seq: Int, fixed: Int? = nil) -> SyncItem {
        .message(seq: seq, Message(id: id, conversationID: c, seq: seq, role: .assistant, proactive: true, text: "提醒：去青栎公司谈跳槽",
                                   createdMs: 2, deviceID: nil, turn: nil, reason: "job_failed", fixedMs: fixed, place: 2))
    }

    func page(_ items: [SyncItem], _ cursor: String) -> SyncPage {
        SyncPage(items: items, cursor: cursor, more: false, freshness: [:])
    }

    /// 同步过一次、又来了 `ids` 这几条的 App，和要弹的那几条。对话的标题也是那件事。
    func arrived(_ client: HeldClient, _ ids: [String] = ["p1"]) async throws -> (AppModel, [Message]) {
        let m = AppModel(client: client, device: me, store: nil, pairing: .made)
        final class Box { var messages: [Message] = [] }
        let box = Box()
        m.onArrival = { box.messages.append($0) }
        client.add(page([.conversation(seq: 1, Conversation(id: c, title: "跳槽", createdMs: 1))], "1"))
        client.add(page(ids.enumerated().map { said($1, $0 + 2) }, "9"))
        try await m.syncOnce(wait: 0)
        try await m.syncOnce(wait: 0)
        #expect(box.messages.map(\.id) == ids && m.title(of: c) == "跳槽")
        return (m, box.messages)
    }

    @Test func writesWhatTheMacGives() async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client)
        client.banners.withLock { $0["p1"] = .success(Banner(title: "提醒", body: "去青栎公司")) }
        #expect(await m.banner(for: messages[0]) == Banner(title: "提醒", body: "去青栎公司"))
        #expect(client.bannersAsked.withLock { $0 } == ["p1"])
    }

    /// 连不上、出错、Mac 不认识、回答断在半路：都只写那一句。
    @Test(arguments: [SecretaryError.macUnreachable, .incomplete, .rejected,
                      .api(status: 404, code: "not_found", detail: "编的", turn: nil),
                      .api(status: 500, code: "internal", detail: "编的", turn: nil)])
    func writesNothingOfItWhenItCannotAsk(_ error: SecretaryError) async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client)
        client.banners.withLock { $0["p1"] = .failure(error) }
        #expect(await m.banner(for: messages[0]) == Banner(title: "秘书", body: "有一件事要跟你说"))
    }

    /// 一直没回答：等到时候就写那一句，不再等它。
    @Test func writesNothingOfItWhenTheMacIsTooSlow() async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client)
        #expect(m.bannerWait == .seconds(20))
        m.bannerWait = .milliseconds(50)
        let start = ContinuousClock.now
        #expect(await m.banner(for: messages[0]) == .quiet)
        #expect(ContinuousClock.now - start < .seconds(30))
        #expect(client.bannersAsked.withLock { $0 } == ["p1"])
    }

    /// 等的时候他点开看过了、同步来了删除通知、那个毛病好了、换了一本总账：不弹。问到了、没问到都一样。
    @Test(arguments: ["看过了", "删了", "好了", "换了一本"], [true, false])
    func showsNothingWhenItIsNoLongerNews(what: String, answered: Bool) async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client)
        client.banners.withLock { $0["p1"] = answered ? .success(Banner(title: "秘书", body: "青栎公司给信了")) : .failure(SecretaryError.macUnreachable) }
        client.beforeBanner.withLock { [c] in
            $0 = { @MainActor in
                switch what {
                case "看过了":
                    m.setInView(true)
                    m.open(c)
                case "删了":
                    client.add(page([.erased(seq: 10, Erased(messages: ["p1"]))], "10"))
                case "好了":
                    client.add(page([said("p1", 10, fixed: 9)], "10"))
                default:
                    client.add(error: SecretaryError.api(status: 409, code: "cursor_reset", detail: "编的", turn: nil))
                }
                try! await m.syncOnce(wait: 0)
            }
        }
        #expect(await m.banner(for: messages[0]) == nil)
    }

    /// Mac 说这一条彻底删了（删除通知还没同步到）：不弹。
    @Test func showsNothingWhenTheMacSaysItIsErased() async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client)
        client.banners.withLock { $0["p1"] = .failure(SecretaryError.api(status: 410, code: "erased", detail: "编的", turn: nil)) }
        #expect(await m.banner(for: messages[0]) == nil)
    }

    /// 一次来了三条：头一条一直没回答，不耽误后面两条。
    @Test func oneThatGetsNoAnswerDoesNotHoldUpTheOthers() async throws {
        let client = HeldClient()
        let (m, messages) = try await arrived(client, ["p1", "p2", "p3"])
        client.banners.withLock {
            $0["p2"] = .failure(SecretaryError.macUnreachable)
            $0["p3"] = .success(Banner(title: "秘书", body: "大提琴可以取了"))
        }
        let first = Task { await m.banner(for: messages[0]) }
        await eventually { client.bannersAsked.withLock { $0 } == ["p1"] }
        #expect(await m.banner(for: messages[1]) == .quiet)
        #expect(await m.banner(for: messages[2]) == Banner(title: "秘书", body: "大提琴可以取了"))
        first.cancel()
        _ = await first.value
    }
}
