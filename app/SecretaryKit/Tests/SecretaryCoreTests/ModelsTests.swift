import Foundation
import Testing
@testable import SecretaryCore

/// 和 Mac 来往的几个对象，照接口的 JSON 读；旧版留在这台设备上的文件只数、不动。
struct ModelsTests {
    @Test func pairInvite() throws {
        let now = 1_796_817_600_000
        let line = FakeSecretaryClient.sampleInvite(nowMs: now)
        let invite = try PairInvite(line: line, nowMs: now)
        #expect(invite.code == "3fa1-09bc-77de" && invite.local == "http://127.0.0.1:8091/lh")
        #expect(invite.expMs == now + 15 * 60_000)
        #expect(throws: SecretaryError.self) { try PairInvite(line: line, nowMs: now + 16 * 60_000) }
        #expect(throws: SecretaryError.self) { try PairInvite(line: "3fa1-09bc-77de", nowMs: now) }
        let v2 = line.replacingOccurrences(of: "\"lh_pair\":1", with: "\"lh_pair\":2")
        #expect(throws: SecretaryError.badInvite("配对格式是第 2 版，这个 App 只认第 1 版，先更新 App。")) {
            try PairInvite(line: v2, nowMs: now)
        }
    }

    /// 以前的后台给的配对内容、hello 里还带着推送公钥、有没有云端：不看，照样读得出。
    @Test func retiredFieldsAreIgnored() throws {
        let now = 1_796_817_600_000
        let line = FakeSecretaryClient.sampleInvite(nowMs: now).replacingOccurrences(of: "\"lh_pair\":1", with: "\"lh_pair\":1,\"push_keys\":\"AAAA\"")
        #expect(try PairInvite(line: line, nowMs: now).code == "3fa1-09bc-77de")
        let least = #"{"device_id":"dev_1","protocols":[1],"server_version":"5.5","server_time_ms":5"#
        #expect(try JSONDecoder().decode(Hello.self, from: Data((least + "}").utf8))
                == Hello(deviceID: "dev_1", protocols: [1], serverVersion: "5.5", serverTimeMs: 5))
        #expect(try JSONDecoder().decode(Hello.self, from: Data((least + #","ohttp_keys":"QUJD","push_keys":"AAAA","cloud":true}"#).utf8))
                == Hello(deviceID: "dev_1", protocols: [1], serverVersion: "5.5", serverTimeMs: 5, ohttpKeys: "QUJD"))
    }

    @Test func jsonValueRoundTrip() throws {
        let value: JSONValue = ["text": "带两盒牛奶", "n": 1.5, "on": true, "none": .null, "list": [1, "二"]]
        #expect(try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value)) == value)
        #expect(value["text"]?.string == "带两盒牛奶" && value["n"]?.number == 1.5 && value["没有"] == nil)
    }

    /// 旧版的对话缓存、没装成块的定位点、日历的清单还在：说得出是哪几个，打开以后原样还在，一个字节没动。
    @Test func oldFilesAreLeftAlone() throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "lh-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(FileStore(directory: dir).leftovers.isEmpty)
        let old = ["cache.json": "编的旧对话", "unsent.json": "编的没送到的话", "device.broken.json": "{",
                   "collect/calendar.json": "编的日历", "collect/track.jsonl": "编的定位点"]
        try FileManager.default.createDirectory(at: dir.appending(path: "collect"), withIntermediateDirectories: true)
        for (name, text) in old { try Data(text.utf8).write(to: dir.appending(path: name)) }
        #expect(FileStore(directory: dir).leftovers == ["cache.json", "unsent.json", "device.broken.json", "collect/calendar.json", "collect/track.jsonl"])
        for (name, text) in old { #expect(try Data(contentsOf: dir.appending(path: name)) == Data(text.utf8)) }
    }

    /// 这个目录标成不进 iCloud 备份。
    @Test func theFolderIsNotBackedUp() throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "lh-test-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = FileStore(directory: dir)
        #expect(try store.directory.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
    }
}
