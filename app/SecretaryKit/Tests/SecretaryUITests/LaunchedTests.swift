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

    func open(_ mac: FakeMac = FakeMac(maxChunkBytes: 100_000), paired: Bool = false) -> Launched {
        let pairing = Pairing(deviceID: "dev_test0000000000", url: "u", local: "l", pairedMs: 1)
        let fake = FakeSecretaryClient(deviceID: paired ? pairing.deviceID : nil)
        let model = AppModel(client: fake, device: me, pairing: paired ? pairing : nil)
        return Launched(model: model, router: Router()) { [root] in
            CollectHub(collector: try Collector(root: root, sources: .init(), uploader: mac))
        }
    }

    /// 存着的文件读不了：说一句；能读了再打开，照启动时那样先找回录音。打开过的不再开第二个。
    @Test func opensOnceItCanBeRead() async throws {
        defer { try? FileManager.default.removeItem(at: root) }
        _ = try Collector(root: root, sources: .init(), uploader: FakeMac())
        try FakeRecorderEngine.writeSilence(seconds: 1, to: root.appending(path: "voice/recording-old.aac"))
        try Data("[]".utf8).write(to: root.appending(path: "voice/memos.json"))
        try chmod("voice/memos.json", 0o000)
        let app = open()
        app.start()
        #expect(app.collect == nil && app.collectFailure?.hasPrefix("这台设备上存的记录打不开：") == true)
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

    /// 连上了 Mac（hello 通了）：之前没送出去的马上送一轮，不用你点。
    @Test func sendsWhenTheMacAnswers() async throws {
        defer { try? FileManager.default.removeItem(at: root) }
        let mac = FakeMac()
        await mac.set(.unreachable)
        let app = open(mac, paired: true)
        let hub = try #require(app.collect)
        try await hub.collector.addNote("编的：等连上再送")
        await hub.upload()
        #expect(hub.status.pending == 1 && hub.notesProblem != nil)

        await mac.set(.accept)
        app.model.setActive(true)
        for _ in 0..<500 where hub.status.pending > 0 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(hub.status.pending == 0 && hub.status.notes.first?.state == .uploaded && hub.notesProblem == nil)
        app.model.setActive(false)
    }
}
