import Foundation

/// App 和 Mac 之间的配对和连接。这个 App 只往 Mac 上送你明确允许的记录：不取对话、不取记忆、不收推送。
///
/// 两个实现：`LiveSecretaryClient`（SecretaryLive：外层 `POST /lh`、分块 OHTTP、设备签名、钥匙串都在它里面）
/// 和 `FakeSecretaryClient`（测试用，不联网）。
public protocol SecretaryClient: Sendable {
    /// `POST /v1/pair`。真实现在这里生成 Secure Enclave 钥匙，配好后把钥匙和 `device_id` 存进钥匙串。
    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing

    #if os(macOS)
    /// 跟同一台 Mac 上的后台要一份新的配对内容（2.1 那一行 JSON，15 分钟、一次性）。后台没在跑抛 `backendDown`。
    func localInvite() async throws -> String
    #endif

    /// `POST /v1/hello`：每次启动、回到前台先调。对时间、拿新的网关公钥。
    func hello(_ device: DeviceInfo) async throws -> Hello

    /// 在这台设备上忘掉配对：删掉本机的钥匙和配对信息（不发请求；吊销在 Mac 上做）。没送的记录、录音不动。
    func forget() async throws

    /// 钥匙上次没读出来的，再读一次；读出来过的不再读。返回配对（没配对为 nil）。还是读不出来抛 `keysUnreadable`。
    func reopenKeys() async throws -> Pairing?

    /// 你自己点了“重新配对”：先再读一次，读出来了就用它、返回配对；真的读不出来才把那份改名放到一边，变成没配对（返回 nil）。
    func setKeysAside() async throws -> Pairing?
}

/// 把这台设备上的一批记录送到 Mac（docs/protocol.md 第 3 节的记录，一条一个 JSON 对象）。
/// 真的走加密层（`LiveSecretaryClient`，内层 `POST /v1/batches`），测试用假的 Mac（SecretaryCollect 的 `FakeMac`）。
public protocol BatchUploader: Sendable {
    /// 现在配着的这台设备的编号；没配对是 nil。没配对时不送：记下的留在发件箱里，配对以后照常送。
    /// 钥匙现在读不出来、不知道配没配的，抛 `keysUnreadable`：这一轮不送，说清楚原因。
    var deviceID: String? { get async throws }

    /// 一批最多多少字节：记录的 JSON 原文加起来，再加上一条一个的分隔符。
    var maxBatchBytes: Int { get }

    /// 送一批。Mac 收下了才返回（以前收过的也算收下）。
    /// 这批 Mac 不收（格式不对）抛 `SecretaryError.api(status: 422, …)`；引用的文件 Mac 还没有抛 `.missingBlobs`；
    /// 其余的错原样抛，发件箱留着这批下次再送。
    func upload(_ records: [Data]) async throws -> BatchReceipt

    /// 一块最多多少字节（解开 base64 以后；接口 3.7 是 512 KiB）。
    var maxChunkBytes: Int { get }

    /// `POST /v1/blobs/held`：这些文件 Mac 有没有、这台设备传到哪儿了。
    func held(_ sha256: [String]) async throws -> BlobsHeld

    /// `PUT /v1/blobs/sha256:<指纹>`：传一块。不是接着的抛 `.offsetMismatch`；指纹对不上抛 `api(422, "hash_mismatch")`；
    /// 太大抛 `api(413, "too_large")`。
    func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut

    /// `POST /v1/memos`：这几条（同一种，1 到 100 个不重复的小写 UUID）里，哪些你在 Mac 上彻底删了。只返回 Mac 明确说删了的；
    /// 没返回的什么都不说明（没删、没有、没听说过都一样）。来源由 Mac 照这台设备认，没允许它查看（access）的抛 `api(403, "not_authorized")`。
    func erased(kind: String, among ids: [String]) async throws -> [String]
}

/// `held` 的回答。
public struct BlobsHeld: Codable, Sendable, Hashable {
    /// Mac 已经有的：不用传。
    public var held: [String]
    public var missing: [String]
    /// `missing` 里这台设备传到一半的：指纹 → Mac 已经收下的字节数。
    public var partial: [String: Int]

    public init(held: [String], missing: [String], partial: [String: Int]) {
        self.held = held
        self.missing = missing
        self.partial = partial
    }
}

/// 一块：`data` 编成 JSON 时是标准 base64（JSONEncoder 默认就是）。
public struct BlobChunk: Codable, Sendable, Hashable {
    /// 这个文件是哪个来源的，和引用它的记录写的一样。没允许采集、保留这个来源时，Mac 回 `403 not_authorized`，什么都不存。
    public var source: String
    /// 这一块从文件的第几字节起，要正好等于 Mac 已经收下的字节数。
    public var offset: Int
    /// 整个文件多少字节。
    public var size: Int
    public var mime: String?
    public var data: Data

    public init(source: String, offset: Int, size: Int, mime: String?, data: Data) {
        self.source = source
        self.offset = offset
        self.size = size
        self.mime = mime
        self.data = data
    }
}

/// 传一块的结果。
public enum BlobPut: Sendable, Hashable {
    /// 收下了，还没传完：下一块从 `received` 起。
    case partial(received: Int)
    /// 最后一块：Mac 重算指纹，对上了，进了文件库。
    case stored
    /// Mac 已经有这个文件。
    case exists
}

/// `POST /v1/batches` 的正文：`{"records":[记录, …]}`。记录在发件箱里已经是 JSON，原样拼进来，不再解开重编。
public enum BatchBody {
    public static func json(_ records: [Data]) -> Data {
        var body = Data(#"{"records":["#.utf8)
        for (i, r) in records.enumerated() {
            if i > 0 { body.append(0x2C) }
            body += r
        }
        return body + Data("]}".utf8)
    }
}

/// Mac 收下一批的回执。每一条都有着落：`records` = `new` + `same` + `refused`。
public struct BatchReceipt: Codable, Sendable, Hashable {
    /// 这批有几条。
    public var records: Int
    /// 新存的几条。
    public var new: Int
    /// 内容没变、没存的几条。
    public var same: Int
    /// 几条被拒收或收下后马上删掉（落在本人在 Mac 上删过的时间窗里）。也算送到了；录音、手写的一条一批，被拒收的这台设备上也删（`Collector`）。
    public var refused: Int

    public init(records: Int, new: Int, same: Int = 0, refused: Int = 0) {
        self.records = records
        self.new = new
        self.same = same
        self.refused = refused
    }
}
