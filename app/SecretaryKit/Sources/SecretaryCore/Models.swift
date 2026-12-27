import Foundation

// 接口第 3 节的对象。JSON 字段名照 docs/秘书接口.md；时间一律 UTC 毫秒（Int）。
// 不认识的字段跳过（Codable 默认如此）。

public struct Conversation: Codable, Sendable, Hashable, Identifiable {
    /// “秘书”那个固定的对话（主动消息都在里面）。每台 Mac 上都是这个编号；彻底删它只是清空。
    public static let inboxID = "00000000-0000-4000-8000-000000000000"

    public var id: String
    public var title: String
    public var createdMs: Int

    enum CodingKeys: String, CodingKey {
        case id, title
        case createdMs = "created_ms"
    }
}

/// 弹出来的通知上写的标题和一句话（接口 3.14）：别人看得到，截图也录得到，所以写什么由 Mac 定。
public struct Banner: Codable, Sendable, Hashable {
    public var title: String
    public var body: String

    public init(title: String, body: String) {
        self.title = title
        self.body = body
    }

    /// 不写是什么事：他说过别往外说的，Mac 给的也是这一句。
    public static let quiet = Banner(title: "秘书", body: "有一件事要跟你说")
}

public struct Message: Codable, Sendable, Hashable, Identifiable {
    public enum Role: String, Codable, Sendable { case user, assistant }

    public var id: String
    public var conversationID: String
    /// 所在的总账位置。本机刚发、后台还没收下的消息没有。
    public var seq: Int?
    public var role: Role
    /// 秘书主动发的（这时 `turn` 为 nil）。
    public var proactive: Bool
    public var text: String
    public var createdMs: Int
    /// 你的消息是发它的那台设备；秘书的消息为 nil。
    public var deviceID: String?
    public var turn: Int?
    /// 主动消息为什么发：`reminder`（提醒到点）、`followup`（秘书记下的事到点，回头问一句）、
    /// `heartbeat`（看检查清单发现了事）、`job_failed`（后台有东西坏了，好了的带 `fixedMs`）；不是主动消息为 nil。
    public var reason: String?
    /// 提醒到点发的那条，连着这个提醒。
    public var reminderID: String?
    /// 从口述备忘来的（`reason: "memo"`，秘书记下了什么）：哪条备忘、什么时候录的。别的为 nil。
    public var memo: MemoOrigin?
    /// “以后都这样吗”（`reason: "learn"`，接口 3.12）：问的是哪一次。别的为 nil。
    public var learnID: String?
    /// 后台的毛病（`reason: "job_failed"`）什么时候好的：Mac 把同一条改成好了的。还没好、没有“好了”这一说的为 nil。
    public var fixedMs: Int?
    /// 同一件事另有一条会告诉你（没答完的那一轮、没重答成的那张卡片）：这一条自己不弹，还是算未读。
    public var quiet: Bool?
    /// 它第一次写下的位置：同一条改写了（重新答了、擦掉了几个字、毛病好了），`seq` 变大，这个不变。排在哪照它。
    /// 和 `seq` 一样，Mac 还没收下的没有。
    public var place: Int?
    /// 只在本机：你写这一句时这台设备的时区（IANA 名字），重发也带它。Mac 收下以后的没有。
    var tz: String?
    /// 只在本机：`text` 是从哪一个 `seq` 起是这几个字的（`Cache.merge` 记）。没有就是从这一版（`seq`）起。
    var textSeq: Int?

    /// 后台签发的消息分段及操作索引。旧消息没有，未决操作不能据此推定为已完成。
    public var parts: [String]?
    public var operations: [ToolOperation]?

    public struct ToolOperation: Codable, Sendable, Hashable {
        public let operationID: String
        public let name: String
        public let state: String
        public let code: String

        enum CodingKeys: String, CodingKey {
            case operationID = "operation_id"
            case name, state, code
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, seq, role, proactive, text, turn, reason, memo, quiet, place, tz
        case textSeq = "text_seq"
        case parts, operations
        case conversationID = "conversation_id"
        case createdMs = "created_ms"
        case deviceID = "device_id"
        case reminderID = "reminder_id"
        case learnID = "learn_id"
        case fixedMs = "fixed_ms"
    }
}

/// 对话页上的一行：一条消息，或者连着几次都好了的后台毛病收成的一行。
/// 2026-12-23 以前断一次每天说一遍，改成好了的以后这几条一字不差，是同一次：只留头一条。
public enum ChatRow: Sendable, Hashable, Identifiable {
    case message(Message)
    case fixed([Message])

    public var id: String {
        switch self {
        case .message(let m): m.id
        case .fixed(let list): "fixed/\(list[0].id)"
        }
    }

    public static func rows(_ messages: [Message]) -> [ChatRow] {
        var rows: [ChatRow] = []
        for m in messages {
            switch rows.last {
            case .message(let last)? where m.fixedMs != nil && last.fixedMs != nil:
                if m.text != last.text { rows[rows.count - 1] = .fixed([last, m]) }
            case .fixed(let list)? where m.fixedMs != nil:
                if m.text != list.last!.text { rows[rows.count - 1] = .fixed(list + [m]) }
            default: rows.append(.message(m))
            }
        }
        return rows
    }
}

/// 一轮的摘要。
public struct Turn: Codable, Sendable, Hashable {
    public enum Status: String, Codable, Sendable { case sent, done, failed }

    public var conversationID: String
    public var turn: Int
    public var questionMessageID: String
    public var answerMessageID: String?
    public var status: Status
    /// 失败的原因：秘书网关记进总账的那句；停止是 `cancelled`，入口重启是 `interrupted`。
    public var error: String?
    /// 失败时哪一头出的错：`local_model` / `cloud` / `internal` / `cancelled` / `interrupted`。
    public var errorCode: String?
    /// 这一轮有没有发到云端。
    public var cloudCalled: Bool?
    public var startedMs: Int
    public var endedMs: Int?
    /// 答的那个模型：云端的，只在本机答的是本地模型。
    public var model: String?
    /// 谁答的：`cloud` / `local`（没配云端，或者有你本人的私事、还没定发不发，只在 Mac 上答的）。以前的轮次没有。
    public var answeredBy: String?

    public var key: TurnKey { TurnKey(conversationID: conversationID, turn: turn) }

    enum CodingKeys: String, CodingKey {
        case turn, status, error, model
        case conversationID = "conversation_id"
        case questionMessageID = "question_message_id"
        case answerMessageID = "answer_message_id"
        case errorCode = "error_code"
        case cloudCalled = "cloud_called"
        case startedMs = "started_ms"
        case endedMs = "ended_ms"
        case answeredBy = "answered_by"
    }
}

/// 发没发给云端，只看 `cloudCalled`，不看谁答的：先只在 Mac 上答、你点了发、没答成的，回答还是 Mac 上的，话已经发出去了。
extension Turn {
    /// 这一轮什么都没发给云端。
    public var stayedOnMac: Bool { cloudCalled == false }

    /// 回答下面那个入口写什么。
    public var answerLabel: String {
        guard answeredBy == "local" else { return "发给云端的原文" }
        return stayedOnMac ? "只在 Mac 上答的，没发给云端" : "发给过云端；这是 Mac 上的回答"
    }
}

/// 对话里的一轮：对话编号 + 第几轮。也是回答消息的编号 `<conversation_id>/<轮次>`。
public struct TurnKey: Codable, Sendable, Hashable, Identifiable {
    public var conversationID: String
    public var turn: Int
    public var id: String { "\(conversationID)/\(turn)" }

    public init(conversationID: String, turn: Int) {
        self.conversationID = conversationID
        self.turn = turn
    }

    enum CodingKeys: String, CodingKey {
        case turn
        case conversationID = "conversation_id"
    }
}

public struct Reminder: Codable, Sendable, Hashable, Identifiable {
    /// `done` 只表示你标了完成；到点发出提醒后仍是 `active`。
    public enum Status: String, Codable, Sendable { case active, done, cancelled }

    public var id: String
    public var conversationID: String?
    public var text: String
    public var dueMs: Int
    public var tz: String
    public var status: Status
    public var createdMs: Int
    /// 到点发出提醒的时刻；没发过为 nil。推迟后清空。
    public var firedMs: Int?
    /// `asked`：你明说的；`heard`：口述备忘里你没说“提醒我”、秘书听出来的；`inferred`：秘书自己从话里记下、
    /// 到时候回头问你的。旧数据没有。
    public var origin: String?
    /// 哪一轮建的；命令行建的为 nil。
    public var turn: Int?
    /// 重复的提醒怎么重复；一次性的为 nil。重复的 `due_ms` 永远是下一次。
    public var repeats: Repeat?
    /// 重复的提醒最近一次标完成的时刻；一次性的一直是 nil（看 `status`）。
    public var doneMs: Int?
    /// 重复的提醒最近一次跳过的是哪一次（那一次原来的 `due_ms`）。没跳过为 nil。
    public var skippedMs: Int? = nil
    /// 从口述备忘筛出来的：哪条备忘、什么时候录的、第几秒说的。别的为 nil。
    public var memo: MemoOrigin?
    /// 说时间的原话（“下周三下午”）；推断的跟进是挑的那一档（“明天上午”）。命令行建的为 nil。
    public var when: String? = nil
    /// 入口怎么换算的（`rule` 是一句中文），原样留着；“为什么”里用的是决定记录（接口 3.9）。
    public var how: JSONValue? = nil

    /// 重复的规则（接口 3.1）。
    public struct Repeat: Codable, Sendable, Hashable {
        /// 入口写好的一句：“每天 08:00”“工作日 18:00，到 12 月 13 日为止”。原样显示，不解析 `rule`。
        public var text: String
        /// RFC 5545 的规则，入口用它算下一次；App 不用。
        public var rule: String
        /// 截止的时刻；没有截止为 nil。
        public var untilMs: Int?

        public init(text: String, rule: String, untilMs: Int? = nil) {
            self.text = text
            self.rule = rule
            self.untilMs = untilMs
        }

        enum CodingKeys: String, CodingKey {
            case text, rule
            case untilMs = "until_ms"
        }
    }

    /// 秘书自己记下的（不是你明说的）。
    public var isInferred: Bool { origin == "inferred" }

    /// 口述备忘里你没说“提醒我”，秘书听出来的。
    public var isHeard: Bool { origin == "heard" }

    public var isRepeating: Bool { repeats != nil }

    /// 重复的提醒：最近这一次到点了、还没标完成（`fired_ms` 不为空，`done_ms` 为空或早于它）。
    public var awaitingDone: Bool {
        guard repeats != nil, status == .active, let fired = firedMs else { return false }
        return (doneMs ?? .min) < fired
    }

    /// 重复的提醒里，`firedAtMs` 那一次（一条“提醒到点了”的消息）现在怎么样。
    public enum Occurrence: Sendable, Hashable {
        /// 最近这一次，到了还没标完成。
        case waiting
        /// 最近这一次，标完成了（之后照常再来）。
        case done
        /// 以前的一次，后面又到过点。
        case past
        /// 规则用完了，不会再来。
        case ended
        /// 整条取消了，以后都不提醒。
        case cancelled
    }

    /// 入口先记提醒发出的时刻（`fired_ms`），再写那条消息，所以最近这一次的消息不早于 `fired_ms`。
    public func occurrence(firedAtMs ms: Int) -> Occurrence {
        if status == .cancelled { return .cancelled }
        guard let fired = firedMs, ms >= fired else { return status == .done ? .ended : .past }
        if (doneMs ?? .min) >= fired { return .done }
        return status == .done ? .ended : .waiting
    }

    enum CodingKeys: String, CodingKey {
        case id, text, tz, status, origin, turn, memo, when, how
        case conversationID = "conversation_id"
        case dueMs = "due_ms"
        case createdMs = "created_ms"
        case firedMs = "fired_ms"
        case repeats = "repeat"
        case doneMs = "done_ms"
        case skippedMs = "skipped_ms"
    }
}

/// 一个来源的数据截至什么时候。时间是后台原样给的 ISO 8601 字符串。
public struct SourceFreshness: Codable, Sendable, Hashable {
    public var lastReceived: String?
    public var lastEvent: String?

    enum CodingKeys: String, CodingKey {
        case lastReceived = "last_received"
        case lastEvent = "last_event"
    }
}

/// 来源 → 截至时间。来源从来没送过数据时是 null。
public typealias Freshness = [String: SourceFreshness?]

/// 这一轮发给云端的原文，逐字。
public struct Outgoing: Codable, Sendable, Hashable {
    public struct Line: Codable, Sendable, Hashable {
        public var role: String
        public var content: String
    }

    public var model: String
    public var messages: [Line]
}

/// `GET /v1/conversations/{id}/turns/{turn}` 的回答。
public struct TurnDetail: Codable, Sendable, Hashable {
    public var turn: Turn
    public var seq: Int
    public var record: TurnRecord
    /// 答的过程，入口写好的几节（查资料、整理、换代号、提醒），原样显示。
    public var explain: [ExplainSection]

    public var title: String { turn.stayedOnMac ? "这一轮的留底" : "发给云端的原文" }

    /// 这一页开头的那段说明。
    public var about: String {
        turn.stayedOnMac ? "下面是答的过程。都在你的 Mac 上做的，这一轮什么都没发给云端。"
            : "下面先是答的过程，再是这一轮发给云端的全部内容，一字不差。名字、号码在发出前已换成代号；代号对照只在你的 Mac 和这台设备上。"
    }

    /// 谁答的；云端答的、没答出来的是 nil。你点了发以后走到了哪一步，这里只说一句，为什么写在「答的过程 · 发不发云端」里。
    public var whoAnswered: String? {
        guard record.answeredBy == "local" else { return nil }
        if turn.stayedOnMac {
            return record.resent == nil ? "只在 Mac 上答（没发给云端）" : "只在 Mac 上答（你点过发，没有发出去）"
        }
        let went = switch (record.resent?.state, record.resent?.errorCode) {
        case ("sending"?, _): "正在发给云端重答"
        case ("withdrawn"?, _), ("failed"?, "dictionary"?): "以前发给过云端，没答成；这次没有发"
        case ("failed"?, _): "发给云端重答，没答成"
        case ("interrupted"?, _): "发给云端重答，没答完 Mac 上的入口就重启了"
        case ("gone"?, _): "发给过云端；用到的东西后来彻底删了，没有云端的回答"
        default: "发给过云端"
        }
        return "Mac 上的回答（\(went)）"
    }
}

/// 答的过程里的一节：标题和几行中文。
public struct ExplainSection: Codable, Sendable, Hashable {
    public var title: String
    public var lines: [String]

    public init(title: String, lines: [String]) {
        self.title = title
        self.lines = lines
    }
}

/// 秘书替你定的一处（接口 3.9 `GET /v1/decisions` 里的一项）。“定成了什么”和“依据”都是入口写好的中文，原样显示。
public struct Decision: Codable, Sendable, Hashable, Identifiable {
    /// 依据：你说的、“关于我”里记着的、按你的习惯、从你的资料里找到的、网页上写的（办事时）、我自己定的。
    public enum Basis: String, Codable, Sendable, CaseIterable {
        case said
        case aboutMe = "about_me"
        case habit
        case found
        case page
        case own = "self"

        public var label: String {
            switch self {
            case .said: "你说的"
            case .aboutMe: "“关于我”里记着的"
            case .habit: "按你的习惯"
            case .found: "从你的资料里找到的"
            case .page: "网页上写的"
            case .own: "我自己定的"
            }
        }
    }

    public var id: String
    public var seq: Int
    public var createdMs: Int
    /// 哪一处：`remember`、`remind`、`heard`、`followup`、`time`、`unclear`、`late`、`held`、`closed`、`told`、`quiet`、
    /// `name`、`fill`、`ask`。合成的两种行：`errand`（办的一件事，`errand` 有值）、`names`（判断过的名字，一共一行）。
    public var point: String
    public var chose: String
    public var why: String
    /// 怎样以后就不这样（入口照依据写好的一句）；没什么可改的为 nil。
    public var change: String?
    public var basis: Basis
    /// `code`（程序）或 `model`（本地模型）。
    public var by: String
    public var model: String?
    public var prompt: String?
    public var conversationID: String?
    public var turn: Int?
    public var reminderID: String?
    public var messageID: String?
    public var memo: MemoOrigin?
    /// 看清单的哪一项。
    public var checkID: String?
    /// 记下的那一条（`point: "remember"`，接口 3.10）。
    public var memoryID: String?
    /// 办哪件事时定的。
    public var errandID: String?
    public var errand: Errand?
    public var detail: Detail
    /// “看了、没什么要说”按天合成的一条：那天看了几次；`names` 是几个名字。别的是 1。
    public var count: Int
    /// 你改了它（接口 3.9）：先改的在前。
    public var corrections: [DecisionCorrection]

    /// 它自己定的：从你的资料里找到的、我自己定的。
    public var isMine: Bool { basis == .found || basis == .own }

    public init(id: String, seq: Int, createdMs: Int, point: String, chose: String, why: String, change: String? = nil, basis: Basis,
                by: String = "code", model: String? = nil, prompt: String? = nil, conversationID: String? = nil,
                turn: Int? = nil, reminderID: String? = nil, messageID: String? = nil, memo: MemoOrigin? = nil,
                checkID: String? = nil, memoryID: String? = nil, errandID: String? = nil, errand: Errand? = nil,
                detail: Detail = Detail(), count: Int = 1, corrections: [DecisionCorrection] = []) {
        self.id = id
        self.seq = seq
        self.createdMs = createdMs
        self.point = point
        self.chose = chose
        self.why = why
        self.change = change
        self.basis = basis
        self.by = by
        self.model = model
        self.prompt = prompt
        self.conversationID = conversationID
        self.turn = turn
        self.reminderID = reminderID
        self.messageID = messageID
        self.memo = memo
        self.checkID = checkID
        self.memoryID = memoryID
        self.errandID = errandID
        self.errand = errand
        self.detail = detail
        self.count = count
        self.corrections = corrections
    }

    /// `detail` 里 App 用到的两样（办事时才有）。
    public struct Detail: Codable, Sendable, Hashable {
        /// 停下来问你时给你看的那张清单。
        public var asked: String?
        /// 填的值原样在依据里；`false` 是推出来的。
        public var exact: Bool?

        public init(asked: String? = nil, exact: Bool? = nil) {
            self.asked = asked
            self.exact = exact
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, seq, point, chose, why, change, basis, by, model, prompt, turn, memo, count, corrections, errand, detail
        case errandID = "errand_id"
        case createdMs = "created_ms"
        case conversationID = "conversation_id"
        case reminderID = "reminder_id"
        case messageID = "message_id"
        case checkID = "check_id"
        case memoryID = "memory_id"
    }
}

/// 办的一件事（`./do`，接口 3.9）：哪个网站、填了几处、猜了几处、你改过几处、停下来问过几次、按了哪些改不回的、办完没有。
public struct Errand: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    public var site: String
    /// 网页的标题。
    public var title: String?
    public var filled: Int
    public var guessed: Int
    public var corrected: Int
    public var asked: Int
    public var pressed: [String]
    public var over: Bool
    /// 你说的第一句。
    public var said: String?
    /// 办完了没有：最后一次判的结论和逐条的判定；还没判过是 nil。
    public var verdict: ErrandVerdict?

    public init(id: String, site: String, title: String? = nil, filled: Int, guessed: Int, corrected: Int = 0, asked: Int,
                pressed: [String] = [], over: Bool = true, said: String? = nil, verdict: ErrandVerdict? = nil) {
        self.id = id
        self.site = site
        self.title = title
        self.filled = filled
        self.guessed = guessed
        self.corrected = corrected
        self.asked = asked
        self.pressed = pressed
        self.over = over
        self.said = said
        self.verdict = verdict
    }
}

/// 办的一件事办完了没有（接口 3.9）：`./do` 每一轮末尾对着存下的网页逐条判，按死规矩定结论。
public struct ErrandVerdict: Codable, Sendable, Hashable {
    /// 「办完了」「没办完」「要你看」「等你说交」（填好了，他说过先别交）。
    public var verdict: String
    /// 没办完：差的那几条；要你看：看不出的那几条。
    public var missing: [String]
    /// 要求以外让人拿不准的（本机模型连不上、有一步做没做成不知道……）。
    public var why: [String]
    public var requirements: [Requirement]

    public struct Requirement: Codable, Sendable, Hashable, Identifiable {
        public var id: String
        public var text: String
        /// `satisfied` 办到了、`unmet` 没办到、`unknown` 看不出。
        public var status: String
        public var reason: String?

        public init(id: String, text: String, status: String, reason: String? = nil) {
            self.id = id
            self.text = text
            self.status = status
            self.reason = reason
        }
    }

    public init(verdict: String, missing: [String] = [], why: [String] = [], requirements: [Requirement] = []) {
        self.verdict = verdict
        self.missing = missing
        self.why = why
        self.requirements = requirements
    }
}

/// 决定下面挂的一处“你改了”（接口 3.9）：`line` 是入口写好的一句（“你改了：取消了这条提醒（原因：…），在 App 里”）。
public struct DecisionCorrection: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    /// `cancel`、`retime`、`skip`（重复的提醒跳过了一次）、`reword`（提醒的内容换了）、`undo`、`edit`、`remove`、`refill`（办事时填过的一格换了）。
    public var action: String
    public var line: String
    public var reason: String?
    /// 在哪儿改的：`app`、`chat`、`file`、`errand`（办事的时候说的）。
    public var `where`: String
    /// 算不算“你纠正了它”：改的是它自己定的，或者撤销、改写它记下的。
    public var counts: Bool
    /// `done`；后来又撤销了是 `undone`。
    public var status: String
    public var createdMs: Int

    public init(id: String, action: String, line: String, reason: String? = nil, where: String, counts: Bool,
                status: String = "done", createdMs: Int) {
        self.id = id
        self.action = action
        self.line = line
        self.reason = reason
        self.where = `where`
        self.counts = counts
        self.status = status
        self.createdMs = createdMs
    }

    enum CodingKeys: String, CodingKey {
        case id, action, line, reason, `where`, counts, status
        case createdMs = "created_ms"
    }
}

/// 这一周到现在（星期一 0 点起）：它自己定了几处、你改了几处（`GET /v1/decisions` 的 `week`）。
public struct WeekCount: Codable, Sendable, Hashable {
    public var fromMs: Int
    /// 分开数：`heard`、`followup`、`time`、`held`、`closed`、`told`、`fill`。
    public var mine: [String: Int]
    public var mineTotal: Int
    public var corrected: Int

    public init(fromMs: Int, mine: [String: Int] = [:], mineTotal: Int, corrected: Int) {
        self.fromMs = fromMs
        self.mine = mine
        self.mineTotal = mineTotal
        self.corrected = corrected
    }

    enum CodingKeys: String, CodingKey {
        case mine, corrected
        case fromMs = "from_ms"
        case mineTotal = "mine_total"
    }
}

/// `GET /v1/decisions` 的回答。
public struct DecisionPage: Codable, Sendable, Hashable {
    public var decisions: [Decision]
    public var more: Bool
    public var week: WeekCount
    /// 筛一件办的事时：那件事。
    public var errand: Errand?
    public var freshness: Freshness

    public init(decisions: [Decision], more: Bool, week: WeekCount, errand: Errand? = nil, freshness: Freshness = [:]) {
        self.decisions = decisions
        self.more = more
        self.week = week
        self.errand = errand
        self.freshness = freshness
    }
}

/// `GET /v1/decisions` 的正文：筛法最多一种（这条提醒的、这条主动消息的、这个对话这一轮的、
/// 办的这件事的、记住的这一条的、`point` 是 `name` 的每个名字），或者都不给（最近的）。
public struct DecisionQuery: Codable, Sendable, Hashable, Identifiable {
    public var id: Self { self }
    public var limit: Int?
    /// 上一页最后一条的 `seq`。
    public var before: Int?
    /// 只要它自己定的。
    public var mine: Bool?
    public var reminderID: String?
    public var messageID: String?
    public var conversationID: String?
    public var turn: Int?
    public var errandID: String?
    public var memoryID: String?
    public var point: String?

    public init(limit: Int? = nil, before: Int? = nil, mine: Bool? = nil, reminderID: String? = nil,
                messageID: String? = nil, conversationID: String? = nil, turn: Int? = nil, errandID: String? = nil,
                memoryID: String? = nil, point: String? = nil) {
        self.errandID = errandID
        self.memoryID = memoryID
        self.point = point
        self.limit = limit
        self.before = before
        self.mine = mine
        self.reminderID = reminderID
        self.messageID = messageID
        self.conversationID = conversationID
        self.turn = turn
    }

    enum CodingKeys: String, CodingKey {
        case limit, before, mine, turn, point
        case errandID = "errand_id"
        case memoryID = "memory_id"
        case reminderID = "reminder_id"
        case messageID = "message_id"
        case conversationID = "conversation_id"
    }
}

/// 总账里这一轮当前版本的 payload（字段以 local_helper/gateway.py 为准），只取 App 用到的。
public struct TurnRecord: Codable, Sendable, Hashable {
    /// 代号对照：代号、类别、真值、哪一轮起的。
    public struct Code: Codable, Sendable, Hashable {
        public var code: String
        public var category: String
        public var value: String
        public var turn: Int?
    }

    /// 发出前最后一查拦下的：真值、换成的代号、原文里的写法。
    public struct Caught: Codable, Sendable, Hashable {
        public var value: String
        public var code: String
        public var found: String
    }

    /// 先只在 Mac 上答、后来你点了发：重答走到了哪一步（`gateway.resend`）。
    public struct Resent: Codable, Sendable, Hashable {
        /// `sending` / `done` / `failed` / `interrupted` / `withdrawn`（没有发）/ `gone`（用到的东西彻底删了）。
        public var state: String
        /// `failed` 时哪一头出的错；`dictionary`：词典读不了，没有发。
        public var errorCode: String?

        enum CodingKeys: String, CodingKey {
            case state
            case errorCode = "error_code"
        }
    }

    public var status: String?
    public var question: String?
    public var answer: String?
    public var answerRaw: String?
    public var outgoing: Outgoing?
    public var codes: [Code]?
    public var caught: [Caught]?
    public var tookMs: [String: Int]?
    public var usage: JSONValue?
    public var error: String?
    public var errorCode: String?
    /// 没发到云端的轮次为 false，这时 `outgoing` 是 nil。
    public var cloudCalled: Bool?
    /// 谁答的：`cloud` / `local`。
    public var answeredBy: String?
    /// 先只在本机答、后来你点了发的：本机那一版回答。
    public var localAnswer: String?
    /// 没点过发的没有。
    public var resent: Resent?

    enum CodingKeys: String, CodingKey {
        case status, question, answer, outgoing, codes, caught, usage, error, resent
        case answerRaw = "answer_raw"
        case tookMs = "took_ms"
        case errorCode = "error_code"
        case cloudCalled = "cloud_called"
        case answeredBy = "answered_by"
        case localAnswer = "local_answer"
    }
}

/// 原样保留的 JSON（比如云端的 token 用量，形状由云端定）。
public enum JSONValue: Codable, Sendable, Hashable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    public init(from decoder: any Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let n = try? c.decode(Double.self) { self = .number(n) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSONValue].self) { self = .array(a) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .null: try c.encodeNil()
        case .bool(let b): try c.encode(b)
        case .number(let n): try c.encode(n)
        case .string(let s): try c.encode(s)
        case .array(let a): try c.encode(a)
        case .object(let o): try c.encode(o)
        }
    }

    /// 对象里的一项。
    public subscript(key: String) -> JSONValue? {
        if case .object(let o) = self { o[key] } else { nil }
    }

    public var number: Double? {
        if case .number(let n) = self { n } else { nil }
    }

    public var string: String? {
        if case .string(let s) = self { s } else { nil }
    }

    /// 任何 Codable 的值转成 JSON 值。
    public init(encoding value: some Encodable) throws {
        self = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value))
    }
}

extension JSONValue: ExpressibleByStringLiteral, ExpressibleByIntegerLiteral, ExpressibleByFloatLiteral,
                     ExpressibleByBooleanLiteral, ExpressibleByArrayLiteral, ExpressibleByDictionaryLiteral {
    public init(stringLiteral value: String) { self = .string(value) }
    public init(integerLiteral value: Int) { self = .number(Double(value)) }
    public init(floatLiteral value: Double) { self = .number(value) }
    public init(booleanLiteral value: Bool) { self = .bool(value) }
    public init(arrayLiteral elements: JSONValue...) { self = .array(elements) }
    public init(dictionaryLiteral elements: (String, JSONValue)...) {
        self = .object(Dictionary(elements, uniquingKeysWith: { $1 }))
    }
}

// MARK: - 配对、hello

/// 这台设备是谁，配对和 hello 时报给后台。
public struct DeviceInfo: Codable, Sendable, Hashable {
    public enum Platform: String, Codable, Sendable { case ios, macos }

    public var name: String
    public var platform: Platform
    public var appVersion: String
    public var osVersion: String

    public init(name: String, platform: Platform, appVersion: String, osVersion: String) {
        self.name = name
        self.platform = platform
        self.appVersion = appVersion
        self.osVersion = osVersion
    }
}

/// 配对好以后界面要知道的。钥匙和其余的在客户端自己存（钥匙串、Secure Enclave）。
public struct Pairing: Codable, Sendable, Hashable {
    public var deviceID: String
    /// 从外面连的地址（iPhone 用）。
    public var url: String
    /// 连本机的地址（Mac 版用）。
    public var local: String
    public var pairedMs: Int

    public init(deviceID: String, url: String, local: String, pairedMs: Int) {
        self.deviceID = deviceID
        self.url = url
        self.local = local
        self.pairedMs = pairedMs
    }
}

/// Mac 的一把推送发件公钥：编号 `k`，`pub` 是 P-256 未压缩点（65 字节）的 base64。
public struct PushKey: Codable, Sendable, Hashable {
    public var k: Int
    public var pub: String

    public init(k: Int, pub: String) {
        self.k = k
        self.pub = pub
    }
}

/// 二维码里那一行 JSON（接口第 2.1 节）。
public struct PairInvite: Codable, Sendable, Hashable {
    public var lhPair: Int
    public var url: String
    public var local: String
    public var code: String
    public var ohttpKeys: String
    public var pushKeys: [PushKey]
    public var expMs: Int

    enum CodingKeys: String, CodingKey {
        case url, local, code
        case lhPair = "lh_pair"
        case ohttpKeys = "ohttp_keys"
        case pushKeys = "push_keys"
        case expMs = "exp_ms"
    }

    /// 读配对的那一行。认格式版本 1；过期的不收。
    public init(line: String, nowMs: Int) throws {
        let data = Data(line.trimmingCharacters(in: .whitespacesAndNewlines).utf8)
        let invite: PairInvite
        do {
            invite = try JSONDecoder().decode(PairInvite.self, from: data)
        } catch {
            throw SecretaryError.badInvite("这不是 local-helper 的配对内容。")
        }
        guard invite.lhPair == 1 else {
            throw SecretaryError.badInvite("配对格式是第 \(invite.lhPair) 版，这个 App 只认第 1 版，先更新 App。")
        }
        guard invite.expMs > nowMs else {
            throw SecretaryError.badInvite("配对码过期了。在 Mac 上重新生成二维码再扫。")
        }
        self = invite
    }
}

public struct Hello: Codable, Sendable, Hashable {
    public var deviceID: String
    public var protocols: [Int]
    public var serverVersion: String
    public var serverTimeMs: Int
    /// Mac 现在在用的网关公钥（`application/ohttp-keys` 的 base64）和推送发件公钥。和存的不同就换。
    public var ohttpKeys: String?
    public var pushKeys: [PushKey]?
    /// Mac 上配没配云端的 key。没配：每一轮只在 Mac 上答。以前的后台没有这一项（那时没配就发不了消息）。
    public var cloud: Bool?

    enum CodingKeys: String, CodingKey {
        case protocols, cloud
        case deviceID = "device_id"
        case serverVersion = "server_version"
        case serverTimeMs = "server_time_ms"
        case ohttpKeys = "ohttp_keys"
        case pushKeys = "push_keys"
    }
}

// MARK: - 同步

/// `GET /v1/sync` 的回答。
public struct SyncPage: Decodable, Sendable, Hashable {
    public var items: [SyncItem]
    public var cursor: String
    public var more: Bool
    public var freshness: Freshness
}

/// 同步条目。同一个 `seq` 可以有几条（一轮答完时：`turn` 和它的回答 `message`）。
public enum SyncItem: Decodable, Sendable, Hashable {
    case conversation(seq: Int, Conversation)
    case message(seq: Int, Message)
    case turn(seq: Int, Turn)
    case reminder(seq: Int, Reminder)
    /// 秘书在对话里记下的一件事（接口 3.10）。
    case memory(seq: Int, MemoryEntry)
    /// 你在对话里让它改了之前定的（接口 3.11）。
    case correction(seq: Int, Correction)
    /// 一次“以后都这样吗”（接口 3.12）。
    case learn(seq: Int, Learn)
    /// 有一类私事发不发云端变了（接口 3.13）：“发不发云端”那一页要重新取。哪一类、变成什么不看，以取到的为准。
    case consent(seq: Int)
    /// 在 Mac 上彻底删掉了（接口 3.2 的删除通知）。
    case erased(seq: Int, Erased)
    /// 不认识的类型：跳过。
    case unknown(seq: Int, type: String)

    public var seq: Int {
        switch self {
        case .conversation(let s, _), .message(let s, _), .turn(let s, _), .reminder(let s, _), .memory(let s, _),
             .correction(let s, _), .learn(let s, _), .consent(let s), .erased(let s, _), .unknown(let s, _): s
        }
    }

    /// 记住的事变了（“记住的事”那一页要重新取）：对话里说的、改的，答了“以后都这样吗”学来的。彻底删掉的另有 `AppModel.swept`。
    /// 你亲手写的、改的不进同步。
    var touchesMemory: Bool {
        switch self {
        case .memory: true
        case .learn(_, let l): l.habitID != nil
        default: false
        }
    }

    enum CodingKeys: String, CodingKey {
        case seq, type, conversation, message, turn, reminder, memory, correction, learn, erased
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let seq = try c.decode(Int.self, forKey: .seq)
        let type = try c.decode(String.self, forKey: .type)
        switch type {
        case "conversation": self = .conversation(seq: seq, try c.decode(Conversation.self, forKey: .conversation))
        case "message": self = .message(seq: seq, try c.decode(Message.self, forKey: .message))
        case "turn": self = .turn(seq: seq, try c.decode(Turn.self, forKey: .turn))
        case "reminder": self = .reminder(seq: seq, try c.decode(Reminder.self, forKey: .reminder))
        case "memory": self = .memory(seq: seq, try c.decode(MemoryEntry.self, forKey: .memory))
        case "correction": self = .correction(seq: seq, try c.decode(Correction.self, forKey: .correction))
        case "learn": self = .learn(seq: seq, try c.decode(Learn.self, forKey: .learn))
        case "consent": self = .consent(seq: seq)
        case "erased": self = .erased(seq: seq, try c.decode(Erased.self, forKey: .erased))
        default: self = .unknown(seq: seq, type: type)
        }
    }
}

/// 彻底删掉了的编号（同步里的 `erased` 条目）。八个数组都在，可以是空的；本机没有的编号跳过。
/// 只删后面几轮时 `conversations` 是空的：对话还在。
public struct Erased: Codable, Sendable, Hashable {
    public var conversations: [String]
    /// 消息编号：你发的、主动消息、回答（`<conversation_id>/<轮次>`）。
    public var messages: [String]
    public var reminders: [String]
    public var turns: [TurnKey]
    /// 口述备忘的编号：录音页里那一行和缓存的文字删掉（iPhone，`AppModel.onErasedMemos`）。
    public var memos: [String]
    /// 记下的事的编号（接口 3.10）：一版都不剩了。
    public var memory: [String]
    /// 在对话里的改动（接口 3.11）。
    public var corrections: [String]
    /// “以后都这样吗”（接口 3.12）。
    public var learns: [String]

    public init(conversations: [String] = [], messages: [String] = [], reminders: [String] = [], turns: [TurnKey] = [],
                memos: [String] = [], memory: [String] = [], corrections: [String] = [], learns: [String] = []) {
        self.conversations = conversations
        self.messages = messages
        self.reminders = reminders
        self.turns = turns
        self.memos = memos
        self.memory = memory
        self.corrections = corrections
        self.learns = learns
    }
}

/// 你在对话里让秘书改了它之前定的（同步里的 `correction` 条目，接口 3.11）：取消了一条提醒、改了时间、改了内容、撤销了记下的一条。
/// App 在那一轮下面显示“改了：…”和“撤销”（改回原来的）。
public struct Correction: Codable, Sendable, Hashable, Identifiable {
    public enum Status: String, Codable, Sendable {
        case done
        /// 又撤销了：改回了原来的。
        case undone
    }

    public var id: String
    /// `cancel`、`retime`、`skip`、`reword`、`undo`。
    public var action: String
    /// “取消了提醒「交房租」（明天 09:00）”“提醒「交房租」改到 12 月 21 日（星期一）10:00”“提醒「买鸡蛋」改成「买牛奶」”“撤销了记下的「住在曼城」”。
    public var line: String
    public var status: Status
    public var reason: String?
    public var conversationID: String
    public var turn: Int
    public var createdMs: Int
    public var changedMs: Int

    public init(id: String, action: String, line: String, status: Status = .done, reason: String? = nil,
                conversationID: String, turn: Int, createdMs: Int, changedMs: Int? = nil) {
        self.id = id
        self.action = action
        self.line = line
        self.status = status
        self.reason = reason
        self.conversationID = conversationID
        self.turn = turn
        self.createdMs = createdMs
        self.changedMs = changedMs ?? createdMs
    }

    enum CodingKeys: String, CodingKey {
        case id, action, line, status, reason, turn
        case conversationID = "conversation_id"
        case createdMs = "created_ms"
        case changedMs = "changed_ms"
    }
}

/// 秘书问的一次“以后都这样吗：…”（同步里的 `learn` 条目，接口 3.12），连着“秘书”对话里那条消息（`messageID`）。
/// 三个答法：是、只这一次（问在用的一条习惯还照不照着办的、问名字的是「不是」，`noTitle`）、改一下再记。
public struct Learn: Codable, Sendable, Hashable, Identifiable {
    public enum Status: String, Codable, Sendable {
        /// 问了，还没答。
        case asked
        case yes
        case no
        /// 改了一下再记的（`line` 是改过的）。
        case edited
        /// 问发不发云端的三个答法：这次发、这类以后都发、这类不发。
        case once, always, never
    }

    /// 问的是什么。
    public enum About: String, Codable, Sendable {
        /// 以后都这样吗：记成一条习惯。
        case habit
        /// 一个名字是不是你的隐私：是、不是都记下。
        case name
        /// 这一轮有你本人的私事（健康、钱……），发不发给云端：`line` 是问的几类（「健康、钱」）。
        case cloud
    }

    public var id: String
    public var about: About
    public var line: String
    public var status: Status
    /// 答“是”“改一下再记”以后记下的那条习惯。还没答就有的：问的就是这一条还照不照着办。
    public var habitID: String?
    /// 答完以后有什么不一样，一句（只有问“以后都这样吗”的有）。
    public var effect: String?
    public var messageID: String?
    public var createdMs: Int
    public var changedMs: Int

    public init(id: String, about: About = .habit, line: String, status: Status = .asked, habitID: String? = nil, effect: String? = nil, messageID: String?,
                createdMs: Int, changedMs: Int? = nil) {
        self.id = id
        self.about = about
        self.line = line
        self.status = status
        self.habitID = habitID
        self.effect = effect
        self.messageID = messageID
        self.createdMs = createdMs
        self.changedMs = changedMs ?? createdMs
    }

    enum CodingKeys: String, CodingKey {
        case id, about, line, status, effect
        case habitID = "habit_id"
        case messageID = "message_id"
        case createdMs = "created_ms"
        case changedMs = "changed_ms"
    }

    /// 答过以后那一句：“没说几点的提醒都定在上午 10 点：记下了，以后没说几点的提醒定在 10:00”“只这一次，没记。以后还照上午 9 点，不再问这个”（以前答的没有后半句）；问名字的答什么都是“记下了：「蓝湖诊所」不是你的隐私…”；
    /// 问发不发云端的：“这次发了，云端重答”，或这一类以后怎么办（那不是习惯，在“发不发云端”那一页改）。
    public var answerText: String? {
        switch status {
        case .asked: nil
        case _ where about == .name: "记下了：\(line)"
        case .yes, .edited: effect.map { "\(line)：\($0)" } ?? "记下了（你的习惯）：\(line)"
        case .always, .never: "定下了：\(line)。在“发不发云端”里能改"
        case .no: effect ?? "好，不记"
        case .once: "你点了“这次发”"
        }
    }

    /// 中间那个按钮上的字。问以后要不要都这样：只这一次。问在用的一条还照不照着办、一个名字是不是隐私：不是。
    public var noTitle: String {
        about == .habit && habitID == nil ? "只这一次" : "不是"
    }

    /// 问发不发云端的，按钮上面那一句：这次问的是哪几类。按钮送出去的 `seen` 和它是同一个 `line`，点的就是看到的这几类。
    public var asks: String? {
        about == .cloud && status == .asked ? "这次问的是：\(line)" : nil
    }
}

/// 答“以后都这样吗”（`PATCH /v1/learn/{id}`）：是、不是（只这一次）、改一下再记（一行，最多 60 字）。
/// 问发不发云端的：这次发、这类以后都发、这类不发，都带着 `seen`：你看到的那张卡片问的是哪几类（`Learn.line`）。
/// Mac 上现在问的不是这几类就不算，抛 `cardChanged`。
public enum LearnAnswer: Encodable, Sendable, Hashable {
    case yes
    case no
    case edit(String)
    case once(seen: String), always(seen: String), never(seen: String)

    enum CodingKeys: String, CodingKey { case answer, line, seen }

    /// 问发不发云端的才有：你看到的那张卡片问的是哪几类。
    public var seen: String? {
        switch self {
        case .once(let seen), .always(let seen), .never(let seen): seen
        case .yes, .no, .edit: nil
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .yes: try c.encode("yes", forKey: .answer)
        case .no: try c.encode("no", forKey: .answer)
        case .edit(let line):
            try c.encode("edit", forKey: .answer)
            try c.encode(line, forKey: .line)
        case .once: try c.encode("once", forKey: .answer)
        case .always: try c.encode("always", forKey: .answer)
        case .never: try c.encode("never", forKey: .answer)
        }
        try c.encodeIfPresent(seen, forKey: .seen)
    }
}

/// 秘书记住的一件事（接口 3.10）：关于你的事（`f12`）或你的习惯（`h3`）。你在对话里说的也在同步里（`memory` 条目），
/// App 在说它的那一轮下面显示“记下了：…”和“撤销”；在用的每一条都在“记住的事”那一页（`GET /v1/memory`）。
public struct MemoryEntry: Codable, Sendable, Hashable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case fact
        case habit
    }

    public enum Status: String, Codable, Sendable {
        /// 在用。
        case active
        /// 被 `replacedBy` 那一条换掉了。
        case replaced
        /// 不用了：`removedBy` 是 `undo`（撤销了“记下了”）、`file`（在 Mac 的文件里删了这一行）或 `app`（在“记住的事”那一页去掉的）。
        case removed
    }

    /// 服务器返回的只读状态。允许以后增加状态或字段，客户端不从正文推测约束。
    public struct Ban: Codable, Sendable, Hashable {
        public struct Hours: Codable, Sendable, Hashable {
            public let start: Int?
            public let end: Int?
        }

        public let enforcement: String?
        public let applicability: String?
        public let deny: [String]?
        public let daily: Int?
        public let hours: Hours?
        public let starts: String?
        public let ends: String?
        public let weekdays: [Int]?
    }

    /// Mac 本次核验的结果。只用于展示，不参与写入和授权；过期后保留静态范围。
    public struct BanState: Codable, Sendable, Hashable {
        public let checkedMs: Int?
        public let validUntilMs: Int?
        public let zone: String?
        public let localDate: String?
        public let today: Bool?
        public let limitToday: Bool?
        public let daily: Int?
        public let window: Ban.Hours?
        public let inWindow: Bool?

        enum CodingKeys: String, CodingKey {
            case zone, today, daily, window
            case checkedMs = "checked_ms"
            case validUntilMs = "valid_until_ms"
            case localDate = "local_date"
            case limitToday = "limit_today"
            case inWindow = "in_window"
        }
    }

    public let ban: Ban?
    public internal(set) var banState: BanState?
    public var id: String
    public var kind: Kind
    public var line: String
    /// 关于你分在哪一节（“家人和朋友”），或你在 Mac 的文件里自己加的标题；没分节的是 nil。
    public var section: String?
    public var status: Status
    public var replacedBy: String?
    public var removedBy: String?
    /// 这一句现在是谁写的：`said`（你说的）、`edited`（你亲手改过）、`written`（你亲手写的）、`learned`（你答了“以后都这样”）、`tool`（本机授权工具记录的）。
    public var origin: String
    public var conversationID: String?
    public var turn: Int?
    public var createdMs: Int
    public var changedMs: Int
    /// 习惯管着程序的哪个默认值：“以后没说几点的提醒定在 8:00”；不管的是 nil。
    public var rule: String?
    /// 你亲手写、亲手改的：本地模型认好了里面的名字、管着哪个默认值没有。
    public var valuesFilled: Bool?
    /// 以前是这样、后来变了的，从什么时候到什么时候：“以前的：2026 年 3 月 2 日记下，2026 年 12 月 25 日改掉”；现在的是 nil。
    public var was: String?

    public init(id: String, kind: Kind, line: String, section: String? = nil, status: Status = .active, replacedBy: String? = nil,
                removedBy: String? = nil, origin: String = "said", conversationID: String?, turn: Int?, createdMs: Int,
                changedMs: Int? = nil, rule: String? = nil, valuesFilled: Bool? = true, was: String? = nil,
                ban: Ban? = nil, banState: BanState? = nil) {
        self.ban = ban
        self.banState = banState
        self.id = id
        self.kind = kind
        self.line = line
        self.section = section
        self.valuesFilled = valuesFilled
        self.was = was
        self.status = status
        self.replacedBy = replacedBy
        self.removedBy = removedBy
        self.origin = origin
        self.conversationID = conversationID
        self.turn = turn
        self.createdMs = createdMs
        self.changedMs = changedMs ?? createdMs
        self.rule = rule
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, line, section, status, origin, turn, rule, was, ban
        case banState = "ban_state"
        case valuesFilled = "values_filled"
        case replacedBy = "replaced_by"
        case removedBy = "removed_by"
        case conversationID = "conversation_id"
        case createdMs = "created_ms"
        case changedMs = "changed_ms"
    }

    /// “关于你”“你的习惯”。
    public var label: String { kind == .fact ? "关于你" : "你的习惯" }

    /// 这一句是谁写的：“你说的”“你写的”“你改的”“学来的”。
    public var originText: String {
        switch origin {
        case "written": "你写的"
        case "edited": "你改的"
        case "learned": "学来的"
        case "tool": "本机授权工具记录的"
        default: "你说的"
        }
    }

    /// 不在用时的说明：“已撤销”“已换掉”“已从文件里删掉”“已去掉”；在用的是 nil。
    public var statusText: String? {
        switch status {
        case .active: nil
        case .replaced: "已换掉"
        case .removed: ["file": "已从文件里删掉", "app": "已去掉"][removedBy] ?? "已撤销"
        }
    }

    /// 改一句、加一条时最多多少字（和入口一样按码位数）。
    public static let maxLine = 200
}

/// `GET /v1/memory` 的回答：在用的每一条，照 Mac 上两个文件里的先后，后面是以前的（`was` 不是 nil）。
public struct MemoryPage: Codable, Sendable, Hashable {
    public var memory: [MemoryEntry]
    public var freshness: Freshness

    public init(memory: [MemoryEntry], freshness: Freshness = [:]) {
        self.memory = memory
        self.freshness = freshness
    }
}

/// 你本人和家里人的一类私事（健康、钱……）发不发云端（接口 3.13）。
public struct Consent: Decodable, Sendable, Hashable, Identifiable {
    public enum Choice: Sendable, Hashable, CaseIterable {
        /// 每次先问我（`null`，没定过的也是）。
        case ask
        /// 可以发（`true`）。
        case send
        /// 不发（`false`）。
        case stay
    }

    public var topic: String
    public var name: String
    public var choice: Choice
    public var changedMs: Int?
    /// 怎么定成这样的，一句话；没定过是 nil。
    public var why: String?
    public var id: String { topic }

    public init(topic: String, name: String, choice: Choice = .ask, changedMs: Int? = nil, why: String? = nil) {
        self.topic = topic
        self.name = name
        self.choice = choice
        self.changedMs = changedMs
        self.why = why
    }

    enum CodingKeys: String, CodingKey {
        case topic, name, send, why
        case changedMs = "changed_ms"
    }

    /// `send` 正好是 `true` 才算可以发，正好是 `false` 才算不发；别的（没有、认不出）都是先问我。
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        topic = try c.decode(String.self, forKey: .topic)
        name = try c.decode(String.self, forKey: .name)
        choice = switch try c.decodeIfPresent(JSONValue.self, forKey: .send) {
        case .bool(true): .send
        case .bool(false): .stay
        default: .ask
        }
        changedMs = try c.decodeIfPresent(Int.self, forKey: .changedMs)
        why = try c.decodeIfPresent(String.self, forKey: .why)
    }
}

/// `GET /v1/consent` 的回答：五类，先后固定。
public struct ConsentPage: Decodable, Sendable, Hashable {
    public var topics: [Consent]
}

/// `PUT /v1/consent/{类}`：`{"send": true}`、`{"send": false}`、`{"send": null}`。
public struct ConsentChange: Encodable, Sendable {
    public var choice: Consent.Choice

    public init(_ choice: Consent.Choice) {
        self.choice = choice
    }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: Consent.CodingKeys.self)
        switch choice {
        case .ask: try c.encodeNil(forKey: .send)
        case .send: try c.encode(true, forKey: .send)
        case .stay: try c.encode(false, forKey: .send)
        }
    }
}

/// 从口述备忘来的提醒、消息的出处（接口 3.1）：哪条备忘、开始录的时刻、这件事在录音里第几秒说的。
public struct MemoOrigin: Codable, Sendable, Hashable {
    public var extID: String
    public var tMs: Int
    public var atS: Double?

    public init(extID: String, tMs: Int, atS: Double? = nil) {
        self.extID = extID
        self.tMs = tMs
        self.atS = atS
    }

    enum CodingKeys: String, CodingKey {
        case extID = "ext_id"
        case tMs = "t_ms"
        case atS = "at_s"
    }

    /// “来自 14:20 的口述备忘”；不是今天录的带日期：“来自 12 月 9 日 14:20 的口述备忘”。
    public func label(now: Date = .now, calendar: Calendar = .current) -> String {
        let at = Date(timeIntervalSince1970: Double(tMs) / 1000)
        let c = calendar.dateComponents([.month, .day, .hour, .minute], from: at)
        let time = String(format: "%02d:%02d", c.hour!, c.minute!)
        return calendar.isDate(at, inSameDayAs: now) ? "来自 \(time) 的口述备忘" : "来自 \(c.month!) 月 \(c.day!) 日 \(time) 的口述备忘"
    }
}

// MARK: - 请求

/// `POST /v1/messages` 的正文。断线后重发一定用同一个 `messageID`。
public struct SendRequest: Codable, Sendable, Hashable {
    public var conversationID: String
    public var messageID: String
    public var text: String
    /// 他写这一句时这台设备的时区（IANA 名字），重发的也是那时的：后台靠它换算“明天 9 点”这类说法。
    public var tz: String?
    /// 他第一次按下发送的时刻（毫秒），重发的也是那个时刻：昨晚没送到、今天重发的“明天”，说的是今天。
    /// 这里是这台设备的钟；送出去之前客户端按存着的时差折成 Mac 的时间。
    public var writtenMs: Int

    public init(conversationID: String, messageID: String, text: String, tz: String? = nil, writtenMs: Int = Clock.nowMs) {
        self.conversationID = conversationID
        self.messageID = messageID
        self.text = text
        self.tz = tz
        self.writtenMs = writtenMs
    }

    enum CodingKeys: String, CodingKey {
        case text, tz
        case conversationID = "conversation_id"
        case messageID = "message_id"
        case writtenMs = "written_ms"
    }
}

/// `PATCH /v1/reminders/{id}` 的正文，四选一：标完成、推迟到某个时刻、取消（可以带原因）、跳过下一次。不能改文字。
/// 重复的提醒：标完成只管已经到点的那一次；推迟只挪下一次；取消是整条以后都不提醒；跳过下一次只对重复的。
public enum ReminderPatch: Encodable, Sendable, Hashable {
    case done
    case due(Int)
    /// 原因：一行，最多 200 字；没写是 nil。
    case cancelled(reason: String?)
    /// 跳过的是哪一次：点的那一刻界面上写的 `due_ms`。Mac 上的下一次已经不是它了（这一下送过一遍、别处跳过了），
    /// 什么都不改，原样回现在的样子：同一下重发不会跳两次。
    case skipNext(dueMs: Int)

    enum CodingKeys: String, CodingKey {
        case status, skip, reason
        case dueMs = "due_ms"
    }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .done: try c.encode(Reminder.Status.done, forKey: .status)
        case .due(let ms): try c.encode(ms, forKey: .dueMs)
        case .cancelled(let reason):
            try c.encode(Reminder.Status.cancelled, forKey: .status)
            try c.encodeIfPresent(reason, forKey: .reason)
        case .skipNext(let ms):
            try c.encode("next", forKey: .skip)
            try c.encode(ms, forKey: .dueMs)
        }
    }
}

extension String {
    /// 字数按 Unicode 码位数算（接口第 3 节约定）；截短时不切开码位。
    var scalarCount: Int { unicodeScalars.count }

    func scalarPrefix(_ n: Int) -> String {
        String(String.UnicodeScalarView(unicodeScalars.prefix(n)))
    }
}

public enum Clock {
    public static var nowMs: Int { Int(Date().timeIntervalSince1970 * 1000) }
}
