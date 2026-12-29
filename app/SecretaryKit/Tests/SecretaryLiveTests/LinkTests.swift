import CryptoKit
import Foundation
import Testing
import SecretaryCore
@testable import SecretaryLive

/// 连接上的事：时差错了怎么改回来，配对和忘掉配对交错，取消，外层（谁都能写的那一层）乱来。
struct LinkTests {
    let gateway = MockGateway()
    let store = MemoryCredentialStore()

    func client(slowest: Duration = .seconds(10)) -> LiveSecretaryClient {
        LiveSecretaryClient(store: store, endpoint: .local, session: MockURLProtocol.session, slowest: slowest,
                            newSigningKey: { .software(P256.Signing.PrivateKey()) })
    }

    func invite() throws -> PairInvite { try PairInvite(line: gateway.invite(), nowMs: Clock.nowMs) }

    /// 配好对的一份，时差改成 `offset`。
    func paired(offset: Int? = nil, slowest: Duration = .seconds(10)) async throws -> LiveSecretaryClient {
        _ = try await client().pair(invite(), as: mac)
        if let offset {
            var identity = try #require(try store.load())
            identity.credentials.clockOffsetMs = offset
            try store.save(identity)
        }
        return client(slowest: slowest)
    }

    var offset: Int { get throws { try #require(try store.load()).credentials.clockOffsetMs } }
    var requests: Int { gateway.with { $0.headers.count } }

    // MARK: 时差

    /// 存着的时差错了、两边的钟都对：hello 自己改回来。
    @Test func aWrongOffsetHeals() async throws {
        let c = try await paired(offset: 300_000)
        await #expect(throws: SecretaryError.clockSkew) { try await c.sync(after: "0", limit: 1, wait: 0) }
        _ = try await c.hello(mac)
        #expect(try abs(offset) < 1000)
        _ = try await c.sync(after: "0", limit: 1, wait: 0)
    }

    /// 这台设备的钟真的差得多：只再试一次，还是说时间不对，存着的不动。没有时差可改的不再试。
    @Test func aWrongClockIsTriedOnceMore() async throws {
        for (stored, tries) in [(500_000, 2), (0, 1)] {
            gateway.with { $0.clockSkewMs = 0; $0.codes = ["3fa1-09bc-77de"] }
            let c = try await paired(offset: stored)
            gateway.with { $0.clockSkewMs = -300_000 }
            let before = requests
            await #expect(throws: SecretaryError.clockSkew) { try await c.hello(mac) }
            #expect(requests - before == tries)
            #expect(try offset == stored)
        }
    }

    /// 回答拖得久的那次不拿来算时差：配对记 0，hello 留着原来的，靠 0 才通的记 0。
    @Test func aSlowAnswerDoesNotSetTheOffset() async throws {
        gateway.with { $0.clockSkewMs = 30_000 }
        _ = try await client(slowest: .zero).pair(invite(), as: mac)
        #expect(try offset == 0)
        gateway.with { $0.codes = ["3fa1-09bc-77de"] }
        _ = try await paired(offset: 20_000, slowest: .zero).hello(mac)
        #expect(try offset == 20_000)
        gateway.with { $0.codes = ["3fa1-09bc-77de"] }
        _ = try await paired(offset: 300_000, slowest: .zero).hello(mac)
        #expect(try offset == 0)
        // 不慢的照算。
        _ = try await client().hello(mac)
        #expect(try abs(offset - 30_000) < 1000)
    }

    /// 按下发送的时刻折成 Mac 的时间再送。
    @Test func writtenIsInTheMacsTime() async throws {
        let c = try await paired(offset: 20_000)
        _ = try? await collect(c.send(SendRequest(conversationID: "c1", messageID: "q1", text: "你好", writtenMs: 1_000_000)))
        let body = gateway.with { $0.envelopes.last!["body"] as! [String: Any] }
        #expect(body["written_ms"] as? Int == 1_020_000)
    }

    // MARK: 配对和忘掉配对交错

    /// 配对的回答在路上，忘掉了配对（或另一次先配好了）：回来以后不写。
    @Test func aLatePairIsNotWritten() async throws {
        let c = try await paired()
        let hold = Hold()
        gateway.with { $0.codes = ["3fa1-09bc-77de"]; $0.hold = hold }
        let late = Task { try await c.pair(invite(), as: mac) }
        try await hold.arrived()
        try await c.forget()
        hold.open()
        await #expect(throws: SecretaryError.notPaired) { try await late.value }
        #expect(try store.load() == nil)
        #expect(try await c.paired == false)
    }

    // MARK: 取消

    /// 自己取消的（退到后台、忘掉配对）说取消了，不说断线。
    @Test func aCancelledSyncSaysCancelled() async throws {
        let c = try await paired()
        let hold = Hold()
        gateway.with { $0.hold = hold }
        let sync = Task { try await c.sync(after: "0", limit: 10, wait: 0) }
        try await hold.arrived()
        sync.cancel()
        await #expect(throws: CancellationError.self) { _ = try await sync.value }
        hold.open()
    }

    // MARK: 外层乱来

    /// 外层叫转到别处：不跟，当成连不上。传文件也一样。
    @Test func redirectsAreNotFollowed() async throws {
        let c = try await paired(), other = MockGateway()
        gateway.with { $0.redirect = URL(string: other.url) }
        await #expect(throws: SecretaryError.macUnreachable) { try await c.sync(after: "0", limit: 10, wait: 0) }
        await #expect(throws: SecretaryError.macUnreachable) {
            try await c.put(String(repeating: "a", count: 64), BlobChunk(source: "iphone:voice", offset: 0, size: 3, mime: "audio/aac", data: Data("abc".utf8)))
        }
        await #expect(throws: SecretaryError.macUnreachable) {
            try await collect(c.send(SendRequest(conversationID: "c1", messageID: "q1", text: "你好")))
        }
        #expect(other.with { $0.headers.count } == 0)
    }

    /// 外层 200，不是 Mac 的那种回答：解都不解。
    @Test func anotherKindOfAnswerIsNotRead() async throws {
        let c = try await paired()
        gateway.with { $0.contentType = "text/html" }
        await #expect(throws: SecretaryError.badResponse) { try await c.sync(after: "0", limit: 10, wait: 0) }
    }

    /// 外层 400 的正文没完没了：读够 4096 字节就不等了。
    @Test(.timeLimit(.minutes(1))) func anEndlessErrorIsCutShort() async throws {
        let c = try await paired()
        gateway.with { $0.forcedOuter = (400, Data(repeating: 0x20, count: 100_000)); $0.neverEnds = true }
        await #expect(throws: SecretaryError.undecryptable) { try await c.sync(after: "0", limit: 10, wait: 0) }
    }

    /// 数着给了几个字节的流。
    final class Counted: AsyncIteratorProtocol {
        var bytes: [UInt8]
        var given = 0
        init(_ bytes: Data) { self.bytes = Array(bytes) }
        func next() async -> UInt8? {
            guard given < bytes.count else { return nil }
            defer { given += 1 }
            return bytes[given]
        }
    }

    /// 一块最多 16384 + 16 字节，最后一块也是：多一个字节就不收，不往下读。
    @Test func aChunkHasALimit() async throws {
        let limit = 16_400
        var ok = ResponseReader(Counted(VarInt.encode(UInt64(limit)) + Data(count: limit) + [0] + Data(count: limit)))
        #expect(try await ok.nextChunk()?.ciphertext.count == limit)
        let last = try await ok.nextChunk()
        #expect(last?.ciphertext.count == limit && last?.final == true)

        let long = Counted(VarInt.encode(UInt64(limit + 1)) + Data(count: 100_000))
        var reader = ResponseReader(long)
        await #expect(throws: SecretaryError.badResponse) { try await reader.nextChunk() }
        #expect(long.given == 4)
        let endless = Counted([0] + Data(count: 100_000))
        reader = ResponseReader(endless)
        await #expect(throws: SecretaryError.badResponse) { try await reader.nextChunk() }
        #expect(endless.given == limit + 2)
    }

    /// 没加密的块长谁都能写：写得再大也只是解不开，App 不崩。
    @Test func aHugeChunkLengthDoesNotCrash() async {
        await #expect(processExitsWith: .success) {
            for length in [Data(repeating: 0xFF, count: 8), VarInt.encode(1 << 48)] {
                var reader = ResponseReader(DataBytes(data: length + Data([1, 2, 3])).makeAsyncIterator())
                await #expect(throws: SecretaryError.badResponse) { try await reader.nextChunk() }
            }
        }
    }
}
