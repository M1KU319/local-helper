import Foundation
import Testing
@testable import SecretaryCollect
@testable import SecretaryCore
@testable import SecretaryUI

/// App 启动时什么都还读不出来（iPhone 重启后没解锁过，系统在后台把它叫起来）：不崩，能读了再打开、接着用。
@MainActor
struct LaunchedTests {
    let root = FileManager.default.temporaryDirectory.appending(path: "lh-launch-\(UUID().uuidString)")
    let me = DeviceInfo(name: "编的手机", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")

    func chmod(_ path: String, _ mode: Int) throws {
        try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: root.appending(path: path).path)
    }

    func open() -> Launched {
        let fake = FakeSecretaryClient.demo(device: me, deviceID: nil, options: .init(pace: .zero, deltaPace: .zero))
        let model = AppModel(client: fake, device: me, store: FileStore(directory: root), pairing: nil)
        return Launched(model: model, router: Router(), screen: nil, fake: nil) { [root] in
            CollectHub(collector: try Collector(root: root, sources: .init(), uploader: FakeMac(maxChunkBytes: 100_000)))
        }
    }

    /// 上次留下的一段没收尾的录音。
    func leaveRecording() throws {
        _ = try Collector(root: root, sources: .init(), uploader: FakeMac())
        try FakeRecorderEngine.writeSilence(seconds: 1, to: root.appending(path: "voice/recording-old.aac"))
    }

    /// 采集的文件读不了：说一句；能读了再打开，照启动时那样先找回录音。打开过的不再开第二个。
    @Test func collectOpensOnceItCanBeRead() async throws {
        defer { try? FileManager.default.removeItem(at: root) }
        try leaveRecording()
        try Data("[]".utf8).write(to: root.appending(path: "voice/memos.json"))
        try chmod("voice/memos.json", 0o000)
        let app = open()
        app.start()
        #expect(app.collect == nil && app.collectFailure?.hasPrefix("采集打不开：") == true)
        await app.reopen()
        #expect(app.collect == nil)

        try chmod("voice/memos.json", 0o600)
        await app.reopen()
        let hub = try #require(app.collect)
        #expect(app.collectFailure == nil)
        for _ in 0..<500 where hub.status.memos.first?.state != .uploaded { try await Task.sleep(for: .milliseconds(10)) }
        #expect(hub.status.memos.map(\.id) == ["old"] && hub.status.memos.first?.state == .uploaded)
        await app.reopen()
        #expect(app.collect === hub)
    }

    /// 本机存的内容还没读出来：哪些录音在 Mac 上删了不知道，先不打开采集；读出来了，先清掉删了的，再找回。
    @Test func collectWaitsForTheCache() async throws {
        defer { try? FileManager.default.removeItem(at: root) }
        try leaveRecording()
        var cache = Cache()
        _ = cache.apply(SyncPage(items: [.erased(seq: 1, Erased(memos: ["old"]))], cursor: "1", more: false, freshness: [:]))
        try FileStore(directory: root).save(cache)
        try FileManager.default.moveItem(at: root.appending(path: "voice/recording-old.aac"), to: root.appending(path: "voice/old.aac"))
        try chmod("cache.json", 0o000)
        let app = open()
        app.start()
        #expect(app.collect == nil && app.collectFailure != nil)

        try chmod("cache.json", 0o600)
        await app.reopen()
        let hub = try #require(app.collect)
        for _ in 0..<500 where !app.model.cache.erasedMemos.isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        await hub.refresh()
        #expect(hub.status.memos.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: root.appending(path: "voice/old.aac").path))
    }

    /// 坏了的文件各说一句：丢了什么、怎么补回来。
    @Test func everyBrokenFileIsExplained() {
        let text = RootView.broken(["cache.broken.json", "state.broken.json", "calendar.broken.json", "memos.broken.json"])
        for part in ["对话", "健康和运动", "日历", "录音的清单", "memos.broken.json"] { #expect(text.contains(part)) }
        #expect(!text.contains("开关"))
    }
}
