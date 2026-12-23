import Foundation
import Observation

/// 正在收的一轮：边收边显示。收到 `done` 就整个换成那条完整的回答，这里删掉。
public struct LiveTurn: Sendable, Hashable {
    public var questionID: String
    /// 后台收下（`accepted`）后才有。
    public var turn: Int?
    public var stage: Stage?
    public var text = ""
    /// 收到的最大事件号：断线后从这里接着收；号不比它大的 `delta` 是重复的，丢掉。
    public var lastN: Int?
    public var stopping = false
    /// 流断了的说明。回答还在 Mac 上继续，再打开这个对话时接着收，同步也会补上。
    public var detached: String?

    public init(questionID: String, turn: Int? = nil) {
        self.questionID = questionID
        self.turn = turn
    }
}

/// 刚发现在 Mac 上彻底删了的（同步里的删除通知，或发消息、看一轮、改提醒时回 410 erased）。
/// 界面说一句；`conversationID` 不为空时，正开着这个对话就退回列表。
public struct Erasure: Sendable, Hashable, Identifiable {
    public let id = UUID()
    public var conversationID: String?
    public var text: String
}

/// 界面的全部状态。界面只读它、调它；它只通过 `SecretaryClient` 和后台说话。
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
    @ObservationIgnored private let store: FileStore?

    public private(set) var pairing: Pairing?
    public private(set) var notifications: Bool
    public private(set) var cache: Cache
    /// 对话编号 → 正在收的一轮。
    public private(set) var live: [String: LiveTurn] = [:]
    public private(set) var connection: Connection = .idle
    /// Mac 上配没配云端（hello 里说的）。没配：每一轮只在 Mac 上答。
    public private(set) var cloud = true
    /// 正在看的对话：它的新消息直接算已读，它正在跑的轮次自动接着收。
    public private(set) var openConversationID: String?
    /// 刚发现删了的：界面说一句（看完调 `dismissErasure`）。
    public private(set) var erasure: Erasure?
    /// “记住的事”那一页：在用的每一条，照 Mac 上两个文件里的先后；刚去掉的留在原处，好撤回。没取过是 nil。不存本机。
    public private(set) var memory: [MemoryEntry]?
    /// 同步里来了记住的事（对话里说的、改的、学来的、删掉的）就加一：那一页开着就重新取。
    public private(set) var memoryNews = 0
    /// 在这一页改过几次：取的时候又改了，取到的是改以前的，再取一次。
    @ObservationIgnored private var memoryEdits = 0

    /// 新来的秘书消息（不在正看着的对话里；第一次同步带来的旧消息、来的时候已经好了的后台毛病不算）：Mac 版用它弹本机通知。
    /// 参数是消息和对话标题。
    @ObservationIgnored public var onArrival: (@MainActor (Message, String) -> Void)?
    /// 没配对时拿到的推送令牌（十六进制、环境）：配对以后马上送（`pair(line:)`）。
    @ObservationIgnored private(set) var unsentPush: (token: String, env: String)?
    /// 删除通知里的口述备忘（iPhone：录音页那一行和缓存的文字删掉）。做完才往下走，游标在这之后才存。
    @ObservationIgnored public var onErasedMemos: (@MainActor ([String]) async -> Void)?
    /// 长轮询等几秒（接口上限 50）。
    @ObservationIgnored public var syncWait = 50
    /// 同步出错后隔多久再连。
    @ObservationIgnored public var retryAfter: Duration = .seconds(10)
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var followers: [UUID: Task<Void, Never>] = [:]

    /// `pairing` 是客户端存着的配对（没配对为 nil）。`store` 为 nil 时只在内存里（测试用）。
    public init(client: any SecretaryClient, device: DeviceInfo, store: FileStore?, pairing: Pairing?) throws {
        self.client = client
        self.device = device
        self.store = store
        self.pairing = pairing
        notifications = try store?.loadDevice().notifications ?? false
        cache = store?.loadCache() ?? Cache()
    }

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
        cache = Cache()
        saveCache()
        setActive(true)
        // 没配对时拿到的推送令牌，现在送。送不成和平时一样只记一句：每次启动都会再登记一次。
        if let push = unsentPush {
            unsentPush = nil
            do {
                try await client.registerPush(token: push.token, env: push.env)
            } catch {
                print("推送令牌登记失败：\(SecretaryError.message(error))")
            }
        }
    }

    /// 在这台设备上忘掉配对（删掉本机的钥匙），回到配对页。吊销设备在 Mac 上做。
    public func forgetPairing() async throws {
        setActive(false)
        for task in followers.values { task.cancel() }
        followers = [:]
        live = [:]
        try await client.forget()
        pairing = nil
        cache = Cache()
        memory = nil
        connection = .idle
        saveCache()
    }

    /// iPhone 拿到推送令牌（每次都登记，令牌会变）。`env`：Debug 编译是 `sandbox`，否则 `production`。
    /// 还没配对（没配对也能录音，第一次点开始录时就问了通知）：先留着，配对以后送。
    public func registerPush(token: Data, env: String) async throws {
        let hex = token.map { String(format: "%02x", $0) }.joined()
        guard isPaired else {
            unsentPush = (hex, env)
            return
        }
        try await client.registerPush(token: hex, env: env)
    }

    public func setNotifications(_ on: Bool) {
        notifications = on
        saveDevice()
    }

    // MARK: - 同步

    /// 前台（iPhone）或一直（Mac）调 `true`：先 hello，再一直长轮询同步。退到后台调 `false`。
    public func setActive(_ active: Bool) {
        if active, isPaired, loop == nil {
            loop = Task { await self.run() }
        } else if !active {
            loop?.cancel()
            loop = nil
        }
    }

    private func run() async {
        while !Task.isCancelled {
            do {
                connection = .connecting
                let hello = try await client.hello(device)
                guard hello.protocols.contains(1) else { throw SecretaryError.outdated }
                cloud = hello.cloud ?? true
                // hello 通了就算连上：之后的长轮询一等就是 50 秒。
                connection = .online
                while !Task.isCancelled {
                    try await syncOnce(wait: syncWait)
                }
            } catch is CancellationError {
                return
            } catch {
                connection = .offline(SecretaryError.message(error))
                try? await Task.sleep(for: retryAfter)
            }
        }
    }

    /// 按游标一直取到最新。第一次（刚配对、清空过，中途断了接着取的也是）取全部：取完全部算已读，不弹通知。
    public func syncOnce(wait: Int) async throws {
        let first = cache.syncedMs == nil
        var page: SyncPage
        do {
            page = try await client.sync(after: cache.cursor, limit: 500, wait: first ? 0 : wait)
        } catch SecretaryError.api(_, "cursor_reset", _, _) {
            // 后台的库换过：清掉本地，从 0 重来。
            cache = Cache()
            try await syncOnce(wait: 0)
            return
        }
        var fresh = absorb(page)
        await eraseMemos(page)
        while page.more {
            page = try await client.sync(after: cache.cursor, limit: 500, wait: 0)
            fresh += absorb(page)
            await eraseMemos(page)
        }
        if first {
            cache.markAllRead()
        } else {
            // 都取完了再弹，照每一条最后的样子：后面几页里又改成好了的、删掉了的不弹。
            for m in fresh where m.conversationID != openConversationID {
                if let now = cache.messages[m.conversationID]?.first(where: { $0.id == m.id }), now.fixedMs == nil { announce(now) }
            }
        }
        cache.syncedMs = Clock.nowMs
        connection = .online
        saveCache()
        if let open = openConversationID { attachIfRunning(open) }
    }

    /// 删除通知里的口述备忘交给录音页那一层（`onErasedMemos`），等它删完。
    private func eraseMemos(_ page: SyncPage) async {
        var ids: [String] = []
        for case .erased(_, let e) in page.items { ids += e.memos }
        if !ids.isEmpty { await onErasedMemos?(ids) }
    }

    /// 合并一页。返回第一次见的秘书消息。
    private func absorb(_ page: SyncPage) -> [Message] {
        // 删除通知：正在收的那几轮停下；“记住的事”那一页上的拿走（刚去掉、还划着的也是）；正开着的对话没了就说一句（界面退回列表）。
        for case .erased(_, let e) in page.items {
            memory?.removeAll { e.memory.contains($0.id) }
            for key in e.turns where live[key.conversationID]?.turn == key.turn { live[key.conversationID] = nil }
            for id in e.conversations {
                live[id] = nil
                if id == openConversationID {
                    erasure = Erasure(conversationID: id, text: SecretaryError.erased("这个对话").message)
                }
            }
        }
        let fresh = cache.apply(page)
        if page.items.contains(where: \.touchesMemory) { memoryNews += 1 }
        if let open = openConversationID { cache.markRead(open) }
        // 同步先带来了这一轮的结局（比如流断了）：不用再边收边显示了。
        for case .turn(_, let t) in page.items where t.status != .sent && live[t.conversationID]?.turn == t.turn {
            live[t.conversationID] = nil
        }
        return fresh
    }

    // MARK: - 对话

    public var conversations: [Conversation] { cache.conversationList }

    public func messages(in conversationID: String) -> [Message] {
        cache.messages[conversationID] ?? []
    }

    public func title(of conversationID: String) -> String {
        cache.conversations[conversationID]?.title ?? "新对话"
    }

    public func isRunning(_ conversationID: String) -> Bool {
        live[conversationID] != nil || cache.runningTurn(in: conversationID) != nil
    }

    /// 打开一个对话：标已读；它有正在跑的轮次（比如另一台设备问的）就接着收。
    public func open(_ conversationID: String) {
        openConversationID = conversationID
        cache.markRead(conversationID)
        saveCache()
        attachIfRunning(conversationID)
    }

    public func close(_ conversationID: String) {
        if openConversationID == conversationID { openConversationID = nil }
    }

    /// 发一条。对话编号没见过就是新对话，后台收到第一条时建。
    public func send(_ text: String, in conversationID: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, live[conversationID] == nil else { return }
        let message = Message(id: UUID().uuidString.lowercased(), conversationID: conversationID, seq: nil,
                              role: .user, proactive: false, text: text, createdMs: Clock.nowMs,
                              deviceID: pairing?.deviceID, turn: nil)
        if cache.conversations[conversationID] == nil {
            cache.conversations[conversationID] = Conversation(id: conversationID, title: text.scalarPrefix(20),
                                                               createdMs: message.createdMs)
        }
        cache.merge(message)
        saveCache()
        start(message)
    }

    /// 没发出去的那条用同一个编号再发：后台见过就不新建，从头回放。
    public func resend(_ messageID: String, in conversationID: String) {
        guard live[conversationID] == nil,
              let message = cache.messages[conversationID]?.first(where: { $0.id == messageID }) else { return }
        cache.unsent[messageID] = nil
        start(message)
    }

    /// 停止正在跑的一轮。流里随后出 `error`（`cancelled`）。
    public func stop(_ conversationID: String) async throws {
        guard let l = live[conversationID], let turn = l.turn else { return }
        live[conversationID]?.stopping = true
        do {
            try await client.cancel(in: conversationID, turn: turn)
        } catch SecretaryError.api(410, "erased", _, _) {
            eraseTurn(TurnKey(conversationID: conversationID, turn: turn), question: l.questionID)
        } catch {
            live[conversationID]?.stopping = false
            throw error
        }
    }

    private func start(_ message: Message) {
        live[message.conversationID] = LiveTurn(questionID: message.id)
        let request = SendRequest(conversationID: message.conversationID, messageID: message.id, text: message.text,
                                  tz: TimeZone.current.identifier)
        follow(client.send(request), in: message.conversationID, question: message.id)
    }

    private func attachIfRunning(_ conversationID: String) {
        guard live[conversationID]?.detached != nil || live[conversationID] == nil,
              let turn = cache.runningTurn(in: conversationID),
              let question = cache.messages[conversationID]?.last(where: { $0.role == .user && $0.turn == turn })
        else { return }
        var after: Int?
        if var l = live[conversationID], l.turn == turn {
            after = l.lastN
            l.detached = nil
            live[conversationID] = l
        } else {
            live[conversationID] = LiveTurn(questionID: question.id, turn: turn)
        }
        follow(client.events(in: conversationID, turn: turn, after: after), in: conversationID, question: question.id)
    }

    /// 收一条流，直到 `done` 或 `error`。每条流只动它自己那一轮（按提问的编号认）的显示。
    private func follow(_ stream: AsyncThrowingStream<TurnEvent, any Error>, in conversationID: String, question: String) {
        let token = UUID()
        followers[token] = Task {
            defer { followers[token] = nil }
            do {
                for try await event in stream {
                    if handle(event, in: conversationID, question: question) { return }
                }
                throw SecretaryError.incomplete
            } catch is CancellationError {
            } catch {
                lost(error, in: conversationID, question: question)
            }
        }
    }

    /// 处理一个事件。返回这一轮是不是结束了（`done` 或 `error`）。
    private func handle(_ event: TurnEvent, in conversationID: String, question: String) -> Bool {
        guard var l = live[conversationID], l.questionID == question else {
            // 显示已经不归这条流了（同步先带来了结局）：只把结局并进缓存。
            if case .done(let done) = event.kind {
                cache.set(done.turn, seq: done.message.seq)
                cache.merge(done.message)
                saveCache()
            }
            return event.kind.ends
        }
        if let n = event.n {
            // 重放（重发同一个编号、接着收）时，收到过的 `delta` 再来一遍：丢掉。
            if case .delta = event.kind, let last = l.lastN, n <= last { return false }
            l.lastN = max(n, l.lastN ?? n)
        }
        switch event.kind {
        case .accepted(let turn, let message, let conversation):
            if let conversation { cache.conversations[conversation.id] = conversation }
            cache.merge(message)
            l.turn = turn
            live[conversationID] = l
            saveCache()
        case .stage(let stage, _):
            l.stage = stage
            live[conversationID] = l
        case .delta(let text):
            l.text += text
            live[conversationID] = l
        case .done(let done):
            // 回答全文以 `done` 里的为准，拼出来的不要了。轮次和回答在总账里是同一个 `seq`。
            let isNew = cache.messages[conversationID]?.contains { $0.id == done.message.id } != true
            cache.set(done.turn, seq: done.message.seq)
            cache.merge(done.message)
            live[conversationID] = nil
            if openConversationID == conversationID {
                cache.markRead(conversationID)
            } else if isNew {
                announce(done.message)
            }
            saveCache()
        case .error("erased", _):
            // 回答到一半，这一轮（或整个对话）在 Mac 上彻底删了：什么都不再记。
            if let turn = l.turn {
                eraseTurn(TurnKey(conversationID: conversationID, turn: turn), question: question)
            } else {
                live[conversationID] = nil
            }
        case .error(let code, let detail):
            if let turn = l.turn {
                // 先记一版失败；同步带来的那一版会覆盖它。
                let started = cache.messages[conversationID]?.first { $0.id == question }?.createdMs ?? Clock.nowMs
                cache.set(Turn(conversationID: conversationID, turn: turn, questionMessageID: question,
                               answerMessageID: nil, status: .failed,
                               error: ["cancelled", "interrupted"].contains(code) ? code : detail,
                               errorCode: code, cloudCalled: nil,
                               startedMs: started, endedMs: Clock.nowMs, model: nil), seq: nil)
            }
            live[conversationID] = nil
            saveCache()
        case .ping, .unknown:
            live[conversationID] = l
        }
        return event.kind.ends
    }

    private func lost(_ error: any Error, in conversationID: String, question: String) {
        guard let l = live[conversationID], l.questionID == question else { return }
        if case SecretaryError.api(410, "erased", _, _) = error {
            // 发消息：这个对话删了。接着收一轮：这一轮（或整个对话）删了，删除通知随后会到。
            if let turn = l.turn {
                eraseTurn(TurnKey(conversationID: conversationID, turn: turn), question: question)
            } else {
                eraseConversation(conversationID)
            }
            return
        }
        if l.turn == nil {
            // 后台没收下：这条没发出去，可以原样重发。
            cache.unsent[question] = SecretaryError.message(error)
            live[conversationID] = nil
            saveCache()
        } else {
            live[conversationID]?.detached = SecretaryError.message(error)
        }
    }

    private func announce(_ message: Message) {
        onArrival?(message, title(of: message.conversationID))
    }

    // MARK: - 彻底删了（410 erased、流里的 erased）

    private func eraseConversation(_ id: String) {
        live[id] = nil
        cache.eraseConversation(id)
        saveCache()
        erasure = Erasure(conversationID: id, text: SecretaryError.erased("这个对话").message)
    }

    /// 一轮删了：它的提问、回答、摘要、留底都删掉。对话还在（整个对话删了的话，删除通知随后会到）。
    private func eraseTurn(_ key: TurnKey, question: String?) {
        if live[key.conversationID]?.turn == key.turn { live[key.conversationID] = nil }
        let ids = [question, key.id, cache.turns[key.id]?.questionMessageID].compactMap { $0 }
        cache.erase(Erased(messages: ids, turns: [key]))
        saveCache()
        erasure = Erasure(conversationID: nil, text: SecretaryError.erased("这一轮").message)
    }

    public func dismissErasure() {
        erasure = nil
    }

    // MARK: - 每一轮的留底

    /// 这一轮发给云端的原文、代号对照。看过的留在本机；还在跑的每次重新取。
    public func detail(_ key: TurnKey) async throws -> TurnDetail {
        if let d = cache.details[key.id], d.turn.status != .sent { return d }
        do {
            let d = try await client.detail(in: key.conversationID, turn: key.turn)
            cache.details[key.id] = d
            saveCache()
            return d
        } catch SecretaryError.api(410, "erased", _, _) {
            cache.erase(Erased(messages: [key.id, cache.turns[key.id]?.questionMessageID].compactMap { $0 }, turns: [key]))
            saveCache()
            throw SecretaryError.erased("这一轮")
        }
    }

    // MARK: - 替你定的事

    /// 秘书替你定的事（接口 3.9）：每次现取，不存本机。
    public func decisions(_ query: DecisionQuery) async throws -> DecisionPage {
        try await client.decisions(query)
    }

    // MARK: - 提醒

    public func reminders(now: Int) -> (due: [Reminder], upcoming: [Reminder]) {
        cache.activeReminders(now: now)
    }

    public func complete(_ reminder: Reminder) async throws {
        try await patch(reminder, .done)
    }

    public func snooze(_ reminder: Reminder, untilMs: Int) async throws {
        try await patch(reminder, .due(untilMs))
    }

    /// 取消；原因可以不写（写了，Mac 上记在“你改了”里，秘书靠它学）。
    public func cancel(_ reminder: Reminder, reason: String? = nil) async throws {
        let reason = reason?.trimmingCharacters(in: .whitespacesAndNewlines)
        try await patch(reminder, .cancelled(reason: reason?.isEmpty == false ? reason : nil))
    }

    /// 重复的提醒跳过下一次（这次提前做了）。
    public func skipNext(_ reminder: Reminder) async throws {
        try await patch(reminder, .skipNext)
    }

    // MARK: - 记住的事

    /// 取“记住的事”那一页（接口 3.10）。`keepDropped`：刚在这一页去掉的还留在原处（能撤回）；
    /// 进这一页、点刷新时不留。
    public func loadMemory(keepDropped: Bool = false) async throws {
        var page: MemoryPage, edits: Int
        repeat {
            edits = memoryEdits
            page = try await client.memory()
        } while edits != memoryEdits
        memory = keepDropped ? Self.keeping(memory ?? [], in: page.memory) : page.memory
    }

    /// 重新取到的，加上刚在这一页去掉的：每一条跟在原来排在它前面、还在的那一条后面。
    static func keeping(_ old: [MemoryEntry], in new: [MemoryEntry]) -> [MemoryEntry] {
        var out = new
        for (i, e) in old.enumerated() where e.removedBy == "app" && !new.contains(where: { $0.id == e.id }) {
            let before = old[..<i].last { p in p.kind == e.kind && out.contains { $0.id == p.id } }
            let at = before.map { b in out.firstIndex { $0.id == b.id }! + 1 }
                ?? out.firstIndex { $0.kind == e.kind } ?? (e.kind == .fact ? 0 : out.count)
            out.insert(e, at: at)
        }
        return out
    }

    /// 加一条，等于在 Mac 的文件里加一行。返回它的编号。
    public func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> String {
        let e = try await client.remember(kind, line)
        changed(e)
        return e.id
    }

    /// 改成这一句，等于在文件里改这一行。
    public func rewrite(_ entry: MemoryEntry, _ line: String) async throws {
        try await touch(entry) { try await self.client.rewrite(memory: entry.id, line) }
    }

    /// 不用了，等于在文件里删这一行（不是彻底删除）。
    public func drop(_ entry: MemoryEntry) async throws {
        try await touch(entry) { try await self.client.rewrite(memory: entry.id, nil) }
    }

    /// 撤回刚去掉的：把这一行写回去。
    public func putBack(_ entry: MemoryEntry) async throws {
        try await rewrite(entry, entry.line)
    }

    /// 撤销秘书记下的一件事（“记下了”旁边的按钮）：Mac 上标成不用了，文件里那一行没了；不是彻底删除。
    public func undo(_ entry: MemoryEntry) async throws {
        try await touch(entry) { try await self.client.undo(memory: entry.id) }
    }

    private func touch(_ entry: MemoryEntry, _ work: () async throws -> MemoryEntry) async throws {
        do {
            changed(try await work())
        } catch SecretaryError.api(410, "erased", _, _) {
            memoryEdits += 1
            memory?.removeAll { $0.id == entry.id }
            cache.eraseMemory(entry.id)
            saveCache()
            throw SecretaryError.erased("这一条")
        }
    }

    /// 一条现在的样子：那一页上换掉原来那条（新的一条先放在最后，下次取的时候归位）；对话里说的，本机存着的也换掉。
    private func changed(_ e: MemoryEntry) {
        memoryEdits += 1
        if let i = memory?.firstIndex(where: { $0.id == e.id }) {
            memory?[i] = e
        } else if e.status == .active {
            memory?.append(e)
        }
        guard e.conversationID != nil else { return }
        cache.memory[e.id] = e
        saveCache()
    }

    /// 撤销在对话里让它改的（“改了：…”旁边的按钮）：改回原来的。改回来的提醒、记下的事从同步来。
    public func undo(_ correction: Correction) async throws {
        do {
            let updated = try await client.undo(correction: correction.id)
            cache.corrections[updated.id] = updated
            saveCache()
        } catch SecretaryError.api(410, "erased", _, _) {
            cache.eraseCorrection(correction.id)
            saveCache()
            throw SecretaryError.erased("这一处改动")
        }
    }

    /// 答“以后都这样吗”。记下的习惯在“记住的事”那一页和 Mac 的“我的习惯”文件里（不在哪个对话里说过，不进同步）。
    public func answer(_ learn: Learn, _ answer: LearnAnswer) async throws {
        do {
            let updated = try await client.answer(learn: learn.id, answer)
            cache.learns[updated.id] = updated
            saveCache()
        } catch SecretaryError.api(410, "erased", _, _) {
            cache.eraseLearn(learn.id)
            saveCache()
            throw SecretaryError.erased("这一次问")
        }
    }

    private func patch(_ reminder: Reminder, _ patch: ReminderPatch) async throws {
        do {
            let updated = try await client.update(reminder: reminder.id, patch)
            cache.reminders[updated.id] = updated
            saveCache()
        } catch SecretaryError.api(410, "erased", _, _) {
            cache.eraseReminder(reminder.id)
            saveCache()
            throw SecretaryError.erased("这条提醒")
        }
    }

    // MARK: - 存盘

    private func saveCache() {
        try! store?.save(cache)
    }

    private func saveDevice() {
        try! store?.save(DeviceState(notifications: notifications))
    }
}
