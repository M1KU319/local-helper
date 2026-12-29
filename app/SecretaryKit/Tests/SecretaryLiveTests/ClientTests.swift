import CryptoKit
import Foundation
import Testing
import SecretaryCore
@testable import SecretaryLive

let mac = DeviceInfo(name: "测试 Mac", platform: .macos, appVersion: "1.0 (1)", osVersion: "macOS 27.2")
let phone = DeviceInfo(name: "测试 iPhone", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")

func collect(_ stream: AsyncThrowingStream<TurnEvent, any Error>) async throws -> [TurnEvent] {
    var out: [TurnEvent] = []
    for try await e in stream { out.append(e) }
    return out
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
        #expect(try await c.paired == false)   // 发件箱靠它决定送不送
        await #expect(throws: SecretaryError.notPaired) { try await c.sync(after: "0", limit: 10, wait: 0) }
        let pairing = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        #expect(pairing.deviceID.wholeMatch(of: /dev_[0-9a-f]{16}/) != nil)
        #expect(try await c.paired)
        let identity = try #require(try store.load())
        #expect(identity.credentials.deviceID == pairing.deviceID)
        #expect(identity.credentials.ohttpKeys == gateway.keyConfigs)
        #expect(identity.credentials.pushKeys.first?.k == 1)
        #expect(abs(identity.credentials.clockOffsetMs) < 1000)
        // iPhone 带推送公钥，后台记下的签名公钥就是本机这把。
        let pushPub = gateway.with { $0.pushPubs[pairing.deviceID] }
        #expect(pushPub == identity.pushKey?.publicKey.x963Representation.base64EncodedString())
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
        await #expect(throws: SecretaryError.api(status: 403, code: "bad_code", detail: "配对码不对、过期、用过或作废。", turn: nil)) {
            _ = try await client().pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: mac)
        }
    }

    @Test func macPairsWithoutPushKey() async throws {
        let c = try await paired(mac)
        let id = try #require(try store.load()).credentials.deviceID
        #expect(gateway.with { $0.pushPubs[id] } == .some(nil))
        #expect(try store.load()?.pushKey == nil)
        _ = c
    }

    @Test func everyEndpoint() async throws {
        let c = try await paired()

        let hello = try await c.hello(mac)
        #expect(hello.protocols == [1] && hello.serverVersion == "mock")

        let page = try await c.sync(after: "0", limit: 200, wait: 0)
        #expect(page.cursor == "2" && page.items.map(\.seq) == [1, 2] && !page.more)
        #expect(page.freshness["mac:gateway"]! == nil)
        await #expect(throws: SecretaryError.api(status: 409, code: "cursor_reset", detail: "游标比服务器最新的还大。", turn: nil)) {
            try await c.sync(after: "9", limit: 200, wait: 0)
        }

        let events = try await collect(c.send(SendRequest(conversationID: "c1", messageID: "q1", text: "你好",
                                                          tz: "Europe/London")))
        #expect((gateway.with { $0.envelopes.last! }["body"] as? [String: Any])?["tz"] as? String == "Europe/London")
        #expect(events.compactMap(\.n) == Array(0...6))
        #expect(events.contains(TurnEvent(n: nil, kind: .ping)))
        guard case .done(let done) = events.last?.kind else { Issue.record("\(events)"); return }
        #expect(done.message.text == "你好，世界。" && done.outgoing?.messages[0].content == "<人物1> 你好")

        let rest = try await collect(c.events(in: "c1", turn: 1, after: 4))
        #expect(rest.compactMap(\.n) == [5, 6])
        let envelope = gateway.with { $0.envelopes.last! }
        #expect(envelope["path"] as? String == "/v1/conversations/c1/turns/1/events")
        #expect((envelope["body"] as? [String: Any])?["after"] as? Int == 4)

        await #expect(throws: SecretaryError.api(status: 409, code: "turn_running", detail: "这个对话正在回答。", turn: 2)) {
            try await collect(c.send(SendRequest(conversationID: "c1", messageID: "q2", text: "busy")))
        }

        await #expect(throws: SecretaryError.api(status: 410, code: "erased", detail: "这个对话已经彻底删了。", turn: nil)) {
            try await collect(c.send(SendRequest(conversationID: "erased", messageID: "q3", text: "还在吗")))
        }

        try await c.cancel(in: "c1", turn: 1)
        let detail = try await c.detail(in: "c1", turn: 1)
        #expect(detail.record.outgoing == nil && detail.record.cloudCalled == false && detail.record.errorCode == "local_model")
        #expect(detail.explain == [ExplainSection(title: "查资料", lines: ["还没查完"])])

        #expect(try await c.banner(of: "c1/1") == Banner(title: "秘书", body: "有一件事要跟你说"))
        #expect(gateway.with { $0.envelopes.last!["method"] as? String } == "GET")
        await #expect(throws: SecretaryError.api(status: 410, code: "erased", detail: "这一条已经彻底删了。", turn: nil)) {
            try await c.banner(of: "p410")
        }

        let decisions = try await c.decisions(DecisionQuery(reminderID: "r1"))
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/decisions")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["reminder_id": "r1"])
        #expect(decisions.decisions.map(\.reminderID) == ["r1"] && decisions.decisions[0].basis == .said && !decisions.more)

        #expect(try await c.update(reminder: "r1", .done).status == .done)
        let cancelled = try await c.update(reminder: "r1", .cancelled(reason: "已经打过了"))
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["status": "cancelled", "reason": "已经打过了"])
        #expect(cancelled.status == .cancelled && cancelled.text == "打电话（已经打过了）")
        _ = try await c.update(reminder: "r1", .cancelled(reason: nil))
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["status": "cancelled"])
        let later = try await c.update(reminder: "r1", .due(500))
        #expect(later.dueMs == 500 && later.firedMs == nil)
        let skipped = try await c.update(reminder: "r1", .skipNext(dueMs: 100))
        let sent = gateway.with { $0.envelopes.last!["body"] as? [String: Any] }
        #expect(sent?["skip"] as? String == "next" && sent?["due_ms"] as? Int == 100 && sent?.count == 2)
        #expect(skipped.repeats?.text == "每天 08:00" && skipped.skippedMs == 100 && skipped.doneMs == nil && skipped.dueMs == 86_400_100)
        // 说的那一次已经不是下一次了：什么都不改。
        #expect(try await c.update(reminder: "r1", .skipNext(dueMs: 99)).dueMs == 100)

        let undone = try await c.undo(memory: "f1", seen: "妈妈叫王芳")
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/memory/f1")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["status": "removed", "seen": "妈妈叫王芳"])
        #expect(undone.status == .removed && undone.removedBy == "undo" && undone.turn == 1 && undone.kind == .fact)
        await #expect(throws: SecretaryError.api(status: 404, code: "not_found", detail: "没有这一条", turn: nil)) {
            try await c.undo(memory: "f404", seen: "x")
        }

        let kept = try await c.memory().memory
        #expect(gateway.with { $0.envelopes.last!["method"] as? String } == "GET")
        #expect(kept.map(\.line) == ["妈妈叫王芳"] && kept[0].section == "家人和朋友" && kept[0].valuesFilled == true)
        let edited1 = try await c.rewrite(memory: "f1", "妈妈叫赵敏", seen: "妈妈叫王芳")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["line": "妈妈叫赵敏", "seen": "妈妈叫王芳"])
        #expect(edited1.line == "妈妈叫赵敏" && edited1.originText == "你改的" && edited1.valuesFilled == false)
        let dropped = try await c.rewrite(memory: "f1", nil, seen: "妈妈叫王芳")
        #expect(gateway.with { ($0.envelopes.last!["body"] as? [String: Any])?["line"] is NSNull })      // 要写明 null，不是不写
        #expect(dropped.status == .removed && dropped.statusText == "已去掉")
        do {                                                                                             // 看到的那一句已经不是现在的
            _ = try await c.rewrite(memory: "f1", "妈妈叫李梅", seen: "妈妈叫王方")
            Issue.record("该说在别处改过了")
        } catch SecretaryError.memoryChanged(let now) {
            #expect(now.id == "f1" && now.line == "妈妈叫王芳")
        }
        let added = try await c.remember(.habit, "回答先说结论")
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/memory")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["kind": "habit", "line": "回答先说结论"])
        #expect(added.kind == .habit && added.section == nil && added.originText == "你写的" && added.turn == nil)

        #expect(try await c.consents().map(\.choice) == [.send, .stay, .ask])
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/consent")
        for (choice, sent) in [(Consent.Choice.send, true as Bool?), (.stay, false), (.ask, nil)] {
            #expect(try await c.choose(choice, consent: "health").choice == choice)
            #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/consent/health")
            let body = gateway.with { $0.envelopes.last!["body"] as? [String: Any] }
            #expect(body?.count == 1 && body?["send"] as? Bool == sent && (sent != nil || body?["send"] is NSNull))    // 先问我要写明 null
        }
        await #expect(throws: SecretaryError.api(status: 404, code: "not_found", detail: "没有这一类", turn: nil)) {
            try await c.choose(.send, consent: "love")
        }

        let unfixed = try await c.undo(correction: "k1")
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/corrections/k1")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["status": "undone"])
        #expect(unfixed.status == .undone && unfixed.turn == 2 && unfixed.line == "取消了提醒「打电话」（明天 09:00）")
        await #expect(throws: SecretaryError.api(status: 409, code: "changed", detail: "改完以后这一条又被改过了，没有撤销", turn: nil)) {
            try await c.undo(correction: "k409")
        }
        let yes = try await c.answer(learn: "l1", .yes)
        #expect(gateway.with { $0.envelopes.last!["path"] as? String } == "/v1/learn/l1")
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["answer": "yes"])
        #expect(yes.status == .yes && yes.habitID == "h4" && yes.answerText == "记下了（你的习惯）：邮件都用英文回")
        let edited = try await c.answer(learn: "l1", .edit("工作邮件都用英文回"))
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["answer": "edit", "line": "工作邮件都用英文回"])
        #expect(edited.status == .edited && edited.line == "工作邮件都用英文回")
        #expect(try await c.answer(learn: "l2", .always(seen: "健康、钱")).status == .always)
        #expect(gateway.with { $0.envelopes.last!["body"] as? [String: String] } == ["answer": "always", "seen": "健康、钱"])
        do {                                                                                             // 问的已经不是看到的那几类
            _ = try await c.answer(learn: "l2", .always(seen: "钱"))
            Issue.record("该说这张卡片换过了")
        } catch SecretaryError.cardChanged(let now, let card) {
            #expect(now.line == "健康、钱" && now.status == .asked && card.learnID == "l2" && card.seq == 31 && card.text.contains("健康、钱"))
        }

        try await c.registerPush(token: "abcd", env: "sandbox")
        let id = try #require(try store.load()).credentials.deviceID
        #expect(gateway.with { $0.pushTokens[id] } == ["token": "abcd", "env": "sandbox"])

        await #expect(throws: SecretaryError.api(status: 404, code: "not_found", detail: "没有这个接口。", turn: nil)) {
            try await c.update(reminder: "a/b", .done)
        }
    }

    @Test func batchUpload() async throws {
        let c = try await paired()
        func record(_ id: Int, text: String = "编的") -> Data {
            Data(#"{"ext_id":"\#(id)","kind":"note","payload":{"text":"\#(text)"},"source":"iphone:manual","t_captured_ms":2,"t_event_ms":1}"#.utf8)
        }
        #expect(try await c.upload([record(1), record(2)]) == BatchReceipt(records: 2, new: 2))
        let envelope = gateway.with { $0.envelopes.last! }
        #expect(envelope["method"] as? String == "POST" && envelope["path"] as? String == "/v1/batches")
        #expect(gateway.with { $0.batches.last!.map { $0["ext_id"] as! String } } == ["1", "2"])

        await #expect(throws: SecretaryError.api(status: 422, code: "bad_batch", detail: "有一条缺 source、kind 或 t_event_ms。", turn: nil)) {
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

    /// 照 tests/vectors/memos-python.json 取文字（接口 3.8）：信封里的 method、path、正文和例子一字不差；回答解出来的每一项都对。
    /// 例子里会变的值写成了占位（`<transcribed_ms>`），换成一个编的数再解。
    @Test func memosVector() async throws {
        let c = try await paired()
        let text = try String(contentsOf: vectorsDirectory.appending(path: "memos-python.json"), encoding: .utf8)
            .replacingOccurrences(of: "\"<transcribed_ms>\"", with: "1799748065000")
        let v = try JSONSerialization.jsonObject(with: Data(text.utf8)) as! [String: Any]
        var answers: [[MemoText]] = []
        for step in v["memos"] as! [[String: Any]] {
            let request = step["request"] as! [String: Any], body = request["body"] as! [String: Any]
            let answer = (step["response"] as! [String: Any])["body"] as! [String: Any]
            gateway.with { $0.memosAnswer = answer }
            let got = try await c.memos(body["ext_ids"] as! [String])
            let sent = gateway.with { $0.envelopes.last! }
            #expect(sent["method"] as? String == request["method"] as? String && sent["path"] as? String == request["path"] as? String)
            #expect((sent["body"] as! NSDictionary).isEqual(to: body), "\(step["note"]!)")
            let back = try JSONSerialization.jsonObject(with: JSONEncoder().encode(["memos": got])) as! NSDictionary
            #expect(back.isEqual(to: answer), "\(step["note"]!)：\(back)")
            answers.append(got)
        }
        let memo = "6b2f0c1e-4d3a-4e5b-9c7d-1a2b3c4d5e6f"
        #expect(answers[0][0] == MemoText(extID: memo, status: .done, text: "明天下午三点去看牙，带上次拍的片子\n下周一面试，有点紧张",
                                          segments: [.init(start: 1, end: 4, text: "明天下午三点去看牙，带上次拍的片子"),
                                                     .init(start: 6, end: 9, text: "下周一面试，有点紧张")],
                                          transcribedMs: 1_799_748_065_000))
        #expect(answers.map { $0.map(\.status) } == [[.done, .unknown], [.erased, .unknown]])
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
        _ = try await c.sync(after: "0", limit: 10, wait: 0)

        // Mac 换了钥匙：hello 拿到新的列表，之后用新的第一把。
        gateway.rotate()
        _ = try await c.hello(mac)
        #expect(try store.load()?.credentials.ohttpKeys == gateway.keyConfigs)
        _ = try await c.sync(after: "0", limit: 10, wait: 0)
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
            await #expect(throws: expected) { try await c.sync(after: "0", limit: 10, wait: 0) }
        }
        // 外层错误不删钥匙。
        #expect(try store.load() != nil)
    }

    @Test func clockTooFarOffIsReported() async throws {
        let c = try await paired()
        gateway.with { $0.clockSkewMs = 120_000 }
        await #expect(throws: SecretaryError.clockSkew) { try await c.sync(after: "0", limit: 10, wait: 0) }
    }

    @Test func tamperedOrCutResponses() async throws {
        let c = try await paired()
        gateway.with { $0.tamper = .swapChunks }
        await #expect(throws: SecretaryError.badResponse) {
            try await collect(c.send(SendRequest(conversationID: "c1", messageID: "q1", text: "你好")))
        }
        gateway.with { $0.tamper = .dropFinal }
        var seen: [TurnEvent] = []
        await #expect(throws: SecretaryError.incomplete) {
            for try await e in c.send(SendRequest(conversationID: "c1", messageID: "q1", text: "你好")) { seen.append(e) }
        }
        // 已收到的照样交出来。
        #expect(seen.last.map { if case .done = $0.kind { true } else { false } } == true)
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

    /// App 的界面状态接上真的客户端：配对、同步、问一句、答案落进缓存。
    @Test @MainActor func appModelOnTheLiveClient() async throws {
        let model = AppModel(client: client(), device: mac, store: nil, pairing: nil)
        try await model.pair(line: gateway.invite())
        model.setActive(false)
        #expect(model.isPaired)
        try await model.syncOnce(wait: 0)
        #expect(model.conversations.map(\.id) == ["c1"])
        model.send("你好", in: "c1")
        let deadline = ContinuousClock.now + .seconds(5)
        while model.live["c1"] != nil, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }
        #expect(model.messages(in: "c1").last(where: { $0.role == .assistant })?.text == "你好，世界。")
        #expect(model.cache.turn(TurnKey(conversationID: "c1", turn: 1))?.status == .done)
    }
}
