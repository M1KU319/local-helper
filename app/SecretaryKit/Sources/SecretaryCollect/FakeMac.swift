import Foundation
import SecretaryCore

/// 假的 Mac：照 `local_helper/ingest.py` 的规矩收记录（测试和演示用）。
/// 同一个 `(source, kind, ext_id)`：内容没变什么都不做；变了追加一版（内容不算 `t_captured_ms`）。
public actor FakeMac: BatchUploader {
    public enum Mode: Sendable {
        case accept
        /// 连不上家里的 Mac。
        case unreachable
        /// Mac 上还没有这个接口（内层 404）。
        case noEndpoint
        /// 这批格式不对（422）。
        case reject
        /// 设备被吊销（外层 401）。
        case revoked
    }

    public struct Key: Hashable, Sendable {
        public var source, kind, extID: String
    }

    public nonisolated let maxBatchBytes: Int
    /// 收到的记录原样记一行（演示时在模拟器里看用）。
    let log: URL?
    public private(set) var mode = Mode.accept
    /// 每条的各个版本，按收到的顺序。
    public private(set) var versions: [Key: [CollectRecord]] = [:]
    /// 成功收下的批数、每批几条。
    public private(set) var batches: [Int] = []
    /// 收下的每一条的原文，按收到的顺序。
    public private(set) var received: [Data] = []

    public init(maxBatchBytes: Int = 1_000_000, log: URL? = nil) {
        self.maxBatchBytes = maxBatchBytes
        self.log = log
    }

    public func set(_ mode: Mode) {
        self.mode = mode
    }

    public func upload(_ records: [Data]) async throws -> BatchReceipt {
        switch mode {
        case .accept: break
        case .unreachable: throw SecretaryError.macUnreachable
        case .noEndpoint: throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这个接口。", turn: nil)
        case .reject: throw SecretaryError.api(status: 422, code: "bad_batch", detail: "第 1 行：kind 不合法", turn: nil)
        case .revoked: throw SecretaryError.rejected
        }
        let bytes = records.reduce(records.count - 1) { $0 + $1.count }
        guard bytes <= maxBatchBytes else { throw SecretaryError.appBug(status: 413) }
        var new = 0
        for line in records {
            let r = try JSONDecoder().decode(CollectRecord.self, from: line)
            let key = Key(source: r.source, kind: r.kind, extID: r.extID)
            if let last = versions[key]?.last, Self.content(last) == Self.content(r) { continue }
            versions[key, default: []].append(r)
            new += 1
        }
        batches.append(records.count)
        received += records
        if let log {
            if !FileManager.default.fileExists(atPath: log.path) { FileManager.default.createFile(atPath: log.path, contents: nil) }
            let handle = try FileHandle(forWritingTo: log)
            try handle.seekToEnd()
            try handle.write(contentsOf: records.reduce(Data()) { $0 + $1 + Data([0x0A]) })
            try handle.close()
        }
        return BatchReceipt(records: records.count, new: new)
    }

    /// 现在的版本：每条最后收到的那版。
    public var current: [Key: CollectRecord] {
        versions.compactMapValues(\.last)
    }

    /// 一共几版（重复的不算）。
    public var versionCount: Int {
        versions.values.reduce(0) { $0 + $1.count }
    }

    static func content(_ r: CollectRecord) -> CollectRecord {
        var r = r
        r.tCapturedMs = 0
        return r
    }
}
