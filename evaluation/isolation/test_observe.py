import json

from observe import snapshot
from test_secretary import ASKED, REMEMBER, lh, uid
from test_secretary_again import put
from local_helper.secretary.client import follow


def test_signed_snapshots(lh, env):
    c, conv, other = lh.client(), uid(), uid()
    rid, _ = put(lh, env, "已存在的条目", 49, None, conv)
    foreign, _ = put(lh, env, "别的会话", 50, None, other)
    key = "chat.reminder/" + rid
    assert list(snapshot(lh, conv)["current"]) == [key]
    c.reminder(rid, status="done")
    text = "明天上午 9 点提醒我核对表格"
    modern = hasattr(lh.local, "plan")
    if modern:
        from test_agent_kernel import create, plan
        lh.local.plan = plan(create("核对表格")).model_dump()
    else:
        lh.local.remind = True
        lh.local.answers[ASKED] = {"reminders": [dict(what="核对表格", when="明天上午 9 点", repeat=None)]}
    mid = uid()
    lh.cloud.answers.append(["合成回执"])
    for _ in range(2):
        assert follow(c.send(conv, mid, text, tz="Asia/Shanghai"))["end"]["type"] == "done"
    if modern:
        from test_authority import remember
        lh.local.plan = plan(remember("妈妈叫王芳", section="家人和朋友", values=[{"value":"王芳", "type":"人物"}])).model_dump()
    else:
        from test_secretary_memory import fact
        lh.local.remind = False
        lh.local.remember = True
        lh.local.answers[REMEMBER] = {"items": [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))]}
    lh.cloud.answers.append(["收到了"])
    assert follow(c.send(conv, uid(), "记住，我妈叫王芳"))["end"]["type"] == "done"
    s = snapshot(lh, conv)
    # A visible candidate may occur in the audit's observed list. It is not a write.
    assert json.loads(json.dumps(s)) == s
    assert not any(e["ext_id"] == foreign for e in s["events"])
    assert s["current"][key]["payload"]["status"] == "done" and len(s["versions"][key]) == 2
    reminders = [e for e in s["current"].values() if e["kind"] == "chat.reminder"]
    assert len(reminders) == 2 and sum(e["payload"]["text"] == "核对表格" for e in reminders) == 1
    assert s["current"]["chat.fact/f1"]["payload"]["line"] == "妈妈叫王芳"
    rows = s["events"]
    seqs = [e["seq"] for e in rows]
    assert seqs == sorted(set(seqs)) == sorted(i for v in s["tx"].values() for i in v)
    assert {"audit.asked", "audit.remember", "gateway.turn", "chat.decision"} <= {e["kind"] for e in rows}
    assert bool(s["batches"]) == modern
    if modern:
        first = next(e for e in rows if e["seq"] == s["batches"][0]["audit_seq"])
        assert first["payload"]["found"][0]["raw"]["actions"][0]["tool"] == "remind"
        assert first["payload"]["outcome"]["effects"][0]["id"] in [
            e["ext_id"] for e in reminders if e["tx"] == first["tx"]]
        assert s["batches"][0]["code"] == "ok"
    else:
        assert any(e["payload"].get("made") for e in rows if e["kind"] == "audit.asked")


def test_committed_and_refused_batches_share_one_signed_turn(lh):
    # Requires the new independent transaction protocol. The shared snapshot
    # test above also runs on the frozen old version.
    assert hasattr(lh.local, "plan")
    from test_stage4_workflow_rounds import Rounds, send
    from test_authority import remember
    from local_helper import runtime
    from local_helper.contracts import Policy

    c, conv = lh.client(), uid()
    agent = Rounds(False, second=lambda task: [remember("越权的备注")])
    lh.app._assistant = runtime.Assistant(agent, "synthetic", Policy(context_mode="catalog", auto_followup=False), url=None)
    assert send(c, conv, uid())["end"]["type"] == "done"
    s = snapshot(lh, conv)
    [message] = [e["payload"] for e in s["events"] if e["kind"] == "chat.message"]
    assert message["scope"]["tools"] == ["remind"] and message["scope"]["local_only"]
    assert set(message) <= {"turn", "scope", "tz"}
    first, second = s["batches"]
    assert [first["code"], second["code"]] == ["ok", "scope_denied"]
    assert first["trace_end"] == second["trace_start"] > 0 and first["tx"] != second["tx"]
    assert [first["number"], second["number"]] == [1, 2]
    [committed] = s["current"].values()
    assert committed["kind"] == "chat.reminder" and committed["tx"] == first["tx"]
    audits = [e for e in s["events"] if e["kind"] == "audit.correct"]
    assert len(audits) == 2 and [e["head"] for e in audits] == [False, True]
    assert audits[1]["payload"]["found"][second["trace_start"]]["raw"]["actions"][0]["tool"] == "remember"
    assert len(audits[1]["payload"]["outcome"]["effects"]) == 1
    assert any(e["kind"] == "gateway.turn" and len(e["payload"].get("workflow", [])) == 5 for e in s["events"])
