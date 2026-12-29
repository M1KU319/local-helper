import Foundation

/// 回答前的三个阶段。
public enum Stage: String, Codable, Sendable, Hashable, CaseIterable {
    /// local：这一轮只在 Mac 上答，不发云端。没配云端的 key 时每一轮都是；配了的，问题和资料里有你本人的私事、你还没定发不发（或定了不发）时是。
    case search, pseudonymize, cloud, local

    public var label: String {
        switch self {
        case .search: "查资料"
        case .pseudonymize: "换代号"
        case .cloud: "云端回答"
        case .local: "只在本机答"
        }
    }

    /// 走到这一步时的几步：最后一步是云端回答或只在本机答。`cloud`：Mac 上配没配云端；没配的查完资料就在本机答，不换代号。
    public func steps(cloud: Bool) -> [Stage] {
        if !cloud, self == .search || self == .local { return [.search, .local] }
        return [.search, .pseudonymize, self == .local ? .local : .cloud]
    }
}

/// `POST /v1/messages` 和 `…/turns/{turn}/events` 流里的一行（接口第 3.3 节）。
public struct TurnEvent: Decodable, Sendable, Hashable {
    /// 这一轮里的事件号，从 0 起；`ping` 没有。
    public var n: Int?
    public var kind: Kind

    public enum Kind: Sendable, Hashable {
        /// 第一件事：后台收下了，定了轮次。`conversation` 只在新建对话时有。
        case accepted(turn: Int, message: Message, conversation: Conversation?)
        case stage(Stage, tMs: Int)
        /// 回答的一段，已换回真名。
        case delta(String)
        /// 最后一件事。回答全文以这里的 `message` 为准。
        case done(TurnDone)
        /// 出错，之后流结束。
        case error(code: String, detail: String)
        case ping
        /// 不认识的类型：跳过。
        case unknown(String)

        /// 这一轮到此结束（之后流也结束）。
        public var ends: Bool {
            switch self {
            case .done, .error: true
            default: false
            }
        }
    }

    public init(n: Int?, kind: Kind) {
        self.n = n
        self.kind = kind
    }

    enum CodingKeys: String, CodingKey {
        case n, type, turn, message, conversation, stage, text, error, detail, outgoing
        case tMs = "t_ms"
        case tookMs = "took_ms"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        n = try c.decodeIfPresent(Int.self, forKey: .n)
        let type = try c.decode(String.self, forKey: .type)
        switch type {
        case "accepted":
            kind = .accepted(turn: try c.decode(Int.self, forKey: .turn),
                             message: try c.decode(Message.self, forKey: .message),
                             conversation: try c.decodeIfPresent(Conversation.self, forKey: .conversation))
        case "stage":
            let raw = try c.decode(String.self, forKey: .stage)
            if let stage = Stage(rawValue: raw) {
                kind = .stage(stage, tMs: try c.decode(Int.self, forKey: .tMs))
            } else {
                kind = .unknown("stage:\(raw)")
            }
        case "delta":
            kind = .delta(try c.decode(String.self, forKey: .text))
        case "done":
            kind = .done(TurnDone(turn: try c.decode(Turn.self, forKey: .turn),
                                  message: try c.decode(Message.self, forKey: .message),
                                  outgoing: try c.decodeIfPresent(Outgoing.self, forKey: .outgoing),
                                  tookMs: try c.decode([String: Int].self, forKey: .tookMs)))
        case "error":
            kind = .error(code: try c.decode(String.self, forKey: .error),
                          detail: try c.decode(String.self, forKey: .detail))
        case "ping":
            kind = .ping
        default:
            kind = .unknown(type)
        }
    }

    /// 读 NDJSON 的一行。
    public init(line: Data) throws {
        self = try JSONDecoder().decode(TurnEvent.self, from: line)
    }
}

public struct TurnDone: Sendable, Hashable {
    public var turn: Turn
    /// 完整的回答，换掉边收边拼的文字。
    public var message: Message
    /// 这一轮发给云端的原文，逐字。只在本机答的轮次是 nil。
    public var outgoing: Outgoing?
    public var tookMs: [String: Int]
}

/// 流里 `error` 的代号（接口第 3.3 节）怎么说给人听。
public enum TurnErrorText {
    public static func label(_ code: String) -> String {
        switch code {
        case "local_model": "本地模型出错"
        case "access_denied": "没有获准用本地模型"
        case "cloud": "云端出错"
        case "cancelled": "已停止"
        case "interrupted": "Mac 上的入口中途重启了"
        case "internal": "Mac 上的入口出错"
        case "erased": "已在 Mac 上彻底删了"
        case "material_erased": "用到的资料刚在 Mac 上彻底删了"
        default: code
        }
    }

    /// 一轮失败时怎么说：哪一头出的错（`error_code`）加上总账里那句（`error`）。
    public static func turnError(_ turn: Turn) -> String {
        switch (turn.errorCode, turn.error) {
        case (_, "cancelled"?), ("cancelled"?, _): "已停止"
        case (_, "interrupted"?), ("interrupted"?, _): "Mac 上的入口中途重启了，这一轮没答完"
        case let ("material_erased"?, error?): error        // 这一句本来就是写给你看的
        case let (code?, error?): "\(label(code))：\(error)"
        case let (nil, error?): error
        case let (code?, nil): label(code)
        case (nil, nil): "没有说原因"
        }
    }
}
