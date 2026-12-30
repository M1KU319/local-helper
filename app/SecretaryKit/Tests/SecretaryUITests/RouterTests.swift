import Foundation
import Testing
@testable import SecretaryCollect
@testable import SecretaryCore
@testable import SecretaryUI

/// 点开本机通知时去哪；界面上几句要和实际做的一致的话。
@MainActor
struct RouterTests {
    /// 录音停了的通知带着页名：跳到录音页。没写、旧版写的认不出：停在现在这一页。
    @Test func aNotificationOpensItsTab() {
        let router = Router()
        #expect(router.tab == .notes && Router.tabKey == "tab")
        router.open(tab: Router.Tab.voice.rawValue)
        #expect(router.tab == .voice)
        for old in [nil, "chats", "reminders", ""] {
            router.open(tab: old)
            #expect(router.tab == .voice)
        }
    }

    /// 坏了的文件各说一句：丢了什么、怎么补回来。
    @Test func everyBrokenFileIsExplained() {
        let text = RootView.broken(["state.broken.json", "notes.broken.json", "memos.broken.json"])
        for part in ["到访先当成关着", "手写的清单", "录音的清单", "memos.broken.json"] { #expect(text.contains(part)) }
        #expect(!text.contains("有一个文件"))
        #expect(RootView.broken(["别的.broken.json"]).contains("有一个文件读不出来"))
    }

    /// 忘掉配对只删钥匙：这样说，不说会删记录。
    @Test func forgettingSaysWhatStays() {
        #expect(SettingsView.forgetText.hasPrefix("只删这台设备上的钥匙和配对信息。"))
        for part in ["写的、录的、没送的记录", "都留着", "再配对以后接着送"] { #expect(SettingsView.forgetText.contains(part)) }
    }

    @Test func times() {
        let now = Calendar.current.date(bySettingHour: 15, minute: 0, second: 0, of: .now)!
        let ms = Int(now.timeIntervalSince1970 * 1000)
        #expect(Fmt.short(ms - 3_600_000, now: now) == "14:00" && Fmt.short(ms - 25 * 3_600_000, now: now) == "昨天 14:00")
        #expect(Fmt.relative(ms - 5000, now: now) == "刚才" && Fmt.relative(ms + 5000, now: now) == "马上")
    }
}
