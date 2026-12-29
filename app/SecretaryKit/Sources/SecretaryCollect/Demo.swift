import Foundation
import SecretaryCore

extension CollectHub {
    /// 演示和截图：假的数据源（编的数据）、假的 Mac。健康、位置、运动已允许，日历没问过。
    /// `memos`：录音页放几条编的录音（两条传到了 Mac，一条传到一半断了网，一条待传）。
    /// `recordingFor`：录音页摆成正在录（假的录音器，已录这么多秒）。
    public static func demo(root: URL, memos: Bool = false, recordingFor: TimeInterval = 0) throws -> CollectHub {
        let now = Clock.nowMs, hour = 3_600_000
        let heart = (0..<120).map {
            FakeHealth.quantity("HKQuantityTypeIdentifierHeartRate", Double(58 + $0 % 17), unit: "count/min", atMs: now - $0 * 600_000)
        }
        let steps = (0..<48).map {
            FakeHealth.quantity("HKQuantityTypeIdentifierStepCount", Double(200 + $0 * 13 % 900), unit: "count", atMs: now - $0 * hour)
        }
        let sleep = (0..<6).map { FakeHealth.sleep(stage: 3 + $0 % 3, fromMs: now - (30 - $0) * hour, toMs: now - (29 - $0) * hour) }
        let health = FakeHealth(types: ["HKQuantityTypeIdentifierHeartRate", "HKQuantityTypeIdentifierStepCount", Mapping.sleep],
                                samples: heart + steps + sleep)
        let motion = FakeMotion(activities: (0..<24).map {
            MotionActivity(startMs: now - $0 * hour, confidence: 2, walking: $0 % 3 == 0, automotive: $0 % 5 == 0)
        })
        let location = FakeLocation()
        // 编的点：苹果园区附近（模拟器默认的位置），不是谁的家或公司。
        location.send(.points((0..<40).map {
            LocationPoint(tMs: now - (40 - $0) * 15_000, lat: 37.3349 + Double($0) * 0.0001, lon: -122.0090, accuracyM: 5)
        }))
        location.send(.visit(Visit(arrivalMs: now - 5 * hour, departureMs: now - 3 * hour, lat: 37.3349, lon: -122.0090, accuracyM: 30)))
        let sources = Collector.Sources(health: health, location: location, motion: motion, calendar: FakeCalendar(auth: .notAsked),
                                        microphone: FakeMicrophone())
        let mac = FakeMac()
        let hub = CollectHub(collector: try Collector(root: root, sources: sources, uploader: mac),
                             recorder: VoiceRecorder(engine: FakeRecorderEngine(startAt: recordingFor)))
        if memos {
            Task { try! await hub.demoMemos(mac, now: now) }
        }
        return hub
    }

    /// 编的录音（文件里是随机的字节，不能放）：传到 Mac 的三条（一条被打断、下一条接着它录），一条 Mac 不收，
    /// 一条大的传了两块就断网，一条上次没录完、找回来的待传。
    func demoMemos(_ mac: FakeMac, now: Int) async throws {
        let minute = 60_000
        @discardableResult
        func add(_ size: Int, minutesAgo: Int, seconds: Double, stop: VoiceMemo.Stop = .user,
                 continues: String? = nil) async throws -> String {
            let id = UUID().uuidString.lowercased()
            let url = collector.voice.recordingURL(id)
            try Data((0..<size).map { _ in UInt8.random(in: 0...255) }).write(to: url)
            let start = now - minutesAgo * minute
            try await collector.addVoiceMemo(id: id, file: url, startMs: start, endMs: start + Int(seconds * 1000), durationS: seconds,
                                             stop: stop, continues: continues)
            return id
        }
        let first = try await add(41_000, minutesAgo: 26 * 60, seconds: 5.1)
        let cut = try await add(230_000, minutesAgo: 5 * 60, seconds: 28.7, stop: .interrupted)
        let next = try await add(120_000, minutesAgo: 5 * 60 - 2, seconds: 15.0, continues: cut)
        await collector.upload()
        // 编的文字：两条转好了，一条还在等。
        await mac.transcribe(first, segments: [MemoText.Segment(start: 0.4, end: 4.6, text: "明天上午十点给物业打电话，问一下停车位的事。")])
        await mac.transcribe(cut, segments: [
            MemoText.Segment(start: 0.8, end: 9.5, text: "周五之前要交季度报告，数据先找周明要一下。"),
            MemoText.Segment(start: 11.0, end: 27.9, text: "还要订两张去杭州的高铁票，出发前记得带上充电器和雨伞。"),
        ])
        _ = next
        try await collector.fetchTexts(opening: true)
        await mac.limitFiles(to: 1)
        try await add(9_000, minutesAgo: 90, seconds: 1.2)
        await collector.upload()
        await mac.limitFiles(to: 268_435_456)
        await mac.goOffline(afterPuts: 2)
        try await add(2_400_000, minutesAgo: 40, seconds: 300)
        try await add(52_000, minutesAgo: 3, seconds: 6.4, stop: .recovered)
        await collector.upload()
        await fetchTexts(opening: true)
    }
}
