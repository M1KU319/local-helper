import SwiftUI
import SecretaryCore
import SecretaryCollect

/// 手写页（iPhone 和 Mac 共用）：写一条记录，或者更正以前的一条。原样记下，App 不改、不补、不解释。
/// 写下就存在这台设备上；配好对就送到 Mac，没配对就先留着。
struct NotesView: View {
    @Environment(CollectHub.self) private var hub: CollectHub?
    @Environment(\.collectFailure) private var collectFailure

    var body: some View {
        Group {
            if let hub {
                NotesList(hub: hub)
            } else {
                ContentUnavailableView("手写用不了", systemImage: "square.and.pencil", description: Text(collectFailure ?? ""))
            }
        }
        .navigationTitle("手写")
    }
}

private struct NotesList: View {
    @Environment(Router.self) private var router
    let hub: CollectHub
    @State private var saving = false
    @State private var correcting: ManualNote?
    /// 正在问删不删的：框里的字照它写，点了也照它删。
    @State private var deleting: NoteRemoval?
    @State private var failure: String?

    var body: some View {
        let notes = hub.status.notes
        Form {
            PairSection()
            editor
            NotedSection(note: "写下就不能改。写错了点“更正”另写一条，原来的那条也留着。") {
                if notes.isEmpty {
                    Text("还没写过").foregroundStyle(.secondary)
                }
                if let problem = hub.notesProblem {
                    Text(problem).font(.caption).foregroundStyle(.orange)
                }
                if let unchecked = hub.status.unchecked[.manual] {
                    Text(unchecked).font(.caption).foregroundStyle(.orange)
                }
                ForEach(notes, id: \.key) { note in
                    NoteRow(note: note, original: notes.first { $0.key == note.targetKey }, paired: hub.status.paired,
                            canCorrect: note.canCorrect(on: hub.status.device),
                            correct: { correcting = note }, delete: { deleting = NoteRemoval(note.key, in: hub.status.notes) })
                }
            } header: {
                Text("写过的")
            }
            if hub.status.notesAside {
                BrokenCopySection(what: "以前坏过的手写清单还放在旁边（notes.broken.json）。里面可能有上面已经没有的话，也可能有你删过的、在 Mac 上彻底删过的。",
                                  note: "删手写的时候，里面认得出是同一条的一起去掉；别的不替你删，也不去问 Mac 删没删。",
                                  warning: "没送到过 Mac、列表里也没有的话，可能只剩这一份：删了就没有了。列表里的、等着送的、Mac 上的不动。") {
                    try await hub.dropBrokenNotes()
                }
            }
        }
        .formStyle(.grouped)
        .scrollDismissesKeyboard(.interactively)
        .task { await hub.refresh() }
        .sheet(item: $correcting) { CorrectionSheet(original: $0, hub: hub) }
        .confirmationDialog("删掉这一条？", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible, presenting: deleting) { shown in
            Button(shown.button, role: .destructive) { delete(shown) }
            Button("先不删", role: .cancel) {}
        } message: { shown in
            Text(shown.text)
        }
        .errorAlert($failure)
    }

    /// 写一条。没存下的草稿放在 `Router` 里：切走、关了窗口再回来还在。
    @ViewBuilder private var editor: some View {
        @Bindable var router = router
        let problem = ManualNote.problem(text: router.draft, ref: router.draftRef)
        NotedSection(note: "标签是给你自己看的几个字，比如“家里/水表”：原样记下，不打开、不查它指的是什么。") {
            TextEditor(text: $router.draft)
                .frame(minHeight: 110)
                .accessibilityLabel("写一条记录")
            TextField("标签（可以不写）", text: $router.draftRef)
            if !router.draft.isEmpty, let problem {
                Text(problem).font(.caption).foregroundStyle(.orange)
            }
            Button("存下", action: save)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(problem != nil || saving)
        } header: {
            Text("写一条")
        }
    }

    private func save() {
        let (text, ref) = (router.draft, router.draftRef)
        saving = true
        Task {
            do {
                try await hub.addNote(text, ref: ref)
                // 存的时候又接着打了字：留着，不清掉。
                if router.draft == text { router.draft = "" }
                if router.draftRef == ref { router.draftRef = "" }
            } catch {
                failure = "没存下：\(CollectError.message(error))"
            }
            saving = false
        }
    }

    private func delete(_ shown: NoteRemoval) {
        Task {
            do {
                // 框开着的时候变了（送到了、又写了更正）：什么都没删，照现在的样子再问一遍。
                if let now = try await hub.deleteNote(shown) { deleting = now }
            } catch {
                let marked = hub.status.notes.contains { $0.key == shown.key && $0.deleting == true }
                failure = (marked ? "没删完，下次打开接着删：" : "没删成：") + CollectError.message(error)
            }
        }
    }
}

private struct NoteRow: View {
    let note: ManualNote
    /// 更正的是哪一条；不在清单里了是 nil。
    let original: ManualNote?
    let paired: Bool
    let canCorrect: Bool
    let correct: () -> Void
    let delete: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            if note.kind == .correction {
                Text(original.map { "更正：“\($0.text.prefix(40))\($0.text.count > 40 ? "…" : "")”" } ?? "更正以前的一条")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text(verbatim: note.text).textSelection(.enabled)
            if let ref = note.ref {
                Label { Text(verbatim: ref) } icon: { Image(systemName: "tag") }
                    .font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 14) {
                Text("\(Fmt.short(note.writtenMs)) · \(note.statusText(paired: paired))")
                    .font(.caption)
                    .foregroundStyle(note.state == .quarantined ? Color.orange : Color.secondary)
                Spacer()
                if canCorrect {
                    Button("更正", action: correct).buttonStyle(.borderless)
                }
                if note.deleting != true {
                    Button("删除", role: .destructive, action: delete).buttonStyle(.borderless)
                }
            }
        }
        .padding(.vertical, 3)
    }
}

/// 更正一条：上面是原来写的，下面写对的。另存一条，原来的不动。
private struct CorrectionSheet: View {
    let original: ManualNote
    let hub: CollectHub
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var saving = false
    @State private var failure: String?

    var body: some View {
        let problem = ManualNote.problem(text: text)
        NavigationStack {
            Form {
                Section("原来写的") {
                    Text(verbatim: original.text).textSelection(.enabled)
                }
                NotedSection(note: "另存一条更正，原来的那条不动，两条都会在 Mac 上。") {
                    TextEditor(text: $text)
                        .frame(minHeight: 110)
                        .accessibilityLabel("写更正")
                    if !text.isEmpty, let problem {
                        Text(problem).font(.caption).foregroundStyle(.orange)
                    }
                } header: {
                    Text("更正")
                }
            }
            .formStyle(.grouped)
            .navigationTitle("更正")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("存下更正", action: save).disabled(problem != nil || saving)
                }
            }
        }
        #if os(macOS)
        .frame(width: 480, height: 420)
        #endif
        .interactiveDismissDisabled(!text.isEmpty)
        .errorAlert($failure)
    }

    private func save() {
        saving = true
        Task {
            do {
                try await hub.addCorrection(text, of: original.id)
                dismiss()
            } catch {
                failure = "没存下：\(CollectError.message(error))"
            }
            saving = false
        }
    }
}
