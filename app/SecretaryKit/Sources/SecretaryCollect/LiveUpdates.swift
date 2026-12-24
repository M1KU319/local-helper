import Foundation
import SecretaryCore

/// 一直收连续定位（`updates` 每次给一条新的流）。流断了（系统抛错，或者自己结束了）：记一笔停过、为什么，等一会儿重新起。
/// 不重新起的话，连续点从这时起就没了，到下次打开 App 才有。
func followLive<Updates: AsyncSequence>(_ updates: @Sendable () -> Updates, now: @Sendable () -> Int = { Clock.nowMs },
                                        pause: @Sendable () async throws -> Void,
                                        yield: @Sendable (LocationEvent) -> Void) async where Updates.Element == LocationPoint? {
    while !Task.isCancelled {
        var why = "系统把它停了"
        do {
            for try await point in updates() {
                if let point { yield(.points([point])) }
            }
        } catch {
            why = error.localizedDescription
        }
        guard !Task.isCancelled else { return }
        yield(.liveStopped(LiveStop(atMs: now(), why: why)))
        guard (try? await pause()) != nil else { return }
    }
}
