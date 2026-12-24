import CryptoKit
import Foundation
import SecretaryCore

/// 真的客户端：每个请求装进 JSON 信封（1.5），加密成一块给 Mac 的网关公钥（1.3），用设备钥匙签名（1.2），
/// `POST` 到入口；回答一块块解开（1.4），按行交出来。
public actor LiveSecretaryClient: SecretaryClient, BatchUploader {
    /// 连哪个地址。
    public enum Endpoint: Sendable {
        /// 配对内容里的 `url`（经 Cloudflare）。
        case remote
        /// 配对内容里的 `local`（`http://127.0.0.1:8091/lh`）。
        case local

        /// iPhone 真机连外面的地址；Mac、命令行、模拟器（就在这台 Mac 上）连本机。
        public static var thisDevice: Endpoint {
            #if os(macOS) || targetEnvironment(simulator)
            .local
            #else
            .remote
            #endif
        }
    }

    let store: any CredentialStore
    let endpoint: Endpoint
    let session: URLSession
    let newSigningKey: @Sendable () throws -> SigningKey
    private var identity: Identity?
    /// 存着的钥匙读不出来的原因：这时 `identity` 是空的，但不是没配对。每个请求都抛它；不生成新钥匙，不盖掉、不删存着的。
    private var problem: KeysProblem?
    /// 创建时读到的：配对（没配对为 nil），或者读不出来的原因。之后的看 `reopenKeys`。
    public nonisolated let atLaunch: (pairing: Pairing?, problem: KeysProblem?)
    /// 配好对、忘掉配对各加一：等回答的时候变了，那个回答就不写。
    private var pairings = 0
    /// 来回超过这么久的，不拿来算时差（`offset`）。
    private let slowest: Duration

    /// `newSigningKey`：配对时怎么生成签名钥匙。默认真机和 Mac 用 Secure Enclave、模拟器用软件钥匙；测试传软件钥匙。
    public init(store: any CredentialStore, endpoint: Endpoint = .thisDevice, session: URLSession = LiveSecretaryClient.session(),
                slowest: Duration = .seconds(10), newSigningKey: @escaping @Sendable () throws -> SigningKey = SigningKey.generate) {
        self.store = store
        self.slowest = slowest
        self.endpoint = endpoint
        self.session = session
        self.newSigningKey = newSigningKey
        do {
            identity = try store.load()
            atLaunch = (identity?.credentials.pairing, nil)
        } catch {
            problem = KeysProblem(error)
            atLaunch = (nil, problem)
        }
    }

    /// 不存缓存、不存 cookie；两次收到数据之间最多等 90 秒（长轮询 50 秒、流里每 15 秒一个 ping）。
    public static func session(configuration: URLSessionConfiguration = .ephemeral) -> URLSession {
        configuration.timeoutIntervalForRequest = 90
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        return URLSession(configuration: configuration)
    }

    // MARK: - 配对、hello

    #if os(macOS)
    public func localInvite() async throws -> String {
        try await PairSocket.forThisApp().line()
    }
    #endif

    public func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing {
        guard let keys = Data(base64Encoded: invite.ohttpKeys), let configs = try? KeyConfig.parseList(keys) else {
            throw SecretaryError.badInvite("配对内容里 Mac 的钥匙格式不对。")
        }
        try readable()
        let signing = try newSigningKey()
        let push: P256.KeyAgreement.PrivateKey? = device.platform == .ios ? P256.KeyAgreement.PrivateKey() : nil
        let body = PairBody(code: invite.code, name: device.name, platform: device.platform.rawValue,
                            signPub: signing.publicKey.x963Representation.base64EncodedString(),
                            pushPub: push?.publicKey.x963Representation.base64EncodedString(),
                            appVersion: device.appVersion, osVersion: device.osVersion)
        let target = try address(endpoint == .local ? invite.local : invite.url)
        let sent = ContinuousClock.now, before = pairings
        let result: PairResult
        do {
            result = try await call(Self.prepare(Envelope(method: "POST", path: "/v1/pair", body: body), keyID: "pair",
                                                 signing: signing, gateway: configs[0], target: target, offsetMs: 0))
        } catch SecretaryError.rejected {
            // 配对请求的外层 401：没有可用的配对码（1.6 第 3 步）。
            throw SecretaryError.noPairCode
        }
        let credentials = Credentials(deviceID: result.deviceID, url: invite.url, local: invite.local, ohttpKeys: keys,
                                      pushKeys: invite.pushKeys,
                                      clockOffsetMs: offset(server: result.serverTimeMs, sent: sent) ?? 0,
                                      pairedMs: Clock.nowMs)
        let identity = Identity(credentials: credentials, signingKey: signing, pushKey: push)
        // 等回答的时候又点了忘掉配对，或者另一次先配好了：这一次的不写。
        guard before == pairings else { throw SecretaryError.notPaired }
        try store.save(identity)
        self.identity = identity
        pairings += 1
        return credentials.pairing
    }

    public func hello(_ device: DeviceInfo) async throws -> Hello {
        var identity = try pairedIdentity()
        let envelope = try Envelope(method: "POST", path: "/v1/hello", body: HelloBody(appVersion: device.appVersion, osVersion: device.osVersion))
        var sent = ContinuousClock.now
        let hello: Hello
        do {
            hello = try await call(prepare(envelope, identity))
        } catch SecretaryError.clockSkew where identity.credentials.clockOffsetMs != 0 {
            // 错的可能是存着的时差，不是钟：当成两边一样，再签一次。只再试这一次。
            identity.credentials.clockOffsetMs = 0
            sent = .now
            hello = try await call(prepare(envelope, identity))
        }
        if let offset = offset(server: hello.serverTimeMs, sent: sent) { identity.credentials.clockOffsetMs = offset }
        // 回答是用现有钥匙的会话加密的，可信：钥匙和存的不同就整张换掉；格式不对就不换。
        if let keys = hello.ohttpKeys.flatMap({ Data(base64Encoded: $0) }), keys != identity.credentials.ohttpKeys,
           (try? KeyConfig.parseList(keys)) != nil {
            identity.credentials.ohttpKeys = keys
        }
        if let push = hello.pushKeys, !push.isEmpty,
           push.allSatisfy({ Data(base64Encoded: $0.pub).flatMap { try? P256.KeyAgreement.PublicKey(x963Representation: $0) } != nil }) {
            identity.credentials.pushKeys = push
        }
        // 等回答的时候忘掉了配对、换了一次配对：这个是以前那台设备的，不写。
        guard self.identity?.credentials.deviceID == identity.credentials.deviceID else { throw SecretaryError.notPaired }
        try store.save(identity)
        self.identity = identity
        return hello
    }

    public func forget() async throws {
        try readable()
        try store.delete()
        identity = nil
        pairings += 1
    }

    // MARK: - 钥匙读不出来

    public func reopenKeys() async throws -> Pairing? {
        if problem != nil {
            do {
                identity = try store.load()
                problem = nil
            } catch {
                problem = KeysProblem(error)
            }
        }
        try readable()
        return identity?.credentials.pairing
    }

    public func setKeysAside() async throws -> Pairing? {
        do {
            return try await reopenKeys()
        } catch {
            try store.setAside()
            problem = nil
            return nil
        }
    }

    private func readable() throws {
        if let problem { throw SecretaryError.keysUnreadable(problem) }
    }

    // MARK: - 接口

    public func sync(after cursor: String, limit: Int, wait: Int) async throws -> SyncPage {
        try await call("GET", "/v1/sync", SyncBody(after: cursor, limit: limit, wait: wait))
    }

    public nonisolated func send(_ request: SendRequest) -> AsyncThrowingStream<TurnEvent, any Error> {
        stream("POST", "/v1/messages") { try await self.onMacClock(request) }
    }

    public nonisolated func events(in conversationID: String, turn: Int, after n: Int?) -> AsyncThrowingStream<TurnEvent, any Error> {
        stream("GET", "/v1/conversations/\(conversationID)/turns/\(turn)/events") { EventsBody(after: n ?? -1) }
    }

    public func cancel(in conversationID: String, turn: Int) async throws {
        let _: JSONValue = try await call("POST", "/v1/conversations/\(conversationID)/turns/\(turn)/cancel", Empty())
    }

    public func detail(in conversationID: String, turn: Int) async throws -> TurnDetail {
        try await call("GET", "/v1/conversations/\(conversationID)/turns/\(turn)", Empty())
    }

    public func banner(of messageID: String) async throws -> Banner {
        try await call("GET", "/v1/messages/\(messageID)/banner", Empty())
    }

    public func decisions(_ query: DecisionQuery) async throws -> DecisionPage {
        try await call("GET", "/v1/decisions", query)
    }

    public func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder {
        let result: ReminderResult = try await call("PATCH", "/v1/reminders/\(id)", patch)
        return result.reminder
    }

    public func memory() async throws -> MemoryPage {
        try await call("GET", "/v1/memory", Empty())
    }

    public func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> MemoryEntry {
        let result: MemoryResult = try await call("POST", "/v1/memory", MemoryAdd(kind: kind, line: line))
        return result.memory
    }

    public func rewrite(memory id: String, _ line: String?, seen: String) async throws -> MemoryEntry {
        let result: MemoryResult = try await call("PATCH", "/v1/memory/\(id)", MemoryLine(line: line, seen: seen))
        return result.memory
    }

    public func undo(memory id: String, seen: String) async throws -> MemoryEntry {
        let result: MemoryResult = try await call("PATCH", "/v1/memory/\(id)", MemoryUndo(seen: seen))
        return result.memory
    }

    public func undo(correction id: String) async throws -> Correction {
        let result: CorrectionResult = try await call("PATCH", "/v1/corrections/\(id)", CorrectionUndo())
        return result.correction
    }

    public func answer(learn id: String, _ answer: LearnAnswer) async throws -> Learn {
        let result: LearnResult = try await call("PATCH", "/v1/learn/\(id)", answer)
        return result.learn
    }

    public func consents() async throws -> [Consent] {
        let page: ConsentPage = try await call("GET", "/v1/consent", Empty())
        return page.topics
    }

    public func choose(_ choice: Consent.Choice, consent topic: String) async throws -> Consent {
        try await call("PUT", "/v1/consent/\(topic)", ConsentChange(choice))
    }

    public func registerPush(token: String, env: String) async throws {
        let _: JSONValue = try await call("PUT", "/v1/push-token", PushTokenBody(token: token, env: env))
    }

    // MARK: - 采集

    /// 入口的正文最多 1 MiB（1.1）：记录 1,000,000 字节，加上信封、补齐、外层的头，还在 1 MiB 以内。
    public nonisolated var maxBatchBytes: Int { 1_000_000 }

    /// `POST /v1/batches`，正文 `{"records": [记录, …]}`（接口 3.6）。
    public func upload(_ records: [Data]) async throws -> BatchReceipt {
        try await call(prepare(Envelope(method: "POST", path: "/v1/batches", json: BatchBody.json(records))))
    }

    /// 一块 512 KiB：base64 以后加上信封、补齐、加密层，外层正文约 683 KiB，在 1 MiB 以内（接口 3.7）。
    public nonisolated var maxChunkBytes: Int { 524_288 }

    public func held(_ sha256: [String]) async throws -> BlobsHeld {
        try await call("POST", "/v1/blobs/held", HeldBody(sha256: sha256))
    }

    public var paired: Bool {
        get throws {
            try readable()
            return identity != nil
        }
    }

    public func memos(_ extIDs: [String]) async throws -> [MemoText] {
        let r: MemosAnswer = try await call("POST", "/v1/memos", MemosBody(extIDs: extIDs))
        return r.memos
    }

    public func put(_ sha256: String, _ chunk: BlobChunk) async throws -> BlobPut {
        let r: PutResult = try await call("PUT", "/v1/blobs/sha256:\(sha256)", chunk)
        // `stored`、`exists` 是“传完了”，手机接着就会删录音：别的一律当没传成。
        switch (r.status, r.received) {
        case ("partial", let received?): return .partial(received: received)
        case ("stored", _): return .stored
        case ("exists", _): return .exists
        default: throw SecretaryError.outdated
        }
    }

    // MARK: - 一个请求

    private func pairedIdentity() throws -> Identity {
        try readable()
        guard let identity else { throw SecretaryError.notPaired }
        return identity
    }

    private func prepare(_ method: String, _ path: String, _ body: some Encodable) throws -> Prepared {
        try prepare(Envelope(method: method, path: path, body: body))
    }

    /// 按下发送的时刻折成 Mac 的时间：两边的钟差多少，请求签名的时刻就补多少，这里也一样。
    private func onMacClock(_ request: SendRequest) throws -> SendRequest {
        var request = request
        request.writtenMs += try pairedIdentity().credentials.clockOffsetMs
        return request
    }

    private func prepare(_ envelope: Envelope) throws -> Prepared {
        try prepare(envelope, pairedIdentity())
    }

    private func prepare(_ envelope: Envelope, _ identity: Identity) throws -> Prepared {
        let c = identity.credentials
        return try Self.prepare(envelope, keyID: c.deviceID,
                                signing: identity.signingKey, gateway: try KeyConfig.parseList(c.ohttpKeys)[0],
                                target: try address(endpoint == .local ? c.local : c.url), offsetMs: c.clockOffsetMs)
    }

    /// 配对内容里的地址。Mac 上还没接好 Cloudflare 隧道时 `url` 是空的：iPhone 连不了，说清楚。
    private func address(_ string: String) throws -> URL {
        guard !string.isEmpty, let url = URL(string: string) else {
            throw SecretaryError.badInvite("Mac 还没有外部地址（Cloudflare 隧道没接好），iPhone 连不上。接好后在 Mac 上重新生成二维码再扫。")
        }
        return url
    }

    private func call<T: Decodable>(_ method: String, _ path: String, _ body: some Encodable) async throws -> T {
        try await call(prepare(method, path, body))
    }

    private nonisolated func stream<Body: Encodable & Sendable>(_ method: String, _ path: String, _ body: @escaping @Sendable () async throws -> Body)
        -> AsyncThrowingStream<TurnEvent, any Error> {
        AsyncThrowingStream<TurnEvent, any Error> { continuation in
            let task = Task {
                do {
                    let prepared = try await self.prepare(method, path, body())
                    for try await line in Self.lines(prepared, session: self.session) {
                        continuation.yield(try JSONDecoder().decode(TurnEvent.self, from: line))
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// 发出去之前的一切：信封补齐、加密、签名。
    struct Prepared: Sendable {
        var request: URLRequest
        var sealed: SealedRequest
        var headers: SignedHeaders
        var envelope: Envelope
    }

    static func prepare(_ envelope: Envelope, keyID: String, signing: SigningKey, gateway: KeyConfig, target: URL,
                        offsetMs: Int) throws -> Prepared {
        let sealed = try SealedRequest.seal(envelope.plaintext, to: gateway)
        let created = Int((Double(Clock.nowMs + offsetMs) / 1000).rounded(.down))
        let headers = try SignedHeaders.make(body: sealed.body, keyID: keyID, created: created, key: signing)
        var request = URLRequest(url: target)
        request.httpMethod = "POST"
        request.httpBody = sealed.body
        // 显式写这几个头，盖掉 URLSession 自动加的（App 名、系统版本、系统语言）。
        for (name, value) in [("Content-Type", Wire.requestContentType), ("User-Agent", "lh"), ("Accept", "*/*"),
                              ("Accept-Language", "en"), ("Accept-Encoding", "identity"),
                              ("Content-Digest", headers.contentDigest), ("Signature-Input", headers.signatureInput),
                              ("Signature", headers.signature)] {
            request.setValue(value, forHTTPHeaderField: name)
        }
        return Prepared(request: request, sealed: sealed, headers: headers, envelope: envelope)
    }

    /// 普通接口：状态行之后的那一行是回答对象。
    private func call<T: Decodable>(_ prepared: Prepared) async throws -> T {
        var value: T?
        for try await line in Self.lines(prepared, session: session) where value == nil {
            value = try JSONDecoder().decode(T.self, from: line)
        }
        guard let value else {
            try Task.checkCancellation()        // 自己取消的，不是断线
            throw SecretaryError.incomplete
        }
        return value
    }

    /// 发出请求，把回答一块块解开，按 `\n` 切成行。第一行是状态：200/201 就交出后面的行；
    /// 不是就把下一行的错误对象（3.5）抛出去。
    static func lines(_ prepared: Prepared, session: URLSession) -> AsyncThrowingStream<Data, any Error> {
        AsyncThrowingStream<Data, any Error> { continuation in
            let task = Task {
                do {
                    let (bytes, response) = try await session.bytes(for: prepared.request, delegate: StayHome())
                    guard let http = response as? HTTPURLResponse else { throw SecretaryError.macUnreachable }      // 地址不是 http(s) 的
                    try await checkOuter(http, bytes: bytes)
                    var reader = ResponseReader(bytes.makeAsyncIterator())
                    var opener = ResponseOpener(sender: prepared.sealed.sender, nonce: try await reader.nonce())
                    var splitter = LineSplitter()
                    var status: Int?
                    var finished = false
                    while let (ciphertext, final) = try await reader.nextChunk() {
                        for line in splitter.feed(try opener.open(ciphertext, final: final)) {
                            guard let s = status else {
                                status = try JSONDecoder().decode(StatusLine.self, from: line).status
                                continue
                            }
                            guard s == 200 || s == 201 else {
                                throw try JSONDecoder().decode(ErrorLine.self, from: line).error(status: s)
                            }
                            continuation.yield(line)
                        }
                        finished = final
                    }
                    guard finished else { throw SecretaryError.incomplete }
                    continuation.finish()
                } catch let error as URLError {
                    continuation.finish(throwing: mapped(error))
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// 连不上的说法：手机没网，还是连不上家里的 Mac。
    static func mapped(_ error: URLError) -> any Error {
        switch error.code {
        case .notConnectedToInternet: SecretaryError.offline
        case .cancelled: CancellationError()
        default: SecretaryError.macUnreachable
        }
    }

    /// 外层状态（1.7）。外层错误谁都能伪造：只报出来，不删钥匙、不重新配对、不重发。
    static func checkOuter(_ response: HTTPURLResponse, bytes: URLSession.AsyncBytes) async throws {
        switch response.statusCode {
        case 200:
            // 别人答的（占了这个口的别的程序、要登录的 Wi-Fi）也会是 200。
            guard response.mimeType == Wire.responseContentType else { throw SecretaryError.badResponse }
        case 400:
            var body = Data()
            for try await b in bytes {
                body.append(b)
                if body.count == 4096 { break }
            }
            let type = (try? JSONDecoder().decode(Problem.self, from: body))?.type ?? ""
            if type.hasSuffix("#date") { throw SecretaryError.clockSkew }
            if type.hasSuffix("#ohttp-key") { throw SecretaryError.needsRepair }
            throw SecretaryError.undecryptable
        case 401:
            throw SecretaryError.rejected
        case 404, 413, 415:
            throw SecretaryError.appBug(status: response.statusCode)
        default:
            throw SecretaryError.macUnreachable
        }
    }

    /// 时差 = Mac 的时间 − 发出和收到的中点。来回拖得久的说不准中点在哪，不算（nil）：错过 60 秒，之后每个请求都会被拒。
    /// 来回多久看不受调钟影响的那个钟。
    private func offset(server: Int, sent: ContinuousClock.Instant) -> Int? {
        let trip = ContinuousClock.now - sent
        guard trip <= slowest else { return nil }
        return server - (Clock.nowMs - Int(trip / .milliseconds(2)))
    }
}

/// 外层叫转到别处的（307、308 之类）一律不跟：请求只去配对时给的那个地址。那个回答照外层的错处理，算连不上。
final class StayHome: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest) async -> URLRequest? { nil }
}

// MARK: - 请求和回答里的小对象

struct Empty: Codable, Sendable {}

struct PairBody: Encodable, Sendable {
    var code, name, platform, signPub: String
    var pushPub: String?
    var appVersion, osVersion: String

    enum CodingKeys: String, CodingKey {
        case code, name, platform
        case signPub = "sign_pub"
        case pushPub = "push_pub"
        case appVersion = "app_version"
        case osVersion = "os_version"
    }

    func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(code, forKey: .code)
        try c.encode(name, forKey: .name)
        try c.encode(platform, forKey: .platform)
        try c.encode(signPub, forKey: .signPub)
        try c.encode(pushPub, forKey: .pushPub)   // Mac 版写 null
        try c.encode(appVersion, forKey: .appVersion)
        try c.encode(osVersion, forKey: .osVersion)
    }
}

struct PairResult: Decodable {
    var deviceID: String
    var serverTimeMs: Int
    var `protocol`: Int

    enum CodingKeys: String, CodingKey {
        case `protocol`
        case deviceID = "device_id"
        case serverTimeMs = "server_time_ms"
    }
}

struct HelloBody: Encodable, Sendable {
    var appVersion, osVersion: String

    enum CodingKeys: String, CodingKey {
        case appVersion = "app_version"
        case osVersion = "os_version"
    }
}

struct SyncBody: Encodable, Sendable {
    var after: String
    var limit, wait: Int
}

struct EventsBody: Encodable, Sendable {
    var after: Int
}

struct PushTokenBody: Encodable, Sendable {
    var token, env: String
}

struct ReminderResult: Decodable {
    var reminder: Reminder
}

struct MemoryAdd: Encodable, Sendable {
    var kind: MemoryEntry.Kind
    var line: String
}

struct MemoryLine: Encodable, Sendable {
    var line: String?
    var seen: String

    enum CodingKeys: String, CodingKey { case line, seen }

    func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(line, forKey: .line)          // 不用了写 null
        try c.encode(seen, forKey: .seen)
    }
}

struct MemoryUndo: Encodable, Sendable {
    var status = "removed"
    var seen: String
}

struct MemoryResult: Decodable {
    var memory: MemoryEntry
}

struct CorrectionUndo: Encodable, Sendable {
    var status = "undone"
}

struct CorrectionResult: Decodable {
    var correction: Correction
}

struct LearnResult: Decodable {
    var learn: Learn
}

struct StatusLine: Decodable {
    var status: Int
}

struct ErrorLine: Decodable {
    var error: String
    var detail: String
    var turn: Int?
    /// `offset_mismatch`：Mac 已经收下的字节数。
    var received: Int?
    /// `missing_blobs`：Mac 还没有的文件。
    var missing: [String]?
    /// `changed`：记住的事里你点的那一条现在的样子。
    var memory: MemoryEntry?
    /// `changed`：你点的那张问发不发云端的卡片，现在的那一问和那条消息。
    var learn: Learn?
    var message: Message?

    func error(status: Int) -> SecretaryError {
        if status == 409 {
            switch error {
            case "offset_mismatch": if let received { return .offsetMismatch(received: received) }
            case "missing_blobs": if let missing { return .missingBlobs(missing) }
            case "changed":
                if let memory { return .memoryChanged(memory) }
                if let learn, let message { return .cardChanged(learn, message) }
            default: break
            }
        }
        return .api(status: status, code: error, detail: detail, turn: turn)
    }
}

struct HeldBody: Encodable, Sendable {
    var sha256: [String]
}

struct MemosBody: Codable, Sendable {
    var extIDs: [String]

    enum CodingKeys: String, CodingKey {
        case extIDs = "ext_ids"
    }
}

struct MemosAnswer: Codable, Sendable {
    var memos: [MemoText]
}

struct PutResult: Decodable {
    var status: String
    var received: Int?
}

struct Problem: Decodable {
    var type: String
}
