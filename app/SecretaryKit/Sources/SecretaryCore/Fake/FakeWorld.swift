import Foundation

/// 演示数据里三个对话的编号。
public enum FakeDemo {
    /// 周五的方案评审：两轮都答完，建了一条提醒。
    public static let review = "6f1c2a9e-3b7d-4c5e-9a10-2d4e6f8a0b1c"
    /// 杭州出差：一轮答完，后来秘书主动发来一条。
    public static let trip = "8a2d4c6e-1f3b-4d5a-8e7c-9b0a1c2d3e4f"
    /// 团子的疫苗：本地模型没响应，这一轮失败。
    public static let vaccine = "2c4e6a8b-0d1f-4e3a-b5c7-d9e1f3a5b7c9"
    /// 每天的事：三轮都建了重复的提醒（每天的、带截止的、一句话建了两条的）。
    public static let daily = "5d7f9b1c-3e5a-4c7e-9f1b-3d5f7a9c1e3b"
    /// 花生过敏：一轮答完，记下了一件关于你的事。
    public static let peanut = "3a5c7e9f-2b4d-4f6a-8c0e-1d3f5a7c9e2b"
    /// “秘书”对话：不属于哪个对话的主动消息（后台出了问题、看检查清单发现的事）发在这里。
    public static let inbox = Conversation.inboxID
    /// 停车罚单：没配云端时的一轮，只在 Mac 上答的（`Options.cloud` 是 false 才有）。
    public static let parking = "7c3e5a1d-9b2f-4e6c-8a0d-1f3b5d7e9c2a"
    /// 办的一件事：填签证表。
    public static let errand = "2026-12-20-153012"
}

/// 假后台的数据：一本只增的账（同步条目）和从它算出的当前状态。全部是编的。
struct FakeWorld: Sendable {
    var seq = 1000
    var log: [SyncItem] = []
    var conversations: [String: Conversation] = [:]
    var messages: [String: Message] = [:]
    var turns: [String: Turn] = [:]
    var turnSeq: [String: Int] = [:]
    /// 一轮头一版的 `seq`：它的回答排在那儿。
    var turnPlace: [String: Int] = [:]
    var records: [String: TurnRecord] = [:]
    var reminders: [String: Reminder] = [:]
    /// 重复的提醒隔多久一次（假后台不解析 `rule`，跳过下一次时用它）。
    var periods: [String: Int] = [:]
    var devices: [String: DeviceInfo] = [:]
    var revoked: Set<String> = []
    /// 彻底删掉了的对话、提醒：再碰回 410 erased。
    var erasedConversations: Set<String> = []
    var erasedReminders: Set<String> = []
    /// 记下的事（接口 3.10）。
    var memory: [String: MemoryEntry] = [:]
    var erasedMemory: Set<String> = []
    var lastEventMs = 0
    /// 替你定的事（接口 3.9）：不进同步，自己编号。
    var decisions: [Decision] = []
    var errands: [String: Errand] = [:]
    var decisionSeq = 5000
    /// 在对话里的改动（接口 3.11）、“以后都这样吗”（接口 3.12）。
    var corrections: [String: Correction] = [:]
    /// 改动 → 它取消的提醒（撤销时改回来）。
    var correctedReminders: [String: String] = [:]
    var learns: [String: Learn] = [:]
    /// 五类私事发不发云端（接口 3.13），先后固定。
    var consents = [Consent(topic: "health", name: "健康"), Consent(topic: "money", name: "钱"), Consent(topic: "status", name: "身份和居留"),
                    Consent(topic: "legal", name: "官司和案底"), Consent(topic: "belief", name: "宗教、政治、性取向")]

    mutating func next() -> Int {
        seq += 1
        return seq
    }

    mutating func put(_ c: Conversation) {
        conversations[c.id] = c
        log.append(.conversation(seq: next(), c))
    }

    mutating func put(_ c: Consent) {
        consents[consents.firstIndex { $0.topic == c.topic }!] = c
        log.append(.consent(seq: next()))
    }

    @discardableResult
    mutating func put(_ m: Message) -> Message {
        var m = m
        m.seq = next()
        m.place = messages[m.id]?.place ?? m.seq
        messages[m.id] = m
        log.append(.message(seq: m.seq!, m))
        lastEventMs = max(lastEventMs, m.createdMs)
        return m
    }

    /// 写一版轮次（`sent` 或 `failed`）。
    mutating func put(_ t: Turn, record: TurnRecord) {
        let s = next()
        turns[t.key.id] = t
        turnSeq[t.key.id] = s
        turnPlace[t.key.id] = turnPlace[t.key.id] ?? s
        records[t.key.id] = record
        log.append(.turn(seq: s, t))
    }

    /// 答完：同一个 `seq` 出两条，轮次和它的回答。
    mutating func finish(_ t: Turn, answer: Message, record: TurnRecord) -> (Turn, Message) {
        let s = next()
        var a = answer
        turnPlace[t.key.id] = turnPlace[t.key.id] ?? s
        (a.seq, a.place) = (s, turnPlace[t.key.id])
        turns[t.key.id] = t
        turnSeq[t.key.id] = s
        records[t.key.id] = record
        messages[a.id] = a
        log.append(.turn(seq: s, t))
        log.append(.message(seq: s, a))
        lastEventMs = max(lastEventMs, a.createdMs)
        return (t, a)
    }

    mutating func put(_ r: Reminder) {
        reminders[r.id] = r
        log.append(.reminder(seq: next(), r))
    }

    /// 在对话里说的才进同步（真后台也一样）；你亲手写的、学来的只在“记住的事”那一页和 Mac 的文件里。
    mutating func put(_ e: MemoryEntry) {
        memory[e.id] = e
        if e.conversationID != nil { log.append(.memory(seq: next(), e)) }
    }

    /// 在用的每一条，照文件里的先后：关于你按节，再是你的习惯。
    var memoryInUse: [MemoryEntry] {
        let fixed = ["身份", "家人和朋友", "住处和联系方式", "健康", "工作和学习", "其他"]
        let rank = { (e: MemoryEntry) -> Int in
            e.kind == .habit ? 100 : e.section.map { fixed.firstIndex(of: $0) ?? 50 } ?? -1
        }
        return memory.values.filter { $0.status == .active }.sorted { (rank($0), $0.createdMs, $0.id) < (rank($1), $1.createdMs, $1.id) }
    }

    /// 用过的最大号往后数，彻底删了的也算用过。
    func nextMemoryID(_ kind: MemoryEntry.Kind) -> String {
        let prefix = kind == .fact ? "f" : "h"
        return prefix + String((erasedMemory.union(memory.keys).filter { $0.hasPrefix(prefix) }.compactMap { Int($0.dropFirst()) }.max() ?? 0) + 1)
    }

    /// 在“记住的事”那一页改了、去掉了它记下的一条（你说的、学来的）：挂在记下它的那条决定下面。
    mutating func corrected(memory e: MemoryEntry, _ what: String, now: Int) {
        guard ["said", "learned"].contains(e.origin), let i = decisions.firstIndex(where: { $0.memoryID == e.id }) else { return }
        decisions[i].corrections.append(DecisionCorrection(id: "k\(decisions[i].corrections.count + 1)-\(e.id)", action: "edit",
                                                           line: "你改了：" + what, reason: nil, where: "app", counts: true,
                                                           createdMs: now))
    }

    mutating func put(_ k: Correction) {
        corrections[k.id] = k
        log.append(.correction(seq: next(), k))
    }

    mutating func put(_ l: Learn) {
        learns[l.id] = l
        log.append(.learn(seq: next(), l))
    }

    /// 在 App 里取消了一条：挂在“为什么有这条”那条决定下面（它自己记下的跟进算你纠正了它，你明说的不算）。
    mutating func corrected(_ r: Reminder, reason: String?, now: Int) {
        guard let i = decisions.firstIndex(where: { $0.reminderID == r.id && ["remind", "heard", "followup"].contains($0.point) })
        else { return }
        let line = "你改了：取消了这条提醒" + (reason.map { "（原因：\($0)）" } ?? "") + "，在 App 里"
        decisions[i].corrections.append(DecisionCorrection(id: "k\(decisions[i].corrections.count + 1)-\(r.id)", action: "cancel",
                                                           line: line, reason: reason, where: "app",
                                                           counts: decisions[i].isMine, createdMs: now))
    }

    /// 记下一件事和它的决定记录（假后台：话里有“以后”记成习惯，“我妈叫”“记住”记成关于你）。
    mutating func remember(_ text: String, conversationID: String, turn: Int, now: Int) {
        let line: String, kind: MemoryEntry.Kind
        if let m = text.firstMatch(of: /以后([^，。,.]+)/) {
            (line, kind) = (String(m.1), .habit)
        } else if let m = text.firstMatch(of: /我妈叫([^，。,.]+)/) {
            (line, kind) = ("妈妈叫\(m.1)", .fact)
        } else if let m = text.firstMatch(of: /记住[，,：:\s]*([^。]+)/) {
            (line, kind) = (String(m.1).trimmingCharacters(in: .punctuationCharacters), .fact)
        } else {
            return
        }
        let id = nextMemoryID(kind)
        let e = MemoryEntry(id: id, kind: kind, line: line, section: line.hasPrefix("妈妈") ? "家人和朋友" : kind == .fact ? "其他" : nil,
                            conversationID: conversationID, turn: turn, createdMs: now)
        put(e)
        decide(Decision(id: "", seq: 0, createdMs: now, point: "remember", chose: "记下了（\(e.label)）：\(line)",
                        why: "你 \(Self.hm(now)) 说的那句话里告诉我的", basis: .said, by: "model",
                        conversationID: conversationID, turn: turn, memoryID: id))
    }

    /// 记一条决定。`seq`、`id` 在这里编。
    mutating func decide(_ d: Decision) {
        var d = d
        decisionSeq += 1
        d.seq = decisionSeq
        d.id = "dec-\(decisionSeq)"
        decisions.append(d)
    }

    /// 新建的一条提醒的两条决定：为什么有这条、时间怎么定的（假后台的说法是编好的）。
    mutating func decide(for r: Reminder, why: String, time: String, timeBasis: Decision.Basis, by: String = "model") {
        let point = r.isInferred ? "followup" : r.isHeard ? "heard" : "remind"
        let chose = r.isInferred ? "记下了，到时候回头问你：\(r.text)" : "建了提醒：\(r.text)"
        decide(Decision(id: "", seq: 0, createdMs: r.createdMs, point: point, chose: chose, why: why,
                        basis: r.isHeard || r.isInferred ? .own : .said, by: by, conversationID: r.conversationID,
                        turn: r.turn, reminderID: r.id, memo: r.memo))
        decide(Decision(id: "", seq: 0, createdMs: r.createdMs, point: "time", chose: "定成 \(Self.dayTime(r.dueMs))",
                        why: time,
                        change: timeBasis == .own && !r.isInferred ? "告诉我哪天几点，就改这一条。以后你说了几点，就照你说的；跟我说一句「没说几点的提醒都定在早上 8 点」这样的，我记着，往后就照它。定这条的时候这两样都没有用得上的，才由我自己定" : nil,
                        basis: timeBasis, by: r.isInferred ? "model" : "code", conversationID: r.conversationID,
                        turn: r.turn, reminderID: r.id, memo: r.memo))
    }

    /// “12 月 10 日（星期四）09:00”，和入口写的一样。
    static func dayTime(_ ms: Int) -> String {
        let cal = Calendar.current
        let c = cal.dateComponents([.month, .day, .weekday, .hour, .minute], from: Date(timeIntervalSince1970: Double(ms) / 1000))
        let week = ["日", "一", "二", "三", "四", "五", "六"][c.weekday! - 1]
        return String(format: "%d 月 %d 日（星期%@）%02d:%02d", c.month!, c.day!, week, c.hour!, c.minute!)
    }

    /// 接口 3.9 的筛法：最多一种；没有筛法时就是最近的，办的事一件合成一行、名字一共一行。新的在前。
    func decisions(_ q: DecisionQuery) -> DecisionPage {
        if let id = q.errandID {
            let its = decisions.filter { $0.errandID == id }
            let rank = { (d: Decision) in d.point == "fill" ? (d.isMine ? 0 : d.detail.exact == false ? 1 : 2) : d.point == "ask" ? 3 : 4 }
            return DecisionPage(decisions: its.sorted { (rank($0), $0.seq) < (rank($1), $1.seq) }, more: false, week: week(), errand: errands[id])
        }
        var rows = decisions
        if q.point == nil, q.reminderID == nil, q.messageID == nil, q.conversationID == nil, q.memoryID == nil {
            rows = decisions.filter { $0.errandID == nil && $0.point != "name" }
            for (id, e) in errands {
                let last = decisions.last { $0.errandID == id }!
                let derived = decisions.filter { $0.errandID == id && $0.point == "fill" && $0.detail.exact == false }.count
                let verdict = e.verdict.map { [$0.verdict + ($0.verdict == "没办完" ? "（差 \($0.missing.count) 条）" : "")] } ?? []
                let parts = verdict + ["填了 \(e.filled) 处", "猜了 \(e.guessed) 处", "推了 \(derived) 处", "你改了 \(e.corrected) 处", "问过你 \(e.asked) 次"] + e.pressed.map { "按了「\($0)」" }
                rows.append(Decision(id: "errand/\(id)", seq: last.seq, createdMs: last.createdMs, point: "errand",
                                     chose: "\(e.site)：" + parts.joined(separator: "，"), why: "你说的：\(e.said ?? "")",
                                     basis: e.guessed > 0 ? .own : .said, by: "model", errandID: id, errand: e))
            }
            let names = decisions.filter { $0.point == "name" && (q.mine != true || $0.isMine) }
            if let last = names.last {
                rows.append(Decision(id: "names", seq: last.seq, createdMs: last.createdMs, point: "names", chose: "名字（\(names.count) 个）",
                                     why: "哪些是你的隐私：隐私 2 个、公开 2 个、拿不准 1 个", basis: .own, by: "model", count: names.count))
            }
        }
        var out = rows.filter { d in
            if let p = q.point { return d.point == p }
            if let id = q.reminderID { return d.reminderID == id }
            if let id = q.memoryID { return d.memoryID == id }
            if let id = q.messageID {
                let m = messages[id]
                return d.messageID == id || (m?.reminderID != nil && d.reminderID == m?.reminderID)
                    || (m?.memo != nil && d.memo?.extID == m?.memo?.extID)
            }
            if let c = q.conversationID { return d.conversationID == c && (q.turn == nil || d.turn == q.turn) }
            return true
        }
        if q.mine == true { out = out.filter(\.isMine) }
        if let before = q.before { out = out.filter { $0.seq < before } }
        out.sort { $0.seq > $1.seq }
        let limit = q.limit ?? 50
        return DecisionPage(decisions: Array(out.prefix(limit)), more: out.count > limit, week: week())
    }

    /// 这一周到现在：它自己定了几处（七种，和入口一样）、你改了几处（算数、没撤销的）。
    func week(now: Date = .now) -> WeekCount {
        var cal = Calendar(identifier: .iso8601)
        cal.timeZone = .current
        let from = Int(cal.dateInterval(of: .weekOfYear, for: now)!.start.timeIntervalSince1970 * 1000)
        let counted = ["heard", "followup", "time", "held", "closed", "told", "fill"]
        let mine = decisions.filter { $0.isMine && counted.contains($0.point) && $0.createdMs >= from }
        let corrected = decisions.flatMap(\.corrections).filter { $0.counts && $0.status == "done" && $0.createdMs >= from }
        return WeekCount(fromMs: from, mine: Dictionary(grouping: mine, by: \.point).mapValues(\.count), mineTotal: mine.count,
                         corrected: corrected.count)
    }

    /// 在 Mac 上彻底删一条口述备忘：同步里出一条删除通知，`memos` 里是它。
    mutating func erase(memo id: String) {
        decisions.removeAll { $0.memo?.extID == id }
        log.append(.erased(seq: next(), Erased(memos: [id])))
    }

    /// 在 Mac 上彻底删一个对话：它的消息、轮次、提醒都没了，同步里出一条删除通知。
    mutating func erase(conversation id: String) {
        let messageIDs = messages.values.filter { $0.conversationID == id }.map(\.id).sorted()
        let turnKeys = turns.values.filter { $0.conversationID == id }.map(\.key).sorted { $0.turn < $1.turn }
        let reminderIDs = reminders.values.filter { $0.conversationID == id }.map(\.id).sorted()
        let memoryIDs = memory.values.filter { $0.conversationID == id }.map(\.id).sorted()
        let correctionIDs = corrections.values.filter { $0.conversationID == id }.map(\.id).sorted()
        let learnIDs = learns.values.filter { l in messageIDs.contains { $0 == l.messageID } }.map(\.id).sorted()
        for k in correctionIDs { corrections[k] = nil }
        for l in learnIDs { learns[l] = nil }
        conversations[id] = nil
        for e in memoryIDs { memory[e] = nil }
        erasedMemory.formUnion(memoryIDs)
        for m in messageIDs { messages[m] = nil }
        for k in turnKeys {
            turns[k.id] = nil
            records[k.id] = nil
            turnSeq[k.id] = nil
            turnPlace[k.id] = nil
        }
        for r in reminderIDs { reminders[r] = nil }
        decisions.removeAll { $0.conversationID == id }
        erasedConversations.insert(id)
        erasedReminders.formUnion(reminderIDs)
        log.append(.erased(seq: next(), Erased(conversations: [id], messages: messageIDs, reminders: reminderIDs, turns: turnKeys,
                                               memory: memoryIDs, corrections: correctionIDs, learns: learnIDs)))
    }

    func nextTurn(in conversationID: String) -> Int {
        (messages.values.filter { $0.conversationID == conversationID }.compactMap(\.turn).max() ?? 0) + 1
    }

    func runningTurn(in conversationID: String) -> Int? {
        guard let q = messages.values.filter({ $0.conversationID == conversationID && $0.role == .user && $0.turn != nil })
            .max(by: { $0.seq! < $1.seq! }), let t = q.turn else { return nil }
        switch turns[TurnKey(conversationID: conversationID, turn: t).id]?.status {
        case nil, .sent?: return t
        default: return nil
        }
    }

    func freshness(now: Int) -> Freshness {
        let iso = { (ms: Int) in Date(timeIntervalSince1970: Double(ms) / 1000).formatted(.iso8601) }
        return [
            "secretary": SourceFreshness(lastReceived: iso(now), lastEvent: iso(lastEventMs)),
            "mac:gateway": SourceFreshness(lastReceived: iso(now), lastEvent: iso(lastEventMs)),
        ]
    }

    // MARK: - 一轮问答（从提问到答完或失败）

    /// 后台收下一条提问：记消息，定轮次。
    mutating func accept(_ r: SendRequest, deviceID: String, now: Int) -> (turn: Int, message: Message, conversation: Conversation?) {
        var created: Conversation?
        if conversations[r.conversationID] == nil {
            let c = Conversation(id: r.conversationID, title: r.text.scalarPrefix(20), createdMs: now)
            put(c)
            created = c
        }
        let turn = nextTurn(in: r.conversationID)
        let m = put(Message(id: r.messageID, conversationID: r.conversationID, seq: nil, role: .user, proactive: false,
                            text: r.text, createdMs: now, deviceID: deviceID, turn: turn))
        remember(r.text, conversationID: r.conversationID, turn: turn, now: now)
        // 明说的提醒：消息一到就建（回答还在生成）。一次性的假后台一律定在明天上午 9 点；
        // 话里有“每天”就建每天的，几点照话里的（“早晚”是两个时刻，各建一条），有“这周”就到周日为止。
        for word in ["提醒我", "叫我"] where r.text.contains(word) {
            let what = String(r.text.split(separator: word, maxSplits: 1).last ?? "").trimmingCharacters(in: .punctuationCharacters)
            guard r.text.contains("每天") else {
                var reminder = Reminder(id: UUID().uuidString.lowercased(), conversationID: r.conversationID, text: what,
                                        dueMs: Self.tomorrow(hour: 9, from: now), tz: TimeZone.current.identifier,
                                        status: .active, createdMs: now, origin: "asked", turn: turn)
                reminder.when = "明天"
                put(reminder)
                decide(for: reminder, why: "你 \(Self.hm(now)) 说的那句话里要我提醒你",
                       time: "你说“明天”，没说几点，我定了上午 9:00", timeBasis: .own)
                break
            }
            var hour = r.text.firstMatch(of: /(\d+)\s*点/).map { Int($0.1)! } ?? 9
            if r.text.contains("晚上"), hour < 12 { hour += 12 }
            let until = r.text.contains("这周") ? Self.endOfWeek(from: now) : nil
            for h in r.text.contains("早晚") ? [hour, hour + 12] : [hour] {
                putDaily(Self.daily(what, hour: h, conversationID: r.conversationID, turn: turn, createdMs: now, untilMs: until))
            }
            break
        }
        return (turn, m, created)
    }

    mutating func putDaily(_ r: Reminder) {
        periods[r.id] = 24 * 3_600_000
        put(r)
    }

    /// 每天 `hour` 点一次的提醒，`due_ms` 是 `createdMs` 之后的第一次。
    static func daily(_ text: String, id: String = UUID().uuidString.lowercased(), hour: Int, conversationID: String, turn: Int?,
                      createdMs: Int, untilMs: Int? = nil) -> Reminder {
        let cal = Calendar.current
        let created = Date(timeIntervalSince1970: Double(createdMs) / 1000)
        var first = cal.date(bySettingHour: hour, minute: 0, second: 0, of: created)!
        if first <= created { first = cal.date(byAdding: .day, value: 1, to: first)! }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd'T'HHmmss"
        let until = untilMs.map { Date(timeIntervalSince1970: Double($0) / 1000) }
        let rule = "DTSTART:\(f.string(from: first))\nRRULE:FREQ=DAILY" + (until.map { ";UNTIL=\(f.string(from: $0))" } ?? "")
        let text_ = String(format: "每天 %02d:00", hour) + (until.map {
            "，到 \(cal.component(.month, from: $0)) 月 \(cal.component(.day, from: $0)) 日为止"
        } ?? "")
        return Reminder(id: id, conversationID: conversationID, text: text, dueMs: Int(first.timeIntervalSince1970 * 1000),
                        tz: TimeZone.current.identifier, status: .active, createdMs: createdMs, origin: "asked", turn: turn,
                        repeats: Reminder.Repeat(text: text_, rule: rule, untilMs: untilMs))
    }

    /// 这周日 23:59。
    static func endOfWeek(from ms: Int) -> Int {
        let cal = Calendar(identifier: .iso8601)
        let week = cal.dateInterval(of: .weekOfYear, for: Date(timeIntervalSince1970: Double(ms) / 1000))!
        return Int(week.end.timeIntervalSince1970 * 1000) - 60_000
    }

    /// 重复的提醒到点：发一条“提醒：…”，提醒写一版（`fired_ms` 是这一次，`due_ms` 推到下一次）。
    mutating func fire(_ id: String, atMs: Int) {
        var r = reminders[id]!
        put(Message(id: UUID().uuidString.lowercased(), conversationID: r.conversationID!, seq: nil, role: .assistant,
                    proactive: true, text: "提醒：\(r.text)", createdMs: atMs, deviceID: nil, turn: nil,
                    reason: "reminder", reminderID: id))
        r.firedMs = atMs
        r.dueMs = atMs + periods[id]!
        put(r)
    }

    /// 推断的跟进：一轮答完后才建，不发消息；文字是事情本身。假后台：话里有“面试”就记一条明天上午 10 点回头问。
    mutating func inferFollowups(_ key: TurnKey, question: Message, now: Int) {
        guard question.text.contains("面试") else { return }
        var r = Reminder(id: UUID().uuidString.lowercased(), conversationID: key.conversationID, text: "面试怎么样了",
                         dueMs: Self.tomorrow(hour: 10, from: now), tz: TimeZone.current.identifier, status: .active,
                         createdMs: now, origin: "inferred", turn: key.turn)
        r.when = "明天上午"
        put(r)
        decide(for: r, why: "你没让我提醒，是我自己要跟进的。起因：你 \(Self.hm(question.createdMs)) 说的那句话",
               time: "你没说什么时候问，我挑了“明天上午”", timeBasis: .own)
    }

    static func date(_ ms: Int) -> Date { Date(timeIntervalSince1970: Double(ms) / 1000) }

    /// “14:20”。
    static func hm(_ ms: Int) -> String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: Date(timeIntervalSince1970: Double(ms) / 1000))
        return String(format: "%02d:%02d", c.hour!, c.minute!)
    }

    static func tomorrow(hour: Int, from ms: Int) -> Int {
        let cal = Calendar.current
        let day = cal.date(byAdding: .day, value: 1, to: Date(timeIntervalSince1970: Double(ms) / 1000))!
        return Int(cal.date(bySettingHour: hour, minute: 0, second: 0, of: day)!.timeIntervalSince1970 * 1000)
    }

    mutating func markSent(_ key: TurnKey, question: Message, script: FakeScript) {
        put(Turn(conversationID: key.conversationID, turn: key.turn, questionMessageID: question.id, answerMessageID: nil,
                 status: .sent, error: nil, cloudCalled: true, startedMs: question.createdMs, endedMs: nil,
                 model: FakeScript.model),
            record: script.record(status: "sent"))
    }

    mutating func answer(_ key: TurnKey, question: Message, script: FakeScript, now: Int) -> (Turn, Message) {
        let answerID = key.id
        let t = Turn(conversationID: key.conversationID, turn: key.turn, questionMessageID: question.id,
                     answerMessageID: answerID, status: .done, error: nil, cloudCalled: !script.local,
                     startedMs: question.createdMs, endedMs: now, model: script.local ? FakeScript.localModel : FakeScript.model,
                     answeredBy: script.local ? "local" : "cloud")
        let a = Message(id: answerID, conversationID: key.conversationID, seq: nil, role: .assistant, proactive: false,
                        text: script.answer, createdMs: now, deviceID: nil, turn: key.turn)
        return finish(t, answer: a, record: script.record(status: "done"))
    }

    /// 失败：`code` 是哪一头（`local_model` / `cloud` / `internal` / `cancelled`），`error` 是那句原文。
    mutating func fail(_ key: TurnKey, question: Message, script: FakeScript, code: String, error: String, now: Int) -> Turn {
        // 还没有 sent 版：换代号之前就停了，没有发到云端。
        let cloudCalled = turns[key.id] != nil
        let t = Turn(conversationID: key.conversationID, turn: key.turn, questionMessageID: question.id,
                     answerMessageID: nil, status: .failed, error: error, errorCode: code, cloudCalled: cloudCalled,
                     startedMs: question.createdMs, endedMs: now, model: FakeScript.model)
        var record = script.record(status: "failed")
        record.error = error
        record.errorCode = code
        record.cloudCalled = cloudCalled
        if !cloudCalled {
            record.outgoing = nil
            record.codes = []
        }
        put(t, record: record)
        return t
    }

    // MARK: - 演示数据

    static let macID = "dev_7e91c04ab2d35f68"

    /// 三个对话（一轮答完的、带主动消息的、失败的）和几条提醒。时间都相对 `now`。
    static func demo(now: Int, me: (id: String, info: DeviceInfo)?, cloud: Bool = true) -> FakeWorld {
        var w = FakeWorld()
        w.devices[macID] = DeviceInfo(name: "书房的 Mac mini", platform: .macos, appVersion: "0.1 (1)", osVersion: "macOS 27.2")
        if let me { w.devices[me.id] = me.info }
        let phone = me?.id ?? macID
        let min = 60_000, hour = 60 * min, day = 24 * hour
        /// 从今天算第几天的几点（本机时区）：说了几点、我定了几点的提醒，时间要对得上。
        let at = { (days: Int, h: Int) -> Int in
            let start = Calendar.current.startOfDay(for: Date(timeIntervalSince1970: Double(now) / 1000))
            return Int(start.timeIntervalSince1970 * 1000) + days * day + h * hour
        }

        // 对话 A：两轮都答完，第二轮建了一条提醒。
        let a = FakeDemo.review
        w.put(Conversation(id: a, title: "周五和林晓雨的方案评审", createdMs: now - 2 * day))
        w.seedTurn(a, 1, at: now - 2 * day, device: phone, script: .review1)
        w.seedTurn(a, 2, at: now - 2 * day + 5 * min, device: phone, script: .review2)
        var pdf = Reminder(id: "rem-pdf", conversationID: a, text: "导出第二版方案的 PDF，发给林晓雨",
                           dueMs: now + 26 * hour, tz: "Europe/London", status: .active, createdMs: now - 2 * day + 5 * min,
                           origin: "asked", turn: 2)
        pdf.when = "明天这个时候"
        w.put(pdf)
        w.decide(for: pdf, why: "你 \(hm(pdf.createdMs)) 说的那句话里要我提醒你", time: "你说“明天这个时候”", timeBasis: .said)

        // 对话 B：一轮答完；后来一条提醒到点，秘书在这个对话里主动发来一条。
        let b = FakeDemo.trip
        w.put(Conversation(id: b, title: "下周去杭州出差", createdMs: now - day))
        w.seedTurn(b, 1, at: now - day, device: phone, script: .trip)
        var train = Reminder(id: "rem-train", conversationID: b, text: "明天 8:35 的高铁去杭州，7:40 出门",
                             dueMs: now - 50 * min, tz: "Europe/London", status: .active, createdMs: now - day + 2 * min,
                             origin: "asked", turn: 1)
        train.when = "明天 7:40"
        w.put(train)
        w.decide(for: train, why: "你 \(hm(train.createdMs)) 说的那句话里要我提醒你", time: "你说“明天 7:40”", timeBasis: .said)
        var call = Reminder(id: "rem-call", conversationID: b, text: "周明回没回接站的时间",
                            dueMs: at(1, 10), tz: "Europe/London", status: .active, createdMs: now - day + 2 * min,
                            origin: "inferred", turn: 1)
        call.when = "明天上午"
        w.put(call)
        w.decide(for: call, why: "你没让我提醒，是我自己要跟进的。起因：你 \(hm(now - day)) 说的那句话",
                 time: "你没说什么时候问，我挑了“明天上午”，定在 10:00", timeBasis: .own)
        // 第 2 轮记下一条习惯；第 3 轮你说“不是这个意思”：撤销它，记下更窄的那条（“改了”和“记下了”都在第 3 轮下面）。
        w.seedTurn(b, 2, at: now - 80 * min, device: phone, script: .emailHabit)
        w.remember("以后邮件都用英文回", conversationID: b, turn: 2, now: now - 80 * min + 1_000)
        w.seedTurn(b, 3, at: now - 70 * min, device: phone, script: .emailFix)
        var english = w.memory["h1"]!
        (english.status, english.removedBy, english.changedMs) = (.removed, "undo", now - 70 * min + 1_000)
        w.put(english)
        w.put(Correction(id: "k-demo", action: "undo", line: "撤销了记下的「邮件都用英文回」", reason: "只有工作邮件用英文",
                         conversationID: b, turn: 3, createdMs: now - 70 * min + 1_000))
        let i = w.decisions.firstIndex { $0.memoryID == "h1" }!
        w.decisions[i].corrections.append(DecisionCorrection(id: "k-demo", action: "undo",
                                                             line: "你改了：撤销了这一条（原因：只有工作邮件用英文），在对话里说的",
                                                             reason: "只有工作邮件用英文", where: "chat", counts: true,
                                                             createdMs: now - 70 * min + 1_000))
        w.remember("以后工作邮件都用英文回", conversationID: b, turn: 3, now: now - 70 * min + 2_000)
        w.put(Reminder(id: "rem-budget", conversationID: b, text: "交季度预算表",
                       dueMs: now - 3 * hour, tz: "Europe/London", status: .done, createdMs: now - day + 3 * min,
                       origin: "asked"))

        // 对话 C：本地模型没响应，这一轮失败。
        let c = FakeDemo.vaccine
        w.put(Conversation(id: c, title: "上次带团子打疫苗是哪天？", createdMs: now - 3 * hour))
        let q = w.put(Message(id: "msg-vaccine", conversationID: c, seq: nil, role: .user, proactive: false,
                              text: "上次带团子打疫苗是哪天？", createdMs: now - 3 * hour, deviceID: phone, turn: 1))
        _ = w.fail(TurnKey(conversationID: c, turn: 1), question: q, script: .reply(to: q.text), code: "local_model",
                   error: "本地模型没有响应：连接超时（30 秒）", now: now - 3 * hour + 31_000)
        var vaccine = Reminder(id: "rem-vaccine", conversationID: c, text: "带团子去宠物医院打第二针疫苗",
                               dueMs: at(3, 9), tz: "Europe/London", status: .active, createdMs: now - 3 * hour,
                               origin: "asked")
        vaccine.when = "大后天"
        w.put(vaccine)
        w.decide(for: vaccine, why: "你 \(hm(vaccine.createdMs)) 说的那句话里要我提醒你",
                 time: "你说“大后天”，没说几点，我定了上午 9:00", timeBasis: .own)

        // 对话 D：三轮都建了重复的提醒。吃药的今天早上到过点、还没标完成（昨天那次也来过）；
        // 背单词的带截止，昨晚那次标完成了；量血压的是刚才一句话建了两条（同一轮），还没到过点。
        let d = FakeDemo.daily
        w.put(Conversation(id: d, title: "每天早上 8 点提醒我吃药", createdMs: now - 3 * day))
        w.seedTurn(d, 1, at: now - 3 * day, device: phone, script: .pills)
        w.putDaily(FakeWorld.daily("吃药", id: "rem-pill", hour: 8, conversationID: d, turn: 1, createdMs: now - 3 * day + 1_000))
        w.decide(for: w.reminders["rem-pill"]!, why: "你 \(hm(now - 3 * day)) 说的那句话里要我提醒你",
                 time: "你说“每天早上 8 点”", timeBasis: .said)
        w.seedTurn(d, 2, at: now - 2 * day, device: phone, script: .words)
        w.putDaily(FakeWorld.daily("背单词", id: "rem-words", hour: 22, conversationID: d, turn: 2, createdMs: now - 2 * day + 1_000,
                                   untilMs: FakeWorld.endOfWeek(from: now + day)))
        let lastEight = w.reminders["rem-pill"]!.dueMs + ((now - w.reminders["rem-pill"]!.dueMs) / day) * day
        w.fire("rem-pill", atMs: lastEight - day)
        w.fire("rem-pill", atMs: lastEight)
        if w.reminders["rem-words"]!.dueMs < now {
            let lastTen = w.reminders["rem-words"]!.dueMs + ((now - w.reminders["rem-words"]!.dueMs) / day) * day
            w.fire("rem-words", atMs: lastTen)
            var words = w.reminders["rem-words"]!
            words.doneMs = lastTen + 20 * min
            w.put(words)
        }
        w.seedTurn(d, 3, at: now - 6 * min, device: phone, script: .pressure)
        for (id, h) in [("rem-bp-am", 8), ("rem-bp-pm", 20)] {
            w.putDaily(FakeWorld.daily("量血压", id: id, hour: h, conversationID: d, turn: 3, createdMs: now - 6 * min + 1_000))
        }

        if !cloud {
            w.put(Conversation(id: FakeDemo.parking, title: "停车罚单多少钱，我交了没有？", createdMs: now - 3 * min))
            w.seedTurn(FakeDemo.parking, 1, at: now - 3 * min, device: phone, script: .parking)
        }

        // “秘书”对话：后台有东西坏了。
        w.put(Conversation(id: FakeDemo.inbox, title: "秘书", createdMs: now - 5 * hour))
        // “秘书”对话：从一条口述备忘里记下了一条提醒（编的）。
        let memo = MemoOrigin(extID: "5d0f8c2e-3b7a-4f1e-9c6d-8a2b4e6f1a3c", tMs: now - 4 * hour)
        var noted = Message(id: "msg-memo", conversationID: FakeDemo.inbox, seq: nil, role: .assistant, proactive: true,
                            text: "从你今天录的口述备忘里记下了：\n- 明天 15:00 提醒你：给物业回电话，问停车位的事（你没说“提醒我”，我听出来的）。"
                                + "\n- 后天上午来问你：周报写完了没有（你没让我提醒，是我自己要跟进的）。",
                            createdMs: now - 3 * hour, deviceID: nil, turn: nil, reason: "memo")
        noted.memo = memo
        w.put(noted)
        var fromMemo = Reminder(id: "rem-memo", conversationID: FakeDemo.inbox, text: "给物业回电话，问停车位的事",
                                dueMs: at(1, 15), tz: "Europe/London", status: .active, createdMs: now - 3 * hour,
                                origin: "heard")
        fromMemo.memo = MemoOrigin(extID: memo.extID, tMs: memo.tMs, atS: 3.5)
        fromMemo.when = "明天下午三点"
        w.put(fromMemo)
        w.decide(for: fromMemo, why: "你没说“提醒我”，是我从你 \(hm(memo.tMs)) 录的口述备忘里听出来的：你说了这个时候要做这件事",
                 time: "你说“明天下午三点”", timeBasis: .said)
        // 同一条备忘里它自己记下的跟进：你在 App 里取消了，写了原因（挂在“为什么有这条”那条决定下面）；
        // 它接着问以后是不是都这样（编的）。
        var weekly = Reminder(id: "rem-weekly", conversationID: FakeDemo.inbox, text: "周报写完了没有", dueMs: at(2, 10),
                              tz: "Europe/London", status: .cancelled, createdMs: now - 3 * hour, origin: "inferred")
        weekly.memo = MemoOrigin(extID: memo.extID, tMs: memo.tMs, atS: 12)
        weekly.when = "后天上午"
        w.put(weekly)
        w.decide(for: weekly, why: "你没让我提醒，是我自己要跟进的。起因：你 \(hm(memo.tMs)) 录的口述备忘",
                 time: "你没说什么时候问，我挑了“后天上午”，定在 10:00", timeBasis: .own)
        w.corrected(weekly, reason: "工作上的事我自己记着", now: now - 170 * min)
        w.put(Learn(id: "learn-demo", line: "「周报写完了没有」的事不用跟进", messageID: "msg-learn", createdMs: now - 150 * min))
        w.put(Message(id: "msg-learn", conversationID: FakeDemo.inbox, seq: nil, role: .assistant, proactive: true,
                      text: "你取消了“周报写完了没有”的跟进，说“工作上的事我自己记着”。以后都这样吗：「周报写完了没有」的事不用跟进（是：以后照这一句，别的事照旧。只这一次：不记，以后照旧。想换个范围或说法：改一下再记，自己写。）",
                      createdMs: now - 150 * min, deviceID: nil, turn: nil,
                      reason: "learn", learnID: "learn-demo"))
        // 发不发云端：健康的点过、钱的改过、身份的说到过所以先停了，别的两类没定过。
        w.put(Consent(topic: "health", name: "健康", choice: .send, changedMs: now - 30 * hour, why: "你点了“这类以后都发”"))
        w.put(Consent(topic: "money", name: "钱", choice: .stay, changedMs: now - 28 * hour, why: "你在 App 里改的"))
        w.put(Consent(topic: "status", name: "身份和居留", choice: .ask, changedMs: now - 5 * hour, why: "你在对话里说到发不发云端，所以先停了"))
        // 看检查清单：今天看了 5 次快递，没什么要说（按天合成的一条）。
        w.decide(Decision(id: "", seq: 0, createdMs: now - 30 * min, point: "quiet",
                          chose: "今天看了「有没有新的快递取件码」5 次，没什么要说",
                          why: "每次都从你的资料里查了（一共用到 7 条），没有你还不知道的新情况", basis: .found, by: "model",
                          conversationID: FakeDemo.inbox, checkID: "c0ffee", count: 5))
        w.put(outage("msg-job-failed", from: now - 2 * hour - 40 * min, saidMs: now - 2 * hour))

        w.put(Message(id: "msg-proactive-trip", conversationID: b, seq: nil, role: .assistant, proactive: true,
                      text: FakeScript.proactiveTrip, createdMs: now - 50 * min, deviceID: nil, turn: nil,
                      reason: "reminder", reminderID: train.id))
        // 看清单时不在 9–21 点：等到时段开始才说。
        w.decide(Decision(id: "", seq: 0, createdMs: now - 40 * min, point: "held", chose: "等到了 09:00 才说",
                          why: "夜里 22:10 看清单就有要说的，按“只在 9–21 点说”的默认规矩",
                          change: "以后你跟我说一句「只在早上 8 点到晚上 10 点找我」这样的，我记着，往后就照那个时段。那时没有，才照默认的 9–21 点。你说了几点的提醒，到点就说", basis: .own,
                          conversationID: FakeDemo.inbox, checkID: "c0ffee"))
        train.firedMs = now - 50 * min
        w.put(train)
        w.seedMemory(now, device: phone)
        w.seedErrand(now - 12 * min)
        w.seedNames(now - 20 * min, learnAt: now - 4 * hour)
        // 决定的先后照时间排（入口的 seq 跟着时间走）。
        w.decisions.sort { ($0.createdMs, $0.seq) < ($1.createdMs, $1.seq) }
        for i in w.decisions.indices { w.decisions[i].seq = i + 1 }
        return w
    }

    /// “秘书”对话里说后台毛病的一条：Windows 那台的本地模型从 `from` 起连不上，`to` 是好了的时刻（还断着是 nil）。
    static func outage(_ id: String, from: Int, to: Int? = nil, saidMs: Int) -> Message {
        func at(_ ms: Int) -> String {
            let c = Calendar.current.dateComponents([.month, .day], from: Date(timeIntervalSince1970: Double(ms) / 1000))
            return "\(c.month!) 月 \(c.day!) 日 \(hm(ms))"
        }
        let text = if let to {
            "Windows 那台的本地模型 \(at(from)) 到 \(Calendar.current.isDate(date(from), inSameDayAs: date(to)) ? hm(to) : at(to)) 连不上，现在好了。"
        } else {
            "Windows 那台的本地模型从 \(at(from)) 起连不上，筛提醒、跟进、检查清单都停着。看看那台电脑开着没有（地址见 docs/模型接口.md）。"
        }
        return Message(id: id, conversationID: FakeDemo.inbox, seq: nil, role: .assistant, proactive: true, text: text,
                       createdMs: saidMs, deviceID: nil, turn: nil, reason: "job_failed", fixedMs: to)
    }

    /// 配对以前攒下的 14 条后台毛病（断了 4 次，头一次每天说了一遍）：说的时候都断着，后来一条一条改成好了的。“秘书”对话里只有它们。
    mutating func onlyOldOutages(now: Int) {
        log.removeAll { if case .message(_, let m) = $0 { m.conversationID == FakeDemo.inbox } else { false } }
        messages = messages.filter { $0.value.conversationID != FakeDemo.inbox }
        func at(_ daysAgo: Int, _ hour: Int, _ minute: Int = 0) -> Int {
            let day = Calendar.current.date(byAdding: .day, value: -daysAgo, to: Self.date(now))!
            return Int(Calendar.current.date(bySettingHour: hour, minute: minute, second: 0, of: day)!.timeIntervalSince1970 * 1000)
        }
        var all = (0..<11).map { (from: at(14, 17, 20), to: at(4, 21, 30), said: $0 == 0 ? at(14, 18) : at(14 - $0, 9)) }
        all += [(at(3, 10, 5), at(3, 12, 30), at(3, 11)), (at(2, 14, 40), at(2, 16), at(2, 15, 30)), (at(1, 9, 10), at(1, 11), at(1, 10))]
        for (i, o) in all.enumerated() { put(Self.outage("old-\(i)", from: o.from, saidMs: o.said)) }
        for (i, o) in all.enumerated() { put(Self.outage("old-\(i)", from: o.from, to: o.to, saidMs: o.said)) }
    }

    /// “记住的事”那一页（编的）：在对话里说的、亲手写的、改过的、学来的各有，关于你分在几节，有一节是自己加的。
    private mutating func seedMemory(_ now: Int, device: String) {
        let day = 86_400_000
        put(Conversation(id: FakeDemo.peanut, title: "我对花生过敏，点外卖要避开花生酱", createdMs: now - 8 * day))
        seedTurn(FakeDemo.peanut, 1, at: now - 8 * day, device: device, script: .peanut)
        let rows: [(MemoryEntry.Kind, String, String?, String, Int, String?)] = [
            (.fact, "妈妈叫王芳，生日是 3 月 5 日", "家人和朋友", "edited", 9, nil),
            (.fact, "对花生过敏，点外卖要避开花生酱", "健康", "said", 8, nil),
            (.fact, "周二、周四在家办公", "工作和学习", "written", 6, nil),
            (.fact, "左脚穿 43 码，右脚穿 42 码半", "其他", "written", 6, nil),
            (.fact, "团子是 2024 年 3 月生的，打针都去滨江那家宠物医院", "宠物", "written", 3, nil),
            (.habit, "每天最多主动找我 5 次", nil, "learned", 4, "以后每天最多主动找你 5 次"),
            (.habit, "回答先说结论，再说理由", nil, "written", 2, nil),
        ]
        for (kind, line, section, origin, days, rule) in rows {
            let at = now - days * day, said = origin == "said"
            let e = MemoryEntry(id: nextMemoryID(kind), kind: kind, line: line, section: section, origin: origin,
                                conversationID: said ? FakeDemo.peanut : nil, turn: said ? 1 : nil, createdMs: at, rule: rule)
            put(e)
            guard origin == "said" || origin == "learned" else { continue }
            decide(Decision(id: "", seq: 0, createdMs: at, point: "remember", chose: "记下了（\(e.label)）：\(line)",
                            why: said ? "你 \(Self.hm(at)) 说的那句话里告诉我的" : "我问你“以后都这样吗”，你答了“是”",
                            basis: .said, by: said ? "model" : "code", conversationID: said ? FakeDemo.peanut : FakeDemo.inbox,
                            turn: said ? 1 : nil, memoryID: e.id))
        }
    }

    /// 办的一件事（./do）：填签证表，有猜的、有推的、有问过的，中途他改了一格、说了一句关于自己的事。只有他知道的它不猜。
    private mutating func seedErrand(_ t: Int) {
        let id = FakeDemo.errand, site = "visa.example.com", hm = Self.hm(t)
        let said = "帮我填 https://visa.example.com/apply 这张签证表，2027-03-01 出发，和我妈一起去"
        func fill(_ n: Int, _ chose: String, _ why: String, _ basis: Decision.Basis, exact: Bool = true, asked: String? = nil,
                  corrections: [DecisionCorrection] = []) -> Decision {
            Decision(id: "", seq: 0, createdMs: t + n * 20_000, point: "fill", chose: chose, why: why, basis: basis, by: "model", errandID: id,
                     detail: .init(asked: asked, exact: exact), corrections: corrections)
        }
        let fix = "城市改成北京。我妈叫陈桂芳，紧急联系人填她"
        decide(fill(1, "「姓」填「ZHANG」", "“关于我”里的 f1「护照上的名字：ZHANG MINGYUAN」", .aboutMe))
        decide(fill(2, "「出生日期」填「1991-07-23」", "“关于我”里的 f2「生日 1991 年 7 月 23 日，男」", .aboutMe))
        decide(fill(3, "「行程 / 入境日期」填「2027-03-01」", "你 \(hm) 说的「2027-03-01 出发」", .said))
        decide(fill(4, "「行程 / 签证种类」填「旅游」", "网页上写的「本页只办理旅游签证」", .page))
        decide(fill(5, "「行程 / 领取方式」填「自取」", "没找到依据，我猜的：没说，到时候能改", .own))
        decide(fill(6, "「从哪听说的」填「网站」", "没找到依据，我猜的：没说，最常见的", .own))
        decide(fill(7, "「称谓」填「Mr」", "“关于我”里的 f2「生日 1991 年 7 月 23 日，男」；推出来的：f2 写着男，英文称谓是 Mr", .aboutMe, exact: false))
        decide(fill(8, "勾上「我声明以上内容属实」", "没找到依据，我猜的：必填；停下来问过你，你点了头", .said,
                    asked: "要在 visa.example.com 上勾上「我声明以上内容属实」。同意的事要你点头。"))
        func list(_ guessed: Int, _ city: String, _ given: Int, _ more: String) -> String { """
        要往 visa.example.com 提交：按「提交申请」，按了可能改不回。
        我猜的 \(guessed) 处：\(city)
          · 〔行程〕领取方式：自取（没说，到时候能改）
          · 〔声明〕从哪听说的：网站（没说，最常见的）
        推的，依据在、怎么推的你看一眼 1 处：
          · 〔基本信息〕称谓：Mr（f2 写着男，英文称谓是 Mr；f2「生日 1991 年 7 月 23 日，男」，2026-12-12 记的）
        照网页上写的填的 1 处：
          · 〔行程〕签证种类：旅游（网页上写的「本页只办理旅游签证」）
        按你说的、记着的填的 \(given) 处：\(more)
          · 〔基本信息〕姓：ZHANG（f1「护照上的名字：ZHANG MINGYUAN」，2026-12-12 记的）
          · 〔基本信息〕出生日期：1991-07-23（f2「生日 1991 年 7 月 23 日，男」，2026-12-12 记的）
          · 〔行程〕入境日期：2027-03-01（你 \(hm) 说的「2027-03-01 出发」）
        """ }
        let guess = list(3, "\n  · 〔行程〕递签城市：上海（没说，挑了一个）", 3, "")
        let fixed = list(2, "", 5, "\n  · 〔行程〕递签城市：北京（你 \(Self.hm(t + 200_000)) 说的「城市改成北京」）\n  · 〔基本信息〕紧急联系人：陈桂芳（你 \(Self.hm(t + 200_000)) 说的「我妈叫陈桂芳」）")
        func ask(_ n: Int, _ answer: String, _ list: String) -> Decision {
            Decision(id: "", seq: 0, createdMs: t + n * 20_000, point: "ask", chose: "按「提交申请」：停下来问你，\(answer)",
                     why: "要往 visa.example.com 提交：按「提交申请」，按了可能改不回。", basis: .said, errandID: id, detail: .init(asked: list))
        }
        decide(ask(9, "你没点头，说「\(fix)」", guess))
        decide(fill(10, "「行程 / 递签城市」填「北京」", "你 \(Self.hm(t + 200_000)) 说的「城市改成北京」", .said, corrections: [
            DecisionCorrection(id: "k-errand", action: "refill", line: "你改了：从「上海」改成「北京」，办事的时候说的「城市改成北京」",
                               where: "errand", counts: true, createdMs: t + 200_000)]))
        decide(fill(11, "「紧急联系人」填「陈桂芳」", "你 \(Self.hm(t + 200_000)) 说的「我妈叫陈桂芳」", .said))
        decide(ask(12, "你点了头", fixed))
        decide(Decision(id: "", seq: 0, createdMs: t + 250_000, point: "remember", chose: "记下了（关于你）：妈妈叫陈桂芳",
                        why: "你 \(Self.hm(t + 200_000)) 办事的时候说的那句话里告诉我的", basis: .said, by: "model", errandID: id))
        let verdict = ErrandVerdict(verdict: "办完了", requirements: [
            .init(id: "r1", text: "每页必填的都填了", status: "satisfied", reason: "走过的 3 页上必填的都有值"),
            .init(id: "r2", text: "交上去", status: "satisfied", reason: "第 14 步按「提交申请」，你点了头"),
            .init(id: "r3", text: "交完看到确认页和申请号", status: "satisfied", reason: "o14 上有确认的字，申请号 VN20270301A"),
            .init(id: "r4", text: "把要付的钱、约的时间、下一步告诉你", status: "satisfied", reason: "确认页上的写给你了"),
            .init(id: "r5", text: "出发日期是 2027 年 3 月 1 日", status: "satisfied", reason: "第 3 步填了入境日期，o14 上是 2027-03-01"),
            .init(id: "r6", text: "紧急联系人是我妈陈桂芳", status: "satisfied", reason: "第 11 步填了陈桂芳")])
        errands[id] = Errand(id: id, site: site, title: "签证申请", filled: 10, guessed: 2, corrected: 1, asked: 3, pressed: ["提交申请"], said: said, verdict: verdict)
    }

    /// 判断过的几个名字，和顺口问的一句。
    private mutating func seedNames(_ t: Int, learnAt: Int) {
        for (n, (chose, why, basis)) in [
            ("「蓝湖诊所」当成你的隐私（机构），发出去以前换成代号", "他复查去的诊所。见过 6 次（12 月 8 日到 12 月 19 日），在屏幕片段里", Decision.Basis.found),
            ("「Raycast」谁都知道（软件），不换成代号", "大家都用的启动器。见过 41 次（12 月 8 日到 12 月 19 日），在屏幕片段里", .found),
            ("「林晓雨」当成你的隐私（人物），发出去以前换成代号", "和他一起做预算的同事。见过 17 次（12 月 9 日到 12 月 18 日），在屏幕片段里", .found),
            ("「周会」是平常说的词，不用换成代号", "每周开一次的会。见过 12 次（12 月 8 日到 12 月 18 日），在屏幕片段里", .found),
            ("「白鹭」拿不准，先当成你的隐私，换成代号", "原文里看不出是人还是项目。见过 4 次（12 月 11 日、12 月 15 日），在屏幕片段里", .found),
        ].enumerated() {
            decide(Decision(id: "", seq: 0, createdMs: t + n * 1000, point: "name", chose: chose, why: why, basis: basis, by: "model"))
        }
        put(Learn(id: "learn-name", about: .name, line: "白鹭是", messageID: "msg-name", createdMs: learnAt))
        put(Message(id: "msg-name", conversationID: FakeDemo.review, seq: nil, role: .assistant, proactive: true,
                    text: "「白鹭」我先当你的隐私，换成代号才发的。它是你身边的人、公司或者项目吗？", createdMs: learnAt, deviceID: nil, turn: nil,
                    reason: "name", learnID: "learn-name"))
    }

    private mutating func seedTurn(_ conversationID: String, _ turn: Int, at ms: Int, device: String, script: FakeScript) {
        let q = put(Message(id: "msg-\(conversationID.prefix(4))-\(turn)", conversationID: conversationID, seq: nil,
                            role: .user, proactive: false, text: script.question, createdMs: ms, deviceID: device, turn: turn))
        let key = TurnKey(conversationID: conversationID, turn: turn)
        if !script.local { markSent(key, question: q, script: script) }
        _ = answer(key, question: q, script: script, now: ms + 21_000)
    }
}
