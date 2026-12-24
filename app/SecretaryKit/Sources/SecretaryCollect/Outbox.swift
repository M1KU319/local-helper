import Foundation

/// 发件箱（docs/protocol.md 第 2 节的四条规矩）：读到的记录先写成手机上的文件，再挪书签；
/// Mac 回答收下之前不删。一个文件一组记录（一行一条 JSON），文件名 `<序号>-<类>-<条数>-<UUID>.jsonl`：
/// 序号只管先后，名字靠 UUID 不会撞（正在送的那一批送完删的时候，删不到后来写的）。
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
        let id: String
        var name: String { url.lastPathComponent }
    }

    /// 一个文件最多这么大，好几个文件合成一批送。
    static let maxEntryBytes = 512 * 1024
    static let protection = FileProtectionType.completeUntilFirstUserAuthentication

    public let directory: URL
    /// Mac 收不了的、太大又切不开的放这里，等人看。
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

    /// 写进发件箱。超过一个文件的大小就分几个文件。
    public func add(_ records: [CollectRecord], _ category: CollectCategory) throws {
        var seq = try nextSeq()
        var lines: [Data] = [], bytes = 0
        for record in records {
            let line = try record.line()
            if !lines.isEmpty, bytes + line.count + 1 > Self.maxEntryBytes {
                try write(lines, seq, category, to: directory)
                seq += 1
                (lines, bytes) = ([], 0)
            }
            lines.append(line)
            bytes += line.count + 1
        }
        if !lines.isEmpty { try write(lines, seq, category, to: directory) }
    }

    /// 不进发件箱，直接放进隔离区（太大、切不开的一条，转不了的样本）。`id`：这个编号的已经放过就不再放（中途被杀重读出来的）。
    func setAside(_ record: CollectRecord, _ category: CollectCategory, id: String = UUID().uuidString.lowercased()) throws {
        guard try !quarantined().contains(where: { $0.id == id }) else { return }
        try write([record.line()], nextSeq(), category, id: id, to: quarantineDirectory)
    }

    private func nextSeq() throws -> Int {
        try (entries(in: directory) + entries(in: quarantineDirectory)).map(\.seq).max().map { $0 + 1 } ?? 1
    }

    @discardableResult
    private func write(_ lines: [Data], _ seq: Int, _ category: CollectCategory, id: String = UUID().uuidString.lowercased(),
                       to dir: URL) throws -> URL {
        let url = dir.appending(path: String(format: "%012d-%@-%d-%@.jsonl", seq, category.rawValue, lines.count, id))
        try lines.reduce(into: Data()) { $0 += $1 + Data([0x0A]) }
            .write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        return url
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
                let parts = url.deletingPathExtension().lastPathComponent.split(separator: "-", maxSplits: 3)
                guard url.pathExtension == "jsonl", parts.count == 4, let seq = Int(parts[0]),
                      let category = CollectCategory(rawValue: String(parts[1])), let count = Int(parts[2]) else { return nil }
                let bytes = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize!
                return Entry(url: url, seq: seq, category: category, count: count, bytes: bytes, id: String(parts[3]))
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

    /// Mac 拒收：挪到隔离区。已经不在的跳过。
    public func quarantine(_ entries: [Entry]) throws {
        for e in entries where FileManager.default.fileExists(atPath: e.url.path) {
            try FileManager.default.moveItem(at: e.url, to: quarantineDirectory.appending(path: e.url.lastPathComponent))
        }
    }

    /// 这个文件里的一条条都有了结果：`refused` 是 Mac 永远收不了的，放进隔离区；`kept` 是这次没送成的，留在发件箱；别的都收下了。
    /// 先写好这两份再删原来的：断在中间就是下次再送一遍，不会少。返回留着的那个文件的名字。
    func settle(_ entry: Entry, refused: [Data], kept: [Data]) throws -> String? {
        if !refused.isEmpty { try write(refused, entry.seq, entry.category, id: entry.id, to: quarantineDirectory) }
        let rest = kept.isEmpty ? nil : try write(kept, entry.seq, entry.category, to: directory)
        try remove([entry])
        return rest?.lastPathComponent
    }
}
