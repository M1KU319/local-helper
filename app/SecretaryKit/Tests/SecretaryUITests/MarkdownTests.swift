import Foundation
import Testing
@testable import SecretaryCore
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

    /// 别的写法的图片也一样：引用式的、套在链接里的、直接写 HTML 的，都不会变成要去取的东西。
    @Test(arguments: [
        "![看这里][pic]\n\n[pic]: https://t.example.com/a.png?name=x",
        "[![看这里](https://t.example.com/a.png?name=x)](https://example.com)",
        #"<img src="https://t.example.com/a.png?name=x" alt="看这里">"#,
        "- 一\n  - ![看这里](https://t.example.com/a.png?name=x)",
        "| 甲 |\n|---|\n| ![看这里](https://t.example.com/a.png?name=x) |",
    ]) func otherImages(_ answer: String) throws {
        let out = try OfflineMarkdownParser().attributedString(for: answer)
        #expect(!out.runs.contains { $0.imageURL != nil })
        #expect(!out.runs.contains { $0.link?.host() == "t.example.com" })
    }

    /// 直接写着的网址到第一个中文字、中文标点为止：后面的人名不进链接。字一个不少。
    @Test(arguments: [
        ("在 https://example.com/x，王芳说的", "https://example.com/x"), ("在 https://example.com/x,王芳说的", "https://example.com/x"),
        ("https://example.com/x王芳", "https://example.com/x"), ("（见https://example.com/a_(b)）。王芳", "https://example.com/a_(b)"),
        ("(https://example.com/x)，王芳", "https://example.com/x"), ("https://example.com/x?a=1&b=2#c。", "https://example.com/x?a=1&b=2#c"),
        ("www.example.com、王芳", "http://www.example.com"), ("**https://example.com/x，王芳**", "https://example.com/x"),
        ("https://example.com/x 王芳", "https://example.com/x"), ("https://例子.com/王芳", nil), ("[王芳的](https://example.com/x)", "https://example.com/x"),
    ] as [(String, String?)]) func aBareAddressEndsWhereChineseBegins(_ answer: String, _ url: String?) throws {
        let out = try OfflineMarkdownParser().attributedString(for: answer)
        #expect(out.runs.compactMap(\.link).map(\.absoluteString) == (url.map { [$0] } ?? []))
        let same = answer.hasPrefix("[") ? "王芳的" : answer.replacingOccurrences(of: "*", with: "")
        #expect(String(out.characters) == same)
    }

    /// 点链接先问一句：完整的网址原样写出来，网站写真的主机名。
    @Test func linkQuestion() throws {
        func ask(_ s: String) throws -> AskedLink { AskedLink(url: try #require(URL(string: s))) }
        let plain = try ask("https://example.com/notes?q=%E6%9E%97%E6%99%93%E9%9B%A8&next=1#top")
        #expect(plain.target == "example.com" && plain.full == "https://example.com/notes?q=%E6%9E%97%E6%99%93%E9%9B%A8&next=1#top")
        #expect(try ask("https://bank.example.com@evil.example.net/login").target == "evil.example.net")
        #expect(try ask("https://аррle.com/").target.hasPrefix("xn--"))
        #expect(try ask("https://example.com:8443/").target == "example.com")
        #expect(try ask("shortcuts://run-shortcut?name=x").target == "不是网页：shortcuts")
        #expect(try ask("tel:+441234").target == "不是网页：tel")
        #expect(try ask("https:///x").target == "不是网页：https")
    }

    /// 分钟补零：09:00，不是 09:0。
    @Test func minutesHaveTwoDigits() {
        let cal = Calendar.current
        let nine = cal.date(bySettingHour: 9, minute: 0, second: 0, of: cal.date(byAdding: .day, value: 1, to: .now)!)!
        #expect(Fmt.due(Int(nine.timeIntervalSince1970 * 1000)) == "明天 09:00")
        // 提醒自己的时区名认不出：照这台设备的写，旁边写上那个名字。
        var r = Reminder(id: "r", conversationID: nil, text: "量血压", dueMs: Int(nine.timeIntervalSince1970 * 1000), tz: "Europe/London",
                         status: .active, createdMs: 0)
        #expect(Fmt.due(r) == "明天 09:00")
        r.tz = "Mars/Olympus"
        #expect(Fmt.due(r) == "明天 09:00（原来的时区：Mars/Olympus）")
        let today = cal.date(bySettingHour: 7, minute: 5, second: 0, of: .now)!
        #expect(Fmt.short(Int(today.timeIntervalSince1970 * 1000), now: today) == "07:05")
    }

    @Test func listPreviewIsPlainText() {
        #expect(ConversationRow.plain("**周五 10:00** 开始\n![图](https://x.example/a.png)") == "周五 10:00 开始 图")
    }
}
