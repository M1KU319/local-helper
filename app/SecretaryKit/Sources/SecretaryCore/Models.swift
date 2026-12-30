import Foundation

// 和 Mac 来往的几个对象。JSON 字段名照 docs/protocol.md 的“配对 App”；时间一律 UTC 毫秒（Int）。
// 不认识的字段跳过（Codable 默认如此）。

/// 任意 JSON：记录里的 `payload` 用它。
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

/// 二维码里那一行 JSON（接口第 2.1 节）。
public struct PairInvite: Codable, Sendable, Hashable {
    public var lhPair: Int
    public var url: String
    public var local: String
    public var code: String
    public var ohttpKeys: String
    public var expMs: Int

    enum CodingKeys: String, CodingKey {
        case url, local, code
        case lhPair = "lh_pair"
        case ohttpKeys = "ohttp_keys"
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

/// `POST /v1/hello` 的回答里 App 用到的。别的字段（以前的后台还带着推送公钥、有没有云端）一律不看。
public struct Hello: Codable, Sendable, Hashable {
    public var deviceID: String
    public var protocols: [Int]
    public var serverVersion: String
    public var serverTimeMs: Int
    /// Mac 现在在用的网关公钥（`application/ohttp-keys` 的 base64）。和存的不同就换。
    public var ohttpKeys: String?

    public init(deviceID: String, protocols: [Int], serverVersion: String, serverTimeMs: Int, ohttpKeys: String? = nil) {
        self.deviceID = deviceID
        self.protocols = protocols
        self.serverVersion = serverVersion
        self.serverTimeMs = serverTimeMs
        self.ohttpKeys = ohttpKeys
    }

    enum CodingKeys: String, CodingKey {
        case protocols
        case deviceID = "device_id"
        case serverVersion = "server_version"
        case serverTimeMs = "server_time_ms"
        case ohttpKeys = "ohttp_keys"
    }
}

public enum Clock {
    public static var nowMs: Int { Int(Date().timeIntervalSince1970 * 1000) }
}
