import Foundation
import Testing
import SecretaryCore
@testable import SecretaryCollect

/// 旧版攒在发件箱里、这一版不要的（健康、运动、日历、连续的定位点）：挪到一边，不送、不删，也不挡新的。数据是编的。
struct RetiredTests {
    let dir = TempDir()

    func collector(_ mac: FakeMac = FakeMac()) throws -> Collector {
        try Collector(root: dir.url, sources: .init(), uploader: mac, platform: .iphone, now: { t0 }, timeZone: { TimeZone(identifier: "UTC")! })
    }

    func line(_ source: String, _ kind: String, _ id: String) -> String {
        #"{"ext_id":"\#(id)","kind":"\#(kind)","payload":{"note":"编的"},"source":"\#(source)","t_captured_ms":1,"t_event_ms":1}"#
    }

    /// 照旧版的样子写一个发件箱文件。返回文件名和里面的字节。
    @discardableResult
    func old(_ seq: Int, _ category: String, _ lines: [String], in folder: String = "outbox") throws -> (name: String, bytes: Data) {
        let box = dir.url.appending(path: folder)
        try FileManager.default.createDirectory(at: box, withIntermediateDirectories: true)
        let name = String(format: "%012d-%@-%d-%@.jsonl", seq, category, lines.count, UUID().uuidString.lowercased())
        let bytes = Data(lines.map { $0 + "\n" }.joined().utf8)
        try bytes.write(to: box.appending(path: name))
        return (name, bytes)
    }

    func files(_ folder: String) throws -> [String: Data] {
        let box = dir.url.appending(path: folder)
        guard FileManager.default.fileExists(atPath: box.path) else { return [:] }
        return try FileManager.default.contentsOfDirectory(at: box, includingPropertiesForKeys: nil)
            .reduce(into: [:]) { $0[$1.lastPathComponent] = try Data(contentsOf: $1) }
    }

    /// 不要的类整个文件原样挪走，一个字节不变；旧隔离区里的旧类不动。旧版攒下的到访、新写的照送。送多少轮都不碰挪走的。
    @Test func removedCategoriesAreSetAside() async throws {
        let health = try old(1, "health", (0..<3).map { line("iphone:health", "health.sample", "h\($0)") })
        try old(2, "location", [line("iphone:location", "location.visit", "旧的到访")])
        let motion = try old(3, "motion", [line("iphone:motion", "motion.activity", "m")])
        let calendar = try old(4, "calendar", [line("iphone:calendar", "calendar.event", "c")])
        let refused = try old(5, "calendar", [line("iphone:calendar", "calendar.event", "不收的")], in: "outbox-quarantine")

        let mac = FakeMac()
        for _ in 0..<2 {                                    // 重开一次也一样
            let c = try collector(mac)
            let note = try await c.addNote("编的：新写的")
            await c.upload()
            let s = await c.status()
            #expect(s.pending == 0 && s.quarantined == 0 && s.uploadError == nil && s.retired == 6)
            #expect(await mac.ids.contains(note.id))
            #expect(try files("outbox-retired") == [health.name: health.bytes, motion.name: motion.bytes, calendar.name: calendar.bytes])
            #expect(try files("outbox-quarantine") == [refused.name: refused.bytes])
            #expect(try files("outbox").isEmpty)
        }
        #expect(await mac.kinds == ["location.visit", "owner.note", "owner.note"])
    }

    /// 一个“位置”文件里又有到访、又有连续的定位点：只挪走定位点那几行，到访照送。分到一半被杀，再来一遍，一条不多。
    @Test func onlyTheTracksLeaveTheLocationFile() async throws {
        let track = line("iphone:location", "location.track", "t"), visits = ["a", "b"].map { line("iphone:location", "location.visit", $0) }
        let mixed = try old(1, "location", [visits[0], track, visits[1]])
        let tracks = try old(2, "location", [track])
        for _ in 0..<2 {
            let c = try collector()
            #expect(try c.outbox.entries().count == 1)
            #expect(try c.outbox.records(in: c.outbox.entries()[0]) == visits.map { Data($0.utf8) })
            #expect(await c.status().retired == 2)
            let aside = try files("outbox-retired")
            #expect(aside.count == 2 && aside[tracks.name] == tracks.bytes && aside.values.allSatisfy { $0 == tracks.bytes })
            try mixed.bytes.write(to: c.outbox.directory.appending(path: mixed.name))       // 两份都写好了、原来的还没删
        }
        let mac = FakeMac()
        let c = try collector(mac)
        await c.upload()
        #expect(await mac.ids == ["a", "b"])
        #expect(await c.status().retired == 2)
    }

    /// 这时挪不动（那个目录建不了）：照样打得开；旧的一条都不送，新的照送，说一句。挪得动了，下一轮就挪好，不用重开。
    @Test func whatCannotBeMovedIsStillNotSent() async throws {
        try old(1, "health", [line("iphone:health", "health.sample", "h")])
        try old(2, "location", [line("iphone:location", "location.track", "t"), line("iphone:location", "location.visit", "a")])
        let blocker = dir.url.appending(path: "outbox-retired")
        try Data("挡着".utf8).write(to: blocker)
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<1)
        let note = try await c.addNote("编的")
        await c.upload()
        #expect(await mac.ids == [visitID(0), note.id])
        var s = await c.status()
        #expect(s.uploadError == CollectError.retiredStuck.message && s.retired == 1 && s.quarantined == 0)
        #expect(try files("outbox").count == 2)

        try FileManager.default.removeItem(at: blocker)
        await c.upload()
        s = await c.status()
        #expect(await mac.ids == [visitID(0), note.id, "a"])
        #expect(s.uploadError == nil && s.retired == 2 && s.pending == 0)
        #expect(try files("outbox-retired").count == 2)
    }

    /// 旧版别的文件（没装成块的定位点、日历的清单、对话的缓存）：不读、不送、不改、不删。
    @Test func otherOldFilesAreLeftAlone() async throws {
        let names = ["collect/track.jsonl", "collect/calendar.json", "cache.json", "unsent.json", "device.json"]
        try FileManager.default.createDirectory(at: dir.url.appending(path: "collect"), withIntermediateDirectories: true)
        for name in names { try Data("编的 \(name)".utf8).write(to: dir.url.appending(path: name)) }
        let mac = FakeMac()
        let c = try collector(mac)
        try await c.addNote("编的")
        await c.upload()
        #expect(await mac.kinds == ["owner.note"])
        #expect(await c.status().broken.isEmpty)
        for name in names { #expect(try Data(contentsOf: dir.url.appending(path: name)) == Data("编的 \(name)".utf8)) }
    }

    /// 送之前再查一遍种类：类对、种类不对的录音记录也不出去，放进隔离区。
    @Test func theLastCheckBeforeSending() async throws {
        try old(1, "voice", [line("iphone:voice", "voice.transcript", "x")])
        try old(2, "manual", [line("iphone:manual", "owner.memory", "y")])
        let mac = FakeMac()
        let c = try collector(mac)
        try c.outbox.addVisits(0..<1)
        await c.upload()
        #expect(await mac.ids == [visitID(0)])
        #expect(await mac.puts == 0)
        #expect(await c.status().quarantined == 2)
    }
}
