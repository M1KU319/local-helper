import SwiftUI
import SecretaryCore

/// 配好以后替你打开的两件（通知；Mac 上还有登录时自动打开）里没成的，和各自的原因。成了就去掉。
@MainActor
@Observable
final class Setup {
    enum Step: String, CaseIterable {
        case notifications = "通知"
        case loginItem = "登录时自动打开"
    }

    private(set) var problems: [Step: String] = [:]

    /// 一件一件来，哪一件没成都不挡下一件。
    func run(_ steps: [(Step, @MainActor () async throws -> Void)]) async {
        for (step, work) in steps {
            do {
                try await work()
                problems[step] = nil
            } catch {
                problems[step] = SecretaryError.message(error)
            }
        }
    }

    /// 在设置里打开了，或者他点了“知道了”。
    func clear(_ step: Step) { problems[step] = nil }

    /// 一件一句。
    var lines: [(step: Step, text: String)] {
        Step.allCases.compactMap { s in problems[s].map { (s, "没能打开“\(s.rawValue)”：\($0)。可以在设置里再开一次。") } }
    }
}

/// 配好以后没打开成的，主页面最上面说着，直到打开了或者点了“知道了”。
struct SetupProblem: View {
    var body: some View {
        ForEach(SystemHooks.setup.lines, id: \.step) { line in
            HStack(alignment: .firstTextBaseline) {
                Label(line.text, systemImage: "exclamationmark.triangle")
                Spacer()
                Button("知道了") { SystemHooks.setup.clear(line.step) }.buttonStyle(.borderless)
            }
            .font(.footnote)
            .padding(.horizontal)
            .padding(.vertical, 8)
            .background(.orange.opacity(0.14))
        }
    }
}
