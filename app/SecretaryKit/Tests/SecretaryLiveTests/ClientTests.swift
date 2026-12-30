import CryptoKit
import Foundation
import Testing
import SecretaryCore
@testable import SecretaryLive

let mac = DeviceInfo(name: "测试 Mac", platform: .macos, appVersion: "1.0 (1)", osVersion: "macOS 27.2")
let phone = DeviceInfo(name: "测试 iPhone", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")

/// 一条手写的记录（编的）。
func record(_ id: Int, text: String = "编的") -> Data {
    Data(#"{"ext_id":"\#(id)","kind":"owner.note","payload":{"text":"\#(text)"},"source":"mac:manual","t_captured_ms":2,"t_event_ms":1}"#.utf8)
}

/// 对着假入口（同一套加密，库的服务端那一半）把每个接口走一遍。
struct ClientTests {
    let gateway = MockGateway()
    let store = MemoryCredentialStore()

    func client() -> LiveSecretaryClient {
        // 测试里不碰 Secure Enclave。
        LiveSecretaryClient(store: store, endpoint: .local, session: MockURLProtocol.session,
                            newSigningKey: { .software(P256.Signing.PrivateKey()) })
    }

    func paired(_ device: DeviceInfo = mac) async throws -> LiveSecretaryClient {
        let c = client()
        _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: device)
        return c
    }

    @Test func pairStoresEverything() async throws {
        let c = client()
        #expect(try await c.deviceID == nil)   // 发件箱靠它决定送不送
        await #expect(throws: SecretaryError.notPaired) { try await c.upload([record(1)]) }
        let pairing = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        #expect(pairing.deviceID.wholeMatch(of: /dev_[0-9a-f]{16}/) != nil)
        #expect(try await c.deviceID == pairing.deviceID)
        let identity = try #require(try store.load())
        #expect(identity.credentials.deviceID == pairing.deviceID)
        #expect(identity.credentials.ohttpKeys == gateway.keyConfigs)

        #expect(abs(identity.credentials.clockOffsetMs) < 1000)
        // 后台记下的签名公钥就是本机这把。
        #expect(gateway.with { $0.devices[pairing.deviceID]?.x963Representation } == identity.signingKey.publicKey.x963Representation)
        // 外层头照文档写。
        let h = gateway.with { $0.headers[0] }
        #expect(h["user-agent"] == "lh" && h["accept-language"] == "en" && h["accept-encoding"] == "identity")
        #expect(h["signature-input"]!.contains(#"keyid="pair""#))
        // 配对码只能用一次：Mac 上没有可用的码了，外层 401（1.6 第 3 步）。
        await #expect(throws: SecretaryError.noPairCode) {
            _ = try await client().pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: mac)
        }
        // 还有别的码时，码不对是里面的 403 bad_code。
        gateway.with { $0.codes = ["aaaa-bbbb-cccc"] }
        await #expect(throws: SecretaryError.api(status: 403, code: "bad_code", detail: "配对码不对、过期、用过或作废。")) {
            _ = try await client().pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: mac)
        }
    }

    /// 这个 App 不收推送：配对时不带推送公钥，iPhone 和 Mac 都一样；带的只有这几样。
    @Test func pairingSendsNoPushKey() async throws {
        for device in [phone, mac] {
            gateway.with { $0.codes = ["3fa1-09bc-77de"] }
            _ = try await client().pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: device)
        }
        let fields = gateway.with { $0.pairFields }
        #expect(fields == Array(repeating: ["code", "name", "platform", "sign_pub", "app_version", "os_version"], count: 2))
    }

    /// 问有没有在 Mac 上彻底删了：正文正好是种类和编号，种类每次都写；只把明确说删了的交出来。
    @Test func erasedIsAskedByKindAndID() async throws {
        let c = try await paired(phone)
        let ids = (0..<3).map { _ in UUID().uuidString.lowercased() }
        gateway.with { $0.erased = ["owner.note": [ids[1]], "voice.memo": ids] }
        for (kind, expected) in [("owner.note", [ids[1]]), ("owner.correction", []), ("voice.memo", ids)] {
            #expect(try await c.erased(kind: kind, among: ids) == expected)
            let sent = gateway.with { $0.envelopes.last! }
            #expect(sent["method"] as? String == "POST" && sent["path"] as? String == "/v1/memos")
            #expect((sent["body"] as! NSDictionary).isEqual(to: ["kind": kind, "ext_ids": ids]))
        }
    }

    /// 回答里别的状态、认不出的几条：跳过，不连累说清楚了的。没有 `memos`、它不是一组：是没答，抛错，不当成“一条都没删”。
    /// 没获准、外层拒了、回答丢了：原样抛。
    @Test func oddAnswersAboutErased() async throws {
        let c = try await paired(phone)
        let id = UUID().uuidString.lowercased()
        func ask(_ status: Int, _ answer: [String: Any]) async throws -> [String] {
            gateway.with { $0.memosAnswer = [["status": status], answer] }
            return try await c.erased(kind: "voice.memo", among: [id])
        }
        let odd: [Any] = [["ext_id": "a", "status": "done", "text": "编的"], ["ext_id": "b"], ["status": "erased"], ["ext_id": 5, "status": "erased"],
                          "erased", NSNull(), ["ext_id": id, "status": "erased"]]
        #expect(try await ask(200, ["memos": odd]) == [id])
        #expect(try await ask(200, ["memos": [Any]()]).isEmpty)
        let missing: [[String: Any]] = [[:], ["memos": NSNull()], ["memos": id], ["memos": ["ext_id": id, "status": "erased"]]]
        for answer in missing {
            await #expect(throws: SecretaryError.outdated) { try await ask(200, answer) }
        }
        await #expect(throws: SecretaryError.api(status: 403, code: "not_authorized", detail: "编的：没获准")) {
            try await ask(403, ["error": "not_authorized", "detail": "编的：没获准"])
        }
        gateway.with { $0.dropNextAnswer = true }
        await #expect(throws: SecretaryError.macUnreachable) { try await ask(200, ["memos": odd]) }
        gateway.with { $0.forcedOuter = (401, nil) }
        await #expect(throws: SecretaryError.rejected) { try await ask(200, ["memos": odd]) }
    }

    /// 这个 App 一共只用六个接口：从配对到送完一条录音、一条手写的、问一遍有没有删过，发出去的就是这些，别的一个都没有。
    @Test func onlySixEndpoints() async throws {
        let c = try await paired()
        let hello = try await c.hello(mac)
        #expect(hello.protocols == [1] && hello.serverVersion == "mock")
        let audio = Data("编的录音".utf8), sha = SHA256.hash(data: audio).map { String(format: "%02x", $0) }.joined()
        #expect(try await c.held([sha]) == BlobsHeld(held: [], missing: [sha], partial: [:]))
        guard case .stored = try await c.put(sha, BlobChunk(source: "iphone:voice", offset: 0, size: audio.count, mime: "audio/aac", data: audio)) else {
            Issue.record("没传成")
            return
        }
        _ = try await c.upload([record(1)])
        _ = try await c.erased(kind: "owner.note", among: [UUID().uuidString.lowercased()])
        try await c.forget()        // 只删本机的，不发请求
        let asked = gateway.with { $0.envelopes.map { "\($0["method"]!) \($0["path"]!)" } }
        #expect(asked == ["POST /v1/pair", "POST /v1/hello", "POST /v1/blobs/held", "PUT /v1/blobs/sha256:\(sha)", "POST /v1/batches",
                          "POST /v1/memos"])
        #expect(gateway.with { Set(($0.envelopes[1]["body"] as! [String: Any]).keys) } == ["app_version", "os_version"])
    }

    @Test func batchUpload() async throws {
        let c = try await paired()
        #expect(try await c.upload([record(1), record(2)]) == BatchReceipt(records: 2, new: 2))
        let envelope = gateway.with { $0.envelopes.last! }
        #expect(envelope["method"] as? String == "POST" && envelope["path"] as? String == "/v1/batches")
        #expect(gateway.with { $0.batches.last!.map { $0["ext_id"] as! String } } == ["1", "2"])

        await #expect(throws: SecretaryError.api(status: 422, code: "bad_batch", detail: "有一条缺 source、kind 或 t_event_ms。")) {
            try await c.upload([Data(#"{"kind":"note"}"#.utf8)])
        }

        // 最大的一批：记录加逗号正好 1,000,000 字节，外层还在 1 MiB 以内。
        let base = record(0, text: "").count
        var big = (0..<99).map { record(10 + $0, text: String(repeating: "x", count: 10_000 - base)) }
        big.append(record(9, text: String(repeating: "x", count: 1_000_000 - 99 - big.reduce(0) { $0 + $1.count } - base)))
        #expect(big.reduce(99) { $0 + $1.count } == c.maxBatchBytes)
        #expect(try await c.upload(big).records == 100)
        #expect(gateway.with { $0.lastBodySize } <= 1_048_576)
    }

    /// 照 tests/vectors/upload-python.json 一步一步发：信封里的 method、path、正文和例子里的一样，回答解出来也一样。
    @Test func uploadVector() async throws {
        let c = try await paired()
        let v = try JSONSerialization.jsonObject(with: Data(contentsOf: vectorsDirectory.appending(path: "upload-python.json")))
            as! [String: Any]
        for step in v["steps"] as! [[String: Any]] {
            let request = step["request"] as! [String: Any], body = request["body"] as! [String: Any]
            let response = step["response"] as? [String: Any]
            if response == nil { gateway.with { $0.dropNextAnswer = true } }
            let path = request["path"] as! String
            var got: Any?
            do {
                switch path {
                case "/v1/blobs/held":
                    let h = try await c.held(body["sha256"] as! [String])
                    got = ["held": h.held, "missing": h.missing, "partial": h.partial] as [String: Any]
                case "/v1/batches":
                    let records = try (body["records"] as! [[String: Any]]).map { try JSONSerialization.data(withJSONObject: $0) }
                    let r = try await c.upload(records)
                    got = ["records": r.records, "new": r.new, "same": r.same, "refused": r.refused]
                default:
                    let chunk = BlobChunk(source: body["source"] as! String, offset: body["offset"] as! Int, size: body["size"] as! Int, mime: body["mime"] as? String,
                                          data: Data(base64Encoded: body["data"] as! String)!)
                    switch try await c.put(String(path.dropFirst("/v1/blobs/sha256:".count)), chunk) {
                    case .partial(let received): got = ["status": "partial", "received": received, "size": chunk.size]
                    case .stored: got = ["status": "stored", "size": chunk.size]
                    case .exists: got = ["status": "exists"]
                    }
                }
            } catch SecretaryError.offsetMismatch(let received) {
                got = ["error": "offset_mismatch", "received": received]
            } catch SecretaryError.macUnreachable {
                got = nil
            }
            let sent = gateway.with { $0.envelopes.last! }
            #expect(sent["method"] as? String == request["method"] as? String && sent["path"] as? String == path)
            #expect((sent["body"] as! NSDictionary).isEqual(to: body), "\(step["note"]!)")
            if var expected = response?["body"] as? [String: Any] {
                expected["detail"] = nil
                #expect((got as? NSDictionary)?.isEqual(to: expected) == true, "\(step["note"]!)：\(String(describing: got))")
            } else {
                #expect(got == nil)
            }
        }
    }

    @Test func helloSetsTheClockOffsetAndNewKeys() async throws {
        let c = try await paired()
        // Mac 的钟快了 45 秒：hello 记下时差。
        gateway.with { $0.clockSkewMs = 45_000 }
        _ = try await c.hello(mac)
        let offset = try #require(try store.load()).credentials.clockOffsetMs
        #expect(abs(offset - 45_000) < 2_000)
        // 再快到 90 秒：不带时差就超过 60 秒，带着就只差 45 秒。
        gateway.with { $0.clockSkewMs = 90_000 }
        _ = try await c.upload([record(1)])

        // Mac 换了钥匙：hello 拿到新的列表，之后用新的第一把。
        gateway.rotate()
        _ = try await c.hello(mac)
        #expect(try store.load()?.credentials.ohttpKeys == gateway.keyConfigs)
        _ = try await c.upload([record(2)])
        #expect(gateway.with { $0.usedKeyIDs.suffix(2) } == [1, 2])
    }

    @Test func outerErrors() async throws {
        let c = try await paired()
        let cases: [(Int, Data?, SecretaryError)] = [
            (401, nil, .rejected),
            (400, Data(#"{"type":"https://iana.org/assignments/http-problem-types#date"}"#.utf8), .clockSkew),
            (400, Data(#"{"type":"https://iana.org/assignments/http-problem-types#ohttp-key"}"#.utf8), .needsRepair),
            (400, nil, .undecryptable),
            (415, nil, .appBug(status: 415)),
            (503, nil, .macUnreachable),
            (530, nil, .macUnreachable),
            (403, Data("<html>".utf8), .macUnreachable),
        ]
        for (status, body, expected) in cases {
            gateway.with { $0.forcedOuter = (status, body) }
            await #expect(throws: expected) { try await c.upload([record(1)]) }
        }
        // 外层错误不删钥匙。
        #expect(try store.load() != nil)
    }

    @Test func clockTooFarOffIsReported() async throws {
        let c = try await paired()
        gateway.with { $0.clockSkewMs = 120_000 }
        await #expect(throws: SecretaryError.clockSkew) { try await c.upload([record(1)]) }
    }

    /// 回答被换了次序、被截断：都不算收下，哪怕“收下了”那一行已经读到。发件箱因此留着，下次再送。
    @Test func tamperedOrCutResponses() async throws {
        let c = try await paired()
        gateway.with { $0.tamper = .swapChunks }
        await #expect(throws: SecretaryError.badResponse) { try await c.upload([record(1)]) }
        gateway.with { $0.tamper = .dropFinal }
        await #expect(throws: SecretaryError.incomplete) { try await c.upload([record(1)]) }
        #expect(SecretaryError.badResponse.lostAnswer && SecretaryError.incomplete.lostAnswer)
    }

    @Test func forgetDeletesTheKeys() async throws {
        let c = try await paired()
        try await c.forget()
        #expect(try store.load() == nil)
        await #expect(throws: SecretaryError.notPaired) { try await c.hello(mac) }
    }

    /// Mac 还没接好隧道时，配对内容里的 url 是空的：iPhone（连 url）给一句清楚的话，不崩。
    @Test func emptyRemoteAddress() async throws {
        let remote = LiveSecretaryClient(store: store, endpoint: .remote, session: MockURLProtocol.session,
                                         newSigningKey: { .software(P256.Signing.PrivateKey()) })
        var empty = try PairInvite(line: gateway.invite(), nowMs: Clock.nowMs)
        empty.url = ""
        await #expect(throws: SecretaryError.badInvite("Mac 还没有外部地址（Cloudflare 隧道没接好），iPhone 连不上。接好后在 Mac 上重新生成二维码再扫。")) {
            try await remote.pair(empty, as: phone)
        }
        // 连本机的照样能配。
        _ = try await client().pair(empty, as: mac)
    }

    @Test func badInvites() async throws {
        let c = client()
        let line = gateway.invite(ohttpKeys: Data([1, 2, 3]))
        await #expect(throws: SecretaryError.badInvite("配对内容里 Mac 的钥匙格式不对。")) {
            try await c.pair(PairInvite(line: line, nowMs: Clock.nowMs), as: mac)
        }
    }

    /// App 的界面状态接上真的客户端：配对、连上、叫发件箱送一轮。
    @Test @MainActor func appModelOnTheLiveClient() async throws {
        let c = client()
        let model = AppModel(client: c, device: mac, pairing: nil)
        var sent: BatchReceipt?
        model.onOnline = { sent = try? await c.upload([record(1)]) }
        try await model.pair(line: gateway.invite())
        #expect(model.isPaired)
        let deadline = ContinuousClock.now + .seconds(5)
        while sent == nil, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }
        #expect(sent == BatchReceipt(records: 1, new: 1) && model.connection == .online)
        model.setActive(false)
    }
}
