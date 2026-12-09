import Foundation
import Testing
@testable import SecretaryUI

/// 回答在本机换回了真名：显示时不许联网。图片网址在解析时就去掉，Textual 拿不到任何网址去加载。
@MainActor
struct MarkdownTests {
    @Test func imagesNeverReachTheRenderer() throws {
        let answer = """
            你要的照片：![林晓雨的照片](https://img.example.com/u/林晓雨.png)

            - 一项 ![](https://tracker.example.com/p.gif?name=林晓雨)
            - 会议纪要在 [这里](https://example.com/notes)

            **加粗**和 `代码` 照常。
            """
        let out = try OfflineMarkdownParser().attributedString(for: answer)
        #expect(!out.runs.contains { $0.imageURL != nil })
        let text = String(out.characters)
        #expect(text.contains("［图片：林晓雨的照片］"))
        #expect(text.contains("一项 ［图片］"))
        #expect(!text.contains("img.example.com") && !text.contains("tracker.example.com"))

        // 链接还在，只有你点了才由系统打开。
        #expect(out.runs.contains { $0.link == URL(string: "https://example.com/notes") })
        // 列表、加粗、代码这些结构还在。
        #expect(out.runs.contains { $0.presentationIntent?.components.contains { $0.kind == .unorderedList } == true })
        #expect(out.runs.contains { $0.inlinePresentationIntent == .stronglyEmphasized })
    }

    /// 分钟补零：09:00，不是 09:0。
    @Test func minutesHaveTwoDigits() {
        let cal = Calendar.current
        let nine = cal.date(bySettingHour: 9, minute: 0, second: 0, of: cal.date(byAdding: .day, value: 1, to: .now)!)!
        #expect(Fmt.due(Int(nine.timeIntervalSince1970 * 1000)) == "明天 09:00")
        let today = cal.date(bySettingHour: 7, minute: 5, second: 0, of: .now)!
        #expect(Fmt.short(Int(today.timeIntervalSince1970 * 1000), now: today) == "07:05")
    }

    @Test func listPreviewIsPlainText() {
        #expect(ConversationRow.plain("**周五 10:00** 开始\n![图](https://x.example/a.png)") == "周五 10:00 开始 图")
    }
}
