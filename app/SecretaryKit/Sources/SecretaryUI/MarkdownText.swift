import Foundation
import SwiftUI
import Textual

/// 显示回答的 Markdown。App 里所有 Markdown 都走这里，不直接用 `StructuredText(markdown:)`。
///
/// 回答在本机已经换回了真名，所以显示时**不许联网**：
/// - 图片 `![说明](网址)` 在解析时就换成文字“［图片：说明］”，网址不留下。Textual 只在
///   解析结果里有图片网址时才去加载（`WithAttachments`），这里一个都不给它。
/// - 链接显示成可点的文字，只有你自己点了才由系统打开；没有链接预览。
/// - 不开 Textual 的表情、公式扩展（它们也走网址）。
struct MarkdownText: View {
    let text: String

    var body: some View {
        StructuredText(text, parser: OfflineMarkdownParser())
            .textual.textSelection(.enabled)
    }
}

/// Foundation 的 Markdown 解析（经 Textual），再把图片全部换成文字。
struct OfflineMarkdownParser: MarkupParser {
    func attributedString(for input: String) throws -> AttributedString {
        let parsed = try AttributedStringMarkdownParser.markdown().attributedString(for: input)
        var out = AttributedString()
        for run in parsed.runs {
            guard run.imageURL != nil else {
                out.append(parsed[run.range])
                continue
            }
            var attributes = run.attributes
            attributes.imageURL = nil
            // 没写说明的图片，Foundation 给的文字是一个占位符 U+FFFC。
            let alt = String(parsed[run.range].characters).replacingOccurrences(of: "\u{FFFC}", with: "")
            out.append(AttributedString(alt.isEmpty ? "［图片］" : "［图片：\(alt)］", attributes: attributes))
        }
        return out
    }
}
