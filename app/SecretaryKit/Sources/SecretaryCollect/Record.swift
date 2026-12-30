import Foundation
import SecretaryCore

/// 这个 App 记的三类（docs/protocol.md 第 4 节）。别的一律不记、不送。
public enum CollectCategory: String, CaseIterable, Codable, Sendable, Hashable, Identifiable {
    /// 到访：你打开了开关才记。
    case location
    /// 口述备忘：录音页录的，录音作为文件传。
    case voice
    /// 你亲手写的记录和更正。
    case manual

    public var id: String { rawValue }

    /// 记录里的 `source`。手写的在 Mac 上是 `mac:manual`，另外两类只有 iPhone 有。
    public func source(on platform: CollectPlatform = .iphone) -> String {
        "\(self == .manual ? platform.rawValue : CollectPlatform.iphone.rawValue):\(rawValue)"
    }

    public var title: String {
        switch self {
        case .location: "到访"
        case .voice: "口述备忘"
        case .manual: "手写"
        }
    }
}

/// 在哪种设备上写的。
public enum CollectPlatform: String, Sendable, Hashable {
    case iphone, mac

    public static var current: CollectPlatform {
        #if os(macOS)
        .mac
        #else
        .iphone
        #endif
    }
}

/// 一条记录（docs/protocol.md 第 3 节）。App 不做汇总、不做解释，看到的、你写的原样放进 `payload`。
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

    /// 能离开这台设备的只有这几种；旧版攒下的别的种类永远不送（`Outbox.retire`，送的那一步再查一遍）。
    public var isAllowed: Bool {
        switch (source, kind) {
        case ("iphone:location", "location.visit"), ("iphone:voice", "voice.memo"),
             ("iphone:manual", "owner.note"), ("iphone:manual", "owner.correction"),
             ("mac:manual", "owner.note"), ("mac:manual", "owner.correction"): true
        default: false
        }
    }

    public init(_ category: CollectCategory, on platform: CollectPlatform = .iphone, kind: String, extID: String, tEventMs: Int, tEventEndMs: Int? = nil,
                tzOffsetMin: Int? = nil, tCapturedMs: Int, gone: Bool? = nil, payload: JSONValue, blobs: [BlobRef]? = nil) {
        source = category.source(on: platform)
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
    /// 录下来是 0 字节（录音器一开始就失败了）：不存、不传。
    case emptyRecording
    /// 发件箱里有这条录音的记录，清单里没有它：清单坏过、还没认回来（`Collector.recoverVoice`），或者删了、记录还没删掉。
    case notListed
    /// 手写的不合规矩：空的、太长……原因直接给人看。
    case badNote(String)
    /// 发件箱里有旧版的记录，挪不到一边去：不送，下次再挪。
    case retiredStuck
    /// Mac 的回执对不上送去的条数：说不准收没收下，不算送到，也不算拒收（`Collector.deliver`）。
    case badReceipt
    /// Mac 收下了，这台设备上没记下来（原因）：不是没送到，不用再写一条、再录一遍。
    case sentNotNoted(String)
    /// 在 Mac 上彻底删过的，这台设备上的还没删干净（原因）：编号记着，不再送、不再列出来，下次接着删。
    case eraseStuck(String)
    /// 旧版的 `cache.json` 在，这时读不了（原因）：不知道哪些录音在 Mac 上删过，录音都先不找回、不送（`Collector.eraseOld`）。
    case oldUnread(String)
    /// 同上，读得到、内容坏了，或者旁边还有旧版改了名的那份（`cache.broken.json`）：再试也没用，要人来核对、来换。
    case oldBroken

    public var message: String {
        switch self {
        case .emptyRecording: "这段录音是空的（0 字节），没有存。"
        case .notListed: "发件箱里有一段录音，清单里没有它（清单坏过，或者刚删、还没清完），先不传。"
        case .badNote(let why): why
        case .retiredStuck: "旧版留下的记录挪不到一边去，没有送，下次再挪。"
        case .badReceipt: "Mac 的回执和送去的条数对不上，说不准收没收下，都留在这台设备上，下次再送。"
        case .sentNotNoted(let why): "有一条已经送到 Mac，这台设备上没记下来，下次再对一遍，Mac 上不会多出一条：\(why)"
        case .eraseStuck(let why): "你在 Mac 上删过的，这台设备上还没删干净，下次接着删：\(why)"
        case .oldUnread(let why): "旧版留下的 cache.json 这时读不了，不知道哪些录音你在 Mac 上删过。录音都没动，先不传，读得了再接着传；"
            + "没收尾的要关掉 App 重开才找回。原因：\(why)"
        case .oldBroken: "旧版留下的 cache.json 坏了，或者旁边还有以前坏过、改了名的 cache.broken.json（名字里也可能带编号），"
            + "认不出哪些录音你在 Mac 上删过。录音都没动，先不传，没收尾的也先不找回。App 修不了，等着也不会好："
            + "先把 App 数据目录里坏的那份私下存好，核对出删过哪些，换上完好的 cache.json，把改了名的移到别处留着，再关掉 App 重开。"
            + "别靠删掉它来接着传。核对好以前也别删 App，录音只在这台设备上。"
        }
    }

    public static func message(_ error: any Error) -> String {
        (error as? CollectError)?.message ?? SecretaryError.message(error)
    }
}
