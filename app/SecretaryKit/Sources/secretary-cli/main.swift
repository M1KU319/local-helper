import Foundation
import SecretaryCore
import SecretaryLive

// 命令行里的秘书客户端：和 App 用同一套 LiveSecretaryClient（加密、签名、钥匙）。
// 签名钥匙在这台 Mac 的 Secure Enclave 里；配对信息存在一个 600 权限的文件里（命令行没有钥匙串的权限）。

let usage = """
    用法：secretary-cli [--state 文件] [--remote] 命令 …

      pair '<配对那一行>'                 配对（local-helper secretary pair 打出来的那一行 JSON）
      hello                               报版本、对时间、更新 Mac 的公钥
      sync [--after 游标] [--wait 秒] [--limit 条]
                                          取同步条目，一条一行；默认从 0 取全部
      send [--conversation 编号] [--message-id 编号] [--cut-after 事件数] 文字…
                                          发一条消息，边收边打出事件；不给对话编号就开新对话；
                                          同一个 --message-id 重发就是从头回放；--cut-after 收到这么多个事件就断开（测接着收）
      events 对话编号 轮次 [--after 事件号] 接着收这一轮
      cancel 对话编号 轮次                停止这一轮
      turn 对话编号 轮次                  这一轮的留底：答的过程、发给云端的原文、代号对照
      decisions [--mine] [--reminder 编号 | --message 编号 | --conversation 编号 [--turn 轮次] | --errand 编号 | --memory 编号 | --point name] [--before seq] [--limit 条]
                                          秘书替你定的事，新的在前，一条一行
      reminder 提醒编号 done|cancel [原因…]|due 毫秒
                                          标完成、取消（可以带原因）、推迟到某个时刻
      memory                              记住的事：在用的每一条，一条一行
      remember fact|habit 一句            加一条（关于你、你的习惯），等于在文件里加一行
      rewrite 编号 --seen 看到的那句 一句 改成这一句，等于在文件里改这一行（不在用的回到在用）；现在的不是看到的那句就不写
      drop 编号 --seen 看到的那句         不用了，等于在文件里删这一行
      undo 编号 --seen 看到的那句         撤销秘书记下的一件事（f12、h3；它换掉的那条回来；不是彻底删除）
      unfix 编号                          撤销在对话里让它改的（改回原来的）
      learn 编号 yes|no|edit 改过的一句   答“以后都这样吗”
      learn 编号 once|always|never --seen 看到的那几类
                                          答发不发云端；--seen 是卡片上问的（健康、钱），现在问的不是这几类就不算
      consents                            发不发云端：五类私事现在各是什么
      consent 类 ask|send|stay            改一类（health、money、status、legal、belief）：先问我、可以发、不发
      forget                              删掉本机的配对（吊销在 Mac 上：local-helper secretary revoke）

      --state   默认 ~/Library/Application Support/SecretaryCLI/state.json
      --remote  连配对内容里的 url（经 Cloudflare），默认连 local（127.0.0.1:8091）
      --timing  每个事件前面写上从发出请求起过了多少毫秒（量首字时间和分块间隔）
    """

var args = Array(CommandLine.arguments.dropFirst())

@MainActor
func option(_ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    let value = args[i + 1]
    args.removeSubrange(i...(i + 1))
    return value
}

@MainActor
func flag(_ name: String) -> Bool {
    guard let i = args.firstIndex(of: name) else { return false }
    args.remove(at: i)
    return true
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

let statePath = option("--state").map { URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath) }
    ?? URL.applicationSupportDirectory.appending(path: "SecretaryCLI/state.json")
let remote = flag("--remote")
let timing = flag("--timing")
let started = ContinuousClock.now
guard let command = args.first else { fail(usage) }
args.removeFirst()

let v = ProcessInfo.processInfo.operatingSystemVersion
let device = DeviceInfo(name: "命令行（\(Host.current().localizedName ?? "Mac")）", platform: .macos,
                        appVersion: "cli 0.1", osVersion: "macOS \(v.majorVersion).\(v.minorVersion)")
let client = LiveSecretaryClient(store: FileCredentialStore(url: statePath), endpoint: remote ? .remote : .local)

func show(_ event: TurnEvent) {
    var n = event.n.map { "\($0) " } ?? ""
    if timing {
        let ms = (ContinuousClock.now - started).components
        n = "+\(ms.seconds * 1000 + ms.attoseconds / 1_000_000_000_000_000) 毫秒 " + n
        if case .delta(let text) = event.kind {
            print("[\(n)delta] \(text.debugDescription)")
            return
        }
    }
    switch event.kind {
    case .accepted(let turn, let message, let conversation):
        print("[\(n)accepted] 第 \(turn) 轮，对话 \(message.conversationID)" + (conversation == nil ? "" : "（新建）"))
    case .stage(let stage, _):
        print("[\(n)stage] \(stage.label)…")
    case .delta(let text):
        print(text, terminator: "")
        fflush(stdout)
    case .done(let done):
        print("\n[\(n)done] 第 \(done.turn.turn) 轮，用时 \(done.tookMs["total"].map { "\($0) 毫秒" } ?? "—")，型号 \(done.outgoing?.model ?? done.turn.model ?? "—")")
        print("--- 全文（以 done 为准）---\n\(done.message.text)")
    case .error(let code, let detail):
        print("\n[\(n)error] \(TurnErrorText.label(code))（\(code)）：\(detail)")
    case .ping:
        break
    case .unknown(let type):
        print("[\(n)\(type)] 不认识，跳过")
    }
}

func line(_ e: MemoryEntry) -> String {
    "\(e.id) \(e.status.rawValue)（\(e.label)\(e.section.map { " · \($0)" } ?? "")）：\(e.line)（\(e.originText)）" + (e.rule.map { "（\($0)）" } ?? "")
}

func line(_ c: Consent) -> String {
    let choice = switch c.choice {
    case .ask: "先问我"
    case .send: "可以发"
    case .stay: "不发"
    }
    return "\(c.topic) \(c.name)：\(choice)" + (c.why.map { "（\($0)）" } ?? "")
}

func item(_ item: SyncItem) -> String {
    switch item {
    case .conversation(let s, let c): "\(s) conversation \(c.id) 「\(c.title)」"
    case .message(let s, let m):
        "\(s) message \(m.id) \(m.role.rawValue)\(m.proactive ? "（主动，\(m.reason ?? "")）" : "")"
            + (m.turn.map { " 第\($0)轮" } ?? "") + "：\(m.text.prefix(60))"
    case .turn(let s, let t):
        "\(s) turn \(t.conversationID)/\(t.turn) \(t.status.rawValue)" + (t.errorCode.map { " \($0)：\(t.error ?? "")" } ?? "")
    case .reminder(let s, let r):
        "\(s) reminder \(r.id) \(r.status.rawValue) 到点 \(r.dueMs)" + (r.repeats.map { "（\($0.text)）" } ?? "") + "：\(r.text)"
    case .memory(let s, let e):
        "\(s) memory \(e.id) \(e.status.rawValue)" + (e.turn.map { " 第\($0)轮" } ?? "") + "（\(e.label)）：\(e.line)"
            + (e.rule.map { "（\($0)）" } ?? "")
    case .correction(let s, let k):
        "\(s) correction \(k.id) \(k.status.rawValue) \(k.conversationID)/\(k.turn)：\(k.line)"
            + (k.reason.map { "（原因：\($0)）" } ?? "")
    case .learn(let s, let l):
        "\(s) learn \(l.id) \(l.status.rawValue) 消息 \(l.messageID ?? "—")：\(l.line)" + (l.habitID.map { " → \($0)" } ?? "")
    case .erased(let s, let e):
        "\(s) erased 对话 \(e.conversations) 消息 \(e.messages.count) 条 提醒 \(e.reminders) 轮次 \(e.turns.map(\.id))"
            + (e.memory.isEmpty ? "" : " 记下的事 \(e.memory)") + (e.corrections.isEmpty ? "" : " 改动 \(e.corrections)")
            + (e.learns.isEmpty ? "" : " 问过的 \(e.learns)")
    case .consent(let s): "\(s) consent"
    case .unknown(let s, let type): "\(s) \(type)（不认识，跳过）"
    }
}

do {
    switch command {
    case "pair":
        guard let line = args.first else { fail(usage) }
        let pairing = try await client.pair(PairInvite(line: line, nowMs: Clock.nowMs), as: device)
        print("配好了：\(pairing.deviceID)，连 \(remote ? pairing.url : pairing.local)，存在 \(statePath.path)")
    case "hello":
        let hello = try await client.hello(device)
        print("设备 \(hello.deviceID)，协议 \(hello.protocols)，后台 \(hello.serverVersion)，Mac 时间 \(hello.serverTimeMs)")
    case "sync":
        var cursor = option("--after") ?? "0"
        let wait = Int(option("--wait") ?? "0")!
        let limit = Int(option("--limit") ?? "200")!
        var more = true
        while more {
            let page = try await client.sync(after: cursor, limit: limit, wait: wait)
            page.items.forEach { print(item($0)) }
            cursor = page.cursor
            more = page.more
        }
        print("游标 \(cursor)")
    case "send":
        let conversation = option("--conversation") ?? UUID().uuidString.lowercased()
        let messageID = option("--message-id") ?? UUID().uuidString.lowercased()
        let cut = option("--cut-after").map { Int($0)! }
        let text = args.joined(separator: " ")
        guard !text.isEmpty else { fail(usage) }
        print("对话 \(conversation)，消息 \(messageID)")
        var seen = 0
        for try await event in client.send(SendRequest(conversationID: conversation, messageID: messageID, text: text,
                                                       tz: TimeZone.current.identifier)) {
            show(event)
            seen += 1
            if seen == cut {
                print("\n[断开] 收到 \(seen) 个事件后断开，最后一个事件号 \(event.n.map(String.init) ?? "—")")
                break
            }
        }
    case "events":
        let after = option("--after").map { Int($0)! }
        guard args.count == 2, let turn = Int(args[1]) else { fail(usage) }
        for try await event in client.events(in: args[0], turn: turn, after: after) {
            show(event)
        }
    case "cancel":
        guard args.count == 2, let turn = Int(args[1]) else { fail(usage) }
        try await client.cancel(in: args[0], turn: turn)
        print("停了")
    case "turn":
        guard args.count == 2, let turn = Int(args[1]) else { fail(usage) }
        let d = try await client.detail(in: args[0], turn: turn)
        print("第 \(d.turn.turn) 轮，\(d.turn.status.rawValue)，发到云端：\(d.turn.stayedOnMac ? "否" : "是")\(d.whoAnswered.map { "，谁答的：\($0)" } ?? "")")
        for s in d.explain { print("【\(s.title)】\n" + s.lines.joined(separator: "\n")) }
        for line in d.turn.stayedOnMac ? [] : d.record.outgoing?.messages ?? [] { print("--- \(line.role) ---\n\(line.content)") }
        for c in d.record.codes ?? [] { print("\(c.code) = \(c.value)（\(c.category)）") }
    case "decisions":
        let query = DecisionQuery(limit: option("--limit").map { Int($0)! }, before: option("--before").map { Int($0)! },
                                  mine: flag("--mine") ? true : nil, reminderID: option("--reminder"),
                                  messageID: option("--message"), conversationID: option("--conversation"),
                                  turn: option("--turn").map { Int($0)! }, errandID: option("--errand"), memoryID: option("--memory"),
                                  point: option("--point"))
        let page = try await client.decisions(query)
        print("这一周：它自己定了 \(page.week.mineTotal) 处，你改了 \(page.week.corrected) 处")
        for d in page.decisions {
            print("\(d.seq) \(d.point) [\(d.basis.label)\(d.count > 1 ? " ×\(d.count)" : "")] \(d.chose) —— \(d.why)" + (d.change.map { "（怎样能改：\($0)）" } ?? ""))
            for k in d.corrections { print("    \(k.line)") }
        }
        if page.more { print("（还有更早的：--before \(page.decisions.last!.seq)）") }
    case "reminder":
        guard args.count >= 2 else { fail(usage) }
        let patch: ReminderPatch = switch args[1] {
        case "done": .done
        case "cancel": .cancelled(reason: args.count > 2 ? args[2...].joined(separator: " ") : nil)
        case "due": .due(Int(args[2])!)
        default: fail(usage)
        }
        let r = try await client.update(reminder: args[0], patch)
        print("\(r.id) \(r.status.rawValue) 到点 \(r.dueMs)：\(r.text)")
    case "memory":
        for e in try await client.memory().memory { print(line(e)) }
    case "remember":
        guard args.count > 1, let kind = MemoryEntry.Kind(rawValue: args[0]) else { fail(usage) }
        print(line(try await client.remember(kind, args.dropFirst().joined(separator: " "))))
    case "rewrite":
        guard let seen = option("--seen"), args.count > 1 else { fail(usage) }
        print(line(try await client.rewrite(memory: args[0], args.dropFirst().joined(separator: " "), seen: seen)))
    case "drop":
        guard let seen = option("--seen"), args.count == 1 else { fail(usage) }
        print(line(try await client.rewrite(memory: args[0], nil, seen: seen)))
    case "undo":
        guard let seen = option("--seen"), args.count == 1 else { fail(usage) }
        let e = try await client.undo(memory: args[0], seen: seen)
        print("\(e.id) \(e.status.rawValue)（\(e.label)）：\(e.line)")
    case "unfix":
        guard args.count == 1 else { fail(usage) }
        let k = try await client.undo(correction: args[0])
        print("\(k.id) \(k.status.rawValue)：\(k.line)")
    case "learn":
        let seen = option("--seen")
        guard args.count >= 2 else { fail(usage) }
        let answer: LearnAnswer = switch (args[1], seen) {
        case ("yes", nil) where args.count == 2: .yes
        case ("no", nil) where args.count == 2: .no
        case ("edit", nil) where args.count > 2: .edit(args[2...].joined(separator: " "))
        case ("once", let seen?) where args.count == 2: .once(seen: seen)
        case ("always", let seen?) where args.count == 2: .always(seen: seen)
        case ("never", let seen?) where args.count == 2: .never(seen: seen)
        default: fail(usage)
        }
        let l = try await client.answer(learn: args[0], answer)
        print("\(l.id) \(l.status.rawValue)：\(l.line)" + (l.habitID.map { " → \($0)" } ?? ""))
    case "consents":
        for c in try await client.consents() { print(line(c)) }
    case "consent":
        guard args.count == 2, let choice = ["ask": Consent.Choice.ask, "send": .send, "stay": .stay][args[1]] else { fail(usage) }
        print(line(try await client.choose(choice, consent: args[0])))
    case "forget":
        try await client.forget()
        print("删掉了 \(statePath.path)")
    default:
        fail(usage)
    }
} catch {
    fail(SecretaryError.message(error))
}
