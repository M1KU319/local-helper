import AVFoundation
import CryptoKit
import Foundation
import SecretaryCore
import Synchronization

/// 一条口述备忘（录音页录的）。录音文件先传到 Mac，再送一条 `voice.memo` 记录（docs/protocol.md 第 4 节）；
/// Mac 收下记录才删手机上的文件，清单里留一行。旧版的清单里还存着转写的文字：原样留在那一行里（`text`），清不清由本人定。
public struct VoiceMemo: Codable, Sendable, Hashable, Identifiable {
    public enum State: String, Codable, Sendable {
        /// 还没被 Mac 收下：可以放、可以删。
        case pending
        /// 文件和记录都收下了：手机上的文件删了。
        case uploaded
        /// Mac 不收（格式不对、文件太大、传了两次指纹都对不上）：只隔离这一条，文件留着等人看，别的照送。
        case quarantined
    }

    /// 怎么停下的（记录的 `payload.stop`）。
    public enum Stop: String, Codable, Sendable {
        /// 按了停止。
        case user
        /// 被打断了（接了电话、Siri、闹钟）：这一段到此为止。打断结束后自动接着录的是新的一条（带 `continues`）。
        case interrupted
        /// 录满 4 小时，自动停下保存。
        case limit
        /// 录音器出错停了（磁盘满、媒体服务重启……）。
        case failed
        /// 没正常收尾（App 被划掉、崩了、被系统杀掉），下次打开 App 时找回来的。
        case recovered
    }

    /// 小写 UUID，也是记录的 `ext_id`、文件名。
    public var id: String
    public var startMs: Int
    public var endMs: Int
    public var durationS: Double
    public var tzOffsetMin: Int
    public var sha256: String
    public var size: Int
    /// Mac 已经收下的字节数（显示“传了多少”）。
    public var sentBytes = 0
    public var state = State.pending
    public var uploadedMs: Int?
    public var stop: Stop
    /// 没传上去的原因（Mac 不收、最近一次的错）：录音页上显示。
    public var problem: String?
    /// 被打断后自动接着录的：接的是哪一条（上一条的编号）。
    public var continues: String?

    /// 引用它的记录送出去过（回答可能丢了，Mac 可能已经收下）：手机上删掉时要送一条 `gone`。
    public var attempted = false
    /// 指纹对不上，从头重传过一次。
    public var hashRetried = false
    /// 他要删，还没删完（`Collector.deleteVoiceMemo` 的第一步就记下）：不再传、不能放，删完这一行才没。
    public var deleting: Bool?

    /// 旧版从 Mac 取来的转写文字，可能只剩这一份：读到什么就原样存回去，不解释、不显示、不送。删这一行才跟着没。
    private var text: JSONValue?

    /// 这一行里有旧版转写的文字：清到最近 `VoiceStore.keepUploaded` 条时不清它。只有状态、没有文字的不算；认不出的样子算有。
    var holdsOldText: Bool {
        if case .object(let old)? = text { return old["text"] != nil || old["segments"] != nil }
        return text != nil
    }

    /// 删它只删列表里这一行：已经传到 Mac 了（不是删到一半的）。确认框照这个写，删的时候照这个办。
    public var rowOnly: Bool { state == .uploaded && deleting != true }

    /// 在手机上等着传的。
    var waiting: Bool { state == .pending && deleting != true }

    public init(id: String, startMs: Int, endMs: Int, durationS: Double, tzOffsetMin: Int, sha256: String, size: Int,
                stop: Stop = .user, continues: String? = nil) {
        self.id = id
        self.startMs = startMs
        self.endMs = endMs
        self.durationS = durationS
        self.tzOffsetMin = tzOffsetMin
        self.sha256 = sha256
        self.size = size
        self.stop = stop
        self.continues = continues
    }

    /// 照它的记录认回来（清单坏过，`Collector.recoverVoice`）。记录里缺东西就认不出来。
    init?(_ r: CollectRecord, size: Int) {
        guard let end = r.tEventEndMs, let tz = r.tzOffsetMin, let sha = r.blobs?.first?.sha256,
              let duration = r.payload["duration_s"]?.number, let stop = r.payload["stop"]?.string.flatMap(Stop.init(rawValue:))
        else { return nil }
        self.init(id: r.extID, startMs: r.tEventMs, endMs: end, durationS: duration, tzOffsetMin: tz, sha256: sha, size: size,
                  stop: stop, continues: r.payload["continues"]?.string)
    }

    /// 录音是 ADTS 的 AAC（`.aac`）：一帧一帧自带帧头，录到一半被杀也读得出来（m4a 要停下时才写样本表，没收尾就整段读不了）。
    static let mime = "audio/aac"
    static let fileExtension = "aac"

    func record(capturedMs: Int) -> CollectRecord {
        var payload: [String: JSONValue] = ["duration_s": .number(durationS), "stop": .string(stop.rawValue)]
        if let continues { payload["continues"] = .string(continues) }
        return CollectRecord(.voice, kind: "voice.memo", extID: id, tEventMs: startMs, tEventEndMs: endMs, tzOffsetMin: tzOffsetMin,
                             tCapturedMs: capturedMs, payload: .object(payload),
                             blobs: [BlobRef(sha256: sha256, mime: Self.mime, name: "\(id).\(Self.fileExtension)")])
    }

    /// 列表里这一行的状态。找回的、接着上一段录的，前面标出来。还没配对（`paired` 为 false）的待传写“配对以后才传”。
    public func statusText(paired: Bool = true) -> String {
        guard deleting != true else { return "正在删" }
        let state = switch state {
        case .uploaded: "已传到 Mac"
        case .quarantined: "没传上去：\(problem ?? "Mac 不收")"
        case .pending where !paired: "配对以后才传 · \(Self.bytes(size))"
        case .pending where sentBytes > 0: "传了 \(Self.bytes(sentBytes)) / \(Self.bytes(size))"
        case .pending: "待传 · \(Self.bytes(size))"
        }
        let marks = (stop == .recovered ? ["上次没录完，已找回"] : []) + (continues != nil ? ["接着上一段"] : [])
        return (marks + [state]).joined(separator: " · ")
    }

    /// 删除确认框里的话：和删的时候实际做的一致（`Collector.deleteVoiceMemo`）。
    public var deletingText: String {
        guard deleting != true else { return "上次没删完，接着删。" }
        let what = switch state {
        case .uploaded: "这里删的只是列表里这一行。Mac 上的录音还在，要彻底删在 Mac 上做。"
        case .pending where attempted: "删了就不再传，手机上的也没了。这段可能已经到了 Mac：\(Self.retiring)Mac 上传到一半的文件一天后自己清掉。"
        case .pending: "删了就不再传，手机上的也没了。"
        case .quarantined where attempted: "Mac 没有收这段。删了就不再传，手机上的也没了。以前送的可能到过 Mac：\(Self.retiring)"
        case .quarantined: "Mac 没有收这段。删了就不再传，手机上的也没了。"
        }
        return what + (holdsOldText ? "这一行里还存着旧版转写的文字，可能只剩这一份，也会一起删掉。" : "")
    }

    /// 坏了的清单还放在旁边时（`CollectStatus.memosAside`），确认框里、删完以后都接着说这一句：不说手机上一点不剩。
    public static let asideText = "以前坏过的录音清单还放在旁边，不会整份删：里面认得出是这一段的一起去掉，认不出来的原样留着，"
        + "可能还有这一段的编号和旧版转写的文字。要清掉，在录音页最下面整份删。"

    /// 告诉 Mac“手机上删了”（记录里的 `gone`）能做到什么：只是不再列出来，不是彻底删。
    static let retiring = "会告诉 Mac 手机上删了，Mac 就不再列出它；到了 Mac 的原件还在，要彻底删在 Mac 上做。重新配对以前送的，Mac 不认这句话。"

    /// 确认框开着的时候这段传到了 Mac，照框里写的删了以后说的一句（`Collector.deleteVoiceMemo` 返回 true）。
    public static let retiredText = "这段刚才已经传到 Mac 了。手机上的删了；“手机上删了”这句话在发件箱里，送到以后 Mac 就不再列出它。"
        + "原件还在 Mac 上，要彻底删在 Mac 上做。"

    /// “41 KB”“2.4 MB”。
    public static func bytes(_ n: Int) -> String {
        n < 1_000_000 ? "\(max(1, n / 1000)) KB" : String(format: "%.1f MB", Double(n) / 1_000_000)
    }
}

/// 打开 App 时找回的结果：找回的编号、没找回的（文件名和原因）、上次删到一半这次还是没删完的（原因）。
public struct VoiceRecovery: Sendable, Hashable {
    public var found: [String] = []
    public var failed: [String] = []
    public var undeleted: [String] = []
}

/// 一组录音的编号，界面和采集两边都能马上看、马上改。
public final class MemoIDs: Sendable {
    private let ids = Mutex<Set<String>>([])

    public func insert(_ id: String) {
        ids.withLock { _ = $0.insert(id) }
    }

    public func remove(_ id: String) {
        ids.withLock { _ = $0.remove(id) }
    }

    public func contains(_ id: String) -> Bool {
        ids.withLock { $0.contains(id) }
    }
}

/// 录音文件和清单：`voice/<编号>.aac`、`voice/memos.json`。和发件箱同样的保护级别（开机后解锁过一次即可读写，
/// 锁屏时也录得下、传得出），在 App 的数据目录里，不进 iCloud 备份。
public struct VoiceStore: Sendable {
    public let directory: URL
    /// 录音器正在写的。打开 App 时的找回跳过它们：不把正在录的文件当成上次留下的。
    /// 开始录一段之前登记，这一段存进清单（`addVoiceMemo`）时去掉。
    public let writing = MemoIDs()
    var listURL: URL { directory.appending(path: "memos.json") }
    /// 清单里最多留几条已经传到 Mac 的；有旧版转写文字的另外留着（`VoiceMemo.holdsOldText`）。
    static let keepUploaded = 50

    public init(root: URL) throws {
        directory = root.appending(path: "voice", directoryHint: .isDirectory)
        try Outbox.makeDirectory(directory)
    }

    public func fileURL(_ id: String) -> URL {
        directory.appending(path: "\(id).\(VoiceMemo.fileExtension)")
    }

    /// 录音器写的文件：录完改名成 `<编号>.aac`。没改名的就是没正常收尾的，下次打开 App 时找回。
    public func recordingURL(_ id: String) -> URL {
        directory.appending(path: "recording-\(id).\(VoiceMemo.fileExtension)")
    }

    /// 目录里的录音文件：编号 → 文件（`recording-` 开头的是没收尾的）。
    func audioFiles() throws -> [(id: String, url: URL, unfinished: Bool)] {
        try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == VoiceMemo.fileExtension }
            .map { url in
                let name = url.deletingPathExtension().lastPathComponent
                return name.hasPrefix("recording-") ? (String(name.dropFirst(10)), url, true) : (name, url, false)
            }
    }

    /// 文件里读出来的时长（秒）：ADTS 一帧一帧数，没收尾的也读得出；读不出是 0。
    static func duration(_ url: URL) -> Double {
        guard let file = try? AVAudioFile(forReading: url) else { return 0 }
        return Double(file.length) / file.fileFormat.sampleRate
    }

    /// 坏了放在旁边的清单，几份都整份删掉。里面可能有别的录音只剩这一份的旧文字：只在你点了、又确认过的时候调。录音文件不在里面。
    func dropBroken() throws { try JSONFile.remove(JSONFile.brokenCopies(listURL)) }

    func save(_ memos: [VoiceMemo]) throws {
        try JSONEncoder().encode(memos).write(to: listURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    static func sha256(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// 边读边算 SHA-256（不把整个文件读进内存）。
    static func fingerprint(_ url: URL) throws -> (sha256: String, size: Int) {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256(), size = 0
        while let data = try handle.read(upToCount: 1 << 20), !data.isEmpty {
            hasher.update(data: data)
            size += data.count
        }
        return (hasher.finalize().map { String(format: "%02x", $0) }.joined(), size)
    }

    func read(_ id: String, offset: Int, count: Int) throws -> Data {
        let handle = try FileHandle(forReadingFrom: fileURL(id))
        defer { try? handle.close() }
        try handle.seek(toOffset: UInt64(offset))
        return try handle.read(upToCount: count) ?? Data()
    }
}

/// 麦克风的权限。真的是 iPhone 上的 `AVAudioApplication`，测试用 `FakeMicrophone`。
public protocol MicrophoneSource: Sendable {
    func authorization() async -> CollectAuth
    /// 第一次点录音时系统会问。返回给没给。
    func requestAuthorization() async -> Bool
}
