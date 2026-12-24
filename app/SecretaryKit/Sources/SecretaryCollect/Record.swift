import Foundation
import SecretaryCore

/// iPhone 上采的四类，每类一个来源（docs/protocol.md 第 4 节）。
public enum CollectCategory: String, CaseIterable, Codable, Sendable, Hashable, Identifiable {
    case health, location, motion, calendar
    /// 口述备忘：录音页录的，录音作为文件传。
    case voice

    public var id: String { rawValue }

    /// 记录里的 `source`。
    public var source: String { "iphone:\(rawValue)" }

    public var title: String {
        switch self {
        case .health: "健康"
        case .location: "位置"
        case .motion: "运动"
        case .calendar: "日历"
        case .voice: "口述备忘"
        }
    }
}

/// 一条记录（docs/protocol.md 第 3 节）。App 不做汇总、不做解释，来源给的字段原样放进 `payload`。
public struct CollectRecord: Codable, Sendable, Hashable {
    public var source: String
    public var kind: String
    /// 来源自己的编号。同一个 `(source, kind, ext_id)` 再送一次：内容没变，Mac 什么都不做；变了，追加一版。
    public var extID: String
    public var tEventMs: Int
    public var tEventEndMs: Int?
    public var tzOffsetMin: Int?
    /// App 读到它的时间。
    public var tCapturedMs: Int
    /// 来源那边删了：`true`。
    public var gone: Bool?
    public var payload: JSONValue
    /// 引用的文件（录音）：文件先传好，Mac 才收这条（接口 3.6、3.7）。
    public var blobs: [BlobRef]?

    public init(_ category: CollectCategory, kind: String, extID: String, tEventMs: Int, tEventEndMs: Int? = nil,
                tzOffsetMin: Int? = nil, tCapturedMs: Int, gone: Bool? = nil, payload: JSONValue, blobs: [BlobRef]? = nil) {
        source = category.source
        self.kind = kind
        self.extID = extID
        self.tEventMs = tEventMs
        self.tEventEndMs = tEventEndMs
        self.tzOffsetMin = tzOffsetMin
        self.tCapturedMs = tCapturedMs
        self.gone = gone
        self.payload = payload
        self.blobs = blobs
    }

    enum CodingKeys: String, CodingKey {
        case source, kind, gone, payload, blobs
        case extID = "ext_id"
        case tEventMs = "t_event_ms"
        case tEventEndMs = "t_event_end_ms"
        case tzOffsetMin = "tz_offset_min"
        case tCapturedMs = "t_captured_ms"
    }

    /// 一行 JSON：键排好序、不转义斜杠，同样的内容总是同样的字节。
    public func line() throws -> Data {
        try Self.encoder().encode(self)
    }

    static func encoder() -> JSONEncoder {
        let e = JSONEncoder()
        e.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return e
    }
}

/// 记录引用的一个文件（docs/protocol.md 第 3 节的 `blobs`）。
public struct BlobRef: Codable, Sendable, Hashable {
    public var sha256: String
    public var role: String
    public var mime: String
    public var name: String

    public init(sha256: String, role: String = "original", mime: String, name: String) {
        self.sha256 = sha256
        self.role = role
        self.mime = mime
        self.name = name
    }
}

/// 这一刻这个时区和 UTC 差几分钟。
func tzOffsetMin(atMs ms: Int, in tz: TimeZone) -> Int {
    tz.secondsFromGMT(for: Date(ms: ms)) / 60
}

extension Date {
    init(ms: Int) {
        self.init(timeIntervalSince1970: Double(ms) / 1000)
    }

    var ms: Int { Int((timeIntervalSince1970 * 1000).rounded()) }
}

/// 采集里会报给界面的错。
public enum CollectError: Error, Sendable, Hashable {
    /// 手机锁着：健康数据要解锁后才读得到（iOS 的规矩）。书签不动，解锁后接着读。
    case locked
    /// 录下来是 0 字节（录音器一开始就失败了）：不存、不传。
    case emptyRecording
    /// 发件箱里有这条录音的记录，清单里没有它：清单坏过、还没认回来（`Collector.recoverVoice`），或者删了、记录还没删掉。
    case notListed
    /// 系统说不出健康库的权限问过没有。
    case healthAuthUnknown
    /// 系统一个日历都没给：这一遍不扫，不当成日程都删了。
    case noCalendars

    public var message: String {
        switch self {
        case .locked: "手机锁着，健康数据要解锁后才读得到，解锁后接着读。"
        case .emptyRecording: "这段录音是空的（0 字节），没有存。"
        case .notListed: "发件箱里有一段录音，清单里没有它（清单坏过，或者刚删、还没清完），先不传。"
        case .healthAuthUnknown: "系统没说问没问过。"
        case .noCalendars: "系统一个日历都没给，这一遍没扫，下次再扫。"
        }
    }

    public static func message(_ error: any Error) -> String {
        (error as? CollectError)?.message ?? SecretaryError.message(error)
    }
}
