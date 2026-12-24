import Foundation
import Testing
@testable import SecretaryCollect
@testable import SecretaryCore
@testable import SecretaryUI

/// 在 Mac 上彻底删了一条录音，从同步收到通知到手机上什么都不剩：真的存盘、真的采集那一层，Mac 是假的。
@MainActor
struct ErasedRecordingTests {
    let root = FileManager.default.temporaryDirectory.appending(path: "lh-erased-\(UUID().uuidString)")
    let me = DeviceInfo(name: "编的手机", platform: .ios, appVersion: "1.0 (1)", osVersion: "iOS 27.2")
    let fake: FakeSecretaryClient

    init() {
        fake = .demo(device: me, deviceID: "dev_test0000000000", options: .init(pace: .zero, deltaPace: .zero))
    }

    /// 打开 App：读存下的、接上录音那一层。
    func open() throws -> (AppModel, CollectHub) {
        let model = AppModel(client: fake, device: me, store: FileStore(directory: root), pairing: nil)
        let hub = CollectHub(collector: try Collector(root: root, sources: .init(), uploader: FakeMac(maxChunkBytes: 100_000)))
        Launch.connect(model, hub)
        return (model, hub)
    }

    func left(_ id: String) throws -> [String] {
        try FileManager.default.subpathsOfDirectory(atPath: root.path).filter { path in
            path.contains(id) || (try? Data(contentsOf: root.appending(path: path)))?.range(of: Data(id.utf8)) != nil
        }.filter { $0 != "cache.json" }     // 编号记在“删过的”里，不是内容
    }

    /// 清理没做成（录音那个文件夹写不了）：编号和游标一起在磁盘上；重开以后先清干净再找回，录音不会被捡回来。
    @Test func cleaningGoesOnAfterRestart() async throws {
        defer { try? FileManager.default.removeItem(at: root) }
        let id = "5d0f8c2e-3b7a-4f1e-9c6d-8a2b4e6f1a3c", voice = root.appending(path: "voice")
        do {
            let (model, hub) = try open()
            try await model.syncOnce(wait: 0)
            let file = root.appending(path: "voice/recording-\(id).aac")
            try FakeRecorderEngine.writeSilence(seconds: 1, to: file)
            try await hub.collector.addVoiceMemo(id: id, file: file, startMs: 1, endMs: 1001)
            await fake.erase(memo: id)
            try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: voice.path)
            try await model.syncOnce(wait: 0)
            #expect(model.cache.erasedMemos == [id])
            #expect(hub.status.memos.isEmpty && hub.recorder.failure?.contains("下次接着删") == true)
        }
        #expect(try !left(id).isEmpty)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: voice.path)

        let (model, hub) = try open()
        #expect(model.cache.erasedMemos == [id])
        await hub.beforeRecovery()
        #expect(try left(id).isEmpty && model.cache.erasedMemos.isEmpty)
        #expect(try await hub.collector.recoverVoice().found.isEmpty)
        #expect(await hub.collector.status().memos.isEmpty)
        #expect(try open().0.cache.erasedMemos.isEmpty)
    }
}
