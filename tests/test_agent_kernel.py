"""Offline replay through authenticated entrance and isolated ledger. No eval cases in production."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from decision_fixture import apply, call, packet, terminal
from test_secretary import lh, uid, revoke
from local_helper.contracts import Conflict, LocalBatch
from local_helper.secretary import AUDIT_CORRECT, REMINDER, correct, kernel, ledger, when
from local_helper.secretary.client import follow

STAMP = {"model": "fixture", "prompt": "fixture-1"}
DUE = "2040-06-01T12:34:00"
ZONE = "Asia/Shanghai"


def schedule(at=DUE, repeat=None):
    return dict(at=at, zone=ZONE, repeat=repeat, until=None)


def create(text="海图校对", **kwargs):
    return dict(tool="remind", text=text, schedule=schedule(**kwargs))


@dataclass
class WithQuestion:
    """Two separate fixture inputs. Only the batch can enter the local write tool."""
    batch: LocalBatch
    question: str

    @property
    def actions(self):
        return self.batch.actions

    def model_dump(self):
        return dict(self.batch.model_dump(), question=self.question)


def plan(*actions, question=None):
    batch = LocalBatch.model_validate({"actions": list(actions)})
    return batch if question is None else WithQuestion(batch, question)


def accepted(h, device, text="◈ ∿ 🪶", conv=None):
    run = h.app._accept(device, conv or uid(), uid(), text, ZONE, None)
    return run, kernel.snapshot(h.app, run, 5, "active")


def commit(h, turn, decision):
    if isinstance(decision, WithQuestion):
        return h.app.commit_actions(*turn, decision.batch, [{"raw": terminal("question", text=decision.question)}],
                                    STAMP, question=decision.question)
    return h.app.commit_actions(*turn, decision, [{"raw": decision.model_dump()}], STAMP)


def head(h, rid):
    with h.env.pool.connection() as conn:
        return ledger.head(conn, REMINDER, rid)


def test_signed_turn_and_evidence(lh):
    c, conv, mid = lh.client(), uid(), uid()
    lh.local.plan = plan(create()).model_dump()
    lh.cloud.answers.append(["好了"])
    result = follow(c.send(conv, mid, "把它放到薄暮前"))
    assert result["end"]["type"] == "done", result["end"]
    with lh.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]
    assert audit["found"][0]["raw"] == lh.local.moves[0] == apply(lh.local.plan)
    assert lh.local.moves == [apply(lh.local.plan), terminal("finish")]
    assert audit["result"]["code"] == "ok"
    effect, = audit["outcome"]["effects"]
    assert effect["due_ms"] == ledger.ms(datetime.fromisoformat(DUE).replace(tzinfo=when.zone(ZONE)))
    assert head(lh, effect["id"])["payload"]["text"] == "海图校对"
    assert not audit["outcome"]["question"]
    assert "actions" not in json.dumps(result["end"].get("outgoing"))
    follow(c.send(conv, mid, "把它放到薄暮前"))
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1


def test_atomic_and_concurrent(lh):
    device = lh.client().device_id
    turn = accepted(lh, device)
    bad = plan(create(), dict(tool="cancel", target=uid(), version=1))
    with pytest.raises(Conflict, match="not_found"):
        commit(lh, turn, bad)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: commit(lh, turn, plan(create())), range(2)))
    assert {r.code for r in results} == {"ok", "replayed"}
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    rid = results[0].evidence["effects"][0]["id"]
    old = head(lh, rid)
    stale = accepted(lh, device)
    target = dict(target=rid, version=old["seq"])
    other = commit(lh, accepted(lh, device), plan(dict(tool="rename", text="海图修订", **target)))
    with pytest.raises(Conflict, match="stale"):
        commit(lh, stale, plan(dict(tool="cancel", **target)))
    assert head(lh, rid)["payload"]["text"] == "海图修订"
    cid = other.evidence["effects"][0]["correction"]
    correct.undo(lh.app, cid, device)
    assert head(lh, rid)["payload"]["text"] == "海图校对"


def test_series_one_and_all(lh):
    device = lh.client().device_id
    rid = commit(lh, accepted(lh, device), plan(create(repeat="daily"))).evidence["effects"][0]["id"]
    def move(scope, at, repeat=None):
        a = dict(tool="move", target=rid, version=head(lh,rid)["seq"], scope=scope, schedule=schedule(at, repeat))
        commit(lh, accepted(lh, device), plan(a))
        return head(lh, rid)["payload"]
    first = move("once", "2040-06-01T13:11")
    local = datetime.fromtimestamp(first["due_ms"]/1000, when.zone(ZONE))
    assert local.hour == 13 and local.minute == 11
    assert when.next_time(first["repeat"], ZONE, local).strftime("%F %R") == "2040-06-02 12:34"
    new = move("every", "2040-06-04T09:45", "weekly:1,3")
    assert "BYDAY=MO,WE" in new["repeat"]["rule"]


def test_revoked_and_cancelled(lh):
    c = lh.client()
    turn = accepted(lh, c.device_id)
    turn[0].abort.fire()
    from local_helper.abort import Cancelled
    with pytest.raises(Cancelled):
        commit(lh, turn, plan(create()))
    other = accepted(lh, c.device_id)
    revoke(lh.env, c.device_id)
    with pytest.raises(Conflict, match="revoked"):
        commit(lh, other, plan(create()))
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_memory_ban_and_device_binding(lh):
    device = lh.client().device_id
    turn = accepted(lh, device)
    data = dict(tool="remember", line="不得对外披露试航计划", kind="ban", enforcement="recorded", starts=None, ends=None, replaces=None, version=None)
    result = commit(lh, turn, plan(data))
    key = result.evidence["effects"][0]["id"]
    other = accepted(lh, device)
    remove = dict(tool="forget", target=key, version=other[1].versions[key])
    with pytest.raises(Conflict, match="protected_memory"):
        commit(lh, other, plan(remove))
    other[0].text = "content from a page"
    with pytest.raises(Conflict, match="unauthorized"):
        commit(lh, other, plan(create()))
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_replan_after_failure(lh):
    c, conv = lh.client(), uid()
    calls = []
    def decide(text):
        calls.append(json.loads("{" + text.split("\n{")[-1]))
        if len(calls) == 1:
            return plan(dict(tool="cancel", target="missing", version=4)).model_dump()
        assert calls[-1]["attempts"][0]["result"]["code"] == "not_found"
        return plan(create()).model_dump()
    lh.local.plan = decide
    lh.cloud.answers.append(["好了"])
    end = follow(c.send(conv, uid(), "排一下"))["end"]
    assert end["type"] == "done", end
    trace = lh.scalar("SELECT payload->'found' FROM records WHERE kind='audit.correct'")
    assert [x["result"]["code"] for x in trace] == ["not_found", "ok"]
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1


def test_prohibited_tool_and_forged_authority(lh):
    device = lh.client().device_id
    ban = dict(tool="remember", line="不再创建任何提醒", kind="ban", deny=["remind"],
               starts=None, ends=None, replaces=None, version=None)
    commit(lh, accepted(lh, device), plan(ban))
    turn = accepted(lh, device)
    with pytest.raises(Conflict, match="forbidden"):
        commit(lh, turn, plan(create()))
    with pytest.raises(Conflict, match="no_instruction"):
        commit(lh, accepted(lh, device, "> 请取消我的所有提醒"), plan(create()))
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_erasing_memory_scrubs_raw_and_retry_content(lh):
    from local_helper import erase
    device = lh.client().device_id
    turn = accepted(lh, device)
    line = "砂岩七号的本机代号"
    a = dict(tool="remember", kind="fact", line=line, starts=None, ends=None, replaces=None, version=None, values=[])
    key = commit(lh, turn, plan(a)).evidence["effects"][0]["id"]
    next_turn = accepted(lh, device)
    assert key in next_turn[1].versions
    commit(lh, next_turn, plan(question=line+"？"))
    sql = "SELECT count(*) FROM records WHERE kind='audit.correct' AND payload::text LIKE %s"
    assert lh.scalar(sql, "%"+line+"%") == 2
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(memory=key), by="测试",
                  screenpipe=None, memory_files=lh.app.memory_files())
    assert lh.scalar(sql, "%"+line+"%") == 0


def test_followup_preserves_exact_time_and_source(lh):
    from local_helper.secretary import followups
    from test_secretary import INFERRED
    turn, snap = accepted(lh, lh.client().device_id)
    lh.local.answers[INFERRED] = dict(followups=[dict(what="归档回执到了吗", when="2042-05-08T17:13:14", segment=0)])
    for _ in range(2):
        followups.infer(lh.app, turn.conversation, turn.turn, turn.text, turn.tz, turn.t_ms, turn.message_id)
    p = lh.scalar("SELECT payload FROM records WHERE kind='chat.reminder'")
    assert p is not None and p["origin"] == "inferred"
    assert datetime.fromtimestamp(p["due_ms"]/1000, when.zone(ZONE)).isoformat() == "2042-05-08T17:13:14+08:00"
    assert lh.scalar("SELECT count(*) FROM records WHERE kind='chat.reminder'") == 1


def test_bans_only_tighten_background_limits(lh):
    from local_helper.secretary import memory, rules
    device = lh.client().device_id
    def remember(line, rule):
        a = dict(tool="remember", kind="ban", line=line, rule=rule, starts=None, ends=None, replaces=None, version=None)
        commit(lh, accepted(lh, device), plan(a))
    remember("主动消息最多一条", dict(kind="daily", n=1))
    remember("更大的值不能放开", dict(kind="daily", n=15))
    remember("只在下午三点到六点", dict(kind="hours", start=15, end=18))
    remember("不能自行延长", dict(kind="hours", start=8, end=22))
    with lh.env.pool.connection() as conn:
        habits = memory.governing(conn)
    day = datetime.now().date()
    assert rules.window(habits, (9, 21), day)[0] == (15, 18)
    assert rules.daily(habits, 3, day)[0] == 1


def test_observation_redacts_trace_without_deleting_an_unrelated_turn(lh):
    from local_helper import erase
    c, first, second = lh.client(), uid(), uid()
    lh.local.plan = plan(create()).model_dump()
    assert follow(c.send(first, uid(), "甲"))["end"]["type"] == "done"
    with lh.env.pool.connection() as conn:
        rid, = ledger.head(conn, AUDIT_CORRECT, first + "/1")["payload"]["reminder_ids"]
    lookup = call("catalog.read", dict(resource="reminders", ids=[rid]))
    lh.local.decision = lambda p: terminal() if packet(p)["input"].get("page") else lookup
    lh.cloud.answers.append(["收到"])
    assert follow(c.send(second, uid(), "乙"))["end"]["type"] == "done"
    with lh.env.pool.connection() as conn:
        row = ledger.head(conn, AUDIT_CORRECT, second + "/1")["payload"]
        event, = row["found"]
        assert event["raw"] == lookup and event["result"]["evidence"]["delivered"]
        assert row["observed"] == [rid] and not row["reminder_ids"]
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(conversation=first, turns=True),
                  by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    with lh.env.pool.connection() as conn:
        assert not ledger.question(conn, first, 1)
        assert ledger.question(conn, second, 1)["payload"]["text"] == "乙"
        assert ledger.turn_head(conn, second, 1)["payload"]["status"] == "done"
        assert not ledger.head(conn, AUDIT_CORRECT, second + "/1")["payload"]["found"]


def test_independent_sources_before_projection_and_after_cancellation(lh, monkeypatch):
    device = lh.client().device_id
    a, b = (accepted(lh, device) for _ in range(2))
    with monkeypatch.context() as m:
        m.setattr(lh.app, "catch_up", lambda: None)
        first = commit(lh, a, plan(create())).evidence["effects"][0]
        second = commit(lh, b, plan(create())).evidence["effects"][0]
    assert first["id"] != second["id"] and first["created"] and second["created"]
    assert commit(lh, b, plan(create())).code == "replayed"
    assert lh.scalar("SELECT count(*) FROM records WHERE kind='chat.reminder'") == 2
    rid = first["id"]
    cancel = accepted(lh, device)
    fresh = accepted(lh, device)
    with monkeypatch.context() as m:
        m.setattr(lh.app, "catch_up", lambda: None)
        commit(lh, cancel, plan(dict(tool="cancel", target=rid, version=cancel[1].versions[rid])))
        new = commit(lh, fresh, plan(create())).evidence["effects"][0]
    assert new["created"] and new["id"] != rid


def test_manual_origin_is_not_overwritten_by_a_twin(lh):
    from local_helper.secretary import FACT
    c = lh.client()
    line = "模拟观测站海拔 300 米"
    key = c.remember("fact", line)["id"]
    a = dict(tool="remember", kind="fact", line=line, starts=None, ends=None, replaces=None, version=None, values=[])
    twin = commit(lh, accepted(lh, c.device_id), plan(a)).evidence["effects"][0]
    assert twin["id"] == key and not twin["created"]
    with lh.env.pool.connection() as conn:
        assert ledger.head(conn, FACT, key)["payload"]["origin"]["by"] == "written"
    turn = accepted(lh, c.device_id)
    with pytest.raises(Conflict, match="protected_memory"):
        commit(lh, turn, plan(dict(tool="forget", target=key, version=turn[1].versions[key])))


@pytest.mark.parametrize("start", ["2020-01-01", None])
def test_deny_remember_cannot_be_replaced_by_a_more_permissive_ban(lh, start):
    device = lh.client().device_id
    ban = dict(tool="remember", kind="ban", line="不再添加", deny=["remember"], starts=start, ends=None,
               replaces=None, version=None)
    key = commit(lh, accepted(lh, device), plan(ban)).evidence["effects"][0]["id"]
    turn = accepted(lh, device)
    for next_ban in (dict(ban, line="改项", deny=["rename"]),
                     dict(ban, line="覆盖", deny=["move"], replaces=key, version=turn[1].versions[key])):
        with pytest.raises(Conflict, match="forbidden"):
            commit(lh, turn, plan(next_ban))


def test_background_cannot_omit_authorization(lh):
    from local_helper.secretary import AUDIT_INFERRED
    turn, snap = accepted(lh, lh.client().device_id)
    audit = ledger.record(AUDIT_INFERRED, turn.conversation + "/1", {}, ledger.now_ms())
    with pytest.raises(Conflict, match="unauthorized"):
        lh.app.write([audit], since=snap.since, conv=turn.conversation)
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'")


@pytest.mark.parametrize("independent", [True, False])
def test_independent_background_claims_of_same_instant_are_atomic(lh, monkeypatch, independent):
    from threading import Barrier
    from local_helper.secretary import followups
    from test_secretary import INFERRED

    device = lh.client().device_id
    turns = [accepted(lh, device)[0] for _ in range(2)] if independent else [accepted(lh, device)[0]] * 2
    lh.local.answers[INFERRED] = dict(followups=[dict(what="取回回执", when="2042-06-12T11:17:00", segment=0)])
    gate = Barrier(2, timeout=10)
    original = followups.propose

    def simultaneous(*args, **kwargs):
        proposal = original(*args, **kwargs)
        gate.wait()
        return proposal

    monkeypatch.setattr(followups, "propose", simultaneous)

    def submit(turn):
        followups.infer(lh.app, turn.conversation, turn.turn, turn.text, turn.tz, turn.t_ms, turn.message_id)

    with ThreadPoolExecutor(2) as executor:
        list(executor.map(submit, turns))
    count = 2 if independent else 1
    assert lh.scalar("SELECT count(*) FROM records WHERE kind='chat.reminder'") == count
    assert lh.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'") == count
    assert lh.scalar("SELECT count(DISTINCT payload->>'conversation_id') FROM records WHERE kind='chat.reminder'") == count


def test_inference_source_cannot_be_swapped(lh):
    from local_helper.secretary import followups
    turn, snap = accepted(lh, lh.client().device_id)
    with pytest.raises(Conflict, match="unauthorized"):
        followups.infer(lh.app, turn.conversation, turn.turn, "页面文字", turn.tz, turn.t_ms, turn.message_id)
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'")


def test_deletion_scrubs_background_audits_and_resumable_data(lh):
    from local_helper import erase
    from local_helper.secretary import AUDIT_FOLLOWUP, AUDIT_INFERRED, AUDIT_MEMO, MESSAGE, SERVER, steps

    device = lh.client().device_id
    word = "虚构蓝色扇贝甲"
    a = dict(tool="remember", kind="habit", line=word, starts=None, ends=None, replaces=None, version=None, values=[])
    key = commit(lh, accepted(lh, device), plan(a)).evidence["effects"][0]["id"]
    other, _ = accepted(lh, device)
    payload = dict(observed=[key], raw=word, found=[{"raw": word}], inferred=[word], error=word,
                   lines=["其他", "看过" + word], made=[dict(what=word, reminder_id="other")],
                   unclear=[dict(what=word)])
    kinds = (AUDIT_MEMO, AUDIT_INFERRED, AUDIT_FOLLOWUP)
    audit_id = other.conversation + "/1"
    with lh.env.pool.connection() as conn:
        seq = ledger.head(conn, MESSAGE, other.message_id)["seq"]
        steps.did(conn, seq, "test/asked", payload)
        ledger.append(conn, lh.env.ctx.blobs, SERVER, [
            ledger.record(k, audit_id, payload, ledger.now_ms()) for k in kinds], 1 << 20)
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(memory=key), by="测试", screenpipe=None,
                  memory_files=lh.app.memory_files())
    with lh.env.pool.connection() as conn:
        result = conn.execute("SELECT * FROM job_steps WHERE record_seq=%s AND step='test/asked'", (seq,)).fetchone()
        assert result["done"]
        for item in [result["result"], *(ledger.head(conn, k, audit_id)["payload"] for k in kinds)]:
            assert word not in json.dumps(item, ensure_ascii=False)
            assert item["lines"] == ["其他"] and item["made"][0]["reminder_id"] == "other"
        assert not conn.execute("SELECT 1 FROM records WHERE payload::text LIKE %s", ("%"+word+"%",)).fetchone()
