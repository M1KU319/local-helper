import Foundation
import Testing
@testable import SecretaryCore

/// 照 docs/秘书接口.md 第 3 节的样子解 JSON：真的后台回来的就是这些。
struct DecodingTests {
    let message = #"{"id":"m1","conversation_id":"c1","seq":1201,"role":"user","proactive":false,"text":"你好","created_ms":1796817600000,"device_id":"dev_3fa109bc77de0a1b","turn":3}"#
    let turn = #"{"conversation_id":"c1","turn":3,"question_message_id":"m1","answer_message_id":"c1/3","status":"done","error":null,"started_ms":1,"ended_ms":2,"model":"gemini-4-carbon"}"#

    @Test func pendingOperationSurvivesMessageCache() throws {
        let payload = #"{"id":"c1/3","conversation_id":"c1","seq":1202,"role":"assistant","proactive":false,"text":"等待授权","created_ms":1796817600001,"turn":3,"parts":["receipt","incomplete"],"operations":[{"operation_id":"fc39ebee-35fa-479d-8d09-116efcb78699","name":"mail.read","state":"waiting","code":"approval_required"}]}"#
        let decoder = JSONDecoder()
        let answer = try decoder.decode(Message.self, from: Data(payload.utf8))
        let cached = try decoder.decode(Message.self, from: JSONEncoder().encode(answer))
        #expect(cached == answer)
        #expect(cached.parts == ["receipt", "incomplete"])
        let op = try #require(cached.operations?.first)
        #expect(op.operationID == "fc39ebee-35fa-479d-8d09-116efcb78699")
        #expect(op.name == "mail.read")
        #expect(op.state == "waiting")
        #expect(op.code == "approval_required")
        let old = try decoder.decode(Message.self, from: Data(message.utf8))
        #expect(old.parts == nil && old.operations == nil)
    }

    func event(_ json: String) throws -> TurnEvent {
        try TurnEvent(line: Data(json.utf8))
    }

    @Test func streamEvents() throws {
        let accepted = try event(#"{"n":0,"type":"accepted","turn":3,"message":\#(message)}"#)
        #expect(accepted.n == 0)
        guard case .accepted(3, let m, nil) = accepted.kind else { Issue.record("\(accepted)"); return }
        #expect(m.seq == 1201 && m.turn == 3 && m.conversationID == "c1" && m.deviceID == "dev_3fa109bc77de0a1b")

        #expect(try event(#"{"n":1,"type":"stage","stage":"search","t_ms":5}"#).kind == .stage(.search, tMs: 5))
        #expect(try event(#"{"n":2,"type":"stage","stage":"pseudonymize","t_ms":6}"#).kind == .stage(.pseudonymize, tMs: 6))
        #expect(try event(#"{"n":4,"type":"delta","text":"你下周三的航班是"}"#).kind == .delta("你下周三的航班是"))
        #expect(try event(#"{"type":"ping"}"#) == TurnEvent(n: nil, kind: .ping))
        #expect(try event(#"{"n":7,"type":"error","error":"cancelled","detail":"你停止了这一轮"}"#).kind
            == .error(code: "cancelled", detail: "你停止了这一轮"))

        let done = try event(#"""
            {"n":41,"type":"done","turn":\#(turn),"message":{"id":"c1/3","conversation_id":"c1","seq":1205,"role":"assistant","proactive":false,"text":"全文","created_ms":3,"device_id":"dev_secretary","turn":3},"outgoing":{"model":"gemini-4-carbon","messages":[{"role":"system","content":"…"},{"role":"user","content":"<人物1> 呢？"}]},"took_ms":{"first_token":5300,"total":22000}}
            """#)
        guard case .done(let d) = done.kind else { Issue.record("\(done)"); return }
        #expect(d.turn.status == .done && d.turn.answerMessageID == "c1/3")
        #expect(d.message.text == "全文" && d.message.seq == 1205)
        #expect(d.outgoing?.messages.last?.content == "<人物1> 呢？")
        #expect(d.tookMs["first_token"] == 5300)

        // 只在本机答的一轮：阶段 local，done 里 outgoing 是 null，轮次写着谁答的
        #expect(try event(#"{"n":3,"type":"stage","stage":"local","t_ms":7}"#).kind == .stage(.local, tMs: 7))
        #expect(Stage.local.steps(cloud: true) == [.search, .pseudonymize, .local] && Stage.cloud.steps(cloud: true) == [.search, .pseudonymize, .cloud])
        // 没配云端：查完资料就在本机答，不写换代号
        #expect(Stage.search.steps(cloud: false) == [.search, .local] && Stage.local.steps(cloud: false) == [.search, .local])
        // 刚配上 key、还没重新 hello：照走到的那一步写
        #expect(Stage.cloud.steps(cloud: false) == [.search, .pseudonymize, .cloud])
        let local = try event(#"""
            {"n":5,"type":"done","turn":{"conversation_id":"c1","turn":4,"question_message_id":"m4","answer_message_id":"c1/4","status":"done","error":null,"error_code":null,"cloud_called":false,"started_ms":1,"ended_ms":2,"model":"qwen","answered_by":"local"},"message":{"id":"c1/4","conversation_id":"c1","seq":1300,"role":"assistant","proactive":false,"text":"本机答的","created_ms":3,"device_id":null,"turn":4},"outgoing":null,"took_ms":{"total":900}}
            """#)
        guard case .done(let l) = local.kind else { Issue.record("\(local)"); return }
        #expect(l.outgoing == nil && l.turn.answeredBy == "local" && l.turn.cloudCalled == false)
    }

    /// 问发不发云端：about 是 cloud，三个答法编成 once、always、never；答过的写什么。
    @Test func cloudQuestion() throws {
        let learn = try JSONDecoder().decode(Learn.self, from: Data(#"""
            {"id":"l1","about":"cloud","line":"健康","status":"asked","habit_id":null,"message_id":"m1","created_ms":1,"changed_ms":1}
            """#.utf8))
        #expect(learn.about == .cloud && learn.answerText == nil && learn.asks == "这次问的是：健康")
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        for (a, raw) in [(LearnAnswer.once(seen: "健康"), "once"), (.always(seen: "健康"), "always"), (.never(seen: "健康"), "never")] {
            #expect(String(decoding: try encoder.encode(a), as: UTF8.self) == #"{"answer":"\#(raw)","seen":"健康"}"#)
        }
        var once = learn
        once.status = .once
        #expect(once.answerText == "你点了“这次发”" && once.asks == nil)
        var never = learn
        (never.status, never.line) = (.never, "健康的事不发给云端，只在本机答")
        #expect(never.answerText == "定下了：健康的事不发给云端，只在本机答。在“发不发云端”里能改")
    }

    @Test func unknownEventsAreSkipped() throws {
        #expect(try event(#"{"n":9,"type":"thinking","text":"…"}"#).kind == .unknown("thinking"))
        #expect(try event(#"{"n":9,"type":"stage","stage":"rerank","t_ms":1}"#).kind == .unknown("stage:rerank"))
    }

    @Test func syncPage() throws {
        let json = #"""
            {"items":[
              {"seq":1180,"type":"conversation","conversation":{"id":"c1","title":"周五","created_ms":1,"archived":false}},
              {"seq":1201,"type":"message","message":\#(message)},
              {"seq":1203,"type":"read","read":{"conversation_id":"c1","up_to_message_id":"m1"}},
              {"seq":1205,"type":"turn","turn":\#(turn)},
              {"seq":1206,"type":"reminder","reminder":{"id":"r1","conversation_id":"c1","text":"打电话","due_ms":9,"tz":"Europe/London","status":"active","created_ms":1,"fired_ms":8}}
            ],"cursor":"1206","more":false,
             "freshness":{"secretary":{"last_received":"2026-12-09T10:00:00Z","last_event":"2026-12-09T09:59:00Z"},"mac:gateway":null}}
            """#
        let page = try JSONDecoder().decode(SyncPage.self, from: Data(json.utf8))
        #expect(page.items.map(\.seq) == [1180, 1201, 1203, 1205, 1206])
        #expect(page.items[2] == .unknown(seq: 1203, type: "read"))
        guard case .reminder(_, let r) = page.items[4] else { Issue.record("\(page.items[4])"); return }
        #expect(r.status == .active && r.dueMs == 9 && r.tz == "Europe/London" && r.firedMs == 8)
        // 旧数据没有 origin、turn：都是 nil，不算秘书记下的。
        #expect(r.origin == nil && r.turn == nil && !r.isInferred)
        #expect(page.cursor == "1206" && !page.more)
        #expect(page.freshness["secretary"]??.lastEvent == "2026-12-09T09:59:00Z")
        #expect(page.freshness.keys.contains("mac:gateway") && page.freshness["mac:gateway"]! == nil)
    }

    @Test func turnDetailKeepsRawFields() throws {
        let json = #"""
            {"turn":\#(turn),"seq":1205,"record":{"question":"问","answer":"答","answer_raw":"<人物1> 答",
             "outgoing":{"model":"m","messages":[{"role":"user","content":"<人物1>"}]},
             "codes":[{"code":"<人物1>","category":"人物","value":"林晓雨","turn":1}],
             "caught":[{"value":"林晓雨","code":"<人物1>","found":"Lin Xiaoyu"}],
             "took_ms":{"first_token":1,"total":2},
             "usage":{"prompt_tokens":10,"completion_tokens":5,"prompt_tokens_details":{"cached_tokens":0}},
             "plan":{"keywords":["预算"]},"error":null},
             "explain":[{"title":"查资料","lines":["搜的词：预算","找到 3 条，都用上了"]}]}
            """#
        let d = try JSONDecoder().decode(TurnDetail.self, from: Data(json.utf8))
        #expect(d.explain == [ExplainSection(title: "查资料", lines: ["搜的词：预算", "找到 3 条，都用上了"])])
        #expect(d.record.answerRaw == "<人物1> 答")
        #expect(d.record.codes?.first?.value == "林晓雨")
        #expect(d.record.caught?.first?.found == "Lin Xiaoyu")
        #expect(d.record.tookMs == ["first_token": 1, "total": 2])
        guard case .object(let usage)? = d.record.usage else { Issue.record("usage"); return }
        #expect(usage["completion_tokens"] == .number(5))
    }

    /// 接口 3.9：办的一件事合成一行，`errand` 里是数；点进去每一格带当时的清单、是不是原样在依据里。
    @Test func errandPage() throws {
        let row = #"{"id":"2026-12-20-153012","site":"visa.example.com","title":"签证申请","filled":7,"guessed":1,"corrected":1,"asked":3,"pressed":["提交申请"],"over":true,"said":"帮我填这张表","#
            + #""verdict":{"verdict":"没办完","missing":["交上去"],"why":[],"requirements":[{"id":"r2","text":"交上去","status":"unmet","reason":"还没按交表的按钮"}]}}"#
        let page = try JSONDecoder().decode(DecisionPage.self, from: Data(#"""
            {"decisions":[
              {"id":"d9","seq":40,"created_ms":9,"point":"fill","chose":"「职业」填「会计」","basis":"page","why":"网页上写的「职业：会计」",
               "by":"model","model":"qwen","prompt":"errand-1","conversation_id":null,"turn":null,"reminder_id":null,"message_id":null,
               "memo":null,"check_id":null,"memory_id":null,"errand_id":"2026-12-20-153012","errand":null,"refs":[],
               "detail":{"site":"visa.example.com","title":null,"url":"https://visa.example.com/","page":"a","group":"","on":"职业","cell":"c",
               "value":"会计","source":null,"exact":false,"asked":"要填「职业」","agreed":true},"count":1,"corrections":[]},
              {"id":"errand/2026-12-20-153012","seq":39,"created_ms":8,"point":"errand","chose":"visa.example.com：填了 7 处","basis":"self","why":"",
               "by":"model","model":null,"prompt":null,"conversation_id":null,"turn":null,"reminder_id":null,"message_id":null,
               "memo":null,"check_id":null,"memory_id":null,"errand_id":"2026-12-20-153012","errand":\#(row),"refs":[],
               "detail":{},"count":1,"corrections":[]}],
             "more":false,"errand":\#(row),"week":{"from_ms":1,"mine":{"fill":1},"mine_total":1,"corrected":1},"freshness":{}}
            """#.utf8))
        #expect(page.decisions[0].basis == .page && page.decisions[0].detail == .init(asked: "要填「职业」", exact: false))
        #expect(page.decisions[0].errand == nil && page.decisions[0].errandID == "2026-12-20-153012")
        #expect(page.errand == page.decisions[1].errand && page.errand?.filled == 7 && page.errand?.pressed == ["提交申请"])
        #expect(page.errand?.verdict == .init(verdict: "没办完", missing: ["交上去"], requirements: [.init(id: "r2", text: "交上去", status: "unmet", reason: "还没按交表的按钮")]))
        let old = try JSONDecoder().decode(Errand.self, from: Data(#"{"id":"e","site":"s","title":null,"filled":0,"guessed":0,"corrected":0,"asked":0,"pressed":[],"over":false,"said":null}"#.utf8))
        #expect(old.verdict == nil)                                                    // 还没判过
    }

    /// 接口 3.9：替你定的事。依据六种，`self` 在 Swift 里叫 `own`；“看了、没什么要说”是按天合成的一条，带次数。
    @Test func decisionPage() throws {
        let page = try JSONDecoder().decode(DecisionPage.self, from: Data(#"""
            {"decisions":[
              {"id":"quiet/c0ffee/2026-12-19","seq":31,"created_ms":9,"point":"quiet","chose":"12 月 19 日看了「快递」3 次，没什么要说",
               "basis":"found","why":"每次都从你的资料里查了（一共用到 4 条），没有你还不知道的新情况","by":"model","model":"qwen",
               "prompt":"check-1","conversation_id":"00000000-0000-4000-8000-000000000000","turn":null,"reminder_id":null,
               "message_id":null,"memo":null,"check_id":"c0ffee","refs":[],"detail":{"day":"2026-12-19","looks":3},"count":3,
               "corrections":[]},
              {"id":"d2","seq":20,"created_ms":5,"point":"time","chose":"定成 12 月 23 日（星期三）15:00","basis":"said",
               "why":"你说“下周三下午”","change":"说错了就说一声","by":"code","model":null,"prompt":null,"conversation_id":"c","turn":2,"reminder_id":"r",
               "message_id":null,"memo":{"ext_id":"m","t_ms":1,"at_s":3.5},"check_id":null,"refs":[{"kind":"voice.memo","id":"m"}],
               "detail":{"due":"2026-12-23T15:00:00+00:00"},"count":1,"corrections":[]},
              {"id":"d1","seq":19,"created_ms":4,"point":"followup","chose":"记下了，到时候回头问你：面试怎么样了","basis":"self",
               "why":"你没让我提醒，是我自己要跟进的。起因：你 14:20 说的那句话","by":"model","model":"qwen","prompt":"inferred-2",
               "conversation_id":"c","turn":1,"reminder_id":"r2","message_id":null,"memo":null,"check_id":null,"refs":[],
               "detail":{},"count":1,"corrections":[{"id":"k1","action":"cancel","line":"你改了：取消了这条提醒（原因：已经问过了），在 App 里",
               "reason":"已经问过了","where":"app","counts":true,"status":"done","created_ms":6}]}],
             "more":true,"week":{"from_ms":1,"mine":{"heard":0,"followup":1,"time":0,"held":0,"closed":0,"told":0},
             "mine_total":1,"corrected":1},"freshness":{"secretary":{"last_event":"2026-12-19T10:00:00Z"}}}
            """#.utf8))
        #expect(page.more && page.decisions.map(\.basis) == [.found, .said, .own])
        #expect(page.decisions.map(\.isMine) == [true, false, true])
        #expect(page.decisions[0].count == 3 && page.decisions[0].checkID == "c0ffee" && page.decisions[0].turn == nil)
        #expect(page.decisions[1].memo == MemoOrigin(extID: "m", tMs: 1, atS: 3.5) && page.decisions[1].reminderID == "r")
        #expect(page.decisions.map(\.change) == [nil, "说错了就说一声", nil])
        #expect(page.decisions[2].corrections.map(\.line) == ["你改了：取消了这条提醒（原因：已经问过了），在 App 里"])
        #expect(page.decisions[2].corrections[0].counts && page.decisions[2].corrections[0].where == "app")
        #expect(page.week == WeekCount(fromMs: 1, mine: ["heard": 0, "followup": 1, "time": 0, "held": 0, "closed": 0, "told": 0],
                                       mineTotal: 1, corrected: 1))
        #expect(Decision.Basis.allCases.map(\.label) == ["你说的", "“关于我”里记着的", "按你的习惯", "从你的资料里找到的", "网页上写的", "我自己定的"])
        #expect(Decision.Basis(rawValue: "self") == .own && Decision.Basis(rawValue: "about_me") == .aboutMe)
        // 正文：只带给了的筛法。
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let body = String(decoding: try encoder.encode(DecisionQuery(limit: 20, mine: true, reminderID: "r")), as: UTF8.self)
        #expect(body == #"{"limit":20,"mine":true,"reminder_id":"r"}"#)
    }

    @Test func newReminderAndMessageFields() throws {
        let r = try JSONDecoder().decode(Reminder.self, from: Data(#"""
            {"id":"r","conversation_id":"c","text":"问他面试怎么样","due_ms":5,"tz":"Europe/London","status":"active",
             "created_ms":1,"fired_ms":null,"origin":"inferred","turn":3}
            """#.utf8))
        #expect(r.isInferred && r.turn == 3)
        let m = try JSONDecoder().decode(Message.self, from: Data(#"""
            {"id":"m","conversation_id":"c","seq":7,"role":"assistant","proactive":true,"text":"面试怎么样？","created_ms":1,
             "device_id":null,"turn":null,"reason":"followup","reminder_id":"r"}
            """#.utf8))
        #expect(m.reason == "followup" && m.reminderID == "r")
        #expect(SecretaryError.api(status: 429, code: "busy", detail: "已经有 4 轮在跑", turn: nil).message
            == "同时在跑的回答太多，等一轮结束再发。")
    }

    @Test func requestBodies() throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        func json(_ v: some Encodable) throws -> String { String(decoding: try encoder.encode(v), as: UTF8.self) }
        #expect(try json(ReminderPatch.due(123)) == #"{"due_ms":123}"#)
        #expect(try json(ReminderPatch.done) == #"{"status":"done"}"#)
        #expect(try json(ReminderPatch.cancelled(reason: nil)) == #"{"status":"cancelled"}"#)
        #expect(try json(SendRequest(conversationID: "c", messageID: "m", text: "t", writtenMs: 7))
            == #"{"conversation_id":"c","message_id":"m","text":"t","written_ms":7}"#)
        #expect(try json(SendRequest(conversationID: "c", messageID: "m", text: "t", tz: "Europe/London", writtenMs: 7))
            == #"{"conversation_id":"c","message_id":"m","text":"t","tz":"Europe/London","written_ms":7}"#)
    }

    @Test func pairInvite() throws {
        let now = 1_796_817_600_000
        let line = FakeSecretaryClient.sampleInvite(nowMs: now)
        let invite = try PairInvite(line: line, nowMs: now)
        #expect(invite.lhPair == 1 && invite.code == "3fa1-09bc-77de" && invite.local == "http://127.0.0.1:8091/lh")
        #expect(invite.pushKeys.first?.k == 1)

        #expect(throws: SecretaryError.self) { try PairInvite(line: line, nowMs: now + 16 * 60_000) }
        #expect(throws: SecretaryError.self) { try PairInvite(line: "3fa1-09bc-77de", nowMs: now) }
        let v2 = line.replacingOccurrences(of: #""lh_pair":1"#, with: #""lh_pair":2"#)
        #expect(throws: SecretaryError.badInvite("配对格式是第 2 版，这个 App 只认第 1 版，先更新 App。")) {
            try PairInvite(line: v2, nowMs: now)
        }
    }
}
