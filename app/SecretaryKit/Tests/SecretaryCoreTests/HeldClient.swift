import Foundation
import Synchronization
@testable import SecretaryCore

/// 一道门：请求走到这里停住，等测试放行。
actor Gate {
    private var held: [CheckedContinuation<Void, Never>] = []
    private var watchers: [CheckedContinuation<Void, Never>] = []
    private var arrivals = 0
    private var isOpen = false

    func pass() async {
        arrivals += 1
        watchers.forEach { $0.resume() }
        watchers = []
        if !isOpen { await withCheckedContinuation { held.append($0) } }
    }

    /// 等到有请求停在门口。
    func arrived() async {
        if arrivals == 0 { await withCheckedContinuation { watchers.append($0) } }
    }

    func open() {
        isOpen = true
        held.forEach { $0.resume() }
        held = []
    }
}

/// 回答停在半路的后台：每个请求先在 `gate` 门口停住，测试放行以后才给 `answers` 里事先写好的回答。
/// 同步不停（长轮询除外）：`pages` 里一页一页给，给完了就是空页。流由测试自己往里推。
final class HeldClient: SecretaryClient {
    struct Answers: Sendable {
        var reminder: Reminder?
        var memory: MemoryEntry?
        /// “记住的事”那一页：一次取一份，按请求到的先后。
        var pages: [MemoryPage] = []
        var correction: Correction?
        var learn: Learn?
        /// 给了它，`learn` 就是现在的那一问：你点的那张换过了。
        var card: Message?
        var detail: TurnDetail?
        var decisions: DecisionPage?
        /// “发不发云端”那一页：一次取一份，按请求到的先后。
        var consents: [[Consent]] = []
        var consent: Consent?
    }

    let gate = Gate()
    /// 长轮询（`wait` 大于 0 的同步）停在这里。
    let longPoll = Gate()
    let answers: Answers
    private let pages: Mutex<[Result<SyncPage, any Error>]>
    private let asked = Mutex(0)
    /// 还开着几条流（连接）。
    let openStreams = Mutex(0)
    /// 发出去的每一句。
    let sent = Mutex<[SendRequest]>([])
    /// hello 停在这里，放行以后回 `hello` 里的（没给就是连不上）。
    let helloGate = Gate()
    let hello = Mutex<Result<Hello, any Error>>(.failure(SecretaryError.macUnreachable))
    /// 说过几次 hello。
    let hellos = Mutex(0)
    /// 登记推送令牌停在这里；`pushErrors` 里有的先一个个报错，之后都收下。收到的都记着。
    let pushGate = Gate()
    let pushErrors = Mutex<[any Error]>([])
    let pushed = Mutex<[String]>([])
    /// 忘掉配对出这个错；`forgetting` 是忘的时候还要做的（等的时候又发生了别的事）。
    let forgetError = Mutex<(any Error)?>(nil)
    let forgetting = Mutex<(@Sendable () async -> Void)?>(nil)
    /// 问过通知上写什么的那几条，按先后；`banners` 里没有的一直不回答（取消了才断）。回答以前先做 `beforeBanner`。
    let bannersAsked = Mutex<[String]>([])
    let banners = Mutex<[String: Result<Banner, any Error>]>([:])
    let beforeBanner = Mutex<(@Sendable () async -> Void)?>(nil)
    private let streams = Mutex<[AsyncThrowingStream<TurnEvent, any Error>.Continuation]>([])

    init(_ pages: [SyncPage] = [], _ answers: Answers = Answers()) {
        self.pages = Mutex(pages.map { .success($0) })
        self.answers = answers
    }

    func add(_ page: SyncPage) { pages.withLock { $0.append(.success(page)) } }

    /// 下一次同步出这个错。
    func add(error: any Error) { pages.withLock { $0.append(.failure(error)) } }

    /// 往最后一条流里推一个事件。
    func push(_ event: TurnEvent.Kind, n: Int? = nil) {
        _ = streams.withLock { $0.last!.yield(TurnEvent(n: n, kind: event)) }
    }

    func fail(_ error: any Error) { streams.withLock { $0.last!.finish(throwing: error) } }

    private func stream() -> AsyncThrowingStream<TurnEvent, any Error> {
        let (stream, c) = AsyncThrowingStream<TurnEvent, any Error>.makeStream()
        openStreams.withLock { $0 += 1 }
        c.onTermination = { [weak self] _ in self?.openStreams.withLock { $0 -= 1 } }
        streams.withLock { $0.append(c) }
        return stream
    }

    func sync(after cursor: String, limit: Int, wait: Int) async throws -> SyncPage {
        if wait > 0 { await longPoll.pass() }
        return try pages.withLock { $0.isEmpty ? .success(SyncPage(items: [], cursor: cursor, more: false, freshness: [:])) : $0.removeFirst() }.get()
    }

    func send(_ request: SendRequest) -> AsyncThrowingStream<TurnEvent, any Error> {
        sent.withLock { $0.append(request) }
        return stream()
    }
    func events(in conversationID: String, turn: Int, after n: Int?) -> AsyncThrowingStream<TurnEvent, any Error> { stream() }

    func detail(in conversationID: String, turn: Int) async throws -> TurnDetail { await gate.pass(); return answers.detail! }
    func banner(of messageID: String) async throws -> Banner {
        bannersAsked.withLock { $0.append(messageID) }
        await beforeBanner.withLock { $0 }?()
        guard let answer = banners.withLock({ $0[messageID] }) else {
            try await Task.sleep(for: .seconds(60))
            throw SecretaryError.macUnreachable
        }
        return try answer.get()
    }
    func decisions(_ query: DecisionQuery) async throws -> DecisionPage { await gate.pass(); return answers.decisions! }
    func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder { await gate.pass(); return answers.reminder! }
    func memory() async throws -> MemoryPage {
        let i = asked.withLock { $0 += 1; return $0 - 1 }
        await gate.pass()
        return answers.pages[i]
    }

    func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> MemoryEntry { await gate.pass(); return answers.memory! }
    func rewrite(memory id: String, _ line: String?, seen: String) async throws -> MemoryEntry {
        await gate.pass()
        if answers.memory!.line != seen { throw SecretaryError.memoryChanged(answers.memory!) }
        return answers.memory!
    }
    func undo(memory id: String, seen: String) async throws -> MemoryEntry { await gate.pass(); return answers.memory! }
    func undo(correction id: String) async throws -> Correction { await gate.pass(); return answers.correction! }
    func answer(learn id: String, _ answer: LearnAnswer) async throws -> Learn {
        await gate.pass()
        if let card = answers.card { throw SecretaryError.cardChanged(answers.learn!, card) }
        return answers.learn!
    }

    func consents() async throws -> [Consent] {
        let i = asked.withLock { $0 += 1; return $0 - 1 }
        await gate.pass()
        return answers.consents[i]
    }
    func choose(_ choice: Consent.Choice, consent topic: String) async throws -> Consent { await gate.pass(); return answers.consent! }

    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing { .made }
    func localInvite() async throws -> String { fatalError() }
    func hello(_ device: DeviceInfo) async throws -> Hello {
        hellos.withLock { $0 += 1 }
        await helloGate.pass()
        return try hello.withLock { $0 }.get()
    }
    func cancel(in conversationID: String, turn: Int) async throws { fatalError() }
    func registerPush(token: String, env: String) async throws {
        await pushGate.pass()
        if let error = pushErrors.withLock({ $0.isEmpty ? nil : $0.removeFirst() }) { throw error }
        pushed.withLock { $0.append(token) }
    }
    func forget() async throws {
        await forgetting.withLock { $0 }?()
        if let error = forgetError.withLock({ $0 }) { throw error }
    }
    /// 停在半路，放行以后还是读不出来。
    func reopenKeys() async throws -> Pairing? { await gate.pass(); throw SecretaryError.keysUnreadable(.broken) }
    func setKeysAside() async throws -> Pairing? { nil }
}

extension Pairing {
    /// 编的一份配对。
    static let made = Pairing(deviceID: "dev_0123456789abcdef", url: "https://s.example.org/lh", local: "http://mac.test/lh", pairedMs: 1)
}

extension Hello {
    static let ok = Hello(deviceID: "dev_0123456789abcdef", protocols: [1], serverVersion: "编的", serverTimeMs: 1)
}
