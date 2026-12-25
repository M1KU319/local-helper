import Foundation

/// 假后台：在内存里照接口第 3 节的规矩办事，按脚本吐事件。
/// 一轮回答在后台自己跑，和连接无关：断了可以用 `events(after:)` 接着收，同步也照样带来结局。
public actor FakeSecretaryClient: SecretaryClient {
    public struct Options: Sendable {
        /// 阶段之间隔多久。
        public var pace: Duration
        /// 回答的小段之间隔多久。
        public var deltaPace: Duration
        /// 一轮发到第几个事件（从 0 数）后停住不动，直到被停止、被删。截图、测试用。
        public var holdAfter: Int?
        /// 模拟连不上家里的 Mac：所有请求都失败。
        public var offline: Bool
        /// Mac 上配没配云端；没配的每一轮只在 Mac 上答。
        public var cloud: Bool
        /// 配对内容里从外面连的地址；空的就是隧道还没接好。
        public var url = "https://s.example.org/lh"
        /// 配对内容多久过期。
        public var inviteFor: Duration = .seconds(15 * 60)
        /// “秘书”对话里只有配对以前攒下的 14 条后台毛病（断了 4 次），都好了。
        public var oldOutages = false
        /// 配对的钥匙读不出来（截图、测试用）。
        public var keys: KeysProblem?

        public init(pace: Duration = .milliseconds(900), deltaPace: Duration = .milliseconds(40),
                    holdAfter: Int? = nil, offline: Bool = false, cloud: Bool = true) {
            self.pace = pace
            self.deltaPace = deltaPace
            self.holdAfter = holdAfter
            self.offline = offline
            self.cloud = cloud
        }

        public static let instant = Options(pace: .zero, deltaPace: .zero)
    }

    /// 一轮在后台的样子：发过的事件，和正在听的连接。
    final class Run {
        let question: Message
        let script: FakeScript
        var events: [TurnEvent] = []
        var finished = false
        var cancelRequested = false
        /// 回答到一半，这个对话在 Mac 上被彻底删了。
        var erased = false
        var listeners: [AsyncThrowingStream<TurnEvent, any Error>.Continuation] = []

        init(question: Message, script: FakeScript) {
            self.question = question
            self.script = script
        }
    }

    var options: Options
    var offline: Bool
    var world: FakeWorld
    /// 这台设备在后台的编号；没配对时为 nil。
    var current: String?
    var runs: [String: Run] = [:]
    var pushToken: String?

    init(world: FakeWorld, current: String?, options: Options) {
        self.world = world
        self.current = current
        self.options = options
        offline = options.offline
    }

    /// 带演示数据的假后台。`deviceID` 给了就当已经配好对。
    public static func demo(device: DeviceInfo, deviceID: String?, options: Options = Options()) -> FakeSecretaryClient {
        var world = FakeWorld.demo(now: Clock.nowMs, me: deviceID.map { ($0, device) }, cloud: options.cloud)
        if options.oldOutages { world.onlyOldOutages(now: Clock.nowMs) }
        return FakeSecretaryClient(world: world, current: deviceID, options: options)
    }

    /// 演示用的配对内容。
    public static func sampleInvite(nowMs: Int, options: Options = .instant) -> String {
        """
        {"lh_pair":1,"url":"\(options.url)","local":"http://127.0.0.1:8091/lh","code":"3fa1-09bc-77de",\
        "ohttp_keys":"AEoBABAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAABAAI=",\
        "push_keys":[{"k":1,"pub":"BAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}],\
        "exp_ms":\(nowMs + Int(options.inviteFor.components.seconds) * 1000)}
        """
    }

    /// 演示同步：等一会儿，秘书主动发来一条。
    public func proactiveLater(after delay: Duration) async throws {
        try await Task.sleep(for: delay)
        postProactive(in: FakeDemo.trip, text: FakeScript.proactiveFollowup, reason: "followup", reminderID: "rem-call")
    }

    /// 秘书主动发一条：同步里一条 `proactive: true` 的消息。
    @discardableResult
    public func postProactive(in conversationID: String, text: String, reason: String = "heartbeat",
                              reminderID: String? = nil) -> Message {
        world.put(Message(id: UUID().uuidString.lowercased(), conversationID: conversationID, seq: nil,
                          role: .assistant, proactive: true, text: text, createdMs: Clock.nowMs,
                          deviceID: nil, turn: nil, reason: reason, reminderID: reminderID))
    }

    /// 演示里说后台毛病的那一条再写一版：好了（`end`），或者又断了（nil）。同一个编号，新的 `seq`。
    public func outage(from: Int, until end: Int?) {
        world.put(FakeWorld.outage("msg-job-failed", from: from, to: end, saidMs: world.messages["msg-job-failed"]!.createdMs))
    }

    // MARK: - 接口

    #if os(macOS)
    public func localInvite() async throws -> String {
        if offline { throw SecretaryError.backendDown }
        return Self.sampleInvite(nowMs: Clock.nowMs, options: options)
    }
    #endif

    public func pair(_ invite: PairInvite, as device: DeviceInfo) async throws -> Pairing {
        if let why = options.keys { throw SecretaryError.keysUnreadable(why) }
        try reachable()
        guard invite.code.wholeMatch(of: /[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}/) != nil else {
            throw SecretaryError.api(status: 403, code: "bad_code", detail: "配对码不对、过期、用过或作废。", turn: nil)
        }
        let id = "dev_" + (0..<8).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
        world.devices[id] = device
        current = id
        return Pairing(deviceID: id, url: invite.url, local: invite.local, pairedMs: Clock.nowMs)
    }

    public func hello(_ device: DeviceInfo) async throws -> Hello {
        let id = try authorized()
        world.devices[id] = device
        return Hello(deviceID: id, protocols: [1], serverVersion: "0.1.0（假后台）", serverTimeMs: Clock.nowMs, cloud: options.cloud)
    }

    public func sync(after cursor: String, limit: Int, wait: Int) async throws -> SyncPage {
        try authorized()
        guard let after = Int(cursor) else {
            throw SecretaryError.api(status: 400, code: "bad_request", detail: "游标不对。", turn: nil)
        }
        guard after <= world.seq else {
            throw SecretaryError.api(status: 409, code: "cursor_reset", detail: "游标比后台最新的还大。", turn: nil)
        }
        let deadline = ContinuousClock.now + .seconds(wait)
        while world.seq <= after, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(100))
        }
        let newer = world.log.filter { $0.seq > after }
        var page = Array(newer.prefix(limit))
        // 同一个 seq 的几条不拆到两页。
        if let last = page.last?.seq {
            page += newer.dropFirst(page.count).prefix { $0.seq == last }
        }
        return SyncPage(items: page, cursor: String(page.last?.seq ?? after), more: newer.count > page.count,
                        freshness: world.freshness(now: Clock.nowMs))
    }

    public nonisolated func send(_ request: SendRequest) -> AsyncThrowingStream<TurnEvent, any Error> {
        let (stream, continuation) = AsyncThrowingStream<TurnEvent, any Error>.makeStream()
        Task { await self.accept(request, continuation) }
        return stream
    }

    public nonisolated func events(in conversationID: String, turn: Int, after n: Int?) -> AsyncThrowingStream<TurnEvent, any Error> {
        let (stream, continuation) = AsyncThrowingStream<TurnEvent, any Error>.makeStream()
        Task { await self.attach(TurnKey(conversationID: conversationID, turn: turn), after: n, continuation) }
        return stream
    }

    public func cancel(in conversationID: String, turn: Int) async throws {
        try authorized()
        try notErased(conversationID)
        guard let run = runs[TurnKey(conversationID: conversationID, turn: turn).id] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一轮。", turn: nil)
        }
        run.cancelRequested = true
    }

    public func detail(in conversationID: String, turn: Int) async throws -> TurnDetail {
        try authorized()
        try notErased(conversationID)
        let key = TurnKey(conversationID: conversationID, turn: turn).id
        guard let t = world.turns[key], let r = world.records[key], let s = world.turnSeq[key] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "这一轮还没有记录。", turn: nil)
        }
        let here = { (c: String?, n: Int?) in c == conversationID && n == turn }
        return TurnDetail(turn: t, seq: s, record: r, explain: FakeScript.explain(
            r, reminders: world.reminders.values.filter { here($0.conversationID, $0.turn) },
            memory: world.memory.values.filter { here($0.conversationID, $0.turn) }.sorted { $0.createdMs < $1.createdMs },
            corrections: world.corrections.values.filter { here($0.conversationID, $0.turn) }))
    }

    public func banner(of messageID: String) async throws -> Banner {
        try authorized()
        guard let m = world.messages[messageID], m.role == .assistant else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一条。", turn: nil)
        }
        return Banner(title: m.reason == "reminder" ? "提醒" : "秘书", body: m.text)
    }

    public func decisions(_ query: DecisionQuery) async throws -> DecisionPage {
        try authorized()
        return world.decisions(query)
    }

    public func memory() async throws -> MemoryPage {
        try authorized()
        return MemoryPage(memory: world.memoryInUse, freshness: world.freshness(now: Clock.nowMs))
    }

    public func remember(_ kind: MemoryEntry.Kind, _ line: String) async throws -> MemoryEntry {
        try authorized()
        let line = try oneLine(line)
        if let twin = world.memoryInUse.first(where: { $0.kind == kind && $0.line == line }) { return twin }
        let e = MemoryEntry(id: world.nextMemoryID(kind), kind: kind, line: line, section: kind == .fact ? "其他" : nil,
                            origin: "written", conversationID: nil, turn: nil, createdMs: Clock.nowMs)
        world.put(e)
        return e
    }

    public func rewrite(memory id: String, _ line: String?, seen: String) async throws -> MemoryEntry {
        try authorized()
        var e = try remembered(id)
        let line = try line.map(oneLine)
        if line == nil, e.status != .active { return e }
        guard seen == e.line || line == e.line else { throw SecretaryError.memoryChanged(e) }
        guard let line else {
            (e.status, e.removedBy, e.changedMs) = (.removed, "app", Clock.nowMs)
            world.put(e)
            world.corrected(memory: e, "在 App 里去掉了这一条", now: e.changedMs)
            return e
        }
        if world.memoryInUse.contains(where: { $0.kind == e.kind && $0.line == line && $0.id != id }) {
            throw SecretaryError.api(status: 409, code: "duplicate", detail: "已经记着一样的一句了", turn: nil)
        }
        guard e.line != line || e.status != .active else { return e }
        if e.line != line {
            world.corrected(memory: e, "在 App 里把「\(e.line)」改成「\(line)」", now: Clock.nowMs)
            (e.line, e.origin, e.rule) = (line, "edited", nil)
        }
        (e.status, e.replacedBy, e.removedBy, e.changedMs) = (.active, nil, nil, Clock.nowMs)
        world.put(e)
        return e
    }

    private func oneLine(_ line: String) throws -> String {
        let s = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty, s.unicodeScalars.count <= MemoryEntry.maxLine, !s.contains(where: \.isNewline) else {
            throw SecretaryError.api(status: 400, code: "bad_request", detail: "line 是一行，最多 \(MemoryEntry.maxLine) 字", turn: nil)
        }
        return s
    }

    private func remembered(_ id: String) throws -> MemoryEntry {
        if world.erasedMemory.contains(id) {
            throw SecretaryError.api(status: 410, code: "erased", detail: "这一条已经彻底删了。", turn: nil)
        }
        guard let e = world.memory[id] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一条", turn: nil)
        }
        return e
    }

    public func undo(memory id: String, seen: String) async throws -> MemoryEntry {
        try authorized()
        var e = try remembered(id)
        guard e.status == .active else { return e }
        guard seen == e.line else { throw SecretaryError.memoryChanged(e) }
        e.status = .removed
        e.removedBy = "undo"
        e.changedMs = Clock.nowMs
        world.put(e)
        return e
    }

    public func undo(correction id: String) async throws -> Correction {
        try authorized()
        guard var k = world.corrections[id] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一处改动", turn: nil)
        }
        guard k.status == .done else { return k }
        if let rid = world.correctedReminders[id], var r = world.reminders[rid] {      // 假后台只改回取消的提醒
            r.status = .active
            world.put(r)
        }
        k.status = .undone
        k.changedMs = Clock.nowMs
        world.put(k)
        return k
    }

    public func answer(learn id: String, _ answer: LearnAnswer) async throws -> Learn {
        try authorized()
        guard var l = world.learns[id] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一次问", turn: nil)
        }
        if l.status == .asked, let seen = answer.seen, seen != l.line { throw SecretaryError.cardChanged(l, world.messages[l.messageID!]!) }
        let status: Learn.Status, line: String
        switch answer {
        case .yes where l.about == .name: (status, line) = (.yes, "「\(l.line.dropLast())」是你的隐私，发出去以前换成代号")
        case .no where l.about == .name: (status, line) = (.no, "「\(l.line.dropLast())」不是你的隐私，以后不换成代号")
        case .yes: (status, line) = (.yes, l.line)
        case .no: (status, line) = (.no, l.line)
        case .edit(let text): (status, line) = (.edited, text)
        case .once: (status, line) = (.once, l.line)
        case .always: (status, line) = (.always, "\(l.line)的事以后都发给云端（名字换成代号）")
        case .never: (status, line) = (.never, "\(l.line)的事不发给云端，只在本机答")
        }
        if l.status != .asked {
            guard l.status == status, l.line == line || l.about == .cloud else {
                throw SecretaryError.api(status: 409, code: "answered", detail: "这一次已经答过了，答的不一样", turn: nil)
            }
            return l
        }
        let now = Clock.nowMs
        if status != .no, l.about == .habit {
            let id = world.nextMemoryID(.habit)
            world.put(MemoryEntry(id: id, kind: .habit, line: line, origin: "learned", conversationID: nil, turn: nil, createdMs: now))
            l.habitID = id
        }
        if status == .always || status == .never {
            for c in world.consents where l.line.components(separatedBy: "、").contains(c.name) {
                world.put(Consent(topic: c.topic, name: c.name, choice: status == .always ? .send : .stay, changedMs: now,
                                  why: status == .always ? "你点了“这类以后都发”" : "你点了“这类不发”"))
            }
        }
        (l.status, l.line, l.changedMs) = (status, line, now)
        world.put(l)
        return l
    }

    public func consents() async throws -> [Consent] {
        try authorized()
        return world.consents
    }

    public func choose(_ choice: Consent.Choice, consent topic: String) async throws -> Consent {
        try authorized()
        guard var c = world.consents.first(where: { $0.topic == topic }) else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这一类", turn: nil)
        }
        guard c.choice != choice else { return c }
        (c.choice, c.changedMs, c.why) = (choice, Clock.nowMs, "你在 App 里改的")
        world.put(c)
        return c
    }

    public func update(reminder id: String, _ patch: ReminderPatch) async throws -> Reminder {
        try authorized()
        if world.erasedReminders.contains(id) {
            throw SecretaryError.api(status: 410, code: "erased", detail: "这条提醒已经彻底删了。", turn: nil)
        }
        guard var r = world.reminders[id] else {
            throw SecretaryError.api(status: 404, code: "not_found", detail: "没有这条提醒。", turn: nil)
        }
        let now = Clock.nowMs
        switch patch {
        case .done where r.isRepeating && r.status == .active:
            // 重复的：只标已经到点、还没标的那一次；没有这样的一次就什么都不变。
            guard r.awaitingDone else { return r }
            r.doneMs = now
        case .done: r.status = .done
        case .cancelled(let reason):
            if r.status == .active { world.corrected(r, reason: reason, now: now) }
            r.status = .cancelled
        case .due(let ms):
            // 推迟：回到 active，到新时间再发（重复的只挪下一次）。
            r.dueMs = ms
            r.status = .active
            r.firedMs = nil
        case .skipNext(let dueMs):
            guard r.isRepeating, r.status == .active, let period = world.periods[id] else {
                throw SecretaryError.api(status: 400, code: "bad_request", detail: "只有还在提醒的重复提醒能跳过下一次", turn: nil)
            }
            guard dueMs == r.dueMs else { return r }      // 这一次已经跳过了
            r.skippedMs = dueMs
            let next = r.dueMs + period
            if let until = r.repeats?.untilMs, next > until { r.status = .done } else { r.dueMs = next }
        }
        world.put(r)
        return r
    }

    public func registerPush(token: String, env: String) async throws {
        try authorized()
        pushToken = token
    }

    public func forget() async throws {
        current = nil
    }

    public func reopenKeys() async throws -> Pairing? {
        if let why = options.keys { throw SecretaryError.keysUnreadable(why) }
        return current.map { Pairing(deviceID: $0, url: options.url, local: "http://127.0.0.1:8091/lh", pairedMs: Clock.nowMs) }
    }

    public func setKeysAside() async throws -> Pairing? {
        options.keys = nil
        current = nil
        return nil
    }

    // MARK: - 一轮在后台怎么跑

    private func accept(_ request: SendRequest, _ continuation: AsyncThrowingStream<TurnEvent, any Error>.Continuation) {
        do {
            let device = try authorized()
            try notErased(request.conversationID)
            if let seen = world.messages[request.messageID] {
                // 同一个编号重发：内容相同就从头回放，不同就是冲突。
                guard seen.text == request.text, seen.conversationID == request.conversationID, let turn = seen.turn else {
                    throw SecretaryError.api(status: 409, code: "id_conflict", detail: "编号用过，内容不同。", turn: nil)
                }
                attach(TurnKey(conversationID: seen.conversationID, turn: turn), after: nil, continuation)
                return
            }
            guard request.text.scalarCount > 0 else {
                throw SecretaryError.api(status: 400, code: "bad_request", detail: "消息是空的。", turn: nil)
            }
            guard request.text.scalarCount <= 20_000 else {
                throw SecretaryError.api(status: 413, code: "too_long", detail: "消息超过 20000 字。", turn: nil)
            }
            if let running = world.runningTurn(in: request.conversationID) {
                throw SecretaryError.api(status: 409, code: "turn_running", detail: "这个对话正在回答。", turn: running)
            }
            let (turn, message, created) = world.accept(request, deviceID: device, now: Clock.nowMs)
            let key = TurnKey(conversationID: request.conversationID, turn: turn)
            var script = FakeScript.reply(to: request.text)
            script.local = !options.cloud
            let run = Run(question: message, script: script)
            runs[key.id] = run
            run.listeners.append(continuation)
            emit(run, .accepted(turn: turn, message: message, conversation: created))
            Task { await self.play(key) }
        } catch {
            continuation.finish(throwing: error)
        }
    }

    private func attach(_ key: TurnKey, after n: Int?, _ continuation: AsyncThrowingStream<TurnEvent, any Error>.Continuation) {
        do {
            try authorized()
            try notErased(key.conversationID)
        } catch {
            continuation.finish(throwing: error)
            return
        }
        guard let run = runs[key.id] else {
            // 入口不再留这一轮的事件（演示数据里早就结束的）：只回 accepted 和结局。
            if let t = world.turns[key.id], let r = world.records[key.id], let q = world.messages[t.questionMessageID] {
                continuation.yield(TurnEvent(n: 0, kind: .accepted(turn: t.turn, message: q, conversation: nil)))
                if t.status == .done, let a = t.answerMessageID.flatMap({ world.messages[$0] }) {
                    continuation.yield(TurnEvent(n: 1, kind: .done(TurnDone(turn: t, message: a, outgoing: r.outgoing,
                                                                            tookMs: r.tookMs ?? [:]))))
                } else if t.status == .failed {
                    continuation.yield(TurnEvent(n: 1, kind: .error(code: t.errorCode ?? "internal", detail: t.error ?? "")))
                }
            }
            continuation.finish()
            return
        }
        for event in run.events where (event.n ?? 0) > (n ?? -1) {
            continuation.yield(event)
        }
        if run.finished {
            continuation.finish()
        } else {
            run.listeners.append(continuation)
        }
    }

    private func play(_ key: TurnKey) async {
        guard let run = runs[key.id] else { return }
        for step in run.script.steps {
            if case .delta = step {
                try? await Task.sleep(for: options.deltaPace)
            } else {
                try? await Task.sleep(for: options.pace)
            }
            if let hold = options.holdAfter {
                while run.events.count > hold, !run.cancelRequested, !run.erased {
                    try? await Task.sleep(for: .milliseconds(100))
                }
            }
            if run.erased {
                // 这一轮什么都不再记，也没有 failed 版。
                emit(run, .error(code: "erased", detail: "这个对话已经彻底删了。"))
                run.finished = true
                for listener in run.listeners { listener.finish() }
                run.listeners = []
                return
            }
            if run.cancelRequested {
                let t = world.fail(key, question: run.question, script: run.script, code: "cancelled", error: "cancelled",
                                   now: Clock.nowMs)
                end(run, .error(code: "cancelled", detail: "你停止了这一轮。"), turn: t)
                return
            }
            switch step {
            case .stage(let stage):
                if stage == .cloud {
                    // 外发全文记进总账，这一轮有了 `sent` 版。
                    world.markSent(key, question: run.question, script: run.script)
                }
                emit(run, .stage(stage, tMs: Clock.nowMs))
            case .delta(let text):
                emit(run, .delta(text))
            case .done:
                let (t, answer) = world.answer(key, question: run.question, script: run.script, now: Clock.nowMs)
                end(run, .done(TurnDone(turn: t, message: answer, outgoing: run.script.local ? nil : run.script.outgoing,
                                        tookMs: run.script.local ? FakeScript.tookLocal : FakeScript.took)), turn: t)
                world.inferFollowups(key, question: run.question, now: Clock.nowMs)
            case .fail(let code, let detail):
                let t = world.fail(key, question: run.question, script: run.script, code: code, error: detail,
                                   now: Clock.nowMs)
                end(run, .error(code: code, detail: detail), turn: t)
            }
        }
    }

    private func emit(_ run: Run, _ kind: TurnEvent.Kind) {
        let event = TurnEvent(n: run.events.count, kind: kind)
        run.events.append(event)
        for listener in run.listeners {
            listener.yield(event)
        }
    }

    private func end(_ run: Run, _ kind: TurnEvent.Kind, turn: Turn) {
        emit(run, kind)
        run.finished = true
        for listener in run.listeners {
            listener.finish()
        }
        run.listeners = []
    }

    /// 测试用：所有正在听的连接都断掉（一轮照样在后台跑）。
    func dropConnections() {
        for run in runs.values {
            for listener in run.listeners {
                listener.finish(throwing: SecretaryError.incomplete)
            }
            run.listeners = []
        }
    }

    /// 测试、演示用：在对话的第 `turn` 轮里让它取消了一条提醒（真后台是 correct.py 从你说的话里认出来的）。
    @discardableResult
    public func cancelInChat(reminder id: String, turn: Int, reason: String? = nil) -> Correction {
        var r = world.reminders[id]!
        let k = Correction(id: "k\(world.corrections.count + 1)", action: "cancel", line: "取消了提醒「\(r.text)」", reason: reason,
                           conversationID: r.conversationID!, turn: turn, createdMs: Clock.nowMs)
        r.status = .cancelled
        world.put(r)
        world.correctedReminders[k.id] = id
        world.put(k)
        return k
    }

    /// 测试用：这一轮有这几类私事，在“秘书”对话里问一句发不发云端。同一个编号再来一次：没发成，卡片改成问这几类。
    public func ask(cloud names: [String], id: String) {
        let now = Clock.nowMs, topics = names.joined(separator: "、")
        world.put(Learn(id: id, about: .cloud, line: topics, messageID: "msg-\(id)", createdMs: now))
        world.put(Message(id: "msg-\(id)", conversationID: FakeDemo.inbox, seq: nil, role: .assistant, proactive: true,
                          text: "这个问题要把你的\(topics)信息发给云端的大模型（名字换成代号），它答得更好。发吗？",
                          createdMs: now, deviceID: nil, turn: nil, reason: "cloud", learnID: id))
    }

    /// 测试用：在 Mac 上彻底删一条口述备忘（删除通知里的 `memos`）。
    public func erase(memo id: String) {
        world.erase(memo: id)
    }

    /// 测试、演示用：在 Mac 上彻底删一个对话（`local-helper erase conversation --id`）。正在回答的那一轮停下。
    public func erase(conversation id: String) {
        world.erase(conversation: id)
        for (key, run) in runs where key.hasPrefix("\(id)/") { run.erased = true }
    }

    private func notErased(_ conversationID: String) throws {
        if world.erasedConversations.contains(conversationID) {
            throw SecretaryError.api(status: 410, code: "erased", detail: "这个对话已经彻底删了。", turn: nil)
        }
    }

    /// 测试用：在 Mac 上吊销一台设备。
    func revoke(_ deviceID: String) {
        world.revoked.insert(deviceID)
    }

    /// 测试用：连不上 / 又连上了。
    func setOffline(_ value: Bool) {
        offline = value
    }

    /// 配对的钥匙读不出来 / 读得出来了。
    func set(keys: KeysProblem?) {
        options.keys = keys
    }

    private func reachable() throws {
        if offline { throw SecretaryError.macUnreachable }
    }

    @discardableResult
    private func authorized() throws -> String {
        try reachable()
        guard let id = current, world.devices[id] != nil, !world.revoked.contains(id) else {
            throw SecretaryError.rejected
        }
        return id
    }
}
