import Foundation
import SwiftUI
import Textual
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// 显示回答的 Markdown。App 里所有 Markdown 都走这里，不直接用 `StructuredText(markdown:)`。
///
/// 回答在本机已经换回了真名，所以显示时**不许联网**：
/// - 图片 `![说明](网址)` 在解析时就换成文字“［图片：说明］”，网址不留下。Textual 只在
///   解析结果里有图片网址时才去加载（`WithAttachments`），这里一个都不给它。
/// - 链接显示成可点的文字，没有链接预览。点了先问一句（`LinkSheet`），你看过完整的网址、点“打开”才由系统打开：
///   回答是云端写的，网址里可能带着你的东西，一打开就送出去了。
/// - 不开 Textual 的表情、公式扩展（它们也走网址）。
struct MarkdownText: View {
    let text: String
    @State private var asking: AskedLink?

    var body: some View {
        StructuredText(text, parser: OfflineMarkdownParser())
            .textual.textSelection(.enabled)
            .environment(\.openURL, OpenURLAction { url in
                asking = AskedLink(url: url)
                return .handled
            })
            .sheet(item: $asking) { LinkSheet(link: $0) }
    }
}

/// 点了的一个链接，怎么写给你看。
struct AskedLink: Identifiable, Equatable {
    let url: URL
    var id: URL { url }

    /// 完整的网址，原样（`%` 编码的不解开）。
    var full: String { url.absoluteString }

    /// 打开的是谁：网站是主机名（带中文的写成 `xn--…`，长得像的冒充不了；`@` 前面的不是网站）；不是网页的写是哪一种。
    var target: String {
        guard ["http", "https"].contains(url.scheme?.lowercased()),
              let host = URLComponents(url: url, resolvingAgainstBaseURL: true)?.encodedHost, !host.isEmpty else {
            return "不是网页：\(url.scheme ?? "没写是哪一种")"
        }
        return host
    }
}

/// 点链接时问的一句：去哪个网站、完整的网址，打开、拷贝、取消。
struct LinkSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    let link: AskedLink

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("打开这个链接？").font(.headline)
            // 真正的域名在主机名的尾巴上：再长也换行写全，不截。
            Text(verbatim: link.target).font(.title3.weight(.semibold)).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            ScrollView {
                Text(verbatim: link.full)
                    .font(.callout.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(minHeight: 60, maxHeight: 240)
            Text("回答是云端写的。网址里要是带着你的东西，一打开就送到那个网站去了。").font(.footnote).foregroundStyle(.secondary)
            HStack {
                Button("取消", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("拷贝") {
                    Self.copy(link.full)
                    dismiss()
                }
                Button("打开") {
                    openURL(link.url)
                    dismiss()
                }
            }
            .buttonStyle(.bordered)
        }
        .padding(20)
        #if os(macOS)
        .frame(width: 460)
        .frame(minHeight: 260)
        #else
        .presentationDetents([.medium, .large])
        #endif
    }

    static func copy(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
    }
}

/// Foundation 的 Markdown 解析（经 Textual），再把图片全部换成文字，把直接写着的网址截到该停的地方。
struct OfflineMarkdownParser: MarkupParser {
    func attributedString(for input: String) throws -> AttributedString {
        let parsed = try AttributedStringMarkdownParser.markdown().attributedString(for: input)
        var out = AttributedString()
        for run in parsed.runs {
            var attributes = run.attributes
            guard run.imageURL != nil else {
                let text = String(parsed[run.range].characters)
                guard run.link != nil, let bare = Self.bare(text), bare.count < text.count else {
                    out.append(parsed[run.range])
                    continue
                }
                attributes.link = Self.address(bare)
                out.append(AttributedString(bare, attributes: attributes))
                attributes.link = nil
                out.append(AttributedString(String(text.dropFirst(bare.count)), attributes: attributes))
                continue
            }
            attributes.imageURL = nil
            // 没写说明的图片，Foundation 给的文字是一个占位符 U+FFFC。
            let alt = String(parsed[run.range].characters).replacingOccurrences(of: "\u{FFFC}", with: "")
            out.append(AttributedString(alt.isEmpty ? "［图片］" : "［图片：\(alt)］", attributes: attributes))
        }
        return out
    }

    /// 直接写着的网址（没有另写说明的）是哪一段：到第一个不是 ASCII 的字为止，末尾的标点不算。Foundation 认到下一个空白，
    /// 「https://example.com/x，王芳」会整个当成网址，一打开就把名字送给那个网站了。不是网址：nil。
    static func bare(_ text: String) -> Substring? {
        guard text.range(of: "^(https?://|www\\.)", options: [.regularExpression, .caseInsensitive]) != nil else { return nil }
        var head = text.prefix { $0.isASCII }
        while let last = head.last, "?!.,:;*_~'\"".contains(last) || last == ")" && head.count(where: { $0 == ")" }) > head.count(where: { $0 == "(" }) {
            head = head.dropLast()
        }
        return head
    }

    /// 这一段打开的是哪个网址；没有主机名的（「https://例子」只剩 https://）不是链接。
    static func address(_ bare: Substring) -> URL? {
        let url = URL(string: bare.lowercased().hasPrefix("http") ? String(bare) : "http://\(bare)")
        return url?.host()?.isEmpty == false ? url : nil
    }
}
