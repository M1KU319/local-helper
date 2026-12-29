import Foundation

/// App 和秘书后台之间的全部来往（docs/秘书接口.md 第 2、3 节）。界面和本地逻辑只依赖它。
///
/// 两个实现：`LiveSecretaryClient`（SecretaryLive：外层 `POST /lh`、分块 OHTTP、设备签名、钥匙串都在它里面）
/// 和 `FakeSecretaryClient`（按脚本吐事件，测试和演示用）。
public protocol SecretaryClient: Sendable {
    /// `POST /v1/pair`。真实现在这里生成 Secure Enclave 钥匙，配好后把钥匙和 `device_id` 存进钥匙串。
    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing

    #if os(macOS)
    /// 跟同一台 Mac 上的后台要一份新的配对内容（2.1 那一行 JSON，15 分钟、一次性）。后台没在跑抛 `backendDown`。
    func localInvite() async throws -> String
    #endif

    /// `POST /v1/hello`：每次启动、回到前台先调。
    func hello(_ device: DeviceInfo) async throws -> Hello

    /// `GET /v1/sync`：唯一的同步入口。第一次 `after` 传 `"0"`，取全部。
    /// `wait` 秒内没有新东西就空手回来。游标比后台最新的还大时抛 `409 cursor_reset`。
    func sync(after cursor: String, limit: Int, wait: Int) async throws -> SyncPage

    /// `POST /v1/messages`：发一条，流式拿回这一轮的事件。同一个 `messageID` 重发会从头回放。
    func send(_ request: SendRequest) -> AsyncThrowingStream<TurnEvent, any Error>

    /// `GET /v1/conversations/{id}/turns/{turn}/events`：断线后接着收，按原来的 `n` 回放 `after` 之后的。
    /// `after` 为 nil 即 -1（从头）。入口不再留这一轮的事件时，只回 `accepted` 和结尾的 `done` 或 `error`。
    func events(in conversationID: String, turn: Int, after n: Int?) -> AsyncThrowingStream<TurnEvent, any Error>

    /// `POST /v1/conversations/{id}/turns/{turn}/cancel`：停止。结果从流里的 `error`（`cancelled`）和同步来，
    /// 回答里的 `turn` App 不用。
    func cancel(in conversationID: String, turn: Int) async throws

    /// `GET /v1/conversations/{id}/turns/{turn}`：发给云端的原文、代号对照、用时。
    func detail(in conversationID: String, turn: Int) async throws -> TurnDetail

    /// `GET /v1/messages/{id}/banner`（接口 3.14）：秘书的这一条，此刻弹出来的通知上写什么。只有 Mac 问。Mac 上可能要几秒才定得下来。
    func banner(of messageID: String) async throws -> Banner

    /// `GET /v1/decisions`（接口 3.9）：秘书替你定的事，新的在前。
    func decisions(_ query: DecisionQuery) async throws -> DecisionPage

    /// `PATCH /v1/reminders/{id}`：标完成、推迟、取消（可以带原因）、跳过下一次，四选一。
    func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder

    /// `GET /v1/memory`（接口 3.10）：在用的每一条记住的事。Mac 先读回两个文件里的改动再给。
    func memory() async throws -> MemoryPage

    /// `POST /v1/memory`：加一条，等于在文件里加一行。已经有一字不差的就给那一条。
    func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> MemoryEntry

    /// `PATCH /v1/memory/{id}`：改成这一句，等于在文件里改这一行（不在用的回到在用）；nil 是不用了，等于删这一行。
    /// 改成和别的一条一字不差的抛 `409 duplicate`。`seen`：你看到的那一句，和 Mac 上现在的不一样就不写，抛 `memoryChanged`。
    func rewrite(memory id: String, _ line: String?, seen: String) async throws -> MemoryEntry

    /// `PATCH /v1/memory/{id}`：撤销秘书记下的一件事（标成不用了，它换掉的那条回来；不是彻底删除）。`seen` 同上。
    func undo(memory id: String, seen: String) async throws -> MemoryEntry

    /// `PATCH /v1/corrections/{id}`（接口 3.11）：撤销在对话里让它改的，改回原来的。改完以后又被改过的抛 `409 changed`。
    func undo(correction id: String) async throws -> Correction

    /// `PATCH /v1/learn/{id}`（接口 3.12）：答“以后都这样吗”。答过、答法不一样的抛 `409 answered`。
    /// 问发不发云端的，Mac 上问的已经不是你看到的那几类：抛 `cardChanged`。
    func answer(learn id: String, _ answer: LearnAnswer) async throws -> Learn

    /// `GET /v1/consent`（接口 3.13）：五类私事各自发不发云端。
    func consents() async throws -> [Consent]

    /// `PUT /v1/consent/{topic}`：你亲手改一类。返回它现在的样子。
    func choose(_ choice: Consent.Choice, consent topic: String) async throws -> Consent

    /// `PUT /v1/push-token`：每次拿到推送令牌都登记一次，新的替掉旧的。只有 iPhone 调。
    func registerPush(token: String, env: String) async throws

    /// 在这台设备上忘掉配对：删掉本机的钥匙和配对信息（不发请求；吊销在 Mac 上做）。
    func forget() async throws

    /// 钥匙上次没读出来的，再读一次；读出来过的不再读。返回配对（没配对为 nil）。还是读不出来抛 `keysUnreadable`。
    func reopenKeys() async throws -> Pairing?

    /// 你自己点了“重新配对”：先再读一次，读出来了就用它、返回配对；真的读不出来才把那份改名放到一边，变成没配对（返回 nil）。
    func setKeysAside() async throws -> Pairing?
}

/// 把 iPhone 采到的一批记录送到 Mac（docs/protocol.md 第 3 节的记录，一条一个 JSON 对象）。
/// 真的走加密层（`LiveSecretaryClient`，内层 `POST /v1/batches`），测试和演示用假的 Mac（SecretaryCollect 的 `FakeMac`）。
public protocol BatchUploader: Sendable {
    /// 和 Mac 配好对了没有。没配对时不送：录好的留在手机上的发件箱里，配对以后照常送。
    /// 钥匙现在读不出来、不知道配没配的，抛 `keysUnreadable`：这一轮不送，说清楚原因。
    var paired: Bool { get async throws }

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

    /// `POST /v1/memos`（接口 3.8）：自己传的口述备忘转出的文字。1–100 个编号，回答的顺序和问的一样。
    func memos(_ extIDs: [String]) async throws -> [MemoText]
}

/// 一条口述备忘在 Mac 上转出的文字（`POST /v1/memos` 回答里的一项）。
public struct MemoText: Codable, Sendable, Hashable {
    public enum Status: String, Codable, Sendable {
        /// 等着转（Mac 收下了还没转完）。
        case waiting
        /// 转好了：带 `text`、`segments`、`transcribedMs`。
        case done
        /// 没转成。
        case failed
        /// 手机上删了（送过 gone）。
        case gone
        /// 在 Mac 上彻底删了：手机上也删。
        case erased
        /// Mac 不认识（还没收到，或者不是这台设备传的）。
        case unknown
    }

    /// 一段：从开始录算起的秒数和这一段的字。
    public struct Segment: Codable, Sendable, Hashable {
        public var start: Double
        public var end: Double
        public var text: String

        public init(start: Double, end: Double, text: String) {
            self.start = start
            self.end = end
            self.text = text
        }
    }

    public var extID: String
    public var status: Status
    /// 全文，一段一行；录音里没人说话是 ""。
    public var text: String?
    public var segments: [Segment]?
    public var transcribedMs: Int?

    public init(extID: String, status: Status, text: String? = nil, segments: [Segment]? = nil, transcribedMs: Int? = nil) {
        self.extID = extID
        self.status = status
        self.text = text
        self.segments = segments
        self.transcribedMs = transcribedMs
    }

    enum CodingKeys: String, CodingKey {
        case status, text, segments
        case extID = "ext_id"
        case transcribedMs = "transcribed_ms"
    }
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
    /// 几条被拒收或收下后马上删掉（落在本人在 Mac 上删过的时间窗里）。也算送到了，不用管。
    public var refused: Int

    public init(records: Int, new: Int, same: Int = 0, refused: Int = 0) {
        self.records = records
        self.new = new
        self.same = same
        self.refused = refused
    }
}
