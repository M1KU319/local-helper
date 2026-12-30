import CryptoKit
import Foundation
import ObliviousX
import Synchronization
import SecretaryCore
@testable import SecretaryLive

/// 测试用的入口：照接口 1.6 的顺序检查外层，用 swift-nio-oblivious-http 的服务端那一半解请求、加密分块回答，
/// 按路径给假的回答。挂在 `URLProtocol` 上，每个测试一个主机名，互不干扰。
final class MockGateway: @unchecked Sendable {
    enum Tamper { case none, swapChunks, dropFinal }

    let host = "g\(UUID().uuidString.prefix(8).lowercased()).test"
    /// 以前的后台给的推送公钥：配对内容、hello 里还带着，App 不看。
    let macPush = P256.KeyAgreement.PrivateKey()
    private let lock = NSLock()

    // 下面这些都在 lock 里读写。
    private(set) var keys: [(id: UInt8, key: P256.KeyAgreement.PrivateKey)] = [(1, .init())]
    var clockSkewMs = 0
    var codes: Set<String> = ["3fa1-09bc-77de"]
    var forcedOuter: (status: Int, body: Data?)?
    var tamper = Tamper.none
    private(set) var devices: [String: P256.Signing.PublicKey] = [:]
    /// 每次配对的正文里有哪几样。
    private(set) var pairFields: [Set<String>] = []
    /// 你在 Mac 上彻底删了的：种类 → 编号。问 `/v1/memos` 时照它答。
    var erased: [String: [String]] = [:]
    /// 问 `/v1/memos` 回什么（加密层里面的状态行、回答）；nil 照常。
    var memosAnswer: [[String: Any]]?
    private(set) var usedKeyIDs: [UInt8] = []
    private(set) var envelopes: [[String: Any]] = []
    /// 收到的每批记录。
    private(set) var batches: [[[String: Any]]] = []
    /// 收下的文件、传到一半的（接口 3.7）。
    private(set) var files: [String: Data] = [:]
    private var partial: [String: Data] = [:]
    /// 下一个请求照常处理，但回答丢了（外层 502）。
    var dropNextAnswer = false
    /// 传一块回什么（加密层里面的状态行、回答）；nil 照常。
    var putAnswer: [[String: Any]]?
    /// 外层 200 回这个 `Content-Type`；nil 是对的那个。
    var contentType: String?
    /// 外层叫转到这里（307）。
    var redirect: URL?
    /// 正文发完了也不收尾，连接一直开着。
    var neverEnds = false
    /// 回答停在半路，等测试放行。
    var hold: Hold?
    /// 外层正文多少字节（最近一个）。
    private(set) var lastBodySize = 0
    private(set) var headers: [[String: String]] = []
    private var seen: Set<Data> = []

    nonisolated(unsafe) private static var registry: [String: MockGateway] = [:]
    private static let registryLock = NSLock()

    init() {
        Self.registryLock.withLock { Self.registry[host] = self }
    }

    static func find(_ host: String) -> MockGateway {
        registryLock.withLock { registry[host]! }
    }

    var url: String { "http://\(host)/lh" }

    func with<T>(_ body: (MockGateway) -> T) -> T { lock.withLock { body(self) } }

    /// 网关公钥列表（`application/ohttp-keys`），最新的在前。
    var keyConfigs: Data { keys.reduce(Data()) { $0 + KeyConfig(keyID: $1.id, publicKey: $1.key.publicKey).encoded } }

    /// 换一把新钥匙（新的在前，旧的还认）。
    func rotate() {
        lock.withLock { keys.insert((UInt8(keys.count + 1), .init()), at: 0) }
    }

    func invite(code: String = "3fa1-09bc-77de", expMs: Int = Clock.nowMs + 15 * 60_000, ohttpKeys: Data? = nil) -> String {
        let json: [String: Any] = [
            "lh_pair": 1, "url": url, "local": url, "code": code,
            "ohttp_keys": (ohttpKeys ?? keyConfigs).base64EncodedString(),
            "push_keys": [["k": 1, "pub": macPush.publicKey.x963Representation.base64EncodedString()]],
            "exp_ms": expMs,
        ]
        return String(decoding: try! JSONSerialization.data(withJSONObject: json), as: UTF8.self)
    }

    private var nowMs: Int { Clock.nowMs + clockSkewMs }

    // MARK: - 外层（1.6）

    func handle(_ request: URLRequest, body: Data) -> (Int, [String: String], Data) {
        lock.withLock { handleLocked(request, body: body) }
    }

    private func handleLocked(_ request: URLRequest, body: Data) -> (Int, [String: String], Data) {
        if let forced = forcedOuter {
            return (forced.status, forced.body == nil ? [:] : ["Content-Type": "application/problem+json"], forced.body ?? Data())
        }
        // 1. 只认 POST /lh 和这个 Content-Type。
        guard request.httpMethod == "POST", request.url?.path == "/lh" else { return (404, [:], Data()) }
        guard request.value(forHTTPHeaderField: "Content-Type") == Wire.requestContentType else { return (415, [:], Data()) }
        // 2. 三个头整条匹配正则。
        let h = ["content-digest", "signature-input", "signature"].map { request.value(forHTTPHeaderField: $0) ?? "" }
        headers.append(["content-digest": h[0], "signature-input": h[1], "signature": h[2],
                        "user-agent": request.value(forHTTPHeaderField: "User-Agent") ?? "",
                        "accept-language": request.value(forHTTPHeaderField: "Accept-Language") ?? "",
                        "accept-encoding": request.value(forHTTPHeaderField: "Accept-Encoding") ?? ""])
        guard let digest = h[0].wholeMatch(of: /sha-256=:([A-Za-z0-9+\/]{43}=):/),
              let input = h[1].wholeMatch(of: /lh=\("@method" "@path" "content-digest"\);created=([1-9][0-9]{9});keyid="(dev_[0-9a-f]{16}|pair)";alg="ecdsa-p256-sha256";tag="lh-1"/),
              let sig = h[2].wholeMatch(of: /lh=:([A-Za-z0-9+\/]{86}==):/)
        else { return (401, [:], Data()) }
        let keyID = String(input.2)
        // 3. 设备认得，或者有可用的配对码。
        guard keyID == "pair" ? !codes.isEmpty : devices[keyID] != nil else { return (401, [:], Data()) }
        // 4. 时间差不超过 60 秒。
        guard abs(Int(input.1)! - nowMs / 1000) <= 60 else {
            return (400, ["Content-Type": "application/problem+json"],
                    Data(#"{"type":"https://iana.org/assignments/http-problem-types#date"}"#.utf8))
        }
        let base = SignedHeaders.base(contentDigest: h[0], signatureParams: String(h[1].dropFirst(3)))
        let signature = Data(base64Encoded: String(sig.1))!
        // 5. 设备请求验签。
        if keyID != "pair", !verify(signature, base, devices[keyID]!) { return (401, [:], Data()) }
        // 正文最多 1 MiB。
        lastBodySize = body.count
        guard body.count <= 1_048_576 else { return (413, [:], Data()) }
        // 6. 摘要。
        guard Data(SHA256.hash(data: body)).base64EncodedString() == String(digest.1) else { return (401, [:], Data()) }
        // 7. 长度、最后一块标记、钥匙编号和算法。
        guard body.count > 89, (body.count - 89) % 1024 == 0, body[72] == 0x00 else { return (400, [:], Data()) }
        usedKeyIDs.append(body[0])
        guard let key = keys.first(where: { $0.id == body[0] })?.key, body[1..<7] == Data([0x00, 0x10, 0x00, 0x01, 0x00, 0x02]) else {
            return (400, ["Content-Type": "application/problem+json"],
                    Data(#"{"type":"https://iana.org/assignments/http-problem-types#ohttp-key"}"#.utf8))
        }
        // 8. 防重放。
        let enc = Data(body[7..<72])
        guard seen.insert(enc).inserted else { return (401, [:], Data()) }
        // 9. 解密。
        let (header, _) = OHTTPEncapsulation.parseRequestHeader(encapsulatedRequest: body)!
        var decapsulator = try! OHTTPEncapsulation.StreamingRequestDecapsulator(requestHeader: header,
                                                                               mediaType: Wire.requestLabel, privateKey: key)
        guard let plaintext = try? decapsulator.decapsulate(content: body[73...], final: true),
              plaintext.count % 1024 == 0,
              let envelope = try? JSONSerialization.jsonObject(with: plaintext) as? [String: Any]
        else { return (400, [:], Data()) }
        envelopes.append(envelope)
        let lines = route(envelope, keyID: keyID, base: base, signature: signature)
        if dropNextAnswer {
            dropNextAnswer = false
            return (502, [:], Data())
        }
        return (200, ["Content-Type": contentType ?? Wire.responseContentType],
                respond(lines, recipient: decapsulator.recipient, enc: header.encapsulatedKey))
    }

    private func verify(_ signature: Data, _ base: String, _ key: P256.Signing.PublicKey) -> Bool {
        guard let s = try? P256.Signing.ECDSASignature(rawRepresentation: signature) else { return false }
        return key.isValidSignature(s, for: Data(base.utf8))
    }

    // MARK: - 里面的接口

    private func route(_ envelope: [String: Any], keyID: String, base: String, signature: Data) -> [Any] {
        let method = envelope["method"] as! String, path = envelope["path"] as! String
        let body = envelope["body"] as! [String: Any]
        if keyID == "pair" {
            guard method == "POST", path == "/v1/pair" else { return error(403, "forbidden", "配对请求只能调 /v1/pair。") }
            let code = body["code"] as! String
            guard codes.contains(code) else { return error(403, "bad_code", "配对码不对、过期、用过或作废。") }
            let pub = try! P256.Signing.PublicKey(x963Representation: Data(base64Encoded: body["sign_pub"] as! String)!)
            guard verify(signature, base, pub) else { return error(400, "bad_request", "签名对不上。") }
            codes.remove(code)
            let id = "dev_" + (0..<8).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
            devices[id] = pub
            pairFields.append(Set(body.keys))
            return [["status": 201], ["device_id": id, "server_time_ms": nowMs, "protocol": 1]]
        }
        switch (method, path) {
        case ("POST", "/v1/hello"):
            return [["status": 200],
                    ["device_id": keyID, "protocols": [1], "server_version": "mock", "server_time_ms": nowMs,
                     "ohttp_keys": keyConfigs.base64EncodedString(),
                     "push_keys": [["k": 1, "pub": macPush.publicKey.x963Representation.base64EncodedString()]]]]
        case ("POST", "/v1/batches"):
            // 一批记录（3.6）：缺 source、kind、t_event_ms 的整批不收；引用的文件没有回 409 missing_blobs。
            let records = body["records"] as! [[String: Any]]
            guard records.allSatisfy({ $0["source"] is String && $0["kind"] is String && $0["t_event_ms"] is Int }) else {
                return error(422, "bad_batch", "有一条缺 source、kind 或 t_event_ms。")
            }
            let missing = records.flatMap { ($0["blobs"] as? [[String: Any]] ?? []).map { $0["sha256"] as! String } }
                .filter { files[$0] == nil }
            guard missing.isEmpty else {
                return [["status": 409], ["error": "missing_blobs", "detail": "文件还没传", "missing": missing]]
            }
            batches.append(records)
            return [["status": 200], ["records": records.count, "new": records.count, "same": 0, "refused": 0]]
        case ("POST", "/v1/blobs/held"):
            let shas = body["sha256"] as! [String]
            return [["status": 200], ["held": shas.filter { files[$0] != nil }, "missing": shas.filter { files[$0] == nil },
                                      "partial": partial.filter { shas.contains($0.key) }.mapValues(\.count)]]
        case ("POST", "/v1/memos") where memosAnswer != nil:
            return memosAnswer!
        case ("POST", "/v1/memos"):
            let erased = Set(erased[body["kind"] as! String] ?? [])
            return [["status": 200], ["memos": (body["ext_ids"] as! [String]).filter(erased.contains).map { ["ext_id": $0, "status": "erased"] }]]
        case ("PUT", _) where path.hasPrefix("/v1/blobs/sha256:") && putAnswer != nil:
            return putAnswer!
        case ("PUT", _) where path.hasPrefix("/v1/blobs/sha256:"):
            // 传文件的一块（3.7）。
            let sha = String(path.dropFirst("/v1/blobs/sha256:".count))
            if files[sha] != nil {
                partial[sha] = nil
                return [["status": 200], ["status": "exists"]]
            }
            let have = partial[sha] ?? Data(), size = body["size"] as! Int
            guard body["offset"] as! Int == have.count else {
                return [["status": 409], ["error": "offset_mismatch", "detail": "从收到的地方接着传", "received": have.count]]
            }
            let now = have + Data(base64Encoded: body["data"] as! String)!
            guard now.count == size else {
                partial[sha] = now
                return [["status": 200], ["status": "partial", "received": now.count, "size": size]]
            }
            partial[sha] = nil
            guard SHA256.hash(data: now).map({ String(format: "%02x", $0) }).joined() == sha else {
                return [["status": 422], ["error": "hash_mismatch", "detail": "指纹对不上", "expected": sha, "actual": ""]]
            }
            files[sha] = now
            return [["status": 201], ["status": "stored", "size": size]]
        default:
            return error(404, "not_found", "没有这个接口。")
        }
    }

    private func error(_ status: Int, _ code: String, _ detail: String) -> [Any] {
        [["status": status], ["error": code, "detail": detail]]
    }

    // MARK: - 回答（1.4、1.5）

    /// 一行一块，最后一块是空的。要调换两块的，把回答那一行拆成两块。
    private func respond(_ lines: [Any], recipient: HPKE.Recipient, enc: Data) -> Data {
        var chunks = lines.map { Wire.line(try! JSONSerialization.data(withJSONObject: $0)) }
        if tamper == .swapChunks {
            let answer = chunks.removeLast()
            chunks += [Data(answer.prefix(100)), Data(answer.dropFirst(100))]
        }
        var response = try! OHTTPEncapsulation.StreamingResponse(context: recipient, encapsulatedKey: enc,
                                                                 mediaType: Wire.responseLabel, ciphersuite: Wire.suite)
        var sealed = chunks.map { try! response.encapsulate($0, final: false) }
        let nonce = sealed[0].prefix(32)
        sealed[0] = sealed[0].dropFirst(32)
        let final = try! response.encapsulate(Data(), final: true)
        if tamper == .swapChunks { sealed.swapAt(1, 2) }
        var body = Data(nonce)
        for s in sealed { body += VarInt.encode(UInt64(s.count)) + s }
        if tamper != .dropFinal { body += Data([0x00]) + final }
        return body
    }
}

/// 一道门：Mac 已经处理完了，回答停在这里，放行才送出去。
final class Hold: Sendable {
    private let arrivals = Mutex(0)
    private let gate = DispatchSemaphore(value: 0)

    func wait() {
        arrivals.withLock { $0 += 1 }
        gate.wait()
    }

    func arrived() async throws {
        while arrivals.withLock({ $0 }) == 0 { try await Task.sleep(for: .milliseconds(1)) }
    }

    func open() { gate.signal() }
}

/// 把请求交给对应主机名的假入口。回答分成 100 字节一段送出，像流一样。
final class MockURLProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body = request.httpBody ?? Self.read(request.httpBodyStream!)
        let gateway = MockGateway.find(request.url!.host!)
        if let to = gateway.with({ $0.redirect }) {
            var next = request
            next.url = to
            let answer = HTTPURLResponse(url: request.url!, statusCode: 307, httpVersion: "HTTP/1.1", headerFields: ["Location": to.absoluteString])!
            client!.urlProtocol(self, wasRedirectedTo: next, redirectResponse: answer)
            // 不跟的话，这个 307 就是回答；跟了的话，系统不再理这一头。
            client!.urlProtocol(self, didReceive: answer, cacheStoragePolicy: .notAllowed)
            return client!.urlProtocolDidFinishLoading(self)
        }
        let (status, headers, data) = gateway.handle(request, body: body)
        gateway.with { $0.hold }?.wait()
        client!.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                                              headerFields: headers)!,
                            cacheStoragePolicy: .notAllowed)
        var i = 0
        while i < data.count {
            client!.urlProtocol(self, didLoad: data[i..<min(i + 100, data.count)])
            i += 100
        }
        if !gateway.with({ $0.neverEnds }) { client!.urlProtocolDidFinishLoading(self) }
    }

    override func stopLoading() {}

    static func read(_ stream: InputStream) -> Data {
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buffer, maxLength: buffer.count)
            guard n > 0 else { break }
            data.append(buffer, count: n)
        }
        return data
    }

    static var session: URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [MockURLProtocol.self]
        return LiveSecretaryClient.session(configuration: configuration)
    }
}
