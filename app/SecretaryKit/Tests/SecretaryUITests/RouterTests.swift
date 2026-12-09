import Foundation
import Testing
@testable import SecretaryCore
@testable import SecretaryUI

/// 点开通知时去哪。
@MainActor
struct RouterTests {
    @Test func notificationForAConversationThatIsHere() {
        var cache = Cache()
        cache.merge(Message(id: "m1", conversationID: "c1", seq: 3, role: .assistant, proactive: true, text: "该出发了",
                            createdMs: 1, deviceID: nil, turn: nil))
        let router = Router()
        router.openFromNotification("c1", cache: cache)
        #expect(router.tab == .chats && router.path == ["c1"] && router.selection == .conversation("c1"))
    }

    /// `push-test` 的测试推送：后台不为它写消息，“秘书”对话可能还没建过。打开对话列表，不打开空白的对话页。
    @Test func notificationForSomethingNotHereOpensTheList() {
        let router = Router()
        router.openReminders()
        router.path = ["old"]
        router.openFromNotification("00000000-0000-4000-8000-000000000000", cache: Cache())
        #expect(router.tab == .chats && router.path.isEmpty && router.selection == nil)
        router.openFromNotification(nil, cache: Cache())
        #expect(router.tab == .chats && router.path.isEmpty)
    }
}
