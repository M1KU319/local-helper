import Foundation
import SecretaryCore

/// 你亲手写的一条：一条记录（`owner.note`），或者对以前某一条的更正（`owner.correction`）。
/// 写下就定了，不能改；写错了再写一条更正，两条都留着。App 不补、不猜、不解释里面说的是谁、是什么。
public struct ManualNote: Codable, Sendable, Hashable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case note = "owner.note"
        case correction = "owner.correction"
    }

    public enum State: String, Codable, Sendable {
        /// 还没被 Mac 收下。
        case pending
        case uploaded
        /// Mac 不收：只隔离这一条，留着等人看，别的照送。
        case quarantined
    }

    /// 小写 UUID，也是记录的 `ext_id`。
    public var id: String
    public var kind: Kind
    public var text: String
    /// 你给它贴的一个标签，原样记下：不打开、不查它指的是什么。只有记录有。
    public var ref: String?
    /// 更正的是哪一条（那一条的 `id`）。只有更正有。
    public var target: String?
    public var writtenMs: Int
    public var tzOffsetMin: Int
    public var state = State.pending
    public var uploadedMs: Int?
    /// 送出去过、没等到 Mac 明确说不收（回答可能丢了，Mac 可能已经收下）。
    public var attempted = false
    /// 送它的是哪台设备（配对时 Mac 给的编号）。换了一次配对，Mac 就不认它是这台设备送的了：不能再更正它。
    /// 几次送的不是同一台、又没等到回答的，说不准是哪台，空着：不猜。
    public var device: String?
    /// 更正才有：它更正的那一条从列表里去掉了，那一条是哪台设备送的。空着是说不准。
    public var targetDevice: String?
    /// 没送成的原因（Mac 不收）。
    public var problem: String?
    /// 你要删，还没删完：不再送，删完这一行才没。
    public var deleting: Bool?

    public static let maxText = 16_384, maxRef = 256

    init(id: String = UUID().uuidString.lowercased(), kind: Kind, text: String, ref: String? = nil, target: String? = nil,
         writtenMs: Int, tzOffsetMin: Int) {
        self.id = id
        self.kind = kind
        self.text = text
        self.ref = ref
        self.target = target
        self.writtenMs = writtenMs
        self.tzOffsetMin = tzOffsetMin
    }

    /// 认是哪一条：种类和编号都要对上。Mac 照来源、种类、编号三样认，一条记录和一条更正可以是同一个编号；只比编号会动到另一条。
    /// 来源不用放进来：一台设备上的手写只有一个来源，别的来源的记录认不成（`init?(_:on:)`）。
    package struct Key: Hashable, Sendable {
        var kind: Kind
        var id: String

        init(kind: Kind, id: String) {
            self.kind = kind
            self.id = id
        }

        /// 这条记录说的是哪一条；不是手写的、来源不是这台设备的，是 nil。
        init?(_ r: CollectRecord, on platform: CollectPlatform) {
            guard r.source == CollectCategory.manual.source(on: platform), let kind = Kind(rawValue: r.kind) else { return nil }
            self.init(kind: kind, id: r.extID)
        }
    }

    package var key: Key { Key(kind: kind, id: id) }

    /// 更正的是哪一条：一定是一条记录，不会是编号碰巧一样的更正。
    package var targetKey: Key? { kind == .correction ? target.map { Key(kind: .note, id: $0) } : nil }

    /// 照它的记录认回来（清单坏过）。来源不是这台设备的不认。
    init?(_ r: CollectRecord, on platform: CollectPlatform) {
        guard let key = Key(r, on: platform), let text = r.payload["text"]?.string else { return nil }
        self.init(id: key.id, kind: key.kind, text: text, ref: r.payload["ref"]?.string, target: r.payload["target"]?.string,
                  writtenMs: r.tEventMs, tzOffsetMin: r.tzOffsetMin ?? 0)
        attempted = true  // 从队列认回来，无论先送还是先修复清单，都无法断言从未送达。
    }

    func record(on platform: CollectPlatform, capturedMs: Int) -> CollectRecord {
        var payload: [String: JSONValue] = ["text": .string(text)]
        if let ref { payload["ref"] = .string(ref) }
        if let target { payload["target"] = .string(target) }
        return CollectRecord(.manual, on: platform, kind: kind.rawValue, extID: id, tEventMs: writtenMs, tzOffsetMin: tzOffsetMin,
                             tCapturedMs: capturedMs, payload: .object(payload))
    }

    /// 这样写行不行；不行是原因，nil 是行。长度照 Mac 那边数的 Unicode 码位算（和界面上看到的字数可能不一样）。
    public static func problem(text: String, ref: String? = nil) -> String? {
        if isBlank(text) { return "还没写字。" }
        let count = text.unicodeScalars.count
        if count > maxText { return "太长了：\(count) 个字，最多 \(maxText) 个。" }
        if let ref, ref.unicodeScalars.count > maxRef { return "标签太长了：最多 \(maxRef) 个字。" }
        if (text + (ref ?? "")).unicodeScalars.contains("\0") { return "里面有 Mac 存不了的空字符（\\0），去掉再存。" }
        return nil
    }

    static func isBlank(_ text: String) -> Bool {
        text.unicodeScalars.allSatisfy { $0.properties.isWhitespace || (0x1C...0x1F).contains($0.value) }
    }

    /// 能不能更正它：是一条记录，Mac 收了（或者等着送）、而且是现在这次配对送的。`device`：现在的设备编号，没配对是 nil。
    public func canCorrect(on device: String?) -> Bool {
        guard kind == .note, deleting != true else { return false }
        return switch state {
        case .pending: true
        case .uploaded: device != nil && self.device == device
        case .quarantined: false
        }
    }

    /// 列表里这一行的状态。
    public func statusText(paired: Bool) -> String {
        guard deleting != true else { return "正在删" }
        return switch state {
        case .uploaded: "已送到 Mac"
        case .quarantined: "没送上去：\(problem ?? "Mac 不收")"
        case .pending: paired ? "等着送" : "配对以后才送"
        }
    }

    /// Mac 上有它，或者可能有。
    var reached: Bool { state == .uploaded || attempted }
}

/// 删一条手写的会动到什么。确认框照它写（`text`），删的时候也照它做（`Collector.deleteNote`）：
/// 框开着的时候变了（送到了、又写了更正），就和点开时的不一样，要拿新的再问一遍。
public struct NoteRemoval: Sendable, Hashable {
    /// 这一条到没到过 Mac。
    public enum Reach: Sendable, Hashable {
        /// Mac 收下过。
        case onMac
        /// 送出去过，没等到回答：说不准。
        case maybe
        /// 一次都没有送到。
        case never
    }

    /// 要删的那一条：点的是哪一行就是哪一条，种类和编号都要对上。
    package let key: ManualNote.Key
    public let reach: Reach
    /// Mac 说过不收它。
    public let refused: Bool
    /// 跟着一起删的更正：它更正的那一条肯定没到过 Mac，更正送去也不收。
    public let dropped: Set<String>
    /// 更正它的、还没送到的，留着接着送的有几条。
    public let kept: Int

    /// 照清单现在的样子算；清单里没有这一条是 nil。
    package init?(_ key: ManualNote.Key, in notes: [ManualNote]) {
        guard let note = notes.first(where: { $0.key == key }) else { return nil }
        let corrections = notes.filter { $0.targetKey == key && $0.state != .uploaded && $0.deleting != true }
        // 自己送出去过的更正不跟着删：它可能到了 Mac。
        let along = note.reached ? [] : corrections.filter { !$0.attempted }.map(\.id)
        self.key = key
        reach = note.state == .uploaded ? .onMac : note.attempted ? .maybe : .never
        refused = note.state == .quarantined
        dropped = Set(along)
        kept = corrections.filter { $0.state == .pending && !along.contains($0.id) }.count
    }

    /// 只凭编号找，单元测试用，界面上用不到：没有这个编号，或者记录和更正都是这个编号、分不清的，是 nil。
    init?(_ id: String, in notes: [ManualNote]) {
        let same = notes.filter { $0.id == id }
        guard same.count == 1 else { return nil }
        self.init(same[0].key, in: notes)
    }

    /// 确认框里的话。
    public var text: String {
        let fate = switch reach {
        case .onMac: "这里删的只是列表里这一行。Mac 上的还在，要彻底删在 Mac 上做。"
        case .maybe where refused: "Mac 这次没有收它，可是以前送的那次说不准到没到：它可能已经到了 Mac，要彻底删在 Mac 上做。"
        case .maybe: "删了就不再送。它可能已经到了 Mac，要彻底删在 Mac 上做。"
        case .never where refused: "Mac 没有收它，删了就没有了。"
        case .never: "它还没送到 Mac，删了就没有了。"
        }
        return fate + (dropped.isEmpty ? "" : "更正它的 \(dropped.count) 条也没送到，跟着一起删。")
            + (kept == 0 ? "" : "更正它的 \(kept) 条留着，照样送。")
    }

    /// 确认框里那个按钮。
    public var button: String {
        reach == .onMac ? "只删这一行" : dropped.isEmpty ? "删掉" : "连更正一起删"
    }
}
