import Foundation

/// 发件箱（docs/protocol.md 第 2 节的四条规矩）：记录先写成这台设备上的文件；
/// Mac 回答收下之前不删。一个文件一组记录（一行一条 JSON），文件名 `<序号>-<类>-<条数>-<UUID>.jsonl`：
/// 序号只管先后，名字靠 UUID 不会撞（正在送的那一批送完删的时候，删不到后来写的）。
///
/// 放在 App 自己的数据目录里（不进 iCloud 备份）。文件的保护级别是
/// “开机后解锁过一次即可读写”：锁屏时被系统叫醒（到访、后台任务）也写得进、读得出。
///
/// 旧版攒下的、这一版不要的（健康、运动、日历、连续的定位点）挪到 `outbox-retired/`（`retire`）：不送，不删，不挡新的。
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

    /// 照文件名认出来的一个文件，不管是哪一类（旧版的类也认）。
    private struct File {
        var url: URL
        var seq: Int
        var category: String
        var count: Int
        var id: String
    }

    /// 一个文件最多这么大，好几个文件合成一批送。
    static let maxEntryBytes = 512 * 1024
    static let protection = FileProtectionType.completeUntilFirstUserAuthentication

    public let directory: URL
    /// Mac 收不了的放这里，等人看。
    public let quarantineDirectory: URL
    /// 旧版留下、这一版不要的放这里：不送、不删。
    public let retiredDirectory: URL

    /// `root`：App 的数据目录（`FileStore.directory`）。
    public init(root: URL) throws {
        directory = root.appending(path: "outbox", directoryHint: .isDirectory)
        quarantineDirectory = root.appending(path: "outbox-quarantine", directoryHint: .isDirectory)
        retiredDirectory = root.appending(path: "outbox-retired", directoryHint: .isDirectory)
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
                try write(lines, seq, category.rawValue, to: directory)
                seq += 1
                (lines, bytes) = ([], 0)
            }
            lines.append(line)
            bytes += line.count + 1
        }
        if !lines.isEmpty { try write(lines, seq, category.rawValue, to: directory) }
    }

    private func nextSeq() throws -> Int {
        try (files(in: directory) + files(in: quarantineDirectory)).map(\.seq).max().map { $0 + 1 } ?? 1
    }

    @discardableResult
    private func write(_ lines: [Data], _ seq: Int, _ category: String, id: String = UUID().uuidString.lowercased(),
                       to dir: URL) throws -> URL {
        let url = dir.appending(path: String(format: "%012d-%@-%d-%@.jsonl", seq, category, lines.count, id))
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
        try files(in: dir).compactMap { f -> Entry? in
            guard let category = CollectCategory(rawValue: f.category) else { return nil }
            let bytes = try f.url.resourceValues(forKeys: [.fileSizeKey]).fileSize!
            return Entry(url: f.url, seq: f.seq, category: category, count: f.count, bytes: bytes, id: f.id)
        }
        .sorted { $0.seq < $1.seq }
    }

    private func files(in dir: URL) throws -> [File] {
        try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.fileSizeKey]).compactMap { url in
            let parts = url.deletingPathExtension().lastPathComponent.split(separator: "-", maxSplits: 3)
            guard url.pathExtension == "jsonl", parts.count == 4, let seq = Int(parts[0]), let count = Int(parts[2]) else { return nil }
            return File(url: url, seq: seq, category: String(parts[1]), count: count, id: String(parts[3]))
        }
    }

    /// 一个文件里的记录，一条一个 JSON 对象的原文。
    public func records(in entry: Entry) throws -> [Data] { try Self.lines(entry.url) }

    private static func lines(_ url: URL) throws -> [Data] {
        try Data(contentsOf: url).split(separator: 0x0A).map { Data($0) }
    }

    /// Mac 收下了：删掉。已经不在的跳过（送的时候在手机上删了，它的记录先删掉了）。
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
        if !refused.isEmpty { try write(refused, entry.seq, entry.category.rawValue, id: entry.id, to: quarantineDirectory) }
        let rest = kept.isEmpty ? nil : try write(kept, entry.seq, entry.category.rawValue, to: directory)
        try remove([entry])
        return rest?.lastPathComponent
    }

    // MARK: - 旧版留下的

    /// 把发件箱里旧版攒下的、这一版不要的挪到 `outbox-retired/`。
    /// - 不认识的类（健康、运动、日历）：整个文件改名挪过去；
    /// - “位置”里连续的定位点：只挪走这几条，到访照样等着送。先把两份都写好再删原来的，名字照原来的定：断在中间，下次再来一遍，一条不多。
    /// 读不成记录的不动：送的时候会放进隔离区。一个文件挪不动不挡别的，都试完了再抛第一个错。
    func retire() throws {
        var failure: (any Error)?
        for f in try files(in: directory) {
            do {
                if CollectCategory(rawValue: f.category) == nil {
                    try moveToRetired(f)
                } else if f.category == CollectCategory.location.rawValue {
                    let lines = try Self.lines(f.url)
                    guard let allowed = try? lines.map({ try JSONDecoder().decode(CollectRecord.self, from: $0).isAllowed }) else { continue }
                    let old = zip(lines, allowed).filter { !$0.1 }.map(\.0), good = zip(lines, allowed).filter(\.1).map(\.0)
                    if old.isEmpty { continue }
                    if good.isEmpty {
                        try moveToRetired(f)
                    } else {
                        try Self.makeDirectory(retiredDirectory)
                        try write(old, f.seq, f.category, id: f.id, to: retiredDirectory)
                        try write(good, f.seq, f.category, id: f.id, to: directory)
                        try FileManager.default.removeItem(at: f.url)
                    }
                }
            } catch {
                failure = failure ?? error
            }
        }
        if let failure { throw failure }
    }

    private func moveToRetired(_ f: File) throws {
        try Self.makeDirectory(retiredDirectory)
        try FileManager.default.moveItem(at: f.url, to: retiredDirectory.appending(path: f.url.lastPathComponent))
    }

    /// 旧版留下、不送也不删的有几条：挪到一边的，加上还没挪成的和旧隔离区里的旧类。
    func retiredCount() -> Int {
        let aside = (try? files(in: retiredDirectory)) ?? []
        let elsewhere = ((try? files(in: directory)) ?? []) + ((try? files(in: quarantineDirectory)) ?? [])
        return (aside + elsewhere.filter { CollectCategory(rawValue: $0.category) == nil }).reduce(0) { $0 + $1.count }
    }
}
