import Foundation
import SecretaryCore

/// 这个 App 发出去的记录的样例（`tests/vectors/collect-swift.json`，`make vectors` 生成）：编的数据走 App 真的那条路
/// （拼记录 → 发件箱 → 送），把假 Mac 收到的每一行原样写下来。Python 那边拿它测收件，两边对格式的理解不会走样。
/// 时刻、编号、时区、录音的字节都固定，同样的代码每次生成的字节一样。地点是伦敦的公共地标。
public enum CollectVectors {
    static let tz = TimeZone(identifier: "Europe/London")!
    /// 2026-07-14 12:00 UTC（伦敦夏令时 13:00）。
    static let capturedMs = 1_784_030_400_000

    public static func make() async throws -> Data {
        let root = FileManager.default.temporaryDirectory.appending(path: "lh-collect-vectors-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        var sent: [CollectPlatform: [Data]] = [:]
        for platform in [CollectPlatform.iphone, .mac] {
            let mac = FakeMac()
            let c = try Collector(root: root.appending(path: platform.rawValue), sources: .init(), uploader: mac, platform: platform,
                                  now: { capturedMs }, timeZone: { tz })
            if platform == .iphone { try await phone(c) }
            try await manual(c, platform == .iphone ? 1 : 4)
            await c.upload()
            sent[platform] = await mac.received
        }
        let phone = sent[.iphone]!, mac = sent[.mac]!
        let cases = try (phone + mac).map { line -> Case in
            Case(name: name(try JSONDecoder().decode(CollectRecord.self, from: line)), line: String(decoding: line, as: UTF8.self))
        }
        let file = File(about: about, timeZone: tz.identifier, capturedMs: capturedMs, cases: cases,
                        uploadBody: String(decoding: BatchBody.json(phone), as: UTF8.self),
                        macUploadBody: String(decoding: BatchBody.json(mac), as: UTF8.self))
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return try e.encode(file) + Data([0x0A])
    }

    static let about = """
        App 发出去的记录（docs/protocol.md 第 3、4 节），每种各几条。cases[].line 是一条记录的原文（App 发出去的字节），\
        upload_body、mac_upload_body 是 iPhone、Mac 各自的记录合成一批时 POST /v1/batches 的正文。数据全是编的，地点是伦敦的公共地标。\
        由 app/ 的 make vectors 生成，不要手改。
        """

    struct File: Encodable {
        var about: String
        var timeZone: String
        var capturedMs: Int
        var cases: [Case]
        var uploadBody: String
        var macUploadBody: String

        enum CodingKeys: String, CodingKey {
            case about, cases
            case timeZone = "time_zone"
            case capturedMs = "captured_ms"
            case uploadBody = "upload_body"
            case macUploadBody = "mac_upload_body"
        }
    }

    struct Case: Encodable {
        var name: String
        var line: String
    }

    static func name(_ r: CollectRecord) -> String {
        switch r.kind {
        case "location.visit" where r.payload["arrival_ms"] == nil: "\(r.kind)：不知道什么时候到的，只有离开时间"
        case "location.visit": "\(r.kind)：" + (r.tEventEndMs == nil ? "到了" : "离开了（同一个 ext_id 的第二版）")
        case "voice.memo": "\(r.kind)：" + (r.gone == true ? "手机上删了（gone）" : r.payload["continues"] == nil ? "一段录音" : "打断以后接着录的")
        case "owner.note": "\(r.source) \(r.kind)" + (r.payload["ref"] == nil ? "" : "：带标签")
        default: "\(r.source) \(r.kind)"
        }
    }

    static func uuid(_ n: Int) -> String {
        String(format: "1f2e3d4c-5b6a-4798-8a9b-%012d", n)
    }

    // MARK: - 编的数据

    /// 大英博物馆：到了，后来离开了（同一个 ext_id 的两版）；国家美术馆：不知道什么时候到的。两段录音：第二段接着第一段，
    /// 第一段送到以后又在手机上删了。
    static func phone(_ c: Collector) async throws {
        try await c.setVisits(true)
        let museum = (lat: 51.51939, lon: -0.12697)
        _ = await c.record(Visit(arrivalMs: 1_784_016_000_000, departureMs: nil, lat: museum.lat, lon: museum.lon, accuracyM: 35))
        _ = await c.record(Visit(arrivalMs: 1_784_016_000_000, departureMs: 1_784_025_000_000, lat: museum.lat, lon: museum.lon, accuracyM: 35))
        _ = await c.record(Visit(arrivalMs: nil, departureMs: 1_784_010_000_000, lat: 51.50893, lon: -0.12831, accuracyM: 40))
        let first = uuid(11), second = uuid(12)
        func memo(_ id: String, _ byte: UInt8, atMs: Int, stop: VoiceMemo.Stop, continues: String? = nil) async throws -> VoiceMemo {
            try Data(repeating: byte, count: 1200).write(to: c.voice.recordingURL(id))
            return try await c.addVoiceMemo(id: id, file: c.voice.recordingURL(id), startMs: atMs, endMs: atMs + 5000, durationS: 5,
                                            stop: stop, continues: continues)
        }
        let shown = try await memo(first, 1, atMs: 1_784_020_000_000, stop: .interrupted)
        _ = try await memo(second, 2, atMs: 1_784_020_010_000, stop: .user, continues: first)
        await c.upload()
        try await c.deleteVoiceMemo(shown)
    }

    static func manual(_ c: Collector, _ n: Int) async throws {
        try await c.addNote("编的：水表读数 0382.6", ref: "家里/水表", id: uuid(n))
        try await c.addNote("编的：车停在 B2 层 117 号\n靠东边的电梯", id: uuid(n + 1))
        try await c.addCorrection("编的：水表读数写错了，是 0328.6", of: uuid(n), id: uuid(n + 2))
    }
}
