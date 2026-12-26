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
    /// 存着的配对钥匙现在读不出来（iPhone 重启后还没解锁过、内容坏了）：不知道配没配，不是没配对。能读了自己接着用（`reopen`）。
    public private(set) var keysProblem: KeysProblem?
    /// App 在他眼前时又读过一次，还是读不出来：配对页上给出“重新配对”。
    public private(set) var keysStuck = false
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
    /// 本机删过几次东西：开着的详情、“为什么”、列表照它关掉或重新取。
    public private(set) var erasures = 0
    /// 存不进（或读不出）这台设备：一直在，界面上一直说着；存进去了就没了。
    public private(set) var storageProblem: String?
    /// 打开时发现坏了、改名放到一边的文件：界面说一句（看完调 `dismissBrokenFiles`）。
    public private(set) var brokenFiles: [String] = []
    /// “记住的事”那一页：在用的每一条，照 Mac 上两个文件里的先后；刚去掉的留在原处，好撤回。没取过是 nil。不存本机。
    public private(set) var memory: [MemoryEntry]?
    /// 同步里来了记住的事（对话里说的、改的、学来的、删掉的）就加一：那一页开着就重新取。
    public private(set) var memoryNews = 0
    /// 在这一页改过几次、本机删过几次：取的时候又改了、又删了，取到的是以前的，再取一次。
    @ObservationIgnored private var memoryEdits = 0
    /// “发不发云端”那一页：五类私事现在的样子。只在内存里，进那一页就取；取不到是 nil，不拿旧的当现在的。
    public private(set) var consents: [Consent]?
    /// 变一次加一：那一页要重新取。
    public private(set) var consentNews = 0
    /// 正在改的那几类：等到 Mac 的回答再能点下一次，先点的不会后到。
    public private(set) var choosing: Set<String> = []

    /// 新来的、该告诉你的一条（`Cache.apply`：秘书消息、没答完的一轮、云端重答了的、没重答成的；不是正看着的；第一次同步带来的旧消息、
    /// 来的时候已经好了的后台毛病不算）：Mac 版用它弹本机通知，写什么问 `banner(for:)`。
    @ObservationIgnored public var onArrival: (@MainActor (Message) -> Void)?
    /// 问通知上写什么，最多等多久。
    @ObservationIgnored public var bannerWait: Duration = .seconds(20)
    /// 还没登记成的推送令牌（十六进制、环境）：配好对、每次 hello 通了都再送，Mac 收下了才丢。
    @ObservationIgnored private(set) var unsentPush: PushToken?
    @ObservationIgnored private var sendingPush = false
    /// 彻底删了的消息、对话的编号，放一份到通知扩展看得到的地方（iPhone）。没放成的，下次存盘时再放。
    @ObservationIgnored public var shareErased: (@MainActor (Set<String>) throws -> Void)?
    @ObservationIgnored private var sharedErased: Set<String>?
    /// 删除通知里的口述备忘（iPhone：录音页那一行、录音文件和缓存的文字删掉）。没删干净就抛错：编号留着，下次同步、下次打开 App 接着删。
    @ObservationIgnored public var onErasedMemos: (@MainActor ([String]) async throws -> Void)?
    /// 本机删了东西：弹出来的系统通知里带着它的，撤掉。
    @ObservationIgnored public var onErased: (@MainActor () -> Void)?
    /// 长轮询等几秒（接口上限 50）。
    @ObservationIgnored public var syncWait = 50
    /// 同步出错后隔多久再连。
    @ObservationIgnored public var retryAfter: Duration = .seconds(10)
    /// 一直连着的话，隔多久再说一次 hello（对时间、拿新的钥匙）。
    @ObservationIgnored var helloEvery: Duration = .seconds(24 * 3600)
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var followers: [UUID: Follower] = [:]
    /// 正开着用（iPhone 在前台；Mac 一直是）。
    @ObservationIgnored private var active = false
    /// App 在他眼前：在最前，窗口看得见（`setInView`）。
    @ObservationIgnored private var inView = false
    /// 新来的、还没弹的。一次同步分几页，中间断了，接着取完再弹。
    @ObservationIgnored private var fresh: [Message] = []
    /// iPhone 退到后台了（`enterBackground`），还没回来。
    @ObservationIgnored private var inBackground = false
    /// 第几本总账：配对、忘掉配对、游标重置各加一。请求、流、同步发出去时记下，回来时变了就什么都不写。
    @ObservationIgnored private var library = 0
    /// 本机的文件读出来了没有。读不了（手机重启后还没解锁过）时只在内存里：不拿空的盖掉没读出来的。
    @ObservationIgnored private var loaded = false
    /// 文件里现在写着的：没送达的话（nil 是说不准，要重写）、这台设备的开关。
    @ObservationIgnored private var savedUnsent: [Message]? = []
    @ObservationIgnored private var savedDevice: DeviceState?

    /// `pairing` 是客户端存着的配对（没配对为 nil）；读不出来的话 `keysProblem` 是原因。`store` 为 nil 时只在内存里（测试用）。
    public init(client: any SecretaryClient, device: DeviceInfo, store: FileStore?, pairing: Pairing?, keysProblem: KeysProblem? = nil) {
        self.client = client
        self.device = device
        self.store = store
        self.pairing = pairing
        self.keysProblem = keysProblem
        notifications = false
        cache = Cache()
        load()
    }

    /// 配好对了。钥匙读不出来时也是 false：要分清是不是真的没配对，看 `keysProblem`。
    public var isPaired: Bool { pairing != nil }

    /// 正在收的一条流：哪个对话的。
    private struct Follower {
        var conversationID: String
        var task: Task<Void, Never>
    }

    struct PushToken: Hashable {
        var token: String
        var env: String
    }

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
        startOver()
        save()
        setActive(true)
        await sendUnsentPush()
    }

    /// 把还没登记成的推送令牌送给 Mac。一次只送一个，先拿到的不会后到；没送成的留着，下次 hello 通了再送。
    /// 送的时候又拿到新的，或者换了一次配对（收下的是以前那一台）：再送一次。
    private func sendUnsentPush() async {
        guard !sendingPush else { return }
        sendingPush = true
        defer { sendingPush = false }
        while isPaired, let push = unsentPush {
            let library = library
            do {
                try await client.registerPush(token: push.token, env: push.env)
            } catch {
                print("推送令牌登记失败：\(SecretaryError.message(error))")
                return
            }
            if unsentPush == push, library == self.library { unsentPush = nil }
        }
    }

    /// 上次没读出来的再读一次：本机存的内容、配对的钥匙。回到前台、手机解锁以后调；都读出来过的什么都不做。
    public func reopen() async {
        load()
        guard keysProblem != nil else { return }
        do {
            await opened(try await client.reopenKeys())
        } catch {
            // 等的时候已经读出来了、已经重新配了：这个晚到的结果不算。
            guard keysProblem != nil else { return }
            if case SecretaryError.keysUnreadable(let why) = error { keysProblem = why }
            keysStuck = active
        }
    }

    /// 他在配对页上点了“重新配对”：再读一次，还是读不出来就把坏的那份改名放到一边。之后 `isPaired` 不成立的话，照没配对的走：
    /// 存的对话不留（`checkOwner`），没送到的话还在，配好以后可以再发。
    public func setKeysAside() async throws {
        await opened(try await client.setKeysAside())
    }

    /// 钥匙读出来了（`pairing` 为 nil 是没配对）：接着用。
    private func opened(_ pairing: Pairing?) async {
        guard keysProblem != nil else { return }        // 另一次先读出来了
        self.pairing = pairing
        keysProblem = nil
        keysStuck = false
        checkOwner()
        guard isPaired else { return }
        if active { setActive(true) }
        await sendUnsentPush()
    }

    /// 在这台设备上忘掉配对（删掉本机的钥匙和存的对话，没送到的话也删），回到配对页。吊销设备在 Mac 上做。
    /// 先停同步再忘：还在路上的 hello 不会把钥匙写回来。先删文件：删不掉就不忘，报错说清楚。没忘成的话接着用，内存里的再存上。
    public func forgetPairing() async throws {
        stopSync()
        do {
            savedUnsent = nil       // 可能删到一半
            do { try store?.wipe() } catch { throw SecretaryError.notWiped(error.localizedDescription) }
            try await client.forget()
        } catch {
            save()
            if active { setActive(true) }
            throw error
        }
        setActive(false)        // 等的时候又回到前台过，同步会又开始
        pairing = nil
        startOver(keepingUndelivered: false)
        connection = .idle
        save()
    }

    /// 换了一本总账：在跑的流停下，还没收下的那句留着、可以再发；还在路上的请求回来了不写（`library` 变了）。
    private func startOver(keepingUndelivered: Bool = true) {
        dropRequests()
        cache.startOver(keepingUndelivered: keepingUndelivered, owner: pairing?.deviceID)
        memory = nil
        consents = nil
        swept()
    }

    /// 缓存要整个换掉：在跑的流停下，还没收下的那句标成没送到；还在路上的请求回来了不写（`library` 变了）。
    private func dropRequests() {
        library += 1
        dropUnaccepted()
        for f in followers.values { f.task.cancel() }
        followers = [:]
        live = [:]
        fresh = []
    }

    /// iPhone 拿到推送令牌（每次都登记，令牌会变）。`env`：`sandbox` 或 `production`，看签名用的推送环境。
    /// 还没配对（没配对也能录音，第一次点开始录时就问了通知）、这次没送成的：留着，以后再送。
    public func registerPush(token: Data, env: String) async {
        unsentPush = PushToken(token: token.map { String(format: "%02x", $0) }.joined(), env: env)
        await sendUnsentPush()
    }

    public func setNotifications(_ on: Bool) {
        notifications = on
        save()
    }

    // MARK: - 同步

    /// 前台（iPhone）或一直（Mac）调 `true`：先 hello，再一直长轮询同步。退到后台调 `false`。
    public func setActive(_ active: Bool) {
        self.active = active
        if active {
            inBackground = false
            load()
            if keysProblem != nil { Task { await reopen() } }       // 读出来了再开始同步
        }
        if active, isPaired, loop == nil {
            loop = Task { await self.run() }
        } else if !active {
            stopSync()
        }
    }

    var isSyncing: Bool { loop != nil }

    private func stopSync() {
        loop?.cancel()
        loop = nil
    }

    /// App 在不在他眼前：iPhone 在前台；Mac 上 App 在最前、窗口看得见（切去别的程序、最小化、隐藏、关了窗口只留菜单栏都不算）。
    /// 不在眼前时，开着的那个对话来了新的照样弹、算未读；回到眼前，那个对话还开着，才算看过。
    public func setInView(_ inView: Bool) {
        guard inView != self.inView else { return }
        self.inView = inView
        if inView, let open = openConversationID, cache.unread(in: open) > 0 {
            cache.markRead(open)
            save()
        }
    }

    /// 他正看着这个对话。弹不弹通知、算不算看过，都只看这一处。
    private func sees(_ conversationID: String) -> Bool {
        inView && openConversationID == conversationID
    }

    /// App 真的退到后台了（iPhone；拉下通知中心不算）：断开正在收的流。连接还开着的话，Mac 以为你在看，答完了不推送。
    /// 刚发出去、Mac 还没收下的那句等它收下再断，不然就白发了：都断开了才返回。回到前台（`setActive(true)`）照常接着收。
    public func enterBackground() async {
        inBackground = true
        for (conversation, l) in live where l.turn != nil { cut(conversation) }
        for f in followers.values { await f.task.value }
    }

    /// 系统给的后台时间用完了：还没等到收下的也断开，标成没送到。Mac 其实收下了的话，同步会带来它。
    public func backgroundTimeEnded() {
        dropUnaccepted()
        for f in followers.values { f.task.cancel() }
        save()
    }

    private func cut(_ conversationID: String) {
        detach(conversationID, "退到后台时断开了，回来接着收。")
        for f in followers.values where f.conversationID == conversationID { f.task.cancel() }
    }

    /// 正在收的一轮断了：留着收到的字，之后接着收。同步先带来了它的结局的（那时还不知道是第几轮）不留：
    /// 不会再有人来收，一直占着，这个对话就再也发不出去。
    private func detach(_ conversationID: String, _ why: String) {
        let ended = live[conversationID]?.turn.flatMap { cache.turn(TurnKey(conversationID: conversationID, turn: $0)) }
            .map { $0.status != .sent } ?? false
        if ended { live[conversationID] = nil } else { live[conversationID]?.detached = why }
    }

    /// 正在发、还没收下的：标成没送到，可以再发。
    private func dropUnaccepted() {
        for (conversation, l) in live where l.turn == nil {
            cache.mark(unsent: l.questionID, in: conversation, .unknown("没等到 Mac 收下。"))
            live[conversation] = nil
        }
    }

    private func run() async {
        while !Task.isCancelled {
            do {
                connection = .connecting
                let hello = try await client.hello(device)
                try Task.checkCancellation()
                guard hello.protocols.contains(1) else { throw SecretaryError.outdated }
                cloud = hello.cloud ?? true
                // hello 通了就算连上：之后的长轮询一等就是 50 秒。
                connection = .online
                Task { await sendUnsentPush() }
                // 隔一阵回到上面再说一次 hello：Mac 的钥匙每 30 天换一把，新的只从 hello 里来。
                let again = ContinuousClock.now + helloEvery
                while !Task.isCancelled, .now < again {
                    try await syncOnce(wait: syncWait)
                }
            } catch is CancellationError {
                if Task.isCancelled { return }      // 不是的话：等同步的时候换了一本总账，接着来
            } catch {
                if Task.isCancelled { return }      // 停下以后才出的错：新的状态已经不归这个循环管了
                connection = .offline(SecretaryError.message(error))
                try? await Task.sleep(for: retryAfter)
            }
        }
    }

    /// 按游标一直取到最新。第一次（刚配对、清空过，中途断了接着取的也是）取全部：取完全部算已读，不弹通知。
    public func syncOnce(wait: Int) async throws {
        let library = library, first = cache.syncedMs == nil
        var wait = first ? 0 : wait, more = true
        while more {
            let page: SyncPage
            do {
                page = try await client.sync(after: cache.cursor, limit: 500, wait: wait)
            } catch SecretaryError.api(_, "cursor_reset", _, _) where library == self.library {
                // 后台的库换过：同步来的清掉，从 0 重来。没送达的话留着。
                startOver()
                save()
                return try await syncOnce(wait: 0)
            }
            guard library == self.library else { throw CancellationError() }
            absorb(page)
            await clearErasedMemos()
            guard library == self.library else { throw CancellationError() }
            more = page.more
            wait = 0
        }
        let arrived = fresh
        fresh = []
        if first {
            cache.markAllRead()
        } else {
            // 都取完了再弹，照每一条最后的样子：看过了的、后面几页里又改成好了的、删掉了的不弹。
            var told: Set<String> = []          // 同一条这一趟里来了两版的，弹一次
            for m in arrived where told.insert(m.id).inserted {
                if let now = cache.news(m.id, in: m.conversationID) { onArrival?(now) }
            }
        }
        cache.synced(atMs: Clock.nowMs)
        connection = .online
        save()
        if let open = openConversationID { attachIfRunning(open) }
    }

    /// 删除通知里的口述备忘交给录音页那一层（`onErasedMemos`），删干净了才划掉。
    /// 先存盘再删：编号和游标一起落了盘，删到一半 App 没了，下次打开接着删。启动时在找回录音之前也要调一次。
    public func clearErasedMemos() async {
        let ids = cache.erasedMemos
        guard !ids.isEmpty, let clear = onErasedMemos else { return }
        save()
        do {
            try await clear(ids)
        } catch {
            return      // 录音页上说了；编号还留着
        }
        cache.cleared(memos: ids)
        save()
    }

    /// 合并一页。该告诉你的记进 `fresh`。
    private func absorb(_ page: SyncPage) {
        fresh += cache.apply(page)
        var erased = false
        for case .erased(_, let e) in page.items {
            erased = true
            if let open = openConversationID, e.conversations.contains(open) {
                erasure = Erasure(conversationID: open, text: SecretaryError.erased("这个对话").message)
            }
        }
        if erased { swept() }
        if page.items.contains(where: \.touchesMemory) { refreshMemory() }
        if page.items.contains(where: { if case .consent = $0 { true } else { false } }) { consentsChanged() }
        if let open = openConversationID, sees(open) { cache.markRead(open) }
        // 同步先带来了这一轮的结局（比如流断了）：不用再边收边显示了。
        for case .turn(_, let t) in page.items where t.status != .sent && live[t.conversationID]?.turn == t.turn {
            live[t.conversationID] = nil
        }
    }

    /// 缓存里删了东西以后：正在收的那几轮停下，“记住的事”那一页上的拿走、重新取，开着的页（照 `erasures`）和弹出来的通知收掉。
    private func swept() {
        erasures += 1
        for (conversation, l) in live
        where cache.isErased(conversation: conversation) || cache.isErased(message: l.questionID)
            || l.turn.map({ cache.isErased(turn: TurnKey(conversationID: conversation, turn: $0)) }) == true {
            live[conversation] = nil
        }
        for i in (consents ?? []).indices { consents![i].why = nil }       // 里面可能引着删掉的那一句
        consentsChanged()
        memory?.removeAll { cache.isErased($0) }
        refreshMemory()
        onErased?()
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

    /// 打开一个对话：在他眼前就标已读；它有正在跑的轮次（比如另一台设备问的）就接着收。
    public func open(_ conversationID: String) {
        openConversationID = conversationID
        if sees(conversationID) { cache.markRead(conversationID) }
        save()
        attachIfRunning(conversationID)
    }

    public func close(_ conversationID: String) {
        if openConversationID == conversationID { openConversationID = nil }
    }

    /// 发一条。对话编号没见过就是新对话，后台收到第一条时建。返回发了没有：没发的字留在输入框里。
    @discardableResult
    public func send(_ text: String, in conversationID: String) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, live[conversationID] == nil else { return false }
        guard !cache.isErased(conversation: conversationID) else {
            erasure = Erasure(conversationID: conversationID, text: SecretaryError.erased("这个对话").message)
            return false
        }
        let message = Message(id: UUID().uuidString.lowercased(), conversationID: conversationID, seq: nil,
                              role: .user, proactive: false, text: text, createdMs: Clock.nowMs,
                              deviceID: pairing?.deviceID, turn: nil, tz: TimeZone.current.identifier)
        // 先落盘再发：发到一半 App 没了，下次打开它还在，能再发。
        cache.add(unsent: message)
        save()
        start(message)
        return true
    }

    /// 没发出去的那条用同一个编号再发：后台见过就不新建，从头回放。
    public func resend(_ messageID: String, in conversationID: String) {
        guard live[conversationID] == nil,
              let message = cache.messages[conversationID]?.first(where: { $0.id == messageID }) else { return }
        cache.mark(unsent: messageID, in: conversationID, nil)
        start(message)
    }

    /// 停止正在跑的一轮。流里随后出 `error`（`cancelled`）。
    public func stop(_ conversationID: String) async throws {
        guard let l = live[conversationID], let turn = l.turn else { return }
        live[conversationID]?.stopping = true
        do {
            try await client.cancel(in: conversationID, turn: turn)
        } catch SecretaryError.api(410, "erased", _, _) {
            erased(l, in: conversationID)
        } catch {
            live[conversationID]?.stopping = false
            throw error
        }
    }

    private func start(_ message: Message) {
        live[message.conversationID] = LiveTurn(questionID: message.id)
        let request = SendRequest(conversationID: message.conversationID, messageID: message.id, text: message.text,
                                  tz: message.tz, writtenMs: message.createdMs)
        follow(client.send(request), in: message.conversationID, question: message.id)
    }

    private func attachIfRunning(_ conversationID: String) {
        guard !inBackground, live[conversationID]?.detached != nil || live[conversationID] == nil,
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
        let token = UUID(), library = library
        followers[token] = Follower(conversationID: conversationID, task: Task {
            defer { followers[token] = nil }
            do {
                for try await event in stream {
                    guard library == self.library else { return }
                    if handle(event, in: conversationID, question: question) { return }
                }
                throw SecretaryError.incomplete
            } catch {
                // 自己断开的（退到后台、换了总账）不算断线。
                if library == self.library, !Task.isCancelled, !(error is CancellationError) {
                    lost(error, in: conversationID, question: question)
                }
            }
        })
    }

    /// 处理一个事件。返回这一轮是不是结束了（`done` 或 `error`）。
    private func handle(_ event: TurnEvent, in conversationID: String, question: String) -> Bool {
        guard var l = live[conversationID], l.questionID == question else {
            // 显示已经不归这条流了（同步先带来了结局，或者这一轮删了）：只把结局并进缓存，删了的缓存不收。
            if case .done(let done) = event.kind {
                cache.set(done.turn, seq: done.message.seq)
                cache.merge(done.message)
                save()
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
            if let conversation { cache.put(conversation) }
            cache.merge(message)
            l.turn = turn
            live[conversationID] = l
            save()
            if inBackground {       // 等的就是这一下：收下了，断开
                cut(conversationID)
                return true
            }
        case .stage(let stage, _):
            l.stage = stage
            live[conversationID] = l
        case .delta(let text):
            l.text += text
            live[conversationID] = l
        case .done(let done):
            // 回答全文以 `done` 里的为准，拼出来的不要了。轮次和回答在总账里是同一个 `seq`。
            cache.set(done.turn, seq: done.message.seq)
            let isNew = cache.merge(done.message)
            live[conversationID] = nil
            if sees(conversationID) {
                cache.markRead(conversationID)
            } else if isNew {
                onArrival?(done.message)
            }
            save()
        case .error("erased", _):
            // 回答到一半，这一轮（或整个对话）在 Mac 上彻底删了：什么都不再记。只有这个代号才删本机的：删的是这一轮用到的资料
            // （`material_erased`），你那句还在 Mac 上，和别的没答完一样显示。
            erased(l, in: conversationID)
        case .error(let code, let detail):
            if let turn = l.turn {
                // 先记一版失败；同步带来的那一版会覆盖它。
                let started = cache.messages[conversationID]?.first { $0.id == question }?.createdMs ?? Clock.nowMs
                let failed = Turn(conversationID: conversationID, turn: turn, questionMessageID: question,
                                  answerMessageID: nil, status: .failed,
                                  error: ["cancelled", "interrupted"].contains(code) ? code : detail,
                                  errorCode: code, cloudCalled: nil,
                                  startedMs: started, endedMs: Clock.nowMs, model: nil)
                let isNew = cache.set(failed, seq: nil)
                if sees(conversationID) {
                    cache.markRead(conversationID)
                } else if isNew, let now = cache.news(failed.key.id, in: conversationID) {
                    onArrival?(now)
                }
            }
            live[conversationID] = nil
            save()
        case .ping, .unknown:
            live[conversationID] = l
        }
        return event.kind.ends
    }

    private func lost(_ error: any Error, in conversationID: String, question: String) {
        guard let l = live[conversationID], l.questionID == question else { return }
        if case SecretaryError.api(410, "erased", _, _) = error {
            erased(l, in: conversationID)
        } else if l.turn == nil {
            // 没等到“收下了”：可以原样重发。
            cache.mark(unsent: question, in: conversationID, SecretaryError.undelivered(error))
            live[conversationID] = nil
            save()
        } else {
            detach(conversationID, SecretaryError.message(error))
        }
    }

    /// 这条通知还要不要弹：说的东西彻底删了的不弹；正看着那个对话、这一条已经在上面了的也不弹。
    public func shows(notificationFor messageID: String?, in conversationID: String?) -> Bool {
        if cache.isErased(message: messageID, in: conversationID) { return false }
        guard let conversationID, sees(conversationID) else { return true }
        return messageID.map { cache.knows($0, in: conversationID) } != true
    }

    /// 这一条的通知上写什么：照 Mac 给的写。没问到（断网、出错、过了 `bannerWait`）写 `Banner.quiet`：不知道他是不是说过别往外说，
    /// 这一条的字、对话的标题都不能写。等的时候看过了、好了、删了的，不弹（nil）。
    public func banner(for message: Message) async -> Banner? {
        let client = client, wait = bannerWait
        let banner = await withTaskGroup(of: Banner?.self) { group in
            group.addTask {
                do {
                    return try await client.banner(of: message.id)
                } catch SecretaryError.api(410, "erased", _, _) {
                    return nil          // 本机那一份等同步里的删除通知删
                } catch {
                    return .quiet
                }
            }
            group.addTask {
                try? await Task.sleep(for: wait)
                return .quiet
            }
            let first = await group.next()!
            group.cancelAll()
            return first
        }
        return cache.news(message.id, in: message.conversationID) == nil ? nil : banner
    }

    // MARK: - 彻底删了（410 erased、流里的 erased）

    /// Mac 说正在收的这一轮删了：提问、回答、摘要、留底都删掉。还没收下的（发消息回 410）只删这一句：
    /// 是整个对话删了还是只删了这一句，回答里分不出，整个对话删了的话删除通知随后会到。
    private func erased(_ l: LiveTurn, in conversationID: String) {
        if let turn = l.turn {
            erase(Erased(turns: [TurnKey(conversationID: conversationID, turn: turn)]))
            erasure = Erasure(conversationID: nil, text: SecretaryError.erased("这一轮").message)
        } else {
            erase(Erased(messages: [l.questionID]))
            erasure = Erasure(conversationID: nil, text: SecretaryError.erased("这个对话（或这一句）").message)
        }
    }

    /// 删掉本机那一份。
    private func erase(_ e: Erased) {
        cache.erase(e)
        swept()
        save()
    }

    /// 发一个请求，回答由 `write` 写进缓存。回来时已经换了一本总账的不写；Mac 说彻底删了（410），本机那一份也删掉。
    private func ask<T>(_ what: String, _ e: Erased, _ work: () async throws -> T, write: (inout Cache, T) -> Void) async throws {
        let library = library
        do {
            let answer = try await work()
            guard library == self.library else { return }
            write(&cache, answer)
            save()
        } catch SecretaryError.api(410, "erased", _, _) {
            if library == self.library { erase(e) }
            throw SecretaryError.erased(what)
        }
    }

    public func dismissErasure() {
        erasure = nil
    }

    // MARK: - 每一轮的留底

    /// 这一轮发给云端的原文、代号对照。看过的留在本机；还在跑的每次重新取。
    public func detail(_ key: TurnKey) async throws -> TurnDetail {
        if let d = cache.details[key.id], d.turn.status != .sent { return d }
        var detail: TurnDetail?
        try await ask("这一轮", Erased(turns: [key])) {
            try await client.detail(in: key.conversationID, turn: key.turn)
        } write: { cache, d in
            cache.put(d)
            detail = cache.isErased(d.turn) ? nil : d
        }
        guard let detail else { throw SecretaryError.erased("这一轮") }      // 等回答的时候删了
        return detail
    }

    // MARK: - 替你定的事

    /// 秘书替你定的事（接口 3.9）：每次现取，不存本机。取的时候删了的不给。
    public func decisions(_ query: DecisionQuery) async throws -> DecisionPage {
        var page = try await client.decisions(query)
        page.decisions.removeAll { cache.isErased($0) }
        return page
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

    /// 重复的提醒跳过下一次。`reminder` 是点的那一刻界面上的样子：跳过的就是上面写的那一次。
    public func skipNext(_ reminder: Reminder) async throws {
        try await patch(reminder, .skipNext(dueMs: reminder.dueMs))
    }

    // MARK: - 发不发云端

    /// 取“发不发云端”那一页（接口 3.13）。取的时候又变了：再取一次。
    public func loadConsents() async throws {
        let library = library
        var page: [Consent], news: Int
        repeat {
            news = consentNews
            do {
                page = try await client.consents()
            } catch {
                if library == self.library, !Task.isCancelled { consents = nil }
                throw error
            }
            guard library == self.library else { return }
        } while news != consentNews
        consents = page
    }

    /// 你亲手改一类。改完（没等到回答的也算：改没改成不知道）那一页重新取。
    public func choose(_ choice: Consent.Choice, for topic: String) async throws {
        guard choosing.insert(topic).inserted else { return }
        defer { choosing.remove(topic) }
        let library = library, erasures = erasures
        defer { if library == self.library { consentsChanged() } }
        let now = try await client.choose(choice, consent: topic)
        guard library == self.library, erasures == self.erasures, let i = consents?.firstIndex(where: { $0.topic == topic }) else { return }
        consents![i] = now
    }

    private func consentsChanged() {
        consentNews += 1
    }

    // MARK: - 记住的事

    /// 一条改动也可能改变其他条款显示的实际限额。重取之前，旧合计不能再算作当前状态。
    private func refreshMemory() {
        for i in (memory ?? []).indices where memory?[i].banState != nil {
            memory?[i].banState = nil
        }
        memoryEdits += 1
        memoryNews += 1
    }

    /// 取“记住的事”那一页（接口 3.10）。`keepDropped`：刚在这一页去掉的还留在原处（能撤回）；
    /// 进这一页、点刷新时不留。
    public func loadMemory(keepDropped: Bool = false) async throws {
        let library = library
        var page: MemoryPage, edits: Int
        repeat {
            edits = memoryEdits
            page = try await client.memory()
            guard library == self.library else { return }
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
        try await touch(nil) { try await self.client.remember(kind, line) }
    }

    /// 改成这一句，等于在文件里改这一行。这几个的 `entry` 都是你看到的那一条：那一句在别处改过了，就不写，抛 `memoryChanged`，
    /// 页上换成现在的那一句。
    public func rewrite(_ entry: MemoryEntry, _ line: String) async throws {
        _ = try await touch(entry) { try await self.client.rewrite(memory: entry.id, line, seen: entry.line) }
    }

    /// 不用了，等于在文件里删这一行（不是彻底删除）。
    public func drop(_ entry: MemoryEntry) async throws {
        _ = try await touch(entry) { try await self.client.rewrite(memory: entry.id, nil, seen: entry.line) }
    }

    /// 撤回刚去掉的：把这一行写回去。
    public func putBack(_ entry: MemoryEntry) async throws {
        try await rewrite(entry, entry.line)
    }

    /// 撤销秘书记下的一件事（“记下了”旁边的按钮）：Mac 上标成不用了，文件里那一行没了；不是彻底删除。
    public func undo(_ entry: MemoryEntry) async throws {
        _ = try await touch(entry) { try await self.client.undo(memory: entry.id, seen: entry.line) }
    }

    /// 改一条（`entry` 是 nil：加一条），把它现在的样子放上那一页：换掉原来那条，新的一条先放在最后，下次取的时候归位；
    /// 对话里说的，本机存着的也换掉。返回编号。
    private func touch(_ entry: MemoryEntry?, _ work: () async throws -> MemoryEntry) async throws -> String {
        let erasures = erasures, version = entry.flatMap { cache.versions["memory:\($0.id)"] }
        var id = "", changed: MemoryEntry?
        try await ask("这一条", Erased(memory: entry.map { [$0.id] } ?? [])) {
            do {
                return try await work()
            } catch SecretaryError.memoryChanged(let now) {
                changed = now
                return now
            }
        } write: { cache, e in
            id = e.id
            memoryEdits += 1
            // 等的时候删过东西：回答可能是删以前的样子，不用它，重新取。
            guard erasures == self.erasures else { memoryNews += 1; return }
            if entry?.ban != nil || e.ban != nil { refreshMemory() }
            if let i = memory?.firstIndex(where: { $0.id == e.id }) {
                memory?[i] = e
            } else if e.status == .active {
                memory?.append(e)
            }
            if e.conversationID != nil { cache.put(e, asOf: version) }
        }
        if let changed, id == changed.id {
            throw cache.isErased(changed) ? SecretaryError.erased("这一条") : SecretaryError.memoryChanged(changed)
        }
        return id
    }

    /// 撤销在对话里让它改的（“改了：…”旁边的按钮）：改回原来的。改回来的提醒、记下的事从同步来。
    public func undo(_ correction: Correction) async throws {
        let version = cache.versions["correction:\(correction.id)"]
        try await ask("这一处改动", Erased(corrections: [correction.id])) {
            try await client.undo(correction: correction.id)
        } write: { $0.put($1, asOf: version) }
    }

    /// 答“以后都这样吗”。记下的习惯在“记住的事”那一页和 Mac 的“我的习惯”文件里（不在哪个对话里说过，不进同步）。
    /// 问发不发云端的卡片已经不是你看到的那张：换上现在的（那一问和那条消息一起换，屏幕上的字和按钮说的才是同一件事），
    /// 抛 `cardChanged`，不替你再点。
    public func answer(_ learn: Learn, _ answer: LearnAnswer) async throws {
        let version = cache.versions["learn:\(learn.id)"]
        var changed: (learn: Learn, card: Message)?
        try await ask("这一次问", Erased(learns: [learn.id])) { () -> (Learn, Message?) in
            do {
                return (try await client.answer(learn: learn.id, answer), nil)
            } catch SecretaryError.cardChanged(let now, let card) {
                return (now, card)
            }
        } write: { cache, now in
            cache.put(now.0, asOf: version)
            if let card = now.1 {
                cache.merge(card)
                changed = (now.0, card)
            }
        }
        if let changed {
            throw cache.isErased(changed.learn) ? SecretaryError.erased("这一次问") : SecretaryError.cardChanged(changed.learn, changed.card)
        }
    }

    private func patch(_ reminder: Reminder, _ patch: ReminderPatch) async throws {
        let version = cache.versions["reminder:\(reminder.id)"]
        try await ask("这条提醒", Erased(reminders: [reminder.id])) {
            try await client.update(reminder: reminder.id, patch)
        } write: { $0.put($1, asOf: version) }
    }

    // MARK: - 存盘

    /// 本机存的内容读出来了。没读出来时不知道哪些录音在 Mac 上删了、还没清完：采集等它（`Launched.openCollect`）。
    public var isLoaded: Bool { store == nil || loaded }

    /// 读本机的文件。读不了的话先只在内存里，下次回到前台、手机解锁以后再读。
    private func load() {
        guard let store, !loaded else { return }
        do {
            let stored = try store.load()
            loaded = true
            dropRequests()      // 第一次没读出来、已经在内存里同步过的：换成文件里那份，照它的游标接着取
            let mine = cache.undelivered
            cache = stored.cache
            for m in mine { cache.add(unsent: m) }
            notifications = stored.device.notifications
            (savedUnsent, savedDevice) = (stored.unsent, stored.device)
            brokenFiles = stored.setAside
            storageProblem = nil
            checkOwner()
            if cache.undelivered != savedUnsent { save() }
        } catch {
            storageProblem = "读不出这台设备上存的（\(error.localizedDescription)）。先从 Mac 重新取，这次的只在内存里，App 一关就没了。"
        }
    }

    /// 存着的对话是不是现在这次配对的。不是（别的那次的，或者没写是哪一次的）：对话、游标都不要，从头同步。没有配对：也不要，文件删掉。
    /// 没送到的话留着，和重新配对时一样。钥匙读不出来的不知道是哪一次：先不动，读出来了再看（`opened`）。
    private func checkOwner() {
        guard isLoaded, keysProblem == nil, pairing == nil || cache.owner != pairing?.deviceID else { return }
        startOver()
        save()
    }

    /// 存盘。存不进：界面上说清楚，内存里的照常用，下次再存（连着的时候不到一分钟就会再存一次）。
    /// 没送达的话先写，它只有这一份；已经删了东西的，坏了放在一边的那份缓存也不留。
    private func save() {
        guard let store, loaded else { return }
        var failed: (any Error)?
        func attempt(_ work: () throws -> Void) {
            do { try work() } catch { failed = failed ?? error }
        }
        let undelivered = cache.undelivered, device = DeviceState(notifications: notifications)
        if undelivered != savedUnsent {
            attempt { try store.save(unsent: undelivered); savedUnsent = undelivered }
        }
        // 没配对不存对话。还有录音没清完的留着文件，记着是哪几条（这时里面没有对话，`startOver`）。
        if isPaired || keysProblem != nil || !cache.erasedMemos.isEmpty { attempt { try store.save(cache) } } else { attempt(store.dropCache) }
        if device != savedDevice {
            attempt { try store.save(device); savedDevice = device }
        }
        if !cache.erased.isEmpty { attempt { try store.dropBrokenCache() } }
        // 忘掉了配对就清空；钥匙只是读不出来的不算忘掉。
        let gone = isPaired || keysProblem != nil ? cache.erasedLately(now: Clock.nowMs) : []
        if let shareErased, gone != sharedErased {
            do {
                try shareErased(gone)
                sharedErased = gone
            } catch {
                print("删过的编号没放到通知扩展那边：\(error.localizedDescription)")
            }
        }
        storageProblem = failed.map { error in
            let why = (error as? CocoaError)?.code == .fileWriteOutOfSpace ? "空间满了" : error.localizedDescription
            let waiting = undelivered.count { savedUnsent?.contains($0) != true }
            return "存不进这台设备（\(why)）。新来的\(waiting > 0 ? "、还没送到的 \(waiting) 句话" : "")只在内存里，App 一关就没了；能存了会自动再存。"
        }
    }

    public func dismissBrokenFiles() {
        brokenFiles = []
    }
}
