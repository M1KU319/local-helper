import Foundation

/// App 和秘书后台之间的全部来往（docs/秘书接口.md 第 2、3 节）。界面和本地逻辑只依赖它。
///
/// 两个实现：`LiveSecretaryClient`（SecretaryLive：外层 `POST /lh`、分块 OHTTP、设备签名、钥匙串都在它里面）
/// 和 `FakeSecretaryClient`（按脚本吐事件，测试和演示用）。
public protocol SecretaryClient: Sendable {
    /// `POST /v1/pair`。真实现在这里生成 Secure Enclave 钥匙，配好后把钥匙和 `device_id` 存进钥匙串。
    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing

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

    /// `PATCH /v1/reminders/{id}`：标完成、推迟、取消，三选一。
    func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder

    /// `PUT /v1/push-token`：每次拿到推送令牌都登记一次，新的替掉旧的。只有 iPhone 调。
    func registerPush(token: String, env: String) async throws

    /// 在这台设备上忘掉配对：删掉本机的钥匙和配对信息（不发请求；吊销在 Mac 上做）。
    func forget() async throws
}

/// 把 iPhone 采到的一批记录送到 Mac（docs/protocol.md 第 3 节的记录，一条一个 JSON 对象）。
/// 真的走加密层（`LiveSecretaryClient`，内层 `POST /v1/batches`），测试和演示用假的 Mac（SecretaryCollect 的 `FakeMac`）。
public protocol BatchUploader: Sendable {
    /// 一批最多多少字节：记录的 JSON 原文加起来，再加上一条一个的分隔符。
    var maxBatchBytes: Int { get }

    /// 送一批。Mac 收下了才返回（以前收过的也算收下）。
    /// 这批 Mac 不收（格式不对）抛 `SecretaryError.api(status: 422, …)`；其余的错原样抛，发件箱留着这批下次再送。
    func upload(_ records: [Data]) async throws -> BatchReceipt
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

/// Mac 收下一批的回执。
public struct BatchReceipt: Codable, Sendable, Hashable {
    /// 这批有几条。
    public var records: Int
    /// 其中几条是新的（同一条内容没变就不算）。
    public var new: Int
    /// 几条被拒收或收下后马上删掉（落在本人在 Mac 上删过的时间窗里）。也算送到了，不用管。
    public var refused: Int

    public init(records: Int, new: Int, refused: Int = 0) {
        self.records = records
        self.new = new
        self.refused = refused
    }
}
