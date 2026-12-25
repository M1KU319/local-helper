import Foundation

/// 本机存的一份：从同步条目合并出来，打开就能看、离线能看。随时可以清空，从游标 0 重新同步。
///
/// 接口 3.1 里 App 本地算的四项（`updated_ms`、`last_message`、`unread`、`running_turn`）不存，从消息和轮次现算。
/// 合并按接口 3.2：对话、消息、提醒、记下的事、改动、“以后都这样吗”按 `id`，轮次按对话 + 轮次，`seq` 大的整个覆盖小的。
///
/// 只能经过这里的方法写。彻底删过的编号记在 `erased` 里，每个写的方法先查它：晚回来的回答、还在跑的流、旧的一页同步，
/// 都带不回删掉的东西。
public struct Cache: Sendable, Hashable {
    /// 这一份是哪一次配对的：那一次的设备编号，每次配对都是新的。没配对时是 nil。别的配对存的不能接着用（`AppModel.checkOwner`）。
    public private(set) var owner: String?
    /// 同步游标。`"0"` 表示还没同步过。
    public private(set) var cursor = "0"
    public private(set) var conversations: [String: Conversation] = [:]
    /// 对话编号 → 消息，按第一次写进总账的先后（`place`）；本机刚发、还没被收下的排在最后。
    public private(set) var messages: [String: [Message]] = [:]
    /// `TurnKey.id` → 轮次摘要。
    public private(set) var turns: [String: Turn] = [:]
    public private(set) var reminders: [String: Reminder] = [:]
    /// 秘书在对话里记下的事（接口 3.10）。
    public private(set) var memory: [String: MemoryEntry] = [:]
    /// 你在对话里让它改的（接口 3.11）。
    public private(set) var corrections: [String: Correction] = [:]
    /// “以后都这样吗”（接口 3.12）。
    public private(set) var learns: [String: Learn] = [:]
    /// 对话、轮次、提醒、记下的事、改动、“以后都这样吗”的当前版本来自哪个 `seq`（消息自己带着 `seq`）。
    /// 键是 `conversation:…`、`turn:…`、`reminder:…`、`memory:…`、`correction:…`、`learn:…`。
    public private(set) var versions: [String: Int] = [:]
    /// `TurnKey.id` → 这一轮的全部（看过一次就留下，离线也能看）。
    public private(set) var details: [String: TurnDetail] = [:]
    /// 消息编号 → 没送到（或者说不准）的说法。
    public private(set) var unsent: [String: Undelivered] = [:]
    /// 对话编号 → 本机读到哪个 `seq`。已读不在设备之间同步。
    public private(set) var readUpTo: [String: Int] = [:]
    /// 没答完的轮次（出错、入口重启断了；你自己停的不算）：`TurnKey.id` → 你看过没有。它没有回答那条消息，另记在这里：
    /// 流里先出错、同步再带来，是同一次，只算一次。
    private var unanswered: [String: Bool] = [:]
    public private(set) var freshness: Freshness = [:]
    public private(set) var syncedMs: Int?
    /// 彻底删过的：`conversation:…`、`turn:对话/轮次`、`message:…`、`reminder:…`、`memory:…`、`correction:…`、`learn:…`。
    /// 编号不会再用，所以不清。“秘书”那个固定的对话只清空、不删，它自己不会在这里。
    public private(set) var erased: Set<String> = []
    /// 其中的对话和消息，各是什么时候删的：通知扩展靠它认出删了以后才到的推送。
    private var erasedMs: [String: Int] = [:]
    /// 删除通知里的口述备忘，录音页那边还没清完的。和游标存在同一个文件里：游标过去了，要清的也一定记下了。
    public private(set) var erasedMemos: [String] = []

    public init() {}

    // MARK: - 合并

    /// 合并一条消息：按编号，`seq` 大的覆盖小的；没有 `seq` 的（本机刚发的）总被有 `seq` 的覆盖。
    /// 改写过的还在原来的位置（`place`）；字没变的，看没看过照旧。返回这条是不是第一次见；删过的不收，返回 false。
    @discardableResult
    public mutating func merge(_ message: Message) -> Bool {
        guard !isErased(message) else { return false }
        var message = message
        var list = messages[message.conversationID, default: []]
        var isNew = true
        if let i = list.firstIndex(where: { $0.id == message.id }) {
            isNew = false
            let old = list[i]
            switch (old.seq, message.seq) {
            case (.some, .none): return false
            case let (.some(o), .some(n)) where n < o: return false
            default: list.remove(at: i)
            }
            if message.text == old.text { message.textSeq = old.textSeq ?? old.seq }
        }
        let at = list.firstIndex { Self.precedes(message, $0) } ?? list.endIndex
        list.insert(message, at: at)
        messages[message.conversationID] = list
        if message.seq != nil { unsent[message.id] = nil }
        return isNew
    }

    static func precedes(_ a: Message, _ b: Message) -> Bool {
        (a.place ?? .max, a.createdMs) < (b.place ?? .max, b.createdMs)
    }

    /// 合并一条同步条目。返回新来的、该告诉你的一条（弹通知用）：第一次见的秘书消息；没答完的一轮；你点了发、云端重答了的那条回答
    /// （编号和原来的一样）；你点了发、没重答成的那张卡片。说同一件事的另一条（`Message.quiet`）不算。
    @discardableResult
    public mutating func apply(_ item: SyncItem) -> Message? {
        switch item {
        case .conversation(let seq, let c):
            if !isErased(conversation: c.id), newer("conversation:\(c.id)", seq) { conversations[c.id] = c }
        case .message(_, let m):
            let old = message(m.id, in: m.conversationID), isNew = merge(m)
            if m.role == .assistant, m.quiet != true, isNew || isNotResent(m, was: old) { return m }
        case .turn(let seq, let t):
            if set(t, seq: seq) { return news(t.key.id, in: t.conversationID) }
        case .reminder(let seq, let r):
            if !isErased(r), newer("reminder:\(r.id)", seq) { reminders[r.id] = r }
        case .memory(let seq, let e):
            if !isErased(e), newer("memory:\(e.id)", seq) { memory[e.id] = e }
        case .correction(let seq, let k):
            if !isErased(k), newer("correction:\(k.id)", seq) { corrections[k.id] = k }
        case .learn(let seq, let l):
            if !isErased(l), newer("learn:\(l.id)", seq) { learns[l.id] = l }
        case .erased(_, let e):
            erase(e)
        case .consent, .unknown:
            break
        }
        return nil
    }

    /// 你点过发的那张卡片（问发不发云端）上又添了话：没重答成，写着为什么。你点的那一下只会去掉上次添的。
    private func isNotResent(_ m: Message, was old: Message?) -> Bool {
        guard let old, old.seq ?? 0 < m.seq ?? 0, m.text.count > old.text.count, let l = learn(of: m), l.about == .cloud else { return false }
        return l.status == .once || l.status == .always
    }

    /// 合并一页同步，挪游标。返回该告诉你的那几条。
    public mutating func apply(_ page: SyncPage) -> [Message] {
        let fresh = page.items.compactMap { apply($0) }
        cursor = page.cursor
        freshness.merge(page.freshness) { _, new in new }
        return fresh
    }

    /// 取到最新了。
    public mutating func synced(atMs ms: Int) {
        syncedMs = ms
    }

    /// `seq` 不比现有的小：记下，返回 true。
    private mutating func newer(_ key: String, _ seq: Int) -> Bool {
        guard seq >= versions[key, default: .min] else { return false }
        versions[key] = seq
        return true
    }

    // MARK: - 请求的回答（没有 `seq`，同步随后会带来同一版）

    /// 流里带来的新对话。同步已经给过的不动。
    public mutating func put(_ c: Conversation) {
        if !isErased(conversation: c.id), versions["conversation:\(c.id)"] == nil { conversations[c.id] = c }
    }

    /// 改完以后的提醒、记下的事、改动、“以后都这样吗”。`asOf` 是请求发出去时本机的版本（`versions` 里的）：
    /// 等回答的时候同步带来了别的版本，就以同步的为准，不拿回答盖它。
    public mutating func put(_ r: Reminder, asOf version: Int?) {
        if !isErased(r), versions["reminder:\(r.id)"] == version { reminders[r.id] = r }
    }

    public mutating func put(_ e: MemoryEntry, asOf version: Int?) {
        if !isErased(e), versions["memory:\(e.id)"] == version { memory[e.id] = e }
    }

    public mutating func put(_ k: Correction, asOf version: Int?) {
        if !isErased(k), versions["correction:\(k.id)"] == version { corrections[k.id] = k }
    }

    public mutating func put(_ l: Learn, asOf version: Int?) {
        if !isErased(l), versions["learn:\(l.id)"] == version { learns[l.id] = l }
    }

    /// 一轮的留底。比本机知道的那一版旧的不留。
    public mutating func put(_ d: TurnDetail) {
        guard !isErased(d.turn), d.seq >= versions["turn:\(d.turn.key.id)", default: .min] else { return }
        details[d.turn.key.id] = d
    }

    /// 记一版轮次。`seq` 不知道时（流里出错，本机先记一版失败）传 nil：同步带来的任何一版都会覆盖它。
    /// 返回这一版是不是该告诉你的（`news`）：没答完，或者 Mac 上答的换成了云端答的。
    @discardableResult
    public mutating func set(_ turn: Turn, seq: Int?) -> Bool {
        guard !isErased(turn) else {
            // 提问删的时候这一轮还没有记录，通知里没有它：现在知道是哪一轮了，回答也拦住。
            eraseTurn(turn.key)
            return false
        }
        let key = "turn:\(turn.key.id)", old = turns[turn.key.id]
        if let seq {
            guard newer(key, seq) else { return false }
            // 这一轮有了新的一版（先只在本机答、后来发了云端的）：看过的留底作废，下次重新取
            if let d = details[turn.key.id], d.seq < seq { details[turn.key.id] = nil }
        } else {
            versions[key] = nil
        }
        turns[turn.key.id] = turn
        switch turn.status {
        case .sent:
            return false
        case .failed:
            guard turn.errorCode != "cancelled", old?.status != .failed, unanswered[turn.key.id] == nil else { return false }
            unanswered[turn.key.id] = false
            return true
        case .done:
            unanswered[turn.key.id] = nil
            guard old?.answeredBy == "local", turn.answeredBy == "cloud",
                  let i = messages[turn.conversationID]?.firstIndex(where: { $0.id == turn.key.id }) else { return false }
            messages[turn.conversationID]![i].textSeq = seq        // 一字不差也是新的一版
            return true
        }
    }

    // MARK: - 还没送达的话

    /// 你刚发的、Mac 还没收下的一句。对话没见过就先建一个，后台收到第一条时才真的建。
    public mutating func add(unsent message: Message) {
        guard !isErased(message) else { return }
        if conversations[message.conversationID] == nil {
            conversations[message.conversationID] = Conversation(id: message.conversationID, title: message.text.scalarPrefix(20),
                                                                 createdMs: message.createdMs)
        }
        merge(message)
    }

    /// 没送到的说法；nil 是正在送。只记 Mac 还没收下的。
    public mutating func mark(unsent id: String, in conversationID: String, _ why: Undelivered?) {
        guard messages[conversationID]?.contains(where: { $0.id == id && $0.seq == nil }) == true else { return }
        unsent[id] = why
    }

    /// Mac 还没收下的每一句，按发的先后。单独存一个文件（`FileStore`）。
    public var undelivered: [Message] {
        messages.values.joined().filter { $0.seq == nil }.sorted { ($0.createdMs, $0.id) < ($1.createdMs, $1.id) }
    }

    // MARK: - 彻底删除（接口 3.2 的删除通知、410 erased）

    /// 删掉这些编号的对话、消息、提醒、轮次、记下的事、改动、“以后都这样吗”，记住删过它们。口述备忘记进 `erasedMemos`。
    public mutating func erase(_ e: Erased) {
        for id in e.conversations { eraseConversation(id) }
        for id in e.messages { eraseMessage(id) }
        for id in e.reminders { eraseReminder(id) }
        for key in e.turns { eraseTurn(key) }
        for id in e.memory { eraseMemory(id) }
        for id in e.corrections { eraseCorrection(id) }
        for id in e.learns { eraseLearn(id) }
        erasedMemos += e.memos.filter { !erasedMemos.contains($0) }
    }

    /// 最近 30 天删的对话和消息的编号（不带前面的 `conversation:`、`message:`）。
    public func erasedLately(now: Int) -> Set<String> {
        Set(erasedMs.filter { $0.value > now - 30 * 86_400_000 }.keys.map { String($0.drop { $0 != ":" }.dropFirst()) })
    }

    private mutating func note(erased keys: String...) {
        for key in keys where erased.insert(key).inserted && (key.hasPrefix("message:") || key.hasPrefix("conversation:")) {
            erasedMs[key] = Clock.nowMs
        }
    }

    /// 一个对话连带它的消息、轮次、提醒、记下的事、改动、问过的“以后都这样吗”、看过的“发给云端的原文”。
    /// 连带的东西都带着对话编号，拦的时候按对话认；“以后都这样吗”不带，单独记。
    /// 记下的事不单独记：你亲手改过的那条在 Mac 上还留着，只是不再挂在这个对话下面。
    public mutating func eraseConversation(_ id: String) {
        note(erased: "conversation:\(id)")
        conversations[id] = nil
        versions["conversation:\(id)"] = nil
        for m in messages[id] ?? [] {
            unsent[m.id] = nil
            if let l = m.learnID { eraseLearn(l) }
        }
        messages[id] = nil
        readUpTo[id] = nil
        for t in turns.values where t.conversationID == id { drop(t.key) }
        for r in reminders.values where r.conversationID == id { eraseReminder(r.id) }
        for e in memory.values where e.conversationID == id { drop(memory: e.id) }
        for k in corrections.values where k.conversationID == id { eraseCorrection(k.id) }
        for key in details.keys where key.hasPrefix("\(id)/") { details[key] = nil }
    }

    /// 一轮：提问、回答、回答下面问的“以后都这样吗”、摘要、看过的原文、在这一轮记下的事、改的。这一轮建的提醒另有自己的编号。
    /// 提问的编号也记下：换了一本总账以后，轮次的编号会用在别的轮次上（`startOver`），那时靠提问认。
    public mutating func eraseTurn(_ key: TurnKey) {
        note(erased: "turn:\(key.id)", "message:\(key.id)")
        if let q = turns[key.id]?.questionMessageID { note(erased: "message:\(q)") }
        for m in messages[key.conversationID] ?? [] where m.turn == key.turn {
            note(erased: "message:\(m.id)")
            unsent[m.id] = nil
            if let l = m.learnID { eraseLearn(l) }
        }
        messages[key.conversationID]?.removeAll { $0.turn == key.turn }
        dropIfOnlyHere(key.conversationID)
        drop(key)
        for e in memory.values where e.conversationID == key.conversationID && e.turn == key.turn { drop(memory: e.id) }
        for k in corrections.values where k.conversationID == key.conversationID && k.turn == key.turn { eraseCorrection(k.id) }
    }

    /// 一条消息。是你的提问，那一轮也没了：还在答的那一轮没有记录，通知里只有提问。
    public mutating func eraseMessage(_ id: String) {
        note(erased: "message:\(id)")
        unsent[id] = nil
        for (conversation, list) in messages {
            guard let m = list.first(where: { $0.id == id }) else { continue }
            if let l = m.learnID { eraseLearn(l) }
            messages[conversation] = list.filter { $0.id != id }
            dropIfOnlyHere(conversation)
            if m.role == .user, let turn = m.turn { eraseTurn(TurnKey(conversationID: conversation, turn: turn)) }
        }
        for t in turns.values where t.questionMessageID == id { eraseTurn(t.key) }
    }

    public mutating func eraseCorrection(_ id: String) {
        erased.insert("correction:\(id)")
        corrections[id] = nil
        versions["correction:\(id)"] = nil
    }

    public mutating func eraseLearn(_ id: String) {
        erased.insert("learn:\(id)")
        learns[id] = nil
        versions["learn:\(id)"] = nil
    }

    public mutating func eraseMemory(_ id: String) {
        erased.insert("memory:\(id)")
        drop(memory: id)
    }

    public mutating func eraseReminder(_ id: String) {
        erased.insert("reminder:\(id)")
        reminders[id] = nil
        versions["reminder:\(id)"] = nil
    }

    /// 你发第一句时本机先建的对话（标题就是那句话），同步还没给过它：里面一句都不剩了就去掉。Mac 上真有它的话同步会带来。
    private mutating func dropIfOnlyHere(_ id: String) {
        if versions["conversation:\(id)"] == nil, messages[id]?.isEmpty == true {
            conversations[id] = nil
            messages[id] = nil
        }
    }

    private mutating func drop(_ key: TurnKey) {
        turns[key.id] = nil
        unanswered[key.id] = nil
        details[key.id] = nil
        versions["turn:\(key.id)"] = nil
    }

    private mutating func drop(memory id: String) {
        memory[id] = nil
        versions["memory:\(id)"] = nil
    }

    /// 录音页那边清完了的。
    public mutating func cleared(memos ids: [String]) {
        erasedMemos.removeAll { ids.contains($0) }
    }

    public func isErased(conversation id: String) -> Bool { erased.contains("conversation:\(id)") }

    public func isErased(turn key: TurnKey) -> Bool {
        isErased(conversation: key.conversationID) || erased.contains("turn:\(key.id)")
    }

    public func isErased(message id: String) -> Bool { erased.contains("message:\(id)") }

    /// 一条通知说的：那个对话、那条消息，有一样删了就算。
    public func isErased(message id: String?, in conversation: String?) -> Bool {
        isErased(in: conversation, nil) || id.map { isErased(message: $0) } == true
    }

    public func isErased(reminder id: String) -> Bool { erased.contains("reminder:\(id)") }

    /// 记下的一条。只看它自己：从删掉的对话里来、你又亲手改过的，在 Mac 上还留着。
    public func isErased(memory id: String) -> Bool { erased.contains("memory:\(id)") }

    /// 挂在一个对话（一轮）下面的：对话、那一轮删了也算。
    private func isErased(in conversation: String?, _ turn: Int?) -> Bool {
        guard let conversation else { return false }
        return turn.map { isErased(turn: TurnKey(conversationID: conversation, turn: $0)) } ?? isErased(conversation: conversation)
    }

    public func isErased(_ m: Message) -> Bool { isErased(message: m.id) || isErased(in: m.conversationID, m.turn) }

    public func isErased(_ t: Turn) -> Bool { isErased(turn: t.key) || isErased(message: t.questionMessageID) }

    /// 提醒只看它自己和它的对话：回答到一半停下的那一轮，建好的提醒可能还在 Mac 上。删了的提醒通知里都有编号。
    public func isErased(_ r: Reminder) -> Bool { isErased(reminder: r.id) || isErased(in: r.conversationID, nil) }

    public func isErased(_ e: MemoryEntry) -> Bool { isErased(memory: e.id) || isErased(in: e.conversationID, e.turn) }

    public func isErased(_ k: Correction) -> Bool { erased.contains("correction:\(k.id)") || isErased(in: k.conversationID, k.turn) }

    public func isErased(_ l: Learn) -> Bool {
        erased.contains("learn:\(l.id)") || l.messageID.map { isErased(message: $0) } == true
    }

    /// 替你定的一处：它说的对话、那一轮、提醒、消息、记下的事，有一样删了就算。
    public func isErased(_ d: Decision) -> Bool {
        isErased(in: d.conversationID, d.turn) || d.reminderID.map { isErased(reminder: $0) } == true
            || d.messageID.map { isErased(message: $0) } == true || d.memoryID.map { isErased(memory: $0) } == true
    }

    /// 这样筛的那一页说的东西删了没有（开着的“为什么”要不要关）。
    public func isErased(_ q: DecisionQuery) -> Bool {
        isErased(in: q.conversationID, q.turn) || q.reminderID.map { isErased(reminder: $0) } == true
            || q.messageID.map { isErased(message: $0) } == true || q.memoryID.map { isErased(memory: $0) } == true
    }

    /// “为什么”那一页一条都没有：（标题，下面一句）。提醒是从你的话、备忘、跟进来的：是没记下来，还是跟着你删的一起没了，这里看不出，两样都说。
    public func unexplained(_ q: DecisionQuery) -> (title: String, text: String) {
        if q.memoryID != nil { return ("没有记下替你定的事", "这条是你自己写的，不是秘书定的。") }
        let id = q.reminderID ?? q.messageID.flatMap { m in messages.values.joined().first { $0.id == m }?.reminderID }
        if let r = id.flatMap({ reminders[$0] }), r.turn != nil || r.memo != nil || r.isInferred {
            return ("没有留下为什么的记录", "当时没记下来，或者跟着你彻底删掉的那些一起没了。")
        }
        return ("没有记下替你定的事", "这条不是秘书定的，比如在 Mac 上用命令建的提醒。")
    }

    /// 换了一本总账（游标重置、重新配对）：同步来的全清掉，从游标 0 重来。`owner`：现在是哪一次配对的。
    /// 留着没送达的话（忘掉配对时不留）、没清完的录音、删过的编号。只在一本总账里算数的编号不留（记下的事的 `f12`、对话的第几轮）：
    /// 新的总账会从头再编一遍，留着会把新的挡在外面。删过的那一轮再来，靠提问的编号拦住。
    public mutating func startOver(keepingUndelivered: Bool, owner: String?) {
        var fresh = Cache()
        fresh.owner = owner
        fresh.erased = erased.filter {
            !$0.hasPrefix("memory:") && !$0.hasPrefix("turn:") && $0.wholeMatch(of: /message:.+\/[0-9]+/) == nil
        }
        fresh.erasedMs = erasedMs.filter { fresh.erased.contains($0.key) }
        fresh.erasedMemos = erasedMemos
        if keepingUndelivered {
            for m in undelivered { fresh.add(unsent: m) }
            fresh.unsent = unsent
        }
        self = fresh
    }

    // MARK: - 现算的

    public func lastMessage(in conversationID: String) -> Message? {
        messages[conversationID]?.last
    }

    /// `updated_ms`：最新一条消息的 `created_ms`；没有消息就是建对话的时间。
    public func updatedMs(_ conversation: Conversation) -> Int {
        lastMessage(in: conversation.id)?.createdMs ?? conversation.createdMs
    }

    /// `running_turn`：最后一条带轮次的提问，它那一轮还没有 `done` 或 `failed`。
    public func runningTurn(in conversationID: String) -> Int? {
        guard let turn = messages[conversationID]?.last(where: { $0.role == .user && $0.turn != nil })?.turn
        else { return nil }
        switch turns[TurnKey(conversationID: conversationID, turn: turn).id]?.status {
        case nil, .sent?: return turn
        case .done?, .failed?: return nil
        }
    }

    /// `unread`：这台设备上次打开这个对话之后来的、或者字改了的秘书消息条数，加上没答完的轮次。好了的后台毛病不算。
    public func unread(in conversationID: String) -> Int {
        (messages[conversationID]?.count(where: isUnread) ?? 0) + unanswered.count { !$0.value && $0.key.hasPrefix("\(conversationID)/") }
    }

    /// 一条消息、一轮的回答（`TurnKey.id`）现在还算不算新的：算就给出它现在的样子。没答完的一轮没有回答，给一条顶替的，字是为什么没答完。
    public func news(_ id: String, in conversationID: String) -> Message? {
        if let m = message(id, in: conversationID) { return isUnread(m) ? m : nil }
        guard unanswered[id] == false, let t = turns[id] else { return nil }
        return Message(id: id, conversationID: conversationID, seq: nil, role: .assistant, proactive: false, text: t.error ?? "",
                       createdMs: t.endedMs ?? t.startedMs, deviceID: nil, turn: t.turn)
    }

    /// 本机已经有这一条了：消息，或者没答完的那一轮。
    public func knows(_ id: String, in conversationID: String) -> Bool {
        unanswered[id] != nil || message(id, in: conversationID) != nil
    }

    private func message(_ id: String, in conversationID: String) -> Message? {
        messages[conversationID]?.first { $0.id == id }
    }

    public func isUnread(_ m: Message) -> Bool {
        m.role == .assistant && (m.textSeq ?? m.seq ?? 0) > readUpTo[m.conversationID] ?? 0 && m.fixedMs == nil
    }

    public mutating func markRead(_ conversationID: String) {
        if let seq = messages[conversationID]?.compactMap(\.seq).max() {
            readUpTo[conversationID] = seq
        }
        for id in unanswered.keys where id.hasPrefix("\(conversationID)/") { unanswered[id] = true }
    }

    public mutating func markAllRead() {
        for id in messages.keys { markRead(id) }
        for id in unanswered.keys { unanswered[id] = true }
    }

    /// 对话列表：最近有动静的在上。
    public var conversationList: [Conversation] {
        conversations.values.sorted { updatedMs($0) > updatedMs($1) }
    }

    public func turn(_ key: TurnKey) -> Turn? {
        turns[key.id]
    }

    /// 这一轮建的提醒（明说的、秘书记下的），按时间先后：一次性的按到点的时刻；重复的（一句话里说了几个时刻，
    /// 比如早晚 8 点）按一天里的钟点，08:00 在 20:00 前面（`due_ms` 是下一次，今晚 20:00 会早于明早 08:00）。
    public func reminders(of key: TurnKey) -> [Reminder] {
        func order(_ r: Reminder) -> (Int, Int, String) {
            guard r.isRepeating else { return (1, r.dueMs, r.id) }
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = TimeZone(identifier: r.tz) ?? .current        // 认不出的时区，界面上照这台设备的写
            let c = cal.dateComponents([.hour, .minute, .second], from: Date(timeIntervalSince1970: Double(r.dueMs) / 1000))
            return (0, c.hour! * 3600 + c.minute! * 60 + c.second!, r.id)
        }
        return reminders.values.filter { $0.conversationID == key.conversationID && $0.turn == key.turn }
            .sorted { order($0) < order($1) }
    }

    /// 这一轮记下的事，按记下的先后。
    public func memory(of key: TurnKey) -> [MemoryEntry] {
        memory.values.filter { $0.conversationID == key.conversationID && $0.turn == key.turn }
            .sorted { ($0.createdMs, $0.id) < ($1.createdMs, $1.id) }
    }

    /// 这一轮让它改的，按改的先后。
    public func corrections(of key: TurnKey) -> [Correction] {
        corrections.values.filter { $0.conversationID == key.conversationID && $0.turn == key.turn }
            .sorted { ($0.createdMs, $0.id) < ($1.createdMs, $1.id) }
    }

    /// 这条消息问的“以后都这样吗”。
    public func learn(of message: Message) -> Learn? {
        message.learnID.flatMap { learns[$0] }
    }

    /// 还在等的提醒：到点的和将来的，各按时间排。
    /// 一次性的 `due_ms` ≤ now 算到点；重复的 `due_ms` 永远是下一次，最近这一次到了还没标完成才算到点（排在它到点的时刻）。
    public func activeReminders(now: Int) -> (due: [Reminder], upcoming: [Reminder]) {
        let active = reminders.values.filter { $0.status == .active }
        func isDue(_ r: Reminder) -> Bool { r.isRepeating ? r.awaitingDone : r.dueMs <= now }
        func at(_ r: Reminder) -> Int { r.awaitingDone ? r.firedMs! : r.dueMs }
        return (active.filter(isDue).sorted { at($0) < at($1) }, active.filter { !isDue($0) }.sorted { $0.dueMs < $1.dueMs })
    }
}

// MARK: - 存盘

extension Cache: Codable {
    enum CodingKeys: String, CodingKey {
        case owner, cursor, conversations, messages, turns, reminders, memory, corrections, learns, versions, details, readUpTo, unanswered, freshness, syncedMs
        case erased, erasedMs, erasedMemos
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        owner = try c.decodeIfPresent(String.self, forKey: .owner)
        cursor = try c.decode(String.self, forKey: .cursor)
        conversations = try c.decode([String: Conversation].self, forKey: .conversations)
        messages = try c.decode([String: [Message]].self, forKey: .messages)
        turns = try c.decode([String: Turn].self, forKey: .turns)
        reminders = try c.decode([String: Reminder].self, forKey: .reminders)
        memory = try c.decode([String: MemoryEntry].self, forKey: .memory)
        corrections = try c.decode([String: Correction].self, forKey: .corrections)
        learns = try c.decode([String: Learn].self, forKey: .learns)
        versions = try c.decode([String: Int].self, forKey: .versions)
        details = try c.decode([String: TurnDetail].self, forKey: .details)
        readUpTo = try c.decode([String: Int].self, forKey: .readUpTo)
        freshness = try c.decode(Freshness.self, forKey: .freshness)
        syncedMs = try c.decodeIfPresent(Int.self, forKey: .syncedMs)
        // 已经装着的 Mac 版存的那份没有这几项。
        unanswered = try c.decodeIfPresent([String: Bool].self, forKey: .unanswered) ?? [:]
        erased = try c.decodeIfPresent(Set<String>.self, forKey: .erased) ?? []
        erasedMs = try c.decodeIfPresent([String: Int].self, forKey: .erasedMs) ?? [:]
        erasedMemos = try c.decodeIfPresent([String].self, forKey: .erasedMemos) ?? []
    }

    /// 没送达的话不在这个文件里（`FileStore` 另存一份）：只为它们建的对话也不写。
    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        let delivered = messages.mapValues { $0.filter { $0.seq != nil } }.filter { !$0.value.isEmpty }
        try c.encodeIfPresent(owner, forKey: .owner)
        try c.encode(cursor, forKey: .cursor)
        try c.encode(conversations.filter { versions["conversation:\($0.key)"] != nil || delivered[$0.key] != nil }, forKey: .conversations)
        try c.encode(delivered, forKey: .messages)
        try c.encode(turns, forKey: .turns)
        try c.encode(reminders, forKey: .reminders)
        try c.encode(memory, forKey: .memory)
        try c.encode(corrections, forKey: .corrections)
        try c.encode(learns, forKey: .learns)
        try c.encode(versions, forKey: .versions)
        try c.encode(details, forKey: .details)
        try c.encode(readUpTo, forKey: .readUpTo)
        try c.encode(unanswered, forKey: .unanswered)
        try c.encode(freshness, forKey: .freshness)
        try c.encodeIfPresent(syncedMs, forKey: .syncedMs)
        try c.encode(erased.sorted(), forKey: .erased)
        try c.encode(erasedMs, forKey: .erasedMs)
        try c.encode(erasedMemos, forKey: .erasedMemos)
    }
}
