import Foundation
import Observation

/// 配对和连接的状态。界面只读它、调它；它只通过 `SecretaryClient` 和 Mac 说话。
/// 记录怎么存、怎么送，在 SecretaryCollect 的 `CollectHub`：连上了，由 `onOnline` 叫它送一轮。
@MainActor
@Observable
public final class AppModel {
    public enum Connection: Hashable, Sendable {
        case idle
        case connecting
        case online
        case offline(String)
    }

    public let client: any SecretaryClient
    public let device: DeviceInfo

    public private(set) var pairing: Pairing?
    /// 存着的配对钥匙现在读不出来（iPhone 重启后还没解锁过、内容坏了）：不知道配没配，不是没配对。能读了自己接着用（`reopen`）。
    public private(set) var keysProblem: KeysProblem?
    /// App 在你眼前时又读过一次，还是读不出来：配对页上给出“重新配对”。
    public private(set) var keysStuck = false
    public private(set) var connection: Connection = .idle

    /// hello 通了：把发件箱里的送一轮。等它送完再等下一次。
    @ObservationIgnored public var onOnline: (@MainActor () async -> Void)?
    /// 连着的话，隔多久再说一次 hello、再送一轮（对时间、拿新的钥匙）。
    @ObservationIgnored public var helloEvery: Duration = .seconds(15 * 60)
    /// 出错后隔多久再连；接着又出错就加倍，最多和 `helloEvery` 一样。
    @ObservationIgnored public var retryAfter: Duration = .seconds(10)
    @ObservationIgnored private var loop: Task<Void, Never>?
    /// 正开着用（iPhone 在前台；Mac 一直是）。
    @ObservationIgnored private var active = false

    /// `pairing` 是客户端存着的配对（没配对为 nil）；读不出来的话 `keysProblem` 是原因。
    public init(client: any SecretaryClient, device: DeviceInfo, pairing: Pairing?, keysProblem: KeysProblem? = nil) {
        self.client = client
        self.device = device
        self.pairing = pairing
        self.keysProblem = keysProblem
    }

    /// 配好对了。钥匙读不出来时也是 false：要分清是不是真的没配对，看 `keysProblem`。
    public var isPaired: Bool { pairing != nil }

    // MARK: - 配对

    #if os(macOS)
    /// 和这台 Mac 上的后台配对：跟它要一份配对的内容，马上用掉。
    public func pairHere() async throws {
        try await pair(line: client.localInvite())
    }
    #endif

    /// 配对的那一行：iPhone 扫到的，或这台 Mac 上的后台给的。
    public func pair(line: String) async throws {
        let invite = try PairInvite(line: line, nowMs: Clock.nowMs)
        pairing = try await client.pair(invite, as: device)
        stop()
        setActive(true)
    }

    /// 上次没读出来的配对钥匙再读一次。回到前台、手机解锁以后调；读出来过的什么都不做。
    public func reopen() async {
        guard keysProblem != nil else { return }
        do {
            opened(try await client.reopenKeys())
        } catch {
            // 等的时候已经读出来了、已经重新配了：这个晚到的结果不算。
            guard keysProblem != nil else { return }
            if case SecretaryError.keysUnreadable(let why) = error { keysProblem = why }
            keysStuck = active
        }
    }

    /// 你在配对页上点了“重新配对”：再读一次，还是读不出来就把坏的那份改名放到一边。没送的记录、录音都不动。
    public func setKeysAside() async throws {
        opened(try await client.setKeysAside())
    }

    /// 钥匙读出来了（`pairing` 为 nil 是没配对）：接着用。
    private func opened(_ pairing: Pairing?) {
        guard keysProblem != nil else { return }        // 另一次先读出来了
        self.pairing = pairing
        keysProblem = nil
        keysStuck = false
        if isPaired, active { setActive(true) }
    }

    /// 在这台设备上忘掉配对：只删本机的钥匙和配对信息。没送的记录、录音、手写的记录、各类开关都留着，再配对以后接着送。
    /// 吊销设备在 Mac 上做。先停下再忘：还在路上的 hello 不会把钥匙写回来。没忘成的话接着用。
    public func forgetPairing() async throws {
        stop()
        do {
            try await client.forget()
        } catch {
            if active { setActive(true) }
            throw error
        }
        setActive(false)        // 等的时候又回到前台过，会又开始
        pairing = nil
        connection = .idle
    }

    // MARK: - 连着

    /// 前台（iPhone）或一直（Mac）调 `true`：先 hello，再送一轮，隔一阵重来。退到后台调 `false`。
    public func setActive(_ active: Bool) {
        self.active = active
        if active, keysProblem != nil { Task { await reopen() } }       // 读出来了再开始连
        if active, isPaired, loop == nil {
            loop = Task { await self.run() }
        } else if !active {
            stop()
        }
    }

    /// 不等下一次了，现在就连（你点了“现在连一次”）。
    public func reconnect() {
        guard active else { return }
        stop()
        setActive(true)
    }

    var isRunning: Bool { loop != nil }

    private func stop() {
        loop?.cancel()
        loop = nil
    }

    private func run() async {
        var wait = retryAfter
        while !Task.isCancelled {
            do {
                if connection != .online { connection = .connecting }
                let hello = try await client.hello(device)
                try Task.checkCancellation()
                guard hello.protocols.contains(1) else { throw SecretaryError.outdated }
                connection = .online
                wait = retryAfter
                await onOnline?()
                // 隔一阵再说一次 hello：Mac 的钥匙每 30 天换一把，新的只从 hello 里来。
                try await Task.sleep(for: helloEvery)
            } catch {
                if Task.isCancelled { return }      // 停下以后才出的错：新的状态已经不归这个循环管了
                connection = .offline(SecretaryError.message(error))
                try? await Task.sleep(for: wait)
                wait = min(wait * 2, max(helloEvery, retryAfter))
            }
        }
    }
}
