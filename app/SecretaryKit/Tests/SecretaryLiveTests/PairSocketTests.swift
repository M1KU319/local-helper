import Foundation
import Network
import Testing
import SecretaryCore
@testable import SecretaryLive

/// Mac 版跟同一台 Mac 上的后台要配对内容：真的 Unix 套接字，对面是测试里的假后台。
struct PairSocketTests {
    // 套接字的路径最长 104 个字节。
    let path = FileManager.default.temporaryDirectory.appending(path: "lh-\(UUID().uuidString.prefix(8)).sock").path

    /// 有人连就把几段依次写给它、关掉。
    func backend(_ parts: [String]) async throws -> NWListener {
        let tcp = NWParameters.tcp
        tcp.requiredLocalEndpoint = .unix(path: path)
        let listener = try NWListener(using: tcp)
        listener.newConnectionHandler = { c in
            c.start(queue: .global())
            for part in parts {
                c.send(content: Data(part.utf8), completion: .contentProcessed { _ in })
            }
            c.send(content: nil, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { _ in c.cancel() })
        }
        let states = AsyncStream { c in listener.stateUpdateHandler = { c.yield($0) } }
        listener.start(queue: .global())
        for await state in states {
            if case .ready = state { break }
            if case .failed(let error) = state { throw error }
        }
        return listener
    }

    @Test func readsTheLineUntilTheBackendCloses() async throws {
        let line = FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs)
        let listener = try await backend([String(line.prefix(100)), String(line.dropFirst(100))])
        defer { listener.cancel() }
        let got = try await PairSocket(path: path).line()
        #expect(got == line)
        #expect(try PairInvite(line: got, nowMs: Clock.nowMs).code == "3fa1-09bc-77de")
    }

    /// 没有这个文件（后台没起过、正常退出删掉了）。
    @Test func noSocketMeansTheBackendIsDown() async {
        await #expect(throws: SecretaryError.backendDown) { try await PairSocket(path: path).line() }
    }

    /// 文件在、没人听（后台被 kill -9，留下的）。
    @Test func aLeftoverSocketMeansTheBackendIsDown() async throws {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: path.utf8) }
        let bound = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        close(fd)
        defer { unlink(path) }
        try #require(bound == 0 && FileManager.default.fileExists(atPath: path))
        await #expect(throws: SecretaryError.backendDown) { try await PairSocket(path: path).line() }
    }
}
