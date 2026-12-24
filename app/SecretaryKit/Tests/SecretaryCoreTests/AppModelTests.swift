import Foundation
import Testing
@testable import SecretaryCore

/// 等到条件成立（最多 5 秒）。
@MainActor
func eventually(_ condition: () -> Bool) async {
    let deadline = ContinuousClock.now + .seconds(5)
    while !condition(), ContinuousClock.now < deadline {
        try? await Task.sleep(for: .milliseconds(10))
    }
}

func tempStore() -> FileStore {
    FileStore(directory: FileManager.default.temporaryDirectory.appending(path: "lh-test-\(UUID().uuidString)"))
}

/// 要弹哪几条：消息的文字（通知上写什么另问，见 BannerTests）。
@MainActor
func arrivals(_ m: AppModel) -> @MainActor () -> [String] {
    final class Box { var texts: [String] = [] }
    let box = Box()
    m.onArrival = { box.texts.append($0.text) }
    return { box.texts }
}

/// 只按给定的事件吐流、按给定的几页同步的客户端：测 App 怎么对付流（断线、`done` 换掉拼出来的字）和同步。
final class StubClient: SecretaryClient {
    let stream: @Sendable () -> AsyncThrowingStream<TurnEvent, any Error>
    let pages: @Sendable (_ after: String, _ wait: Int) throws -> SyncPage

    init(_ stream: @escaping @Sendable () -> AsyncThrowingStream<TurnEvent, any Error> = { fatalError() },
         pages: @escaping @Sendable (String, Int) throws -> SyncPage = { _, _ in fatalError() }) {
        self.stream = stream
        self.pages = pages
    }

    func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing { fatalError() }
    func localInvite() async throws -> String { fatalError() }
    func hello(_ device: DeviceInfo) async throws -> Hello { fatalError() }
    func sync(after cursor: String, limit: Int, wait: Int) async throws -> SyncPage { try pages(cursor, wait) }
    func send(_ request: SendRequest) -> AsyncThrowingStream<TurnEvent, any Error> { stream() }
    func events(in conversationID: String, turn: Int, after n: Int?) -> AsyncThrowingStream<TurnEvent, any Error> { stream() }
    func cancel(in conversationID: String, turn: Int) async throws { fatalError() }
    func detail(in conversationID: String, turn: Int) async throws -> TurnDetail { fatalError() }
    func banner(of messageID: String) async throws -> Banner { fatalError() }
    func decisions(_ query: DecisionQuery) async throws -> DecisionPage { fatalError() }
    func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder { fatalError() }
    func memory() async throws -> MemoryPage { fatalError() }
    func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> MemoryEntry { fatalError() }
    func rewrite(memory id: String, _ line: String?, seen: String) async throws -> MemoryEntry { fatalError() }
    func undo(memory id: String, seen: String) async throws -> MemoryEntry { fatalError() }
    func undo(correction id: String) async throws -> Correction { fatalError() }
    func answer(learn id: String, _ answer: LearnAnswer) async throws -> Learn { fatalError() }
    func consents() async throws -> [Consent] { fatalError() }
    func choose(_ choice: Consent.Choice, consent topic: String) async throws -> Consent { fatalError() }
    func registerPush(token: String, env: String) async throws { fatalError() }
    func forget() async throws { fatalError() }
    func reopenKeys() async throws -> Pairing? { fatalError() }
    func setKeysAside() async throws -> Pairing? { fatalError() }

    static func events(_ kinds: [TurnEvent.Kind], thenThrow error: (any Error)? = nil) -> StubClient {
        numbered(kinds.enumerated().map { TurnEvent(n: $0.offset, kind: $0.element) }, thenThrow: error)
    }

    static func numbered(_ events: [TurnEvent], thenThrow error: (any Error)? = nil) -> StubClient {
        StubClient {
            AsyncThrowingStream { c in
                for e in events { c.yield(e) }
                c.finish(throwing: error)
            }
        }
    }
}

@MainActor
struct AppModelTests {
    let question = Message(id: "q", conversationID: "c", seq: 10, role: .user, proactive: false, text: "问",
                           createdMs: 1, deviceID: nil, turn: 1)

    @Test func firstSyncLoadsEverythingAsRead() async throws {
        let m = AppModel(client: demoFake(), device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        #expect(m.connection == .online)
        #expect(m.cache.cursor != "0" && m.cache.syncedMs != nil)
        // “每天的事”排在哪儿看现在几点（吃药的提醒每天 8 点来一条），不比它。
        #expect(m.conversations.map(\.id).filter { $0 != FakeDemo.daily } == [FakeDemo.trip, FakeDemo.inbox, FakeDemo.vaccine, FakeDemo.review, FakeDemo.peanut])
        #expect(m.cache.lastMessage(in: FakeDemo.inbox)?.reason == "job_failed")
        #expect(m.conversations.allSatisfy { m.cache.unread(in: $0.id) == 0 })
        #expect(m.cache.lastMessage(in: FakeDemo.trip)?.proactive == true)
        #expect(m.cache.turn(TurnKey(conversationID: FakeDemo.vaccine, turn: 1))?.status == .failed)
        let (due, upcoming) = m.reminders(now: Clock.nowMs)
        // 重复的：吃药的这次到了还没标（算到点）；背单词的昨晚标过了、量血压的还没到过点（算将来）。
        #expect(Set(due.map(\.id)) == ["rem-train", "rem-pill"] && due.allSatisfy { $0.firedMs != nil })
        let once = upcoming.filter { !$0.isRepeating }
        #expect(Set(once.map(\.id)) == ["rem-call", "rem-memo", "rem-pdf", "rem-vaccine"] && once.map(\.dueMs) == once.map(\.dueMs).sorted())
        #expect(Set(upcoming.filter(\.isRepeating).map(\.id)) == ["rem-words", "rem-bp-am", "rem-bp-pm"])
    }

    /// hello 通了就显示“已连上”，不等 50 秒的长轮询回来。
    @Test func onlineWhileLongPolling() async throws {
        let m = AppModel(client: demoFake(), device: me, store: nil, pairing: Pairing(deviceID: "dev_test0000000000",
                                                                                        url: "u", local: "l", pairedMs: 1))
        m.setActive(true)
        await eventually { m.cache.syncedMs != nil }
        try await Task.sleep(for: .milliseconds(300))   // 这时第二次同步正在等（最多 50 秒）
        #expect(m.connection == .online)
        m.setActive(false)
    }

    @Test func sendStreamsAndLandsTheAnswer() async throws {
        let m = AppModel(client: demoFake(), device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        m.setInView(true)
        m.open("c-new")
        m.send("  林晓雨要的预算表我改到哪了？ ", in: "c-new")
        #expect(m.live["c-new"] != nil)
        #expect(m.messages(in: "c-new").first?.seq == nil)
        await eventually { m.live["c-new"] == nil }
        let messages = m.messages(in: "c-new")
        #expect(messages.map(\.role) == [.user, .assistant])
        #expect(messages[0].text == "林晓雨要的预算表我改到哪了？" && messages[0].seq != nil)
        #expect(messages[1].text == FakeScript.reply(to: "").answer)
        #expect(m.title(of: "c-new") == "林晓雨要的预算表我改到哪了？")
        #expect(m.cache.turn(TurnKey(conversationID: "c-new", turn: 1))?.status == .done)
        #expect(m.cache.unread(in: "c-new") == 0)

        // 同步再带来同样的条目：合并，不重复。
        try await m.syncOnce(wait: 0)
        #expect(m.messages(in: "c-new").count == 2)

        let detail = try await m.detail(TurnKey(conversationID: "c-new", turn: 1))
        #expect(detail.record.outgoing?.messages.last?.content.contains("<人物1>") == true)
        #expect(m.cache.details["c-new/1"] == detail)
    }

    @Test func doneReplacesStreamedText() async throws {
        let done = TurnDone(
            turn: Turn(conversationID: "c", turn: 1, questionMessageID: "q", answerMessageID: "c/1", status: .done,
                       error: nil, startedMs: 1, endedMs: 2, model: "m"),
            message: Message(id: "c/1", conversationID: "c", seq: 11, role: .assistant, proactive: false,
                             text: "完整的回答", createdMs: 2, deviceID: nil, turn: 1),
            outgoing: Outgoing(model: "m", messages: []), tookMs: [:])
        let m = AppModel(client: StubClient.events([
            .accepted(turn: 1, message: question, conversation: nil), .stage(.cloud, tMs: 1), .delta("拼出来的半"),
            .done(done),
        ]), device: me, store: nil, pairing: nil)
        m.send("问", in: "c")
        await eventually { m.live["c"] == nil }
        #expect(m.messages(in: "c").filter { $0.role == .assistant }.map(\.text) == ["完整的回答"])
        #expect(!m.messages(in: "c").contains { $0.text.contains("拼出来的半") })
    }

    @Test func repeatedDeltasAreDroppedByN() async throws {
        let m = AppModel(client: StubClient.numbered([
            TurnEvent(n: 0, kind: .accepted(turn: 1, message: question, conversation: nil)),
            TurnEvent(n: 1, kind: .delta("甲")), TurnEvent(n: 2, kind: .delta("乙")),
            TurnEvent(n: nil, kind: .ping),
            TurnEvent(n: 1, kind: .delta("甲")), TurnEvent(n: 2, kind: .delta("乙")), TurnEvent(n: 3, kind: .delta("丙")),
        ], thenThrow: SecretaryError.incomplete), device: me, store: nil, pairing: nil)
        m.send("问", in: "c")
        await eventually { m.live["c"]?.detached != nil }
        #expect(m.live["c"]?.text == "甲乙丙")
        #expect(m.live["c"]?.lastN == 3)
    }

    @Test func droppedStreamKeepsWhatArrived() async throws {
        let m = AppModel(client: StubClient.events([
            .accepted(turn: 1, message: question, conversation: nil), .stage(.cloud, tMs: 1), .delta("一半"),
        ], thenThrow: SecretaryError.macUnreachable), device: me, store: nil, pairing: nil)
        m.send("问", in: "c")
        await eventually { m.live["c"]?.detached != nil }
        #expect(m.live["c"]?.text == "一半")
        #expect(m.live["c"]?.lastN == 2)
        #expect(m.live["c"]?.detached == SecretaryError.macUnreachable.message)
    }

    @Test func rejectedBeforeAcceptedIsUnsent() async throws {
        let m = AppModel(client: StubClient.events(
            [], thenThrow: SecretaryError.api(status: 409, code: "turn_running", detail: "这个对话正在回答。", turn: 1)),
            device: me, store: nil, pairing: nil)
        m.send("问", in: "c")
        await eventually { m.live["c"] == nil }
        let id = m.messages(in: "c").first!.id
        #expect(m.cache.unsent[id] == .failed("这个对话正在回答。"))
    }

    @Test func failureKeepsTheReason() async throws {
        let m = AppModel(client: demoFake(), device: me, store: nil, pairing: nil)
        m.send("这次会失败吗", in: "c")
        await eventually { m.live["c"] == nil }
        let turn = m.cache.turn(TurnKey(conversationID: "c", turn: 1))
        #expect(turn?.status == .failed && turn?.error == "本地模型没有响应：连接超时（30 秒）")
        #expect(m.messages(in: "c").count == 1)
    }

    @Test func stopMidway() async throws {
        let m = AppModel(client: demoFake(.init(pace: .zero, deltaPace: .zero, holdAfter: 3)), device: me, store: nil, pairing: nil)
        m.send("问一句", in: "c")
        await eventually { m.live["c"]?.lastN == 3 }
        #expect(m.live["c"]?.stage == .cloud)
        try await m.stop("c")
        await eventually { m.live["c"] == nil }
        #expect(m.cache.turn(TurnKey(conversationID: "c", turn: 1))?.error == "cancelled")
    }

    @Test func resumeAfterTheConnectionDrops() async throws {
        let f = demoFake(.init(pace: .zero, deltaPace: .zero, holdAfter: 6))
        let m = AppModel(client: f, device: me, store: nil, pairing: nil)
        m.open("c")
        m.send("问一句", in: "c")
        await eventually { m.live["c"]?.lastN == 6 }
        let before = m.live["c"]!.text
        await f.dropConnections()
        await eventually { m.live["c"]?.detached != nil }

        // 再打开这个对话：从第 6 个事件之后接着收，已经显示的字不重复。
        try await m.syncOnce(wait: 0)
        m.close("c")
        m.open("c")
        #expect(m.live["c"]?.detached == nil)
        try await m.stop("c")
        await eventually { m.live["c"] == nil }
        #expect(before.isEmpty == false)
        #expect(m.cache.turn(TurnKey(conversationID: "c", turn: 1))?.status == .failed)
    }

    @Test func openingFollowsATurnStartedElsewhere() async throws {
        let f = demoFake(.init(pace: .milliseconds(30), deltaPace: .milliseconds(2)))
        let m = AppModel(client: f, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        // 另一台设备问的（这里直接调假后台，不经过这个 App）。
        _ = f.send(SendRequest(conversationID: FakeDemo.review, messageID: "elsewhere", text: "周五几点？"))
        try await m.syncOnce(wait: 1)   // 长轮询：等假后台收下那条提问
        #expect(m.cache.runningTurn(in: FakeDemo.review) == 3)
        m.open(FakeDemo.review)
        #expect(m.live[FakeDemo.review]?.turn == 3)
        await eventually { m.live[FakeDemo.review] == nil }
        #expect(m.messages(in: FakeDemo.review).last?.id == "\(FakeDemo.review)/3")
    }

    /// 停在这个对话、App 又在他眼前，新来的才直接算看过。
    @Test func proactiveMessagesCountAsUnreadUnlessSeen() async throws {
        let f = demoFake()
        let m = AppModel(client: f, device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        await f.postProactive(in: FakeDemo.trip, text: "周明回邮件了")
        try await m.syncOnce(wait: 0)
        #expect(m.cache.unread(in: FakeDemo.trip) == 1)
        #expect(m.cache.lastMessage(in: FakeDemo.trip)?.text == "周明回邮件了")
        m.setInView(true)
        m.open(FakeDemo.trip)
        #expect(m.cache.unread(in: FakeDemo.trip) == 0)
        await f.postProactive(in: FakeDemo.trip, text: "又一条")
        try await m.syncOnce(wait: 0)
        #expect(m.cache.unread(in: FakeDemo.trip) == 0)
    }

    @Test func cursorResetRebuildsFromZero() async throws {
        let store = tempStore()
        var stale = Cache()
        stale.startOver(keepingUndelivered: true, owner: Pairing.made.deviceID)
        _ = stale.apply(SyncPage(items: [.conversation(seq: 1, Conversation(id: "gone", title: "旧库里的", createdMs: 1))], cursor: "999999",
                                 more: false, freshness: [:]))
        try store.save(stale)
        let m = AppModel(client: demoFake(), device: me, store: store, pairing: .made)
        try await m.syncOnce(wait: 0)
        #expect(m.cache.conversations["gone"] == nil)
        #expect(m.conversations.count == 6)
    }

    @Test func offlineStillShowsWhatWasSynced() async throws {
        let store = tempStore()
        let online = AppModel(client: demoFake(), device: me, store: store, pairing: .made)
        try await online.syncOnce(wait: 0)

        let offline = AppModel(client: demoFake(.init(offline: true)), device: me, store: store, pairing: .made)
        #expect(offline.conversations.count == 6)
        #expect(offline.messages(in: FakeDemo.review).count == 5)
        await #expect(throws: SecretaryError.macUnreachable) { try await offline.syncOnce(wait: 0) }
    }

    @Test func resendUsesTheSameMessageID() async throws {
        let f = demoFake()
        let m = AppModel(client: f, device: me, store: nil, pairing: nil)
        await f.setOffline(true)
        m.send("问一句", in: "c")
        await eventually { m.live["c"] == nil }
        let id = m.messages(in: "c").first!.id
        #expect(m.cache.unsent[id] == .unknown(SecretaryError.macUnreachable.message))

        await f.setOffline(false)
        m.resend(id, in: "c")
        await eventually { m.live["c"] == nil }
        #expect(m.cache.unsent[id] == nil)
        #expect(m.messages(in: "c").map(\.id) == [id, "c/1"])
    }

    /// 明说的提醒在回答出来之前就到；秘书自己记下的在答完以后到。都挂在建它的那一轮上。
    @Test func remindersOfATurn() async throws {
        let f = demoFake()
        let m = AppModel(client: f, device: me, store: nil, pairing: nil)
        m.send("明天上午 9 点提醒我给周明回电话", in: "c")
        await eventually { m.live["c"] == nil }
        try await m.syncOnce(wait: 0)
        let asked = m.cache.reminders(of: TurnKey(conversationID: "c", turn: 1))
        #expect(asked.map(\.text) == ["给周明回电话"] && asked[0].origin == "asked" && !asked[0].isInferred)

        m.send("明天下午面试，有点紧张", in: "c")
        await eventually { m.live["c"] == nil }
        try await m.syncOnce(wait: 0)
        let inferred = m.cache.reminders(of: TurnKey(conversationID: "c", turn: 2))
        #expect(inferred.count == 1 && inferred[0].isInferred)
        // 就地取消。
        try await m.cancel(inferred[0])
        #expect(m.cache.reminders(of: TurnKey(conversationID: "c", turn: 2))[0].status == .cancelled)
        #expect(m.cache.reminders(of: TurnKey(conversationID: "c", turn: 1)).count == 1)
    }

    @Test func reminderActions() async throws {
        let m = AppModel(client: demoFake(), device: me, store: nil, pairing: nil)
        try await m.syncOnce(wait: 0)
        let now = Clock.nowMs
        let due = try #require(m.reminders(now: now).due.first { !$0.isRepeating })
        try await m.snooze(due, untilMs: now + 3 * 3_600_000)
        #expect(m.reminders(now: now).due.allSatisfy { $0.isRepeating })
        // 推迟后 fired_ms 清空，到新时间再发。
        #expect(m.reminders(now: now).upcoming.contains { $0.id == due.id && $0.dueMs == now + 3 * 3_600_000 && $0.firedMs == nil })

        let first = m.reminders(now: now).upcoming.filter { !$0.isRepeating }[0]
        try await m.complete(first)
        #expect(m.cache.reminders[first.id]?.status == .done)
        let next = m.reminders(now: now).upcoming.filter { !$0.isRepeating }[0]
        try await m.cancel(next)
        #expect(m.cache.reminders[next.id]?.status == .cancelled)
        #expect(m.reminders(now: now).upcoming.filter { !$0.isRepeating }.count == 3)

        // 重复的：完成这一次（下一次照常）、跳过下一次、以后都不提醒。
        let pill = try #require(m.reminders(now: now).due.first { $0.id == "rem-pill" })
        try await m.complete(pill)
        #expect(m.cache.reminders["rem-pill"]?.status == .active && m.cache.reminders["rem-pill"]?.awaitingDone == false)
        #expect(!m.reminders(now: now).due.contains { $0.id == "rem-pill" })
        try await m.skipNext(m.cache.reminders["rem-pill"]!)
        #expect(m.cache.reminders["rem-pill"]?.dueMs == pill.dueMs + 86_400_000)
        try await m.cancel(m.cache.reminders["rem-pill"]!)
        #expect(m.cache.reminders["rem-pill"]?.status == .cancelled)

        // 同步回来的是同样的结果。
        try await m.syncOnce(wait: 0)
        #expect(m.cache.reminders[first.id]?.status == .done && m.cache.reminders[next.id]?.status == .cancelled)
    }

    /// 没配对时拿到的推送令牌（没配对也能录音，第一次点开始录时就问了通知）：先留着，配对以后马上送到 Mac。
    @Test func pushTokenBeforePairingIsSentAfterPairing() async throws {
        let fake = demoFake(paired: false)
        let m = AppModel(client: fake, device: me, store: tempStore(), pairing: nil)
        await m.registerPush(token: Data([0xab, 0xcd]), env: "sandbox")
        #expect(await fake.pushToken == nil && m.unsentPush?.token == "abcd")
        try await m.pair(line: FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs))
        #expect(await fake.pushToken == "abcd" && m.unsentPush == nil)
        m.setActive(false)
        // 配好对以后再来的令牌直接送。
        await m.registerPush(token: Data([0x01, 0x02]), env: "sandbox")
        #expect(await fake.pushToken == "0102")
    }

    @Test func pairing() async throws {
        let store = tempStore()
        let m = AppModel(client: demoFake(paired: false), device: me, store: store, pairing: nil)
        #expect(!m.isPaired)
        await #expect(throws: SecretaryError.rejected) { try await m.syncOnce(wait: 0) }

        let line = FakeSecretaryClient.sampleInvite(nowMs: Clock.nowMs)
        await #expect(throws: SecretaryError.self) { try await m.pair(line: "随便一行") }
        await #expect(throws: SecretaryError.api(status: 403, code: "bad_code", detail: "配对码不对、过期、用过或作废。", turn: nil)) {
            try await m.pair(line: line.replacingOccurrences(of: "3fa1-09bc-77de", with: "nope"))
        }
        try await m.pair(line: line)
        #expect(m.isPaired && m.pairing?.local == "http://127.0.0.1:8091/lh")
        m.setActive(false)
        try await m.syncOnce(wait: 0)
        #expect(m.conversations.count == 6)

        try await m.forgetPairing()
        #expect(!m.isPaired && m.conversations.isEmpty)
        await #expect(throws: SecretaryError.rejected) { try await m.syncOnce(wait: 0) }
    }

    /// Mac 版点“配对”：跟后台要一份内容，马上配上。后台没在跑：说清楚，还是没配对。
    @Test func pairingHere() async throws {
        let m = AppModel(client: demoFake(paired: false), device: me, store: tempStore(), pairing: nil)
        try await m.pairHere()
        #expect(m.isPaired)
        m.setActive(false)

        var options = FakeSecretaryClient.Options.instant
        options.offline = true
        let down = AppModel(client: demoFake(options, paired: false), device: me, store: tempStore(), pairing: nil)
        await #expect(throws: SecretaryError.backendDown) { try await down.pairHere() }
        #expect(!down.isPaired)
    }

    /// Mac 上没配云端：hello 里说了，每一轮只在 Mac 上答，没有发给云端的原文；答的过程里写明是没配云端。
    @Test func noCloud() async throws {
        let f = demoFake(.init(pace: .zero, deltaPace: .zero, cloud: false))
        let m = AppModel(client: f, device: me, store: nil,
                             pairing: Pairing(deviceID: "dev_test0000000000", url: "u", local: "l", pairedMs: 1))
        m.setActive(true)
        await eventually { m.cache.syncedMs != nil }
        #expect(!m.cloud)
        m.send("周五几点？", in: FakeDemo.review)
        await eventually { m.live[FakeDemo.review] == nil && m.cache.turn(TurnKey(conversationID: FakeDemo.review, turn: 3))?.status == .done }
        let t = try #require(m.cache.turn(TurnKey(conversationID: FakeDemo.review, turn: 3)))
        #expect(t.answeredBy == "local" && t.cloudCalled == false)
        let d = try await f.detail(in: FakeDemo.review, turn: 3)
        #expect(d.record.outgoing == nil && d.record.caught == nil && !d.explain.contains { $0.title == "换代号" })
        #expect(d.explain.last?.title == "发不发云端")
        m.setActive(false)
    }
}
