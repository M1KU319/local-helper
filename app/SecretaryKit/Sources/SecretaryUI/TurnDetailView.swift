import SwiftUI
import SecretaryCore

/// 一轮的留底：答的过程（查了什么、用了哪些、换了几个代号、为什么当成或不当成提醒），发给云端的原文
/// （逐字、纯文字，不当 Markdown 显示）、代号对照、最后一查拦下的。这是核对隐私的地方。
struct TurnDetailView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let key: TurnKey
    @State private var detail: TurnDetail?
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            Group {
                if let detail {
                    content(detail)
                } else if let failure {
                    ContentUnavailableView("取不到这一轮", systemImage: "exclamationmark.icloud", description: Text(failure))
                } else {
                    ProgressView("正在从 Mac 上取…")
                }
            }
            .navigationTitle(detail?.record.answeredBy == "local" ? "这一轮的留底" : "发给云端的原文")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
            }
        }
        .onChange(of: model.erasures) { if model.cache.isErased(turn: key) { dismiss() } }
        .task {
            do {
                detail = try await model.detail(key)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    private func content(_ d: TurnDetail) -> some View {
        let r = d.record
        let about = r.answeredBy == "local" ? "下面是答的过程。查资料、回答都在你的 Mac 上，这一轮什么都没发出去。"
            : "下面先是答的过程，再是这一轮发给云端的全部内容，一字不差。名字、号码在发出前已换成代号；代号对照只在你的 Mac 和这台设备上。"
        return ScrollViewReader { proxy in List {
            NotedSection(note: about) {
                LabeledContent("第几轮", value: "第 \(d.turn.turn) 轮")
                LabeledContent("状态", value: status(d.turn))
                if r.answeredBy == "local" { LabeledContent("谁答的", value: "只在 Mac 上答（没发给云端）") }
                if let m = r.outgoing?.model, r.cloudCalled != false { LabeledContent("云端型号", value: m) }
                if let total = r.tookMs?["total"] { LabeledContent("一共用时", value: Fmt.seconds(total)) }
                if let tokens = tokens(r.usage) { LabeledContent("token", value: tokens) }
            }

            ForEach(d.explain, id: \.title) { s in
                Section("答的过程 · \(s.title)") {
                    ForEach(Array(s.lines.enumerated()), id: \.offset) { i, line in
                        Text(verbatim: line).font(.callout).id("\(s.title)-\(i)")
                    }
                }
            }

            if let o = r.outgoing, r.cloudCalled != false {
                Section("发给云端的原文（\(o.messages.count) 条）") {
                    ForEach(Array(o.messages.enumerated()), id: \.offset) { _, line in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(role(line.role)).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            Text(verbatim: line.content).font(.callout.monospaced()).textSelection(.enabled)
                        }
                        .padding(.vertical, 4)
                    }
                }
            } else if r.answeredBy != "local" {
                Section {
                    Text("这一轮没有发到云端。").foregroundStyle(.secondary)
                }
            }

            if let codes = r.codes, !codes.isEmpty {
                Section {
                    ForEach(codes, id: \.code) { c in
                        LabeledContent {
                            Text(verbatim: "\(c.value)（\(c.category)）")
                        } label: {
                            Text(verbatim: c.code).monospaced()
                        }
                    }
                } header: {
                    Text("代号对照")
                } footer: {
                    Text("只在本机，不发出去。")
                }
            }

            // 没走到最后一查的（没配云端、换代号以前就失败了）没有这一节。
            if let caught = r.caught {
                Section("发出前最后一查拦下的") {
                    ForEach(caught, id: \.self) { c in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: "“\(c.found)” → \(c.code)").monospaced()
                            Text(verbatim: "是“\(c.value)”换了个写法").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    if caught.isEmpty {
                        Text("没有").foregroundStyle(.secondary)
                    }
                }
            }

            if let raw = r.answerRaw {
                Section("云端的原始回答（带代号）") {
                    Text(verbatim: raw).font(.callout.monospaced()).textSelection(.enabled)
                }
            }

            if d.turn.status == .failed {
                Section("没答出来") {
                    Text(verbatim: TurnErrorText.turnError(d.turn))
                }
            }
        }
        // 截图用：停在答的过程的最后三段。
        .modifier(ScrollForScreenshot(proxy: proxy, id: "\(d.explain.suffix(3).first?.title ?? "")-0"))
        }
    }

    private func status(_ t: Turn) -> String {
        switch t.status {
        case .sent: "正在问云端"
        case .done: "答完了"
        case .failed: t.error == "cancelled" ? "已停止" : "失败"
        }
    }

    private func role(_ r: String) -> String {
        switch r {
        case "system": "系统提示"
        case "user": "你（换过代号）"
        case "assistant": "云端之前的回答"
        default: r
        }
    }

    private func tokens(_ usage: JSONValue?) -> String? {
        guard case .object(let o)? = usage,
              case .number(let input)? = o["prompt_tokens"], case .number(let output)? = o["completion_tokens"]
        else { return nil }
        return "发 \(Int(input))，收 \(Int(output))"
    }
}
