import CryptoKit
import Foundation
import SecretaryCore

/// 一条口述备忘（录音页录的）。录音文件先传到 Mac，再送一条 `voice.memo` 记录（docs/protocol.md 第 4 节）；
/// Mac 收下记录才删手机上的文件，清单里留一行。
public struct VoiceMemo: Codable, Sendable, Hashable, Identifiable {
    public enum State: String, Codable, Sendable {
        /// 还没被 Mac 收下：可以放、可以删。
        case pending
        /// 文件和记录都收下了：手机上的文件删了。
        case uploaded
        /// Mac 不收（文件太大、传了两次指纹都对不上）：文件和记录留在隔离区，等人看。
        case quarantined
    }

    /// 怎么停下的。
    public enum Stop: String, Codable, Sendable {
        /// 录满 4 小时，自动停下保存。
        case limit
        /// 来电之类的打断：停下，保存已录的部分。
        case interrupted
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
    public var stop: Stop?
    /// 引用它的记录送出去过（回答可能丢了，Mac 可能已经收下）：手机上删掉时要送一条 `gone`。
    public var attempted = false
    /// 指纹对不上，从头重传过一次。
    public var hashRetried = false

    public init(id: String, startMs: Int, endMs: Int, durationS: Double, tzOffsetMin: Int, sha256: String, size: Int,
                stop: Stop? = nil) {
        self.id = id
        self.startMs = startMs
        self.endMs = endMs
        self.durationS = durationS
        self.tzOffsetMin = tzOffsetMin
        self.sha256 = sha256
        self.size = size
        self.stop = stop
    }

    static let mime = "audio/mp4"

    func record(capturedMs: Int) -> CollectRecord {
        CollectRecord(.voice, kind: "voice.memo", extID: id, tEventMs: startMs, tEventEndMs: endMs, tzOffsetMin: tzOffsetMin,
                      tCapturedMs: capturedMs, payload: ["duration_s": .number(durationS)],
                      blobs: [BlobRef(sha256: sha256, mime: Self.mime, name: "\(id).m4a")])
    }
}

/// 录音文件和清单：`voice/<编号>.m4a`、`voice/memos.json`。和发件箱同样的保护级别（开机后解锁过一次即可读写，
/// 锁屏时也录得下、传得出），在 App 的数据目录里，不进 iCloud 备份。
public struct VoiceStore: Sendable {
    public let directory: URL
    var listURL: URL { directory.appending(path: "memos.json") }
    /// 清单里最多留几条已经传到 Mac 的。
    static let keepUploaded = 50

    public init(root: URL) throws {
        directory = root.appending(path: "voice", directoryHint: .isDirectory)
        try Outbox.makeDirectory(directory)
    }

    public func fileURL(_ id: String) -> URL {
        directory.appending(path: "\(id).m4a")
    }

    /// 录音器写的临时文件：录完改名成 `<编号>.m4a`。
    public func recordingURL(_ id: String) -> URL {
        directory.appending(path: "recording-\(id).m4a")
    }

    func load() throws -> [VoiceMemo] {
        try Collector.load([VoiceMemo].self, from: listURL) ?? []
    }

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
