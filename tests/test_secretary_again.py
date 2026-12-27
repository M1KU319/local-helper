"""按来源重放、取消、并发冲突及结构化澄清。真实签名客户端、本地模拟服务、合成数据。"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from decision_fixture import apply
from privacy_decision import ORDINARY, LOCAL
from test_secretary import HUSH, Lh, uid
from test_agent_kernel import head, plan
from test_secretary_proactive import outgoing_user as sent, proactive, reminders

from local_helper.secretary import AUDIT_CORRECT, REMINDER, SERVER, consent, ledger, when
from local_helper.secretary.client import follow

RENT = "明天上午九点提醒我交房租"


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def outgoing_user(lh) -> str:
    """发给云端的那一条，标点换回中文的（换代号时统一成了半角）。"""
    return sent(lh).translate(str.maketrans(":,()", "：，（）"))


def items(*xs: tuple) -> dict:
    """（what，when，repeat，until）…"""
    return {"reminders": [{"what": w, "when": t, "deadline": False, "repeat": r, "until": u} for w, t, r, u in ((*x, None, None)[:4] for x in xs)]}


def changes(*xs: dict) -> dict:
    return {"changes": [{"target": "r1", "action": "retime", "what": None, "when": None, "which": None, "once": False, "reason": None, **x} for x in xs]}


def put(lh, env, text: str = "吃药", hours: int = 3, repeat: str | None = "daily",
        conv: str | None = None) -> tuple[str, datetime]:
    """直接建一条在等的（整点，today + hours 小时）。"""
    now = datetime.now().astimezone(when.zone("Europe/London"))
    due = (now + timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
    w = when.When(due, repeat=when.cli_repeat(repeat, due, None) if repeat else None)
    rid, t = uid(), ledger.now_ms()
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": conv or uid(), "text": text, "due_ms": ledger.ms(w.due), "tz": "Europe/London", "status": "active",
            "fired_ms": None, "turn": 1 if conv else None, "created_ms": t, "origin": "asked", "when": "x", "how": w.how, "repeat": w.repeat, "model": "m",
            "prompt": "p", "seen": consent.pack(set())}, t)], 1 << 20)
    lh.app.catch_up()
    return rid, w.due


@pytest.fixture()
def cloud_down(lh):
    """云端出错的开关。"""
    tr = lh.app.cloud._http._transport
    real = tr.handler

    def turn(down: bool) -> None:
        tr.handler = (lambda r: httpx.Response(500, text="boom")) if down else real
    return turn


def timing(at, repeat=None):
    return dict(at=at.isoformat(), zone="Europe/London", repeat=repeat, until=None)


def rent():
    return dict(tool="remind", text="交房租", schedule=timing(
        (datetime.now(when.zone("Europe/London")) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)))


def move(lh, rid, at, repeat=None):
    return dict(tool="move", target=rid, version=head(lh, rid)["seq"],
                scope="every" if repeat else "once", schedule=timing(at, repeat))


def result(env, conv, turn=1):
    with env.pool.connection() as conn:
        return ledger.head(conn, AUDIT_CORRECT, f"{conv}/{turn}")["payload"]["result"]


def test_sent_again_after_a_failed_turn(lh, env, cloud_down):
    """相同消息 ID 重发两次只执行一次。另一个消息 ID 可以表达内容相同的独立任务。"""
    c, conv, mid = lh.client(), uid(), uid()
    c.push_token("ab" * 32)
    lh.local.plan = dict(plan(rent()).model_dump(), supplement=True)
    cloud_down(True)
    assert follow(c.send(conv, mid, RENT))["end"]["type"] == "error"
    m, = lh.wait(lambda: proactive(env, "made"))
    assert m["conversation_id"] == conv and m["turn"] == 1 and "建了提醒「交房租」" in m["text"] and "不用再说一遍" in m["text"]
    cloud_down(False)
    for _ in range(2):
        follow(c.send(conv, mid, RENT))
        assert len(reminders(env)) == 1
    assert len(proactive(env, "made")) == 1 and lh.apns.got == []
    lh.cloud.answers.append(["收到"])
    assert follow(c.send(conv, uid(), RENT))["end"]["type"] == "done"
    one, two = reminders(env)
    assert one["reminder_id"] != two["reminder_id"] and one["due_ms"] == two["due_ms"]
    assert {one["turn"], two["turn"]} == {1, 2} and one["text"] == two["text"] == "交房租"


def test_sent_again_after_it_was_changed_elsewhere(lh, env, cloud_down):
    """另一来源已改写并标为本机私密。重发不覆盖，后续改期也不能将新标题带到云端。"""
    c, conv, other, mid = lh.client(), uid(), uid(), uid()
    lh.local.plan = dict(plan(rent()).model_dump(), supplement=True)
    cloud_down(True)
    follow(c.send(conv, mid, RENT))
    cloud_down(False)
    rid = reminders(env)[0]["reminder_id"]
    def by_id(action):
        def choose(prompt):
            context = json.loads(prompt.splitlines()[-1])["input"]
            if "page" not in context:
                return dict(actions=[], question=None, read=dict(resource="reminders", ids=[rid]))
            row, = context["page"]["items"]
            assert row["id"] == rid and row["version"] == action["version"]
            return dict(plan(action).model_dump(), supplement=True)
        return choose

    lh.local.plan = by_id(dict(tool="rename", target=rid, version=head(lh, rid)["seq"], text="去青栎公司谈跳槽"))
    lh.local.answers[HUSH] = LOCAL
    assert follow(c.send(other, uid(), "交房租那天去青栎公司谈跳槽，别告诉别人"))["end"]["type"] == "done"
    lh.local.answers[HUSH] = ORDINARY
    before = head(lh, rid)
    assert before["payload"]["text"] == "去青栎公司谈跳槽"
    n = lh.cloud.calls
    follow(c.send(conv, mid, RENT))
    assert head(lh, rid)["seq"] == before["seq"] and len(reminders(env)) == 1
    lh.local.plan = by_id(move(lh, rid, datetime.now().astimezone().replace(microsecond=0)+timedelta(days=3)))
    follow(c.send(conv, uid(), "把那条移到三天后"))
    with env.pool.connection() as conn:
        got = ledger.turn_head(conn, conv, 2)["payload"]
    assert "跳槽" in got["local_note"] and (got["stay"], got["answered_by"], lh.cloud.calls) == ("past", "local", n)


def test_a_change_sent_again_moves_once(lh, env, cloud_down):
    c, conv, mid = lh.client(), uid(), uid()
    rid, due = put(lh, env, "交房租", 48, None)
    lh.local.plan = dict(plan(move(lh, rid, due + timedelta(hours=1))).model_dump(), supplement=True)
    cloud_down(True)
    follow(c.send(conv, mid, "交房租那个晚一个小时"))
    made, = lh.wait(lambda: proactive(env, "made"))
    assert "交房租" in made["text"]
    cloud_down(False)
    follow(c.send(conv, mid, "交房租那个晚一个小时"))
    assert head(lh, rid)["payload"]["due_ms"] == ledger.ms(due + timedelta(hours=1))
    assert env.scalar("SELECT count(*) FROM records WHERE kind='chat.correction'") == 1


@pytest.mark.parametrize("step", ["remind", "move"])
def test_stopped_while_it_is_being_worked_out(lh, env, step):
    """问模型时点停止，晚到的结果不能提交。"""
    c, conv, ready, gate, out = lh.client(), uid(), threading.Event(), threading.Event(), {}
    rid, due = put(lh, env)
    action = rent() if step == "remind" else move(lh, rid, due+timedelta(hours=1))

    def decide(_):
        ready.set()
        gate.wait(5)
        return plan(action).model_dump()

    lh.local.plan = decide
    thread = threading.Thread(target=lambda: out.update(follow(c.send(conv, uid(), RENT if step == "remind" else "吃药晚一小时"))))
    thread.start()
    try:
        assert ready.wait(10)
        c.cancel(conv, 1)
    finally:
        gate.set()
        thread.join(15)
    time.sleep(0.5)
    assert out["end"]["error"] == "cancelled" and head(lh, rid)["payload"]["due_ms"] == ledger.ms(due)
    assert [r["text"] for r in reminders(env)] == ["吃药"] and proactive(env) == []


def test_one_unclear_item_does_not_take_the_others_with_it(lh, env):
    c = lh.client()
    question = "睡觉前是几点，2 月 30 日是指哪一天？"
    lh.local.plan = dict(plan(rent(), question=question).model_dump(), supplement=True)
    lh.cloud.answers.append(["好"])
    end = follow(c.send(uid(), uid(), "睡觉前叫我关火，明天上午九点提醒我交房租，2月30号提醒我交表"))["end"]
    assert [r["text"] for r in reminders(env)] == ["交房租"] and question in end["message"]["text"]
    note = outgoing_user(lh)
    assert "交房租" in note and "Traceback" not in note and "Error" not in note and proactive(env) == []


@pytest.mark.parametrize("repeat", ["daily", None])
def test_what_was_missing_is_filled_in_next_turn(lh, env, repeat):
    c, conv = lh.client(), uid()
    question = "几点？"
    first = "每天提醒我吃药" if repeat else "明天提醒我吃药"
    lh.local.plan = plan(question=question).model_dump()
    lh.cloud.answers += [["收到"], ["好"]]
    assert question in follow(c.send(conv, uid(), first))["end"]["message"]["text"]
    assert reminders(env) == []
    observed = []
    due = (datetime.now(when.zone("Europe/London"))+timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)

    def decide(prompt):
        observed.append(json.loads("{" + prompt.split("\n{")[-1])["input"]["history"])
        return plan(dict(tool="remind", text="吃药", schedule=timing(due, repeat))).model_dump()

    lh.local.plan = decide
    follow(c.send(conv, uid(), "早上8点"))
    assert observed[0][0]["user"] == first and observed[0][0]["question"] == question
    r, = reminders(env)
    assert r["due_ms"] == ledger.ms(due) and r["turn"] == 2
    assert (r["repeat"] and r["repeat"]["text"]) == ("每天 08:00" if repeat else None)


@pytest.mark.parametrize("text,question", [
    ("吃药先别取消", None), ("吃药那个不用推迟", None), ("吃药取消了吗", None),
    ("后天那次吃药不用提醒，睡觉前那次也不用", "睡觉前指几点？"), ("吃药改到开完会", "会议几点结束？"),
])
def test_nothing_moves_when_he_did_not_ask_for_it(lh, env, text, question):
    c, conv = lh.client(), uid()
    rid, _ = put(lh, env)
    before = head(lh, rid)
    lh.local.plan = plan(question=question).model_dump()
    lh.cloud.answers.append(["好"])
    end = follow(c.send(conv, uid(), text))["end"]
    assert head(lh, rid)["seq"] == before["seq"]
    assert result(env, conv)["evidence"] == dict(effects=[], lines=[], question=question)
    assert end["message"]["text"] == "好" + ("\n\n待补充\n> " + question if question else "")


def test_a_named_day_never_cancels_the_whole_series(lh, env):
    """Agent 明确要求跳过下一次，系列其余日期保持不变。"""
    c = lh.client()
    rid, due = put(lh, env, hours=26)
    lh.local.plan = plan(dict(tool="skip", target=rid, version=head(lh, rid)["seq"])).model_dump()
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "下次吃药不用提醒了"))
    p = head(lh, rid)["payload"]
    assert p["status"] == "active" and "EXDATE" in p["repeat"]["rule"]
    assert p["due_ms"] == ledger.ms(due + timedelta(days=1))


def test_two_changes_to_one_reminder_in_a_sentence(lh, env):
    """单次和系列都改下一次，当前协议未指定例外优先关系。核验真实交付。"""
    c, conv = lh.client(), uid()
    now = datetime.now(when.zone("Europe/London"))
    rid, due = put(lh, env, hours=24 + 14 - now.hour)
    old = head(lh, rid)
    tomorrow = due.replace(hour=10)
    requested = plan(move(lh, rid, tomorrow), move(lh, rid, tomorrow.replace(hour=9), "daily"))
    lh.local.plan = requested.model_dump()
    lh.cloud.answers.append(["收到"])
    got = follow(c.send(conv, uid(), "吃药明天那次改到上午10点，以后都改到上午9点"))
    assert got["end"]["type"] == "done" and got["text"] == got["end"]["message"]["text"]
    text = got["text"]
    assert "单次" in text and "10:00" in text and "系列" in text and "09:00" in text
    assert text.count("未执行") == 2 and "冲突" in text
    assert "duplicate_target" not in text and "conflicting_edits" not in text
    assert head(lh, rid) == old
    with env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
        assert ledger.answered(conn, conv, 1)["payload"]["answer"] == text
    assert audit["result"]["code"] == "conflicting_edits"
    assert audit["found"][0]["raw"] == apply(requested.model_dump()) and audit["found"][0]["refresh"]["target"] == rid
    assert audit["outcome"]["effects"] == [] and audit["made"] == []


def test_changed_elsewhere_while_it_is_being_worked_out(lh, env):
    c, conv, gate, ready = lh.client(), uid(), threading.Event(), threading.Event()
    rid, due = put(lh, env)
    action = move(lh, rid, due+timedelta(hours=1), "daily")

    def decide(_):
        ready.set()
        gate.wait(5)
        return plan(action).model_dump()

    lh.local.plan = decide
    lh.cloud.answers.append(["好"])
    thread = threading.Thread(target=lambda: follow(c.send(conv, uid(), "吃药以后都晚一小时")))
    thread.start()
    try:
        assert ready.wait(10)
        lh.client("macos", "另一台").reminder(rid, skip="next", due_ms=ledger.ms(due))
        was = head(lh, rid)
    finally:
        gate.set()
        thread.join(15)
    assert head(lh, rid)["seq"] == was["seq"]
    with env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    assert audit["found"][0]["result"]["code"] == "stale"
    assert audit["result"]["code"] in ("stale", "invalid_version")


def test_a_change_to_what_it_already_is(lh, env):
    c, conv = lh.client(), uid()
    rid, due = put(lh, env, "交房租", 48, None)
    was = head(lh, rid)
    lh.local.plan = plan(move(lh, rid, due)).model_dump()
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "时间照旧"))
    assert head(lh, rid)["seq"] == was["seq"]
    assert result(env, conv)["evidence"]["effects"] == [dict(tool="move", id=rid, unchanged=True)]
