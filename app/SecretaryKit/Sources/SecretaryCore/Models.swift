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

    enum CodingKeys: String, CodingKey {
        case id, seq, role, proactive, text, turn
        case conversationID = "conversation_id"
        case createdMs = "created_ms"
        case deviceID = "device_id"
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
    public var startedMs: Int
    public var endedMs: Int?
    public var model: String?

    public var key: TurnKey { TurnKey(conversationID: conversationID, turn: turn) }

    enum CodingKeys: String, CodingKey {
        case turn, status, error, model
        case conversationID = "conversation_id"
        case questionMessageID = "question_message_id"
        case answerMessageID = "answer_message_id"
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

    enum CodingKeys: String, CodingKey {
        case id, text, tz, status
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

    enum CodingKeys: String, CodingKey {
        case status, question, answer, outgoing, codes, caught, usage, error
        case answerRaw = "answer_raw"
        case tookMs = "took_ms"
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

/// 配对好以后本机记下的。钥匙不在这里：真实现放钥匙串和 Secure Enclave。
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

/// 二维码里那一行 JSON（接口第 2.1 节）。
public struct PairInvite: Codable, Sendable, Hashable {
    public struct PushKey: Codable, Sendable, Hashable {
        public var k: Int
        public var pub: String
    }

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

    enum CodingKeys: String, CodingKey {
        case protocols
        case deviceID = "device_id"
        case serverVersion = "server_version"
        case serverTimeMs = "server_time_ms"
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

    enum CodingKeys: String, CodingKey {
        case text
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
