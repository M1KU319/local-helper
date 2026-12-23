import Foundation

/// 本机存的一份：从同步条目合并出来，打开就能看、离线能看。随时可以清空，从游标 0 重新同步。
///
/// 接口 3.1 里 App 本地算的四项（`updated_ms`、`last_message`、`unread`、`running_turn`）不存，从消息和轮次现算。
/// 合并按接口 3.2：对话、消息、提醒、记下的事、改动、“以后都这样吗”按 `id`，轮次按对话 + 轮次，`seq` 大的整个覆盖小的。
public struct Cache: Codable, Sendable, Hashable {
    /// 同步游标。`"0"` 表示还没同步过。
    public var cursor = "0"
    public var conversations: [String: Conversation] = [:]
    /// 对话编号 → 消息，按总账顺序；本机刚发、还没被收下的排在最后。
    public var messages: [String: [Message]] = [:]
    /// `TurnKey.id` → 轮次摘要。
    public var turns: [String: Turn] = [:]
    public var reminders: [String: Reminder] = [:]
    /// 秘书在对话里记下的事（接口 3.10）。
    public var memory: [String: MemoryEntry] = [:]
    /// 你在对话里让它改的（接口 3.11）。
    public var corrections: [String: Correction] = [:]
    /// “以后都这样吗”（接口 3.12）。
    public var learns: [String: Learn] = [:]
    /// 对话、轮次、提醒、记下的事、改动、“以后都这样吗”的当前版本来自哪个 `seq`（消息自己带着 `seq`）。
    /// 键是 `conversation:…`、`turn:…`、`reminder:…`、`memory:…`、`correction:…`、`learn:…`。
    public var versions: [String: Int] = [:]
    /// `TurnKey.id` → 这一轮的全部（看过一次就留下，离线也能看）。
    public var details: [String: TurnDetail] = [:]
    /// 消息编号 → 没发出去的原因。
    public var unsent: [String: String] = [:]
    /// 对话编号 → 本机读到哪个 `seq`。已读不在设备之间同步。
    public var readUpTo: [String: Int] = [:]
    public var freshness: Freshness = [:]
    public var syncedMs: Int?

    public init() {}

    // MARK: - 合并

    /// 合并一条消息：按编号，`seq` 大的覆盖小的；没有 `seq` 的（本机刚发的）总被有 `seq` 的覆盖。
    /// 秘书主动发的改过以后（后台的毛病好了）留在原来的位置。返回这条是不是第一次见。
    @discardableResult
    public mutating func merge(_ message: Message) -> Bool {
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
            if message.proactive { message.place = old.place ?? old.seq }
        }
        let at = list.firstIndex { Self.precedes(message, $0) } ?? list.endIndex
        list.insert(message, at: at)
        messages[message.conversationID] = list
        if message.seq != nil { unsent[message.id] = nil }
        return isNew
    }

    static func precedes(_ a: Message, _ b: Message) -> Bool {
        (a.place ?? a.seq ?? .max, a.createdMs) < (b.place ?? b.seq ?? .max, b.createdMs)
    }

    /// 合并一条同步条目。返回第一次见的秘书消息（弹通知用）。
    @discardableResult
    public mutating func apply(_ item: SyncItem) -> Message? {
        switch item {
        case .conversation(let seq, let c):
            if newer("conversation:\(c.id)", seq) { conversations[c.id] = c }
        case .message(_, let m):
            if merge(m), m.role == .assistant { return m }
        case .turn(let seq, let t):
            set(t, seq: seq)
        case .reminder(let seq, let r):
            if newer("reminder:\(r.id)", seq) { reminders[r.id] = r }
        case .memory(let seq, let e):
            if newer("memory:\(e.id)", seq) { memory[e.id] = e }
        case .correction(let seq, let k):
            if newer("correction:\(k.id)", seq) { corrections[k.id] = k }
        case .learn(let seq, let l):
            if newer("learn:\(l.id)", seq) { learns[l.id] = l }
        case .erased(_, let e):
            erase(e)
        case .unknown:
            break
        }
        return nil
    }

    // MARK: - 彻底删除（接口 3.2 的删除通知、410 erased）

    /// 删掉这些编号的对话、消息、提醒、轮次、记下的事、改动、“以后都这样吗”。本机没有的跳过。之后同步里不会再出现它们。
    public mutating func erase(_ e: Erased) {
        for id in e.conversations { eraseConversation(id) }
        for id in e.messages {
            for (conversation, list) in messages where list.contains(where: { $0.id == id }) {
                messages[conversation] = list.filter { $0.id != id }
            }
            unsent[id] = nil
        }
        for id in e.reminders { eraseReminder(id) }
        for key in e.turns { eraseTurn(key) }
        for id in e.memory { eraseMemory(id) }
        for id in e.corrections { eraseCorrection(id) }
        for id in e.learns { eraseLearn(id) }
    }

    /// 一个对话连带它的消息、轮次、提醒、记下的事、改动、问过的“以后都这样吗”、看过的“发给云端的原文”。
    public mutating func eraseConversation(_ id: String) {
        conversations[id] = nil
        versions["conversation:\(id)"] = nil
        for m in messages[id] ?? [] {
            unsent[m.id] = nil
            if let l = m.learnID { eraseLearn(l) }
        }
        messages[id] = nil
        readUpTo[id] = nil
        for t in turns.values where t.conversationID == id { eraseTurn(t.key) }
        for r in reminders.values where r.conversationID == id { eraseReminder(r.id) }
        for e in memory.values where e.conversationID == id { eraseMemory(e.id) }
        for k in corrections.values where k.conversationID == id { eraseCorrection(k.id) }
        for key in details.keys where key.hasPrefix("\(id)/") { details[key] = nil }
    }

    /// 一轮：摘要、看过的原文、在这一轮记下的事、改的（这一轮的提问、回答作为消息另外删）。
    public mutating func eraseTurn(_ key: TurnKey) {
        turns[key.id] = nil
        details[key.id] = nil
        versions["turn:\(key.id)"] = nil
        for e in memory.values where e.conversationID == key.conversationID && e.turn == key.turn { eraseMemory(e.id) }
        for k in corrections.values where k.conversationID == key.conversationID && k.turn == key.turn {
            eraseCorrection(k.id)
        }
    }

    public mutating func eraseCorrection(_ id: String) {
        corrections[id] = nil
        versions["correction:\(id)"] = nil
    }

    public mutating func eraseLearn(_ id: String) {
        learns[id] = nil
        versions["learn:\(id)"] = nil
    }

    public mutating func eraseMemory(_ id: String) {
        memory[id] = nil
        versions["memory:\(id)"] = nil
    }

    public mutating func eraseReminder(_ id: String) {
        reminders[id] = nil
        versions["reminder:\(id)"] = nil
    }

    /// 记一版轮次。`seq` 不知道时（流里出错，本机先记一版失败）传 nil：同步带来的任何一版都会覆盖它。
    public mutating func set(_ turn: Turn, seq: Int?) {
        let key = "turn:\(turn.key.id)"
        if let seq {
            guard newer(key, seq) else { return }
            // 这一轮有了新的一版（先只在本机答、后来发了云端的）：看过的留底作废，下次重新取
            if let d = details[turn.key.id], d.seq < seq { details[turn.key.id] = nil }
        } else {
            versions[key] = nil
        }
        turns[turn.key.id] = turn
    }

    /// `seq` 不比现有的小：记下，返回 true。
    private mutating func newer(_ key: String, _ seq: Int) -> Bool {
        guard seq >= versions[key, default: .min] else { return false }
        versions[key] = seq
        return true
    }

    /// 合并一页同步，挪游标。返回第一次见的秘书消息。
    public mutating func apply(_ page: SyncPage) -> [Message] {
        let fresh = page.items.compactMap { apply($0) }
        cursor = page.cursor
        freshness.merge(page.freshness) { _, new in new }
        return fresh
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

    /// `unread`：这台设备上次打开这个对话之后来的秘书消息条数。好了的后台毛病不算。
    public func unread(in conversationID: String) -> Int {
        let mark = readUpTo[conversationID] ?? 0
        return messages[conversationID]?.count(where: { $0.role == .assistant && ($0.seq ?? 0) > mark && $0.fixedMs == nil }) ?? 0
    }

    public mutating func markRead(_ conversationID: String) {
        if let seq = messages[conversationID]?.compactMap(\.seq).max() {
            readUpTo[conversationID] = seq
        }
    }

    public mutating func markAllRead() {
        for id in messages.keys { markRead(id) }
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
            cal.timeZone = TimeZone(identifier: r.tz)!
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
