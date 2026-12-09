import Foundation

// 接口第 3 节的对象。JSON 字段名照 docs/秘书接口.md；时间一律 UTC 毫秒（Int）。
// 不认识的字段跳过（Codable 默认如此）。

public struct Conversation: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    public var title: String
    public var createdMs: Int

    enum CodingKeys: String, CodingKey {
        case id, title
        case createdMs = "created_ms"
    }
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
    /// `heartbeat`（看检查清单发现了事）、`job_failed`（后台有东西坏了）；不是主动消息为 nil。
    public var reason: String?
    /// 提醒到点发的那条，连着这个提醒。
    public var reminderID: String?

    enum CodingKeys: String, CodingKey {
        case id, seq, role, proactive, text, turn, reason
        case conversationID = "conversation_id"
        case createdMs = "created_ms"
        case deviceID = "device_id"
        case reminderID = "reminder_id"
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
    public var model: String?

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
    /// `asked`：你明说的；`inferred`：秘书自己从话里记下、到时候回头问你的。旧数据没有。
    public var origin: String?
    /// 哪一轮建的；命令行建的为 nil。
    public var turn: Int?

    /// 秘书自己记下的（不是你明说的）。
    public var isInferred: Bool { origin == "inferred" }

    enum CodingKeys: String, CodingKey {
        case id, text, tz, status, origin, turn
        case conversationID = "conversation_id"
        case dueMs = "due_ms"
        case createdMs = "created_ms"
        case firedMs = "fired_ms"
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

    enum CodingKeys: String, CodingKey {
        case status, question, answer, outgoing, codes, caught, usage, error
        case answerRaw = "answer_raw"
        case tookMs = "took_ms"
        case errorCode = "error_code"
        case cloudCalled = "cloud_called"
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

    /// 读扫到或粘贴进来的一行。认格式版本 1；过期的不收。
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
            throw SecretaryError.badInvite("配对码过期了。在 Mac 上重新运行 local-helper secretary pair。")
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

    enum CodingKeys: String, CodingKey {
        case protocols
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
    /// 不认识的类型：跳过。
    case unknown(seq: Int, type: String)

    public var seq: Int {
        switch self {
        case .conversation(let s, _), .message(let s, _), .turn(let s, _), .reminder(let s, _), .unknown(let s, _): s
        }
    }

    enum CodingKeys: String, CodingKey { case seq, type, conversation, message, turn, reminder }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let seq = try c.decode(Int.self, forKey: .seq)
        let type = try c.decode(String.self, forKey: .type)
        switch type {
        case "conversation": self = .conversation(seq: seq, try c.decode(Conversation.self, forKey: .conversation))
        case "message": self = .message(seq: seq, try c.decode(Message.self, forKey: .message))
        case "turn": self = .turn(seq: seq, try c.decode(Turn.self, forKey: .turn))
        case "reminder": self = .reminder(seq: seq, try c.decode(Reminder.self, forKey: .reminder))
        default: self = .unknown(seq: seq, type: type)
        }
    }
}

// MARK: - 请求

/// `POST /v1/messages` 的正文。断线后重发一定用同一个 `messageID`。
public struct SendRequest: Codable, Sendable, Hashable {
    public var conversationID: String
    public var messageID: String
    public var text: String
    /// 这台设备现在的时区（IANA 名字）：后台靠它换算“明天 9 点”这类说法。
    public var tz: String?

    public init(conversationID: String, messageID: String, text: String, tz: String? = nil) {
        self.conversationID = conversationID
        self.messageID = messageID
        self.text = text
        self.tz = tz
    }

    enum CodingKeys: String, CodingKey {
        case text, tz
        case conversationID = "conversation_id"
        case messageID = "message_id"
    }
}

/// `PATCH /v1/reminders/{id}` 的正文，三选一：标完成、推迟到某个时刻、取消。不能改文字。
public enum ReminderPatch: Encodable, Sendable, Hashable {
    case done
    case due(Int)
    case cancelled

    enum CodingKeys: String, CodingKey {
        case status
        case dueMs = "due_ms"
    }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .done: try c.encode(Reminder.Status.done, forKey: .status)
        case .due(let ms): try c.encode(ms, forKey: .dueMs)
        case .cancelled: try c.encode(Reminder.Status.cancelled, forKey: .status)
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
