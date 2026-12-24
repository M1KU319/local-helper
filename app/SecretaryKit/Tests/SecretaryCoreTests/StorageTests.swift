import Foundation
import Testing
@testable import SecretaryCore

/// 存盘：存不进、读不出、文件坏了、游标重置，没送达的话都还在，界面上说得出来。数据是编的。
@MainActor
struct StorageTests {
    let c = "0c000000-0000-4000-8000-000000000001"

    func chmod(_ url: URL, _ mode: Int) throws {
        try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: url.path)
    }

    func open(_ store: FileStore, _ client: any SecretaryClient = HeldClient()) -> AppModel {
        AppModel(client: client, device: me, store: store, pairing: .made)
    }

    /// 没有这个文件是空的。
    func read(_ url: URL) throws -> String { String(decoding: try JSONFile.read(url) ?? Data(), as: UTF8.self) }

    var synced: SyncPage {
        SyncPage(items: [.conversation(seq: 1, Conversation(id: c, title: "周五的事", createdMs: 1)),
                         .message(seq: 2, Message(id: "m1", conversationID: c, seq: 2, role: .assistant, proactive: true, text: "周五见", createdMs: 1,
                                                  deviceID: nil, turn: nil))], cursor: "2", more: false, freshness: [:])
    }

    /// 发到一半 App 没了：重开以后这句还在，标着没送到，用同一个编号再发；Mac 收下以后文件里就没有它了。
    @Test func undeliveredSurvivesRestart() async throws {
        let store = tempStore()
        let first = open(store, HeldClient([synced]))
        try await first.syncOnce(wait: 0)
        first.send("带两盒牛奶", in: c)
        let id = first.messages(in: c).last!.id

        let client = HeldClient()
        let again = open(store, client)
        #expect(again.messages(in: c).map(\.id) == ["m1", id])
        #expect(again.cache.unsent[id] != nil && again.live.isEmpty)
        #expect(try !read(store.cacheURL).contains("牛奶"))

        again.resend(id, in: c)
        var q = again.messages(in: c).last!
        #expect(again.cache.unsent[id] == nil)
        q.seq = 3
        q.turn = 1
        client.push(.accepted(turn: 1, message: q, conversation: nil), n: 0)
        await eventually { again.live[c]?.turn == 1 }
        #expect(try !read(store.unsentURL).contains("牛奶"))
        #expect(open(store).messages(in: c).last?.seq == 3)
    }

    /// 目录只读：不崩，界面上说；内存里的照常用；能写了下一次就存上。
    @Test func readOnlyFolder() async throws {
        let store = tempStore()
        let client = HeldClient([synced])
        let m = open(store, client)
        try chmod(store.directory, 0o555)
        defer { try? chmod(store.directory, 0o755) }
        try await m.syncOnce(wait: 0)
        m.send("带两盒牛奶", in: c)
        m.setNotifications(true)
        #expect(m.storageProblem?.contains("还没送到的 1 句话") == true)
        #expect(m.messages(in: c).count == 2 && m.notifications)

        try chmod(store.directory, 0o755)
        try await m.syncOnce(wait: 0)
        #expect(m.storageProblem == nil)
        let again = open(store)
        #expect(again.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶"] && again.notifications)
    }

    @Test func diskFull() async throws {
        var store = tempStore()
        store.write = { _, _ in throw CocoaError(.fileWriteOutOfSpace) }
        let m = open(store, HeldClient([synced]))
        try await m.syncOnce(wait: 0)
        #expect(m.storageProblem == "存不进这台设备（空间满了）。新来的只在内存里，App 一关就没了；能存了会自动再存。")
        #expect(m.messages(in: c).count == 1)
    }

    /// 删的那一刻存不进：游标也没存上，下次打开从老地方接着同步，删除通知再来一次。
    @Test func eraseSurvivesFailedSave() async throws {
        let store = tempStore()
        let erase = SyncPage(items: [.erased(seq: 5, Erased(conversations: [c]))], cursor: "5", more: false, freshness: [:])
        let m = open(store, HeldClient([synced, erase]))
        try await m.syncOnce(wait: 0)
        try chmod(store.directory, 0o555)
        try await m.syncOnce(wait: 0)
        try chmod(store.directory, 0o755)
        #expect(m.conversations.isEmpty)
        let again = open(store, HeldClient([erase]))
        #expect(again.cache.cursor == "2")
        try await again.syncOnce(wait: 0)
        #expect(open(store).conversations.isEmpty)
    }

    /// 缓存坏了：不悄悄当成空的。坏的那份改名留着、说一声、从头同步；没送到的话在另一个文件里，还在。
    @Test func brokenCache() async throws {
        let store = tempStore()
        let first = open(store, HeldClient([synced]))
        try await first.syncOnce(wait: 0)
        first.send("带两盒牛奶", in: c)
        try Data(#"{"cursor":"2","conversa"#.utf8).write(to: store.cacheURL)

        let erase = SyncPage(items: [.erased(seq: 5, Erased(messages: ["m1"]))], cursor: "5", more: false, freshness: [:])
        let again = open(store, HeldClient([synced, erase]))
        #expect(again.brokenFiles == ["cache.broken.json"])
        let aside = store.directory.appending(path: "cache.broken.json")
        #expect(try read(aside) == #"{"cursor":"2","conversa"#)
        #expect(again.cache.cursor == "0" && again.messages(in: c).map(\.text) == ["带两盒牛奶"])
        #expect(again.title(of: c) == "带两盒牛奶")
        try await again.syncOnce(wait: 0)
        #expect(again.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶"] && again.title(of: c) == "周五的事")
        #expect(FileManager.default.fileExists(atPath: aside.path))
        again.dismissBrokenFiles()
        #expect(again.brokenFiles == [])

        // 坏的那份里可能有刚删的：来了删除就扔掉。
        try await again.syncOnce(wait: 0)
        #expect(!FileManager.default.fileExists(atPath: aside.path))
    }

    @Test func otherBrokenFiles() async throws {
        let store = tempStore()
        try Data("[{".utf8).write(to: store.unsentURL)
        try Data("}".utf8).write(to: store.deviceURL)
        let m = open(store, HeldClient([synced]))
        #expect(m.brokenFiles == ["unsent.broken.json", "device.broken.json"])
        try await m.syncOnce(wait: 0)
        #expect(try read(store.directory.appending(path: "unsent.broken.json")) == "[{")
        #expect(open(store).brokenFiles == [])
    }

    /// 文件在、却读不了（手机重启后还没解锁过，系统就在后台打开了 App）：不当成空的，也不拿空的盖上去；读得了再读。
    @Test func unreadableIsNotEmpty() async throws {
        let store = tempStore()
        let first = open(store, HeldClient([synced]))
        try await first.syncOnce(wait: 0)
        first.send("带两盒牛奶", in: c)
        for url in [store.cacheURL, store.unsentURL] { try chmod(url, 0o000) }
        let m = open(store, HeldClient([synced]))
        #expect(m.storageProblem != nil && m.brokenFiles.isEmpty)
        try await m.syncOnce(wait: 0)
        m.send("再买点盐", in: c)
        for url in [store.cacheURL, store.unsentURL] { try chmod(url, 0o600) }
        m.setActive(true)
        #expect(m.storageProblem == nil)
        #expect(m.messages(in: c).map(\.text) == ["周五见", "带两盒牛奶", "再买点盐"])
        #expect(open(store).messages(in: c).map(\.text) == ["周五见", "带两盒牛奶", "再买点盐"])
    }

    /// 读不出来时已经在内存里同步过、正停在半路的那一页，等文件读出来以后才到：不拿它的游标盖过去，不然中间那段永远不来了。
    @Test func pageInFlightWhenTheFilesOpen() async throws {
        let store = tempStore()
        try await open(store, HeldClient([synced])).syncOnce(wait: 0)
        try chmod(store.cacheURL, 0o000)
        let client = HeldClient([synced])
        let m = open(store, client)
        try await m.syncOnce(wait: 0)
        let late = Task { try? await m.syncOnce(wait: 50) }
        await client.longPoll.arrived()
        try chmod(store.cacheURL, 0o600)
        m.setActive(true)
        client.add(SyncPage(items: [], cursor: "777", more: false, freshness: [:]))
        await client.longPoll.open()
        await late.value
        #expect(m.cache.cursor == synced.cursor)
    }

    /// 游标重置只清同步来的：没送到的话还在，正在送的那句标成没送到、可以再发。
    @Test func cursorResetKeepsUndelivered() async throws {
        let store = tempStore()
        let client = HeldClient([synced])
        let m = open(store, client)
        try await m.syncOnce(wait: 0)
        m.send("带两盒牛奶", in: c)
        let id = m.messages(in: c).last!.id
        client.add(error: SecretaryError.api(status: 409, code: "cursor_reset", detail: "", turn: nil))
        try await m.syncOnce(wait: 0)
        for x in [m, open(store)] {
            #expect(x.messages(in: c).map(\.id) == [id])
            #expect(x.cache.unsent[id] != nil && x.live.isEmpty)
        }
    }

    /// 重新配对也一样留着；自己点忘掉配对，磁盘上什么都不剩。
    @Test func forgettingRemovesEverything() async throws {
        let store = tempStore()
        let m = AppModel(client: HeldClient([synced]), device: me, store: store, pairing: Pairing(deviceID: "d", url: "u", local: "l", pairedMs: 1))
        try await m.syncOnce(wait: 0)
        m.send("带两盒牛奶", in: c)
        try Data("牛奶".utf8).write(to: store.directory.appending(path: "unsent.broken.json"))
        try await m.forgetPairing()
        #expect(!m.isPaired && m.conversations.isEmpty)
        for url in try FileManager.default.contentsOfDirectory(at: store.directory, includingPropertiesForKeys: nil) {
            let text = try read(url)
            #expect(!text.contains("牛奶") && !text.contains("周五"), "\(url.lastPathComponent)")
        }
    }

    /// 已经装着的 Mac 版存的那份：没写是哪一次配对的，没有删过的编号，没送到的话写在缓存里。照样读得出：对话从头同步，
    /// 没送到的话留着，搬进单独的文件。
    @Test func olderCacheFile() async throws {
        let store = tempStore()
        var cache = Cache()
        _ = cache.apply(synced)
        var json = try #require(try JSONSerialization.jsonObject(with: JSONEncoder().encode(cache)) as? [String: Any])
        json["erased"] = nil
        json["erasedMemos"] = nil
        json["unsent"] = ["old": "连不上"]
        var messages = try #require(json["messages"] as? [String: [[String: Any]]])
        messages[c]!.append(["id": "old", "conversation_id": c, "role": "user", "proactive": false, "text": "带两盒牛奶", "created_ms": 9])
        json["messages"] = messages
        try JSONSerialization.data(withJSONObject: json).write(to: store.cacheURL)

        let m = open(store)
        #expect(m.brokenFiles == [] && m.cache.cursor == "0")
        #expect(m.messages(in: c).map(\.id) == ["old"] && m.cache.unsent["old"] != nil)
        #expect(try read(store.unsentURL).contains("牛奶") && !read(store.cacheURL).contains("牛奶"))
    }
}
