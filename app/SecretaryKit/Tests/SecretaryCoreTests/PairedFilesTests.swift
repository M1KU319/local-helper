import Foundation
import Testing
@testable import SecretaryCore

/// 本机存的对话是哪一次配对的（`Cache.owner`）：不是现在这一次的不接着用，没有配对的不留；忘掉配对把文件删掉。没送到的话只在忘掉配对时删。
/// 数据是编的。
@MainActor
struct PairedFilesTests {
    let c = "0c000000-0000-4000-8000-000000000001"
    let other = Pairing(deviceID: "dev_00000000000000ff", url: "u", local: "l", pairedMs: 2)

    var synced: SyncPage {
        SyncPage(items: [.conversation(seq: 1, Conversation(id: c, title: "旧 Mac 的事", createdMs: 1)),
                         .message(seq: 2, Message(id: "m1", conversationID: c, seq: 2, role: .assistant, proactive: true, text: "周五见", createdMs: 1,
                                                  deviceID: nil, turn: nil, place: 2))], cursor: "2", more: false, freshness: [:])
    }

    func chmod(_ url: URL, _ mode: Int) throws { try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: url.path) }

    func exists(_ url: URL) -> Bool { FileManager.default.fileExists(atPath: url.path) }

    func open(_ store: FileStore, _ pairing: Pairing?, keys: KeysProblem? = nil, _ client: any SecretaryClient = HeldClient()) -> AppModel {
        AppModel(client: client, device: me, store: store, pairing: pairing, keysProblem: keys)
    }

    /// 配着 `pairing`、同步过、有一句没送到的一份。
    func filled(_ store: FileStore, _ pairing: Pairing = .made) async throws {
        let m = open(store, pairing, HeldClient([synced]))
        try await m.syncOnce(wait: 0)
        m.send("带两盒牛奶", in: c)
        #expect(exists(store.cacheURL) && exists(store.unsentURL))
    }

    /// 只剩没送到的那句，从头同步。
    func expectFresh(_ m: AppModel, _ at: SourceLocation = #_sourceLocation) {
        #expect(m.cache.cursor == "0" && m.messages(in: c).map(\.text) == ["带两盒牛奶"] && m.cache.unsent.count == 1, sourceLocation: at)
        #expect(!m.conversations.contains { $0.title == "旧 Mac 的事" }, sourceLocation: at)
    }

    @Test func theSamePairingGoesOn() async throws {
        let store = tempStore()
        try await filled(store)
        let m = open(store, .made)
        #expect(m.cache.cursor == "2" && m.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶"])
    }

    /// 打开时配的是另一次。
    @Test func anotherPairing() async throws {
        let store = tempStore()
        try await filled(store)
        expectFresh(open(store, other))
        #expect(try !String(contentsOf: store.cacheURL, encoding: .utf8).contains("周五见"))
        expectFresh(open(store, other))
    }

    /// 文件这会儿读不了的时候重新配对（换了一台 Mac）：读得了以后，以前那台的对话和游标不回来。
    @Test func pairedWhileTheFilesAreUnreadable() async throws {
        let store = tempStore()
        try await filled(store, other)
        try chmod(store.cacheURL, 0o000)
        let m = open(store, nil)
        #expect(m.storageProblem != nil)
        try await m.pair(line: FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs))
        m.setActive(false)
        try chmod(store.cacheURL, 0o600)
        m.setActive(true)
        m.setActive(false)
        #expect(m.storageProblem == nil)
        expectFresh(m)
    }

    /// 真的没有配对：存的对话不留，文件删掉；没送到的话还在，配好以后可以再发。
    @Test func notPaired() async throws {
        let store = tempStore()
        try await filled(store)
        expectFresh(open(store, nil))
        #expect(!exists(store.cacheURL) && exists(store.unsentURL))
    }

    /// 钥匙读不出来，不是没配对：文件不动。读出来了、还是那一次的：接着用；他重新配了：不要了。
    @Test func keysUnreadable() async throws {
        let store = tempStore()
        try await filled(store)
        let before = try Data(contentsOf: store.cacheURL)
        var options = FakeSecretaryClient.Options.instant
        options.keys = .locked
        let mac = FakeSecretaryClient.demo(device: me, deviceID: Pairing.made.deviceID, options: options)
        let m = open(store, nil, keys: .locked, mac)
        #expect(m.cache.cursor == "2" && m.messages(in: c).count == 2)
        #expect(try Data(contentsOf: store.cacheURL) == before)
        await mac.set(keys: nil)
        await m.reopen()
        #expect(m.isPaired && m.cache.cursor == "2" && m.messages(in: c).count == 2)

        let gone = open(store, nil, keys: .broken)
        try await gone.setKeysAside()
        expectFresh(gone)
        #expect(!exists(store.cacheURL) && exists(store.unsentURL))
    }

    /// 忘掉配对：两个文件（连放在一边的坏的）都没有了，这台设备的开关还在。空间满了，写不进，照样删得掉。
    @Test(arguments: [false, true]) func forgettingRemovesTheFiles(_ full: Bool) async throws {
        var store = tempStore()
        let m = open(store, .made, HeldClient([synced]))
        m.setNotifications(true)
        try await m.syncOnce(wait: 0)
        m.send("带两盒牛奶", in: c)
        try Data("牛奶".utf8).write(to: JSONFile.broken(store.unsentURL))
        store.write = { _, _ in throw CocoaError(.fileWriteOutOfSpace) }
        let last = full ? open(store, .made) : m
        try await last.forgetPairing()
        #expect(!last.isPaired && last.conversations.isEmpty)
        #expect(try FileManager.default.contentsOfDirectory(atPath: store.directory.path) == ["device.json"])
        #expect(open(store, nil).notifications)
    }

    /// 删不掉：说清楚，不算忘掉，对话都还在，照常用；能删了再点一次就行。
    @Test func cannotBeRemoved() async throws {
        let store = tempStore()
        try await filled(store)
        let m = open(store, .made)
        try chmod(store.directory, 0o555)
        var said = ""
        do { try await m.forgetPairing() } catch { said = SecretaryError.message(error) }
        try chmod(store.directory, 0o755)
        #expect(said.contains("删不掉") && said.contains("没有忘掉配对"))
        #expect(m.isPaired && m.messages(in: c).count == 2)
        try await m.forgetPairing()
        #expect(!m.isPaired && !exists(store.cacheURL) && !exists(store.unsentURL))
    }

    /// 删到一半删不动了（放在一边的那份锁着）：已经删掉的重新存上，没送到的话不丢。
    @Test func removedHalfway() async throws {
        let store = tempStore()
        try await filled(store)
        let locked = JSONFile.broken(store.unsentURL)
        try Data("牛奶".utf8).write(to: locked)
        try FileManager.default.setAttributes([.immutable: true], ofItemAtPath: locked.path)
        defer { try? FileManager.default.setAttributes([.immutable: false], ofItemAtPath: locked.path) }
        let m = open(store, .made)
        await #expect(throws: SecretaryError.self) { try await m.forgetPairing() }
        #expect(m.isPaired)
        let again = open(store, .made)
        #expect(again.cache.cursor == "2" && again.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶"])
    }

    /// 文件删了，钥匙没忘成：还是配着的，对话和没送到的话重新存上。
    @Test func keysCannotBeForgotten() async throws {
        let store = tempStore()
        try await filled(store)
        let client = HeldClient(), m = open(store, .made, client)
        client.forgetError.withLock { $0 = SecretaryError.backendDown }
        await #expect(throws: SecretaryError.backendDown) { try await m.forgetPairing() }
        #expect(m.isPaired)
        let again = open(store, .made)
        #expect(again.cache.cursor == "2" && again.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶"])
    }

    /// 在 Mac 上删了的录音还没从手机上清完就忘掉了配对：记着是哪几条，清完了文件才没有。里面没有对话。
    @Test func erasedRecordingsAreStillKnown() async throws {
        let store = tempStore()
        let erase = SyncPage(items: [.erased(seq: 5, Erased(memos: ["memo-1"]))], cursor: "5", more: false, freshness: [:])
        let m = open(store, .made, HeldClient([synced, erase]))
        m.onErasedMemos = { _ in throw CancellationError() }
        for _ in 0..<2 { try await m.syncOnce(wait: 0) }
        try await m.forgetPairing()
        let again = open(store, nil)
        #expect(again.cache.erasedMemos == ["memo-1"] && again.conversations.isEmpty)
        #expect(try !String(contentsOf: store.cacheURL, encoding: .utf8).contains("周五见"))
        again.onErasedMemos = { _ in }
        await again.clearErasedMemos()
        #expect(!exists(store.cacheURL))
    }
}
