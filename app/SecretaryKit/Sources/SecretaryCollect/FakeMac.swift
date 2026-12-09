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
    public nonisolated let maxChunkBytes: Int
    /// 收到的记录原样记一行（演示时在模拟器里看用）。
    let log: URL?
    /// 收下的文件：指纹 → 字节。
    public private(set) var files: [String: Data] = [:]
    /// 传到一半的：指纹 → 已经收下的字节。
    public private(set) var partial: [String: Data] = [:]
    /// 收到的每一块（指纹、offset、字节数），按顺序。
    public private(set) var chunks: [(sha256: String, offset: Int, count: Int)] = []
    /// 收下这一块、但回答丢了：第几次 `put`（从 1 数）。
    var loseAnswerOfPut: Set<Int> = []
    /// 下一个传完的文件算出的指纹对不上（几次）。
    var corruptNext = 0
    var puts = 0
    var offlineAfterPuts: Int?
    /// 下一批之前，Mac 那边的文件都没了（传完 7 天才送记录）。
    var dropFilesBeforeNextBatch = false
    /// 比这大的文件回 413。
    var maxFileBytes = 268_435_456
    /// 带这种记录的一批回 422。
    var rejectKind: String?
    /// 传块回 400（格式不对）。
    var badChunks = false
    /// 传块回 500（Mac 那边出错，下次再试）。
    var brokenChunks = false
    /// 和这台“手机”配好对了没有。
    public private(set) var paired = true
    public private(set) var mode = Mode.accept
    /// 每条的各个版本，按收到的顺序。
    public private(set) var versions: [Key: [CollectRecord]] = [:]
    /// 成功收下的批数、每批几条。
    public private(set) var batches: [Int] = []
    /// 收下的每一条的原文，按收到的顺序。
    public private(set) var received: [Data] = []

    public init(maxBatchBytes: Int = 1_000_000, maxChunkBytes: Int = 524_288, log: URL? = nil) {
        self.maxBatchBytes = maxBatchBytes
        self.maxChunkBytes = maxChunkBytes
        self.log = log
    }

    public func set(_ mode: Mode) {
        self.mode = mode
    }

    /// 测试用：第几次 `put` 收下了但回答丢了。
    public func loseAnswer(ofPut n: Int) {
        loseAnswerOfPut.insert(n)
    }

    /// 演示、测试用：再收 `n` 块以后就连不上了（传到一半断网）。
    public func goOffline(afterPuts n: Int) {
        offlineAfterPuts = puts + n
    }

    /// 测试用：接下来几个传完的文件，Mac 算出的指纹对不上。
    public func corrupt(_ times: Int) {
        corruptNext = times
    }

    /// 测试用：下一批之前，Mac 那边的文件都没了（比如传完 7 天才送记录）。
    public func dropFilesBeforeNextBatch(_ on: Bool) {
        dropFilesBeforeNextBatch = on
    }

    /// 测试用：比这大的文件回 413。
    public func limitFiles(to bytes: Int) {
        maxFileBytes = bytes
    }

    /// 测试用：带这种记录的一批回 422。
    public func reject(kind: String?) {
        rejectKind = kind
    }

    /// 测试用：传块回 400。
    public func refuseChunks(_ on: Bool) {
        badChunks = on
    }

    /// 测试用：没配对 / 配好对了。
    public func setPaired(_ on: Bool) {
        paired = on
    }

    /// 测试用：传块回 500。
    public func breakChunks(_ on: Bool) {
        brokenChunks = on
    }

    // MARK: - 文件（接口 3.7）

    public func held(_ sha256: [String]) async throws -> BlobsHeld {
        try reachable()
        return BlobsHeld(held: sha256.filter { files[$0] != nil }, missing: sha256.filter { files[$0] == nil },
                         partial: partial.filter { sha256.contains($0.key) && files[$0.key] == nil }.mapValues(\.count))
    }

    public func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut {
        try reachable()
        if let n = offlineAfterPuts, puts >= n {
            mode = .unreachable
            offlineAfterPuts = nil
            throw SecretaryError.macUnreachable
        }
        puts += 1
        if files[sha256] != nil {
            partial[sha256] = nil
            return .exists
        }
        guard !badChunks else { throw SecretaryError.api(status: 400, code: "bad_request", detail: "编的：这个文件格式不对", turn: nil) }
        guard !brokenChunks else { throw SecretaryError.api(status: 500, code: "internal", detail: "编的：Mac 那边出错了", turn: nil) }
        guard chunk.size <= maxFileBytes, chunk.data.count <= maxChunkBytes else {
            throw SecretaryError.api(status: 413, code: "too_large", detail: "文件超过 256 MiB，或一块超过 512 KiB", turn: nil)
        }
        let have = partial[sha256] ?? Data()
        guard chunk.offset == have.count else { throw SecretaryError.offsetMismatch(received: have.count) }
        chunks.append((sha256, chunk.offset, chunk.data.count))
        let now = have + chunk.data
        let result: BlobPut
        if now.count < chunk.size {
            partial[sha256] = now
            result = .partial(received: now.count)
        } else {
            partial[sha256] = nil
            let actual = corruptNext > 0 ? String(repeating: "0", count: 64) : VoiceStore.sha256(now)
            corruptNext = max(corruptNext - 1, 0)
            guard actual == sha256 else {
                throw SecretaryError.api(status: 422, code: "hash_mismatch", detail: "指纹对不上", turn: nil)
            }
            files[sha256] = now
            result = .stored
        }
        if loseAnswerOfPut.contains(puts) { throw SecretaryError.macUnreachable }
        return result
    }

    private func reachable() throws {
        switch mode {
        case .unreachable: throw SecretaryError.macUnreachable
        case .revoked: throw SecretaryError.rejected
        default: break
        }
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
        let decoded = try records.map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
        if let rejectKind, decoded.contains(where: { $0.kind == rejectKind }) {
            throw SecretaryError.api(status: 422, code: "bad_batch", detail: "第 1 行：编的格式不对", turn: nil)
        }
        if dropFilesBeforeNextBatch {
            files = [:]
            dropFilesBeforeNextBatch = false
        }
        let missing = Set(decoded.flatMap { $0.blobs ?? [] }.map(\.sha256).filter { files[$0] == nil }).sorted()
        guard missing.isEmpty else { throw SecretaryError.missingBlobs(missing) }
        var new = 0
        for r in decoded {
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

    // MARK: - 口述备忘的文字（接口 3.8）

    /// 转好的、没转成的（编的）：备忘编号 → 回答。
    var texts: [String: MemoText] = [:]
    /// 在 Mac 上彻底删了的备忘。
    var erasedMemos: Set<String> = []
    /// 每次 `POST /v1/memos` 问了哪些编号。
    public private(set) var memoAsks: [[String]] = []

    /// 测试、演示用：这条备忘转好了。
    public func transcribe(_ extID: String, segments: [MemoText.Segment], atMs: Int = 1_799_748_300_000) {
        texts[extID] = MemoText(extID: extID, status: .done, text: segments.map(\.text).joined(separator: "\n"), segments: segments,
                                transcribedMs: atMs)
    }

    /// 测试用：这条没转成。
    public func failTranscript(_ extID: String) {
        texts[extID] = MemoText(extID: extID, status: .failed)
    }

    /// 测试用：这条备忘在 Mac 上彻底删了。
    public func eraseMemo(_ extID: String) {
        erasedMemos.insert(extID)
    }

    public func memos(_ extIDs: [String]) async throws -> [MemoText] {
        try reachable()
        memoAsks.append(extIDs)
        return extIDs.map { id in
            if erasedMemos.contains(id) { return MemoText(extID: id, status: .erased) }
            guard let r = current[Key(source: "iphone:voice", kind: "voice.memo", extID: id)] else {
                return MemoText(extID: id, status: .unknown)
            }
            if r.gone == true { return MemoText(extID: id, status: .gone) }
            return texts[id] ?? MemoText(extID: id, status: .waiting)
        }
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
