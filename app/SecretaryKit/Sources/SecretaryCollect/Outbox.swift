import Foundation

/// 发件箱（docs/protocol.md 第 2 节的四条规矩）：读到的记录先写成手机上的文件，再挪书签；
/// Mac 回答收下之前不删。一个文件一组记录（一行一条 JSON），文件名 `<序号>-<类>-<条数>.jsonl`，按序号送。
///
/// 放在 App 自己的数据目录里（和对话缓存同一处，不进 iCloud 备份）。文件的保护级别是
/// “开机后解锁过一次即可读写”：锁屏时被系统叫醒（定位、健康数据、后台任务）也写得进、读得出。
public struct Outbox: Sendable {
    public struct Entry: Sendable, Hashable {
        public let url: URL
        public let seq: Int
        public let category: CollectCategory
        /// 几条记录。
        public let count: Int
        /// 文件多少字节。
        public let bytes: Int
    }

    /// 一个文件最多这么大，好几个文件合成一批送。
    static let maxEntryBytes = 512 * 1024
    static let protection = FileProtectionType.completeUntilFirstUserAuthentication

    public let directory: URL
    /// Mac 拒收（422）的放这里，等人看。
    public let quarantineDirectory: URL

    /// `root`：App 的数据目录（`FileStore.directory`）。
    public init(root: URL) throws {
        directory = root.appending(path: "outbox", directoryHint: .isDirectory)
        quarantineDirectory = root.appending(path: "outbox-quarantine", directoryHint: .isDirectory)
        for dir in [directory, quarantineDirectory] {
            try Self.makeDirectory(dir)
        }
    }

    static func makeDirectory(_ url: URL) throws {
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true,
                                                attributes: [.protectionKey: protection])
    }

    /// 写进发件箱。超过一个文件的大小就分几个文件。返回写了几条。
    @discardableResult
    public func add(_ records: [CollectRecord], _ category: CollectCategory) throws -> Int {
        // 序号只往上走，删掉的号也不再用：正在送的那一批的文件名不会被新写的文件占掉（送完删它时删错）。
        var seq = try max(lastSeq(), (entries(in: directory) + entries(in: quarantineDirectory)).map(\.seq).max() ?? 0) + 1
        var chunk = Data(), n = 0
        func flush() throws {
            // 先记下序号、再写条目：崩在两步之间只是跳过一个号，号不会重用。
            try Data(String(seq).utf8).write(to: seqURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            let name = String(format: "%012d-%@-%d.jsonl", seq, category.rawValue, n)
            try chunk.write(to: directory.appending(path: name),
                            options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            seq += 1
            chunk = Data()
            n = 0
        }
        for record in records {
            let line = try record.line() + Data([0x0A])
            if n > 0, chunk.count + line.count > Self.maxEntryBytes { try flush() }
            chunk += line
            n += 1
        }
        if n > 0 { try flush() }
        return records.count
    }

    /// 用过的最大序号（`outbox/seq`）。
    var seqURL: URL { directory.appending(path: "seq") }

    func lastSeq() throws -> Int {
        guard FileManager.default.fileExists(atPath: seqURL.path) else { return 0 }
        return Int(String(decoding: try Data(contentsOf: seqURL), as: UTF8.self))!
    }

    /// 等着送的，按序号排。
    public func entries() throws -> [Entry] {
        try entries(in: directory)
    }

    /// 隔离区里的。
    public func quarantined() throws -> [Entry] {
        try entries(in: quarantineDirectory)
    }

    private func entries(in dir: URL) throws -> [Entry] {
        try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.fileSizeKey])
            .compactMap { url -> Entry? in
                let parts = url.deletingPathExtension().lastPathComponent.split(separator: "-")
                guard url.pathExtension == "jsonl", parts.count == 3, let seq = Int(parts[0]),
                      let category = CollectCategory(rawValue: String(parts[1])), let count = Int(parts[2]) else { return nil }
                let bytes = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize!
                return Entry(url: url, seq: seq, category: category, count: count, bytes: bytes)
            }
            .sorted { $0.seq < $1.seq }
    }

    /// 一个文件里的记录，一条一个 JSON 对象的原文。
    public func records(in entry: Entry) throws -> [Data] {
        try Data(contentsOf: entry.url).split(separator: 0x0A).map { Data($0) }
    }

    /// Mac 收下了：删掉。已经不在的跳过（传的时候录音在手机上删了，它的记录先删掉了）。
    public func remove(_ entries: [Entry]) throws {
        for e in entries where FileManager.default.fileExists(atPath: e.url.path) { try FileManager.default.removeItem(at: e.url) }
    }

    /// Mac 拒收：挪到隔离区。
    public func quarantine(_ entries: [Entry]) throws {
        for e in entries {
            try FileManager.default.moveItem(at: e.url, to: quarantineDirectory.appending(path: e.url.lastPathComponent))
        }
    }
}
