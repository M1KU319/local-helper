import CryptoKit
import Foundation
import Security
import Testing
import SecretaryCore
@testable import SecretaryLive

/// 内存里的钥匙串：照系统的规矩（没有的改不了、已经有的加不了），能读不出来，能在改到第几次以后停住（像 App 被杀了）。
final class FakeKeychain: Keychain, @unchecked Sendable {
    private let lock = NSLock()
    private var items: [String: Data] = [:]
    private var reading = errSecSuccess
    private var left = Int.max

    private func name(_ q: [String: Any]) -> String {
        "\(q[kSecAttrAccessGroup as String] as? String ?? "own")/\(q[kSecAttrAccount as String] as! String)"
    }

    var names: Set<String> { lock.withLock { Set(items.keys) } }
    subscript(_ name: String) -> Data? {
        get { lock.withLock { items[name] } }
        set { lock.withLock { items[name] = newValue } }
    }
    func answerReads(with status: OSStatus) { lock.withLock { reading = status } }
    func stop(after changes: Int) { lock.withLock { left = changes } }

    /// 改一次。停住以后什么都不做。
    private func change(_ work: () -> OSStatus) -> OSStatus {
        lock.withLock {
            guard left > 0 else { return errSecInternalError }
            let status = work()
            if status == errSecSuccess { left -= 1 }
            return status
        }
    }

    func read(_ query: [String: Any]) -> (OSStatus, Data?) {
        lock.withLock {
            guard reading == errSecSuccess else { return (reading, nil) }
            guard let data = items[name(query)] else { return (errSecItemNotFound, nil) }
            return (errSecSuccess, data)
        }
    }

    func add(_ item: [String: Any]) -> OSStatus {
        change {
            guard items[name(item)] == nil else { return errSecDuplicateItem }
            #expect(item[kSecAttrAccessible as String] as? String == kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly as String)
            items[name(item)] = item[kSecValueData as String] as? Data
            return errSecSuccess
        }
    }

    func update(_ query: [String: Any], _ changes: [String: Any]) -> OSStatus {
        change {
            guard let old = items[name(query)] else { return errSecItemNotFound }
            items[name(query)] = nil
            items[name(query.merging(changes) { $1 })] = changes[kSecValueData as String] as? Data ?? old
            return errSecSuccess
        }
    }

    func delete(_ query: [String: Any]) -> OSStatus {
        change { items.removeValue(forKey: name(query)) == nil ? errSecItemNotFound : errSecSuccess }
    }
}

/// 存着的配对：写到一半断了、读不出来、坏了，都不会没了、不会配错钥匙、不会被当成没配对。钥匙都是现生成的。
struct KeysTests {
    let keychain = FakeKeychain()
    var store: KeychainCredentialStore { KeychainCredentialStore(sharedGroup: "team.shared", keychain: keychain) }
    let gateway = MockGateway()

    func identity(_ id: String, at url: String = "u") -> Identity {
        Identity(credentials: Credentials(deviceID: id, url: url, local: url, ohttpKeys: gateway.keyConfigs, pushKeys: [PushKey(k: 1, pub: id)],
                                          clockOffsetMs: 0, pairedMs: 1),
                 signingKey: .software(P256.Signing.PrivateKey()), pushKey: P256.KeyAgreement.PrivateKey())
    }

    func signing(_ i: Identity?) -> Data? { i?.signingKey.publicKey.x963Representation }

    func client(_ store: any CredentialStore, made: @escaping @Sendable () -> Void = {}) -> LiveSecretaryClient {
        LiveSecretaryClient(store: store, endpoint: .local, session: MockURLProtocol.session, newSigningKey: {
            made()
            return .software(P256.Signing.PrivateKey())
        })
    }

    // MARK: 钥匙串

    @Test func keychainRoundTrip() throws {
        #expect(try store.load() == nil && store.pushSecrets() == nil)
        let first = identity("dev_1")
        try store.save(first)
        #expect(keychain.names == ["own/identity", "team.shared/push"])
        let loaded = try #require(try store.load())
        #expect(loaded.credentials == first.credentials && signing(loaded) == signing(first))
        #expect(loaded.pushKey?.rawRepresentation == first.pushKey?.rawRepresentation)
        let push = try #require(try store.pushSecrets())
        #expect(push.key.rawRepresentation == first.pushKey?.rawRepresentation && push.macKeys == first.credentials.pushKeys)
        try store.delete()
        #expect(keychain.names.isEmpty)
        #expect(try store.load() == nil)
    }

    /// 换一份的时候停在哪一步：配对都还在，设备编号和签名钥匙总是配套的（全是旧的或全是新的）。
    @Test func stoppedWhileReplacing() throws {
        let old = identity("dev_old"), new = identity("dev_new")
        try store.save(old)
        var done = false, steps = 0
        while !done {
            let keychain = FakeKeychain(), store = KeychainCredentialStore(sharedGroup: "team.shared", keychain: keychain)
            try store.save(old)
            keychain.stop(after: steps)
            done = (try? store.save(new)) != nil
            let left = try #require(try store.load())
            #expect(left.credentials.deviceID == (done ? "dev_new" : "dev_old"))
            #expect(signing(left) == signing(done ? new : old))
            #expect(left.pushKey != nil)
            steps += 1
        }
        #expect(steps > 1)
    }

    /// 第一次配对停在半路：还是没配对，再配一次就好。
    @Test func stoppedWhilePairing() throws {
        let new = identity("dev_new")
        keychain.stop(after: 1)
        #expect(throws: KeychainError.self) { try store.save(new) }
        #expect(try store.load() == nil)
        keychain.stop(after: .max)
        try store.save(new)
        #expect(try signing(store.load()) == signing(new))
    }

    // MARK: 读不出来

    /// 手机重启后还没解锁过：不是没配对。什么都不发、不生成新钥匙、存着的一个字节都不动；能读了接着用。
    @Test func lockedIsNotUnpaired() async throws {
        try store.save(identity("dev_0123456789abcdef", at: gateway.url))
        let before = keychain["own/identity"]
        keychain.answerReads(with: errSecInteractionNotAllowed)
        let c = client(store) { Issue.record("读不出来的时候生成了新钥匙") }
        #expect(c.atLaunch.pairing == nil && c.atLaunch.problem == .locked)
        let error = SecretaryError.keysUnreadable(.locked)
        await #expect(throws: error) { try await c.paired }
        await #expect(throws: error) { try await c.sync(after: "0", limit: 1, wait: 0) }
        await #expect(throws: error) { _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone) }
        await #expect(throws: error) { try await c.forget() }
        await #expect(throws: error) { try await c.reopenKeys() }
        #expect(keychain["own/identity"] == before)
        #expect(gateway.with { $0.headers.isEmpty })

        keychain.answerReads(with: errSecSuccess)
        #expect(try await c.reopenKeys()?.deviceID == "dev_0123456789abcdef")
        #expect(try await c.paired)
        #expect(keychain["own/identity"] == before)
    }

    /// 他点了“重新配对”，这一下其实读得出来了：用它，什么都不挪。
    @Test func repairReadsOnceMore() async throws {
        try store.save(identity("dev_0123456789abcdef"))
        keychain.answerReads(with: errSecInteractionNotAllowed)
        let c = client(store)
        keychain.answerReads(with: errSecSuccess)
        #expect(try await c.setKeysAside()?.deviceID == "dev_0123456789abcdef")
        #expect(keychain.names == ["own/identity", "team.shared/push"])
    }

    /// 真坏了：他点了才挪开、改名留着，再配一次；没点以前不动。忘掉配对时连放在一边的一起删。
    @Test func brokenKeychainIsKeptAside() async throws {
        try store.save(identity("dev_old"))
        let bad = Data("{坏了".utf8)
        keychain["own/identity"] = bad
        let c = client(store)
        #expect(c.atLaunch.problem == .broken)
        #expect(keychain["own/identity"] == bad)
        #expect(try await c.setKeysAside() == nil)
        #expect(keychain["own/identity.broken"] == bad && keychain["own/identity"] == nil && keychain["team.shared/push.broken"] != nil)
        #expect(try await !c.paired)
        let pairing = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        #expect(try store.load()?.credentials.deviceID == pairing.deviceID)
        #expect(keychain["own/identity.broken"] == bad)
        try await c.forget()
        #expect(keychain.names.isEmpty)
    }

    /// Mac 版的文件坏了、没有权限读：打得开，说得出是哪一种，文件不动；点了才改名留着。
    @Test func brokenFile() async throws {
        let url = FileManager.default.temporaryDirectory.appending(path: "lh-keys-\(UUID().uuidString)/credentials.json")
        defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
        let file = FileCredentialStore(url: url)
        try file.save(identity("dev_old"))
        let good = try Data(contentsOf: url)
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: url.path)
        guard case .refused? = client(file).atLaunch.problem else { Issue.record("没有权限读，说成了别的"); return }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        #expect(client(file).atLaunch.pairing?.deviceID == "dev_old")

        // 签名钥匙的种类不认识，也是坏了：不能拿别的种类的读法凑合。
        for bad in [Data(good.dropLast(20)), Data(String(decoding: good, as: UTF8.self).replacing(#""software""#, with: #""别的""#).utf8)] {
            try bad.write(to: url)
            let c = client(file)
            #expect(c.atLaunch.pairing == nil && c.atLaunch.problem == .broken)
            await #expect(throws: SecretaryError.keysUnreadable(.broken)) {
                _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: mac)
            }
            #expect(try Data(contentsOf: url) == bad)
            #expect(try await c.setKeysAside() == nil)
            #expect(try Data(contentsOf: url.deletingLastPathComponent().appending(path: "credentials.broken.json")) == bad)
            #expect(try file.load() == nil)
        }
    }

    // MARK: 删过的编号

    /// 主 App 放一份，通知扩展读：整个换掉；忘掉配对就没了。读不出来要抛错，不当成什么都没删。
    @Test func erasedIDsAreShared() throws {
        #expect(try store.erasedIDs() == [])
        try store.share(erased: ["m1", "c1"])
        try store.share(erased: ["m2"])
        #expect(try store.erasedIDs() == ["m2"] && keychain.names == ["team.shared/erased"])
        keychain.answerReads(with: errSecInteractionNotAllowed)
        #expect(throws: KeychainError.self) { try store.erasedIDs() }
        keychain.answerReads(with: errSecSuccess)
        try store.delete()
        #expect(keychain.names.isEmpty)
    }

    /// 删了以后才到的推送：不写原来的字。别的照写。
    @Test func aPushAboutSomethingErasedIsNotShown() {
        let push = PushMessage(v: 1, type: "proactive", conversationID: "c1", messageID: "m1", title: "秘书", body: "带两盒牛奶", tMs: 1)
        #expect(push.shown(erased: ["m1"]) == ("秘书", "这条已经删了") && push.shown(erased: ["c1"]) == ("秘书", "这条已经删了"))
        #expect(push.shown(erased: ["m2"]) == ("秘书", "带两盒牛奶"))
    }

    // MARK: 晚到的 hello

    /// hello 的回答还在路上，忘掉了配对：回来以后不把钥匙写回去。
    @Test func lateHelloDoesNotBringThePairingBack() async throws {
        let c = client(store)
        _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        let hold = Hold()
        gateway.with { $0.hold = hold }
        let hello = Task { try await c.hello(phone) }
        try await hold.arrived()
        try await c.forget()
        hold.open()
        await #expect(throws: SecretaryError.notPaired) { try await hello.value }
        #expect(try store.load() == nil)
        #expect(keychain.names.isEmpty)
    }

    // MARK: Mac 的回答认不出来

    /// 传一块的回答是没见过的状态、少了字段：抛错。当成“已经有了”的话，手机接着就把录音删了。
    @Test func unknownPutAnswerIsNotDone() async throws {
        let c = client(MemoryCredentialStore())
        _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        let chunk = BlobChunk(source: "iphone:voice", offset: 0, size: 3, mime: "audio/aac", data: Data("abc".utf8))
        func put(_ status: Int, _ answer: [String: Any]) async throws -> BlobPut {
            gateway.with { $0.putAnswer = [["status": status], answer] }
            return try await c.put(String(repeating: "a", count: 64), chunk)
        }
        for answer in [["status": "queued"], ["status": "partial"], ["status": ""]] {
            await #expect(throws: SecretaryError.outdated) { try await put(200, answer) }
        }
        await #expect(throws: SecretaryError.api(status: 409, code: "offset_mismatch", detail: "编的", turn: nil)) {
            try await put(409, ["error": "offset_mismatch", "detail": "编的"])
        }
        await #expect(throws: SecretaryError.api(status: 409, code: "missing_blobs", detail: "编的", turn: nil)) {
            try await put(409, ["error": "missing_blobs", "detail": "编的"])
        }
        guard case .partial(received: 2) = try await put(200, ["status": "partial", "received": 2]) else { Issue.record("partial"); return }
        guard case .exists = try await put(200, ["status": "exists"]) else { Issue.record("exists"); return }
        guard case .stored = try await put(201, ["status": "stored"]) else { Issue.record("stored"); return }
    }

    /// 地址答的不是 HTTP：报连不上，不崩。
    @Test func answerThatIsNotHTTP() async throws {
        final class Plain: URLProtocol, @unchecked Sendable {
            override class func canInit(with request: URLRequest) -> Bool { true }
            override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
            override func startLoading() {
                client!.urlProtocol(self, didReceive: URLResponse(url: request.url!, mimeType: "text/plain", expectedContentLength: 0, textEncodingName: nil),
                                    cacheStoragePolicy: .notAllowed)
                client!.urlProtocolDidFinishLoading(self)
            }
            override func stopLoading() {}
        }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [Plain.self]
        let c = LiveSecretaryClient(store: MemoryCredentialStore(), endpoint: .local, session: LiveSecretaryClient.session(configuration: configuration),
                                    newSigningKey: { .software(P256.Signing.PrivateKey()) })
        await #expect(throws: SecretaryError.macUnreachable) {
            _ = try await c.pair(PairInvite(line: gateway.invite(), nowMs: Clock.nowMs), as: phone)
        }
    }
}
