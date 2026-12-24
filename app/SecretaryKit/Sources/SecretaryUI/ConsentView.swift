import SwiftUI
import SecretaryCore

/// 发不发云端（接口 3.13）：你本人和家里人的五类私事，每一类先问我、可以发、不发。只有在这里点和点对话里的卡片才改得了。
/// 进这一页取一次；别处改了、连上了重新取。取不到就说取不到，不拿上一次的当现在的。
struct ConsentView: View {
    @Environment(AppModel.self) private var model
    @State private var unreachable: String?
    @State private var failure: String?

    static let note = "名字、号码会换成代号再发；只认你在这里和对话里的卡片上点的，说的话只会让它停下来问你。"

    var body: some View {
        Group {
            if let consents = model.consents {
                Form {
                    Section {
                        Text(Self.note).font(.callout).foregroundStyle(.secondary)
                    }
                    Section {
                        ForEach(consents) { row($0) }
                    }
                }
                .formStyle(.grouped)
            } else if let unreachable {
                ContentUnavailableView {
                    Label("取不到", systemImage: "exclamationmark.icloud")
                } description: {
                    Text(unreachable)
                } actions: {
                    Button("再取一次") { Task { await load() } }
                }
            } else {
                ProgressView("正在从 Mac 上取…").frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .navigationTitle("发不发云端")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task(id: Reload(news: model.consentNews, online: model.connection == .online)) { await load() }
        .errorAlert($failure)
    }

    private struct Reload: Equatable {
        var news: Int
        var online: Bool
    }

    private func row(_ c: Consent) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(c.name)
            Picker(c.name, selection: Binding(get: { c.choice }, set: { choose($0, c) })) {
                ForEach(Consent.Choice.allCases, id: \.self) { Text(Self.label($0)).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .disabled(model.choosing.contains(c.topic))
            if let why = c.why { Text(why).font(.caption).foregroundStyle(.secondary) }
        }
        .padding(.vertical, 2)
    }

    static func label(_ choice: Consent.Choice) -> String {
        switch choice {
        case .ask: "先问我"
        case .send: "可以发"
        case .stay: "不发"
        }
    }

    private func choose(_ choice: Consent.Choice, _ c: Consent) {
        Task {
            do {
                try await model.choose(choice, for: c.topic)
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }

    private func load() async {
        do {
            try await model.loadConsents()
            unreachable = nil
        } catch {
            if !Task.isCancelled { unreachable = SecretaryError.message(error) }
        }
    }
}

#if os(macOS)
/// Mac 的设置窗口里打开的那一张。
struct ConsentSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ConsentView()
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
                }
        }
        .frame(width: 480, height: 620)
    }
}
#endif
