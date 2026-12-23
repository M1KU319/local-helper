#if os(macOS)
import Foundation
import Network
import SecretaryCore

/// 同一台 Mac 上的后台给配对内容的口（接口 2.1）：一个只有本用户连得上的 Unix 套接字，连上就写来一行、关掉。
public struct PairSocket: Sendable {
    let path: String

    public init(path: String) {
        self.path = path
    }

    /// 这个 App 的：`~/Library/Application Support/<bundle id>/pair.sock`。测试用的那份 bundle id 不同，找到的是联调入口的。
    public static func forThisApp() -> PairSocket {
        PairSocket(path: URL.applicationSupportDirectory.appending(path: "\(Bundle.main.bundleIdentifier!)/pair.sock").path)
    }

    /// 配对的那一行。没有这个套接字、没人在听，都是后台没在跑。
    public func line() async throws -> String {
        let connection = NWConnection(to: .unix(path: path), using: .tcp)
        defer { connection.cancel() }
        let states = AsyncStream { c in connection.stateUpdateHandler = { c.yield($0) } }
        connection.start(queue: .global())
        for await state in states {
            switch state {
            case .waiting, .failed: throw SecretaryError.backendDown
            case .ready: return try await connection.everything()
            default: continue
            }
        }
        throw CancellationError()
    }
}

private extension NWConnection {
    /// 读到对方关掉为止。
    func everything() async throws -> String {
        var all = Data(), end = false
        while !end {
            let part: Data
            (part, end) = try await withCheckedThrowingContinuation { done in
                receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, end, error in
                    if let error { done.resume(throwing: error) } else { done.resume(returning: (data ?? Data(), end)) }
                }
            }
            all += part
        }
        return String(decoding: all, as: UTF8.self)
    }
}
#endif
