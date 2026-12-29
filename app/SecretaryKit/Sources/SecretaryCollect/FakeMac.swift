import Foundation
import SecretaryCore

/// 假的 Mac：照 `local_helper/ingest.py` 的规矩收记录（测试和演示用）。
///
/// 同一条 = 同一个 `(source, kind, ext_id)`，存哪几版见 `hear`。现在的一版是读到的时间最晚的，同一时刻的取后到的：
/// 晚到的旧版盖不了新版，删了又出现的活过来。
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
    /// 编号在里面的记录，带着它的一批整批回这个状态（422：收不了；500：Mac 收的时候出错）。
    var poisoned: [String: Int] = [:]
    /// 外层正文最多装得下多少字节的记录、多大的一块文件：超过的回外层 413。
    var bodyLimit: Int
    /// 没获准采集、保留的来源：带着它的一批、它的文件整个回 403，什么都不存。
    var denied: Set<String> = []
    /// 来过几批（收没收下都算）。
    public private(set) var uploads = 0
    /// 传块回这个状态（400：看不懂这个请求；426：App 太旧；403：没获准采集）。
    var badChunks: Int?
    /// 传块回 500（Mac 那边出错，下次再试）。
    var brokenChunks = false
    /// 和这台“手机”配好对了没有。
    public private(set) var paired = true
    public private(set) var mode = Mode.accept
    /// 现在这台“手机”配对得来的设备编号，和每条录音是哪一台送的：文字只答自己送的（接口 3.8）。
    var device = 1
    var senders: [String: Set<Int>] = [:]
    /// 每条的各个版本，按存下的顺序。
    public private(set) var versions: [Key: [CollectRecord]] = [:]
    /// 每条说过的每一次（没变的也记着），按读到的时间、谁先到排。
    private var said: [Key: [Said]] = [:]
    /// 成功收下的批数、每批几条。
    public private(set) var batches: [Int] = []
    /// 收下的每一条的原文，按收到的顺序。
    public private(set) var received: [Data] = []

    public init(maxBatchBytes: Int = 1_000_000, maxChunkBytes: Int = 524_288, log: URL? = nil) {
        self.maxBatchBytes = maxBatchBytes
        bodyLimit = maxBatchBytes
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

    /// 测试用：带着这一条的一批整批回这个状态；nil 是好了。
    public func poison(_ extID: String, status: Int?) {
        poisoned[extID] = status
    }

    /// 测试用：外层正文装不下这么多（App 按 `maxBatchBytes` 凑的）。
    public func limitBody(to bytes: Int) {
        bodyLimit = bytes
    }

    /// 测试用：这一类不许采集了，或者又许了。
    public func deny(_ category: CollectCategory, _ on: Bool = true) {
        if on { denied.insert(category.source) } else { denied.remove(category.source) }
    }

    private func permitted(_ sources: some Sequence<String>) throws {
        guard denied.isDisjoint(with: sources) else {
            throw SecretaryError.api(status: 403, code: "not_authorized", detail: "你没有允许采集、保留这一批里的来源：这一批什么都没存", turn: nil)
        }
    }

    /// 测试用：传块回这个状态；nil 是好了。
    public func refuseChunks(_ status: Int?) {
        badChunks = status
    }

    /// 测试用：没配对 / 配好对了。
    public func setPaired(_ on: Bool) {
        paired = on
    }

    /// 测试用：忘掉配对、重新配了一次：Mac 给了新的设备编号。
    public func pairAgain() {
        device += 1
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
        try permitted([chunk.source])
        if files[sha256] != nil {
            partial[sha256] = nil
            return .exists
        }
        guard chunk.data.count <= bodyLimit else { throw SecretaryError.appBug(status: 413) }
        if let status = badChunks { throw SecretaryError.api(status: status, code: "refused", detail: "编的：这一块不收", turn: nil) }
        guard !chunk.data.isEmpty else { throw SecretaryError.api(status: 400, code: "bad_request", detail: "data 是空的", turn: nil) }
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
        uploads += 1
        switch mode {
        case .accept: break
        case .unreachable: throw SecretaryError.macUnreachable
        case .noEndpoint: throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这个接口。", turn: nil)
        case .reject: throw SecretaryError.api(status: 422, code: "bad_batch", detail: "第 1 行：kind 不合法", turn: nil)
        case .revoked: throw SecretaryError.rejected
        }
        // 照真的：数据库存不了 \u0000。一行不行，整批一条都不收（接口 3.6）。
        if let i = records.firstIndex(where: { String(decoding: $0, as: UTF8.self).contains("\\u0000") }) {
            throw SecretaryError.api(status: 422, code: "bad_batch", detail: "第 \(i + 1) 行：字符串里有 \\u0000", turn: nil)
        }
        let bytes = records.reduce(records.count - 1) { $0 + $1.count }
        guard bytes <= bodyLimit else { throw SecretaryError.appBug(status: 413) }
        let decoded = try records.map { try JSONDecoder().decode(CollectRecord.self, from: $0) }
        try permitted(decoded.map(\.source))
        for (i, r) in decoded.enumerated() {
            func refuse(_ why: String) -> SecretaryError { .api(status: 422, code: "bad_batch", detail: "第 \(i + 1) 行：\(why)", turn: nil) }
            if r.kind == rejectKind || poisoned[r.extID] == 422 { throw refuse("编的格式不对") }
            // 照 ingest.py：`payload` 不转义的 UTF-8 紧凑 JSON 最多 512 KiB。
            guard try CollectRecord.encoder().encode(r.payload).count <= 512 * 1024 else {
                throw refuse("payload 太大；大块内容请作为文件上传，在 blobs 里引用")
            }
            if poisoned[r.extID] == 500 {
                throw SecretaryError.api(status: 500, code: "internal", detail: "编的：Mac 收这一批时出错了", turn: nil)
            }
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
            if r.kind == "voice.memo" { senders[r.extID, default: []].insert(device) }
            let stored = Self.hear(r, &said[key, default: []])
            versions[key, default: []] += stored
            if !stored.isEmpty { new += 1 }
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
        return BatchReceipt(records: records.count, new: new, same: records.count - new)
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
            guard senders[id]?.contains(device) == true else { return MemoText(extID: id, status: .unknown) }
            if erasedMemos.contains(id) { return MemoText(extID: id, status: .erased) }
            guard let r = current[Key(source: "iphone:voice", kind: "voice.memo", extID: id)] else {
                return MemoText(extID: id, status: .unknown)
            }
            if r.gone == true { return MemoText(extID: id, status: .gone) }
            return texts[id] ?? MemoText(extID: id, status: .waiting)
        }
    }

    /// 每条现在的一版。
    public var current: [Key: CollectRecord] {
        versions.compactMapValues(Self.latest)
    }

    /// 读到的时间最晚的；同一时刻的取后到的。
    static func latest(_ versions: [CollectRecord]) -> CollectRecord? {
        versions.enumerated().max { ($0.element.tCapturedMs, $0.offset) < ($1.element.tCapturedMs, $1.offset) }?.element
    }

    /// 来源说的一次；`own`：存成了一版。
    struct Said {
        var record: CollectRecord
        var own: Bool
    }

    /// 来源又说了一次，返回要存的版。规则和总账的一样（local_helper/ingest.py 的 `History`，例子在 tests/vectors/versions.json）：
    /// 同一刻说过一样的，是重传；和不晚于它的里头最新的那次一样，没变；别的存成一版。它插在一次“没变”前面时，来源那时候是又变回去了，
    /// 那一次也补一版；那一刻后来又改了的不用补。
    static func hear(_ r: CollectRecord, _ said: inout [Said]) -> [CollectRecord] {
        func t(_ i: Int) -> Int { said[i].record.tCapturedMs }
        guard !said.contains(where: { $0.record.tCapturedMs == r.tCapturedMs && content($0.record) == content(r) }) else { return [] }
        let i = said.firstIndex { $0.record.tCapturedMs > r.tCapturedMs } ?? said.count
        let own = i == 0 || content(said[i - 1].record) != content(r)
        said.insert(Said(record: r, own: own), at: i)
        let after = i + 1
        guard own, after < said.count, !said[after].own, after + 1 == said.count || t(after + 1) != t(after) else { return own ? [r] : [] }
        said[after].own = true
        return [r, said[after].record]
    }

    /// 一共几版（重复的不算）。
    public var versionCount: Int {
        versions.values.reduce(0) { $0 + $1.count }
    }

    /// 除了读到的时间以外的全部。附件的先后不算。
    static func content(_ r: CollectRecord) -> CollectRecord {
        var r = r
        r.tCapturedMs = 0
        r.blobs?.sort { ($0.sha256, $0.role, $0.name, $0.mime) < ($1.sha256, $1.role, $1.name, $1.mime) }
        return r
    }
}
