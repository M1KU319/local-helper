#if os(macOS)
import Testing
import UserNotifications
@testable import SecretaryCore
@testable import SecretaryUI

/// Mac 上交给系统的那一条通知：只有 Mac 给的标题和那一句，去掉 Markdown 记号，最多 200 个字。不真的弹。
@MainActor
struct BannerRequestTests {
    @Test func carriesOnlyWhatTheMacGave() {
        let r = SystemHooks.request(Banner(title: "提醒", body: "**交房租**，见 [账单](https://example.org)\n今天"), message: "p1", in: "c1")
        #expect((r.content.title, r.content.subtitle, r.content.body) == ("提醒", "", "交房租，见 账单 今天"))
        #expect(r.identifier == "p1" && r.trigger == nil && r.content.threadIdentifier == "c1")
        #expect(r.content.userInfo as? [String: String] == ["conversation_id": "c1", "message_id": "p1"])
        let n = SystemHooks.Notice(r.content)           // 撤掉、点开照它认
        #expect(n.conversation == "c1" && n.message == "p1")
    }

    @Test func aLongAnswerIsCut() {
        let r = SystemHooks.request(Banner(title: "秘书", body: String(repeating: "长", count: 500)), message: "c1/1", in: "c1")
        #expect(r.content.body == String(repeating: "长", count: 200))
    }
}
#endif
