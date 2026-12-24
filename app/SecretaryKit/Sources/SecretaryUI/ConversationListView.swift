import SwiftUI
import SecretaryCore

/// iPhone 的对话列表。
struct ConversationListView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router

    var body: some View {
        List(model.conversations) { c in
            NavigationLink(value: c.id) { ConversationRow(conversation: c) }
        }
        .listStyle(.plain)
        .overlay {
            if model.conversations.isEmpty {
                ContentUnavailableView("还没有对话", systemImage: "bubble.left.and.bubble.right",
                                       description: Text("点右上角，问秘书一件事。"))
            }
        }
        .safeAreaInset(edge: .top) {
            if case .offline = model.connection {
                ConnectionText()
                    .font(.footnote)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .background(.orange.opacity(0.12))
            }
        }
        .navigationTitle("秘书")
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button { router.newConversation() } label: { Label("新对话", systemImage: "square.and.pencil") }
            }
        }
    }
}

/// 一个对话一行：标题、最后一条、时间、未读数；正在回答时写“回答中”。
struct ConversationRow: View {
    @Environment(AppModel.self) private var model
    let conversation: Conversation

    var body: some View {
        let id = conversation.id
        let unread = model.cache.unread(in: id)
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Text(conversation.title)
                    .font(.headline)
                    .fontWeight(unread > 0 ? .bold : .semibold)
                    .lineLimit(1)
                Spacer()
                Text(Fmt.short(model.cache.updatedMs(conversation)))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            HStack(alignment: .top) {
                if model.isRunning(id) {
                    Label("回答中…", systemImage: "ellipsis.bubble").font(.subheadline).foregroundStyle(.tint)
                } else if let last = model.cache.lastMessage(in: id) {
                    preview(last).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                }
                Spacer(minLength: 8)
                if unread > 0 {
                    Text("\(unread)")
                        .font(.caption2.bold())
                        .foregroundStyle(.white)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(.tint))
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func preview(_ m: Message) -> Text {
        let plain = Self.plain(m.text)
        if m.proactive {
            let icon = m.fixedMs != nil ? "checkmark.circle" : m.reason == "job_failed" ? "exclamationmark.triangle.fill" : "bell.fill"
            return Text("\(Image(systemName: icon)) \(plain)")
        }
        switch model.cache.unsent[m.id] {
        case .failed: return Text("没发出去：\(plain)")
        case .unknown: return Text("不知道送到没有：\(plain)")
        case nil: break
        }
        if m.role == .user { return Text("你：\(plain)") }
        return Text(plain)
    }

    /// 去掉 Markdown 记号，只留文字（只用系统的解析，不联网）。
    static func plain(_ markdown: String) -> String {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        let text = (try? AttributedString(markdown: markdown, options: options)).map { String($0.characters) } ?? markdown
        return text.replacingOccurrences(of: "\n", with: " ")
    }
}
