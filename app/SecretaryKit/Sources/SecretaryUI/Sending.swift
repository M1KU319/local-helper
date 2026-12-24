import Foundation
import SecretaryCore

/// 点了按钮、还在路上的那几件：回来以前同一件不再送第二遍，它的按钮也点不了。没成的原因留着给界面说。
@MainActor
@Observable
final class Sending {
    private(set) var ids: Set<String> = []
    var failure: String?

    @discardableResult
    func run(_ id: String, _ work: @escaping @MainActor () async throws -> Void) -> Task<Void, Never>? {
        guard ids.insert(id).inserted else { return nil }
        return Task {
            defer { ids.remove(id) }
            do {
                try await work()
            } catch {
                failure = SecretaryError.message(error)
            }
        }
    }
}
