"""秘书怎么学（secretary/corrections.py、correct.py、learn.py、rules.py，docs/秘书后台.md「它怎么学」）：你改了它定的
记下来、在对话里说的改动、问“以后都这样吗”、习惯管程序的默认值、每周的数、取消了的跟进不再建、又说一遍记一版、
8090 用记忆以前读回。真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务。话、名字全是编的。"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from conftest import note
from decision_fixture import apply, call, terminal
from test_gateway import ask as gw_ask, chat, fakes
from test_secretary import ASKED, CORRECT, FILL, FOLLOWUP, INFERRED, LEARN, REMEMBER, SAME, Lh, uid
from test_secretary_memory import explain, fact, found, habit, heads, say
from test_secretary_proactive import inferred, proactive, reminders

from local_helper import erase
from local_helper.contracts import LocalBatch
from local_helper.secretary import (CORRECTION, DECISION, INBOX, REMINDER, SERVER, consent, correct, corrections, decisions, followups, heartbeat, learn, ledger,
                                    memory, memos, rules, standing, when)
from local_helper.secretary.client import ApiError, follow


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def local(y, mo, d, h, mi=0) -> datetime:
    return datetime(y, mo, d, h, mi).astimezone()


def corrs(env) -> list[dict]:
    """更正记录的当前版本（没删的），按建的先后。"""
    return env.scalar("SELECT coalesce(json_agg(p ORDER BY p->>'created_ms'), '[]') FROM (SELECT DISTINCT ON (ext_id) payload p"
                      " FROM records WHERE kind = 'chat.correction' AND erased_by IS NULL"
                      " ORDER BY ext_id, t_captured DESC, seq DESC) x")


def learns(env) -> list[dict]:
    return env.scalar("SELECT coalesce(json_agg(p ORDER BY p->>'created_ms'), '[]') FROM (SELECT DISTINCT ON (ext_id) payload p"
                      " FROM records WHERE kind = 'chat.learn' AND erased_by IS NULL"
                      " ORDER BY ext_id, t_captured DESC, seq DESC) x")


def cloud_user(lh) -> str:
    """最近一次发给云端的全文（规范化过，找的时候用 found）。"""
    return json.dumps(lh.cloud.bodies[-1], ensure_ascii=False)


def head(env, rid: str) -> dict:
    """这条提醒现在的样子，不带出处（seen，另在 test_consent_sources.py 里查）。"""
    with env.pool.connection() as conn:
        return {k: v for k, v in ledger.head(conn, REMINDER, rid)["payload"].items() if k != "seen"}


def remind(lh, c, conv: str, text: str, what: str, when_said: str | None, deadline: bool = False,
           repeat: str | None = None, topics: list[dict] = ()) -> str:
    """说一句要提醒的话（模型摘出 what、when_said、repeat，deadline：模型说是不是截止；topics：它算不算在用的几条说的那一类），返回建的提醒编号。"""
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": what, "when": when_said, "deadline": deadline, "repeat": repeat,
                                              "until": None, "topics": list(topics)}]}
    lh.cloud.answers.append(["好的。"])
    follow(c.send(conv, uid(), text))
    lh.local.remind, lh.local.answers[ASKED] = False, {"reminders": []}
    return lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s ORDER BY record_seq DESC LIMIT 1", what)


def ringing(h: dict, n: int) -> list[datetime]:
    """重复的提醒接下来 n 次在什么时候响。"""
    out = [datetime.fromtimestamp(h["due_ms"] / 1000).astimezone()]
    while len(out) < n:
        out.append(when.next_time(h["repeat"], h["tz"], out[-1]))
    return out


def talk(lh, c, conv: str, text: str, changes: list[dict] | None = None, plan: bool = True) -> dict:
    """说一句（定查什么判断在改：plan；认改动的回答：changes），答完。返回 follow 的结果。"""
    lh.local.correct = plan
    if changes is not None:
        lh.local.answers[CORRECT] = {"changes": [{"what": None, "once": False, "reason": None, **x} for x in changes]}
    lh.cloud.answers.append(["好的。"])
    got = follow(c.send(conv, uid(), text))
    lh.local.correct, lh.local.answers[CORRECT] = False, {"changes": []}
    assert got["end"]["type"] == "done", got["end"]
    return got


def asks(got: dict) -> list[str]:
    """程序自己问他的那几行（talk 的结果里，回答的末尾）：第一行是问的，下面是像的几条。没问的是空的。"""
    text = got["end"]["message"]["text"]
    return text[text.index("你要"):].split("\n") if "你要" in text else []


THE_REST = ["平常的不变", "别的照旧", "以后还是老样子", "其他不动"]


@pytest.mark.parametrize("flagged", [True, False])
@pytest.mark.parametrize("rest", THE_REST)
def test_the_rest_stays_as_it_is_is_no_question(lh, env, rest, flagged):
    """「浇花这条就这一次放到下午三点，平常的不变」：照办，不问；记成只这一次，不算以后的习惯，第二次也不问「以后都这样吗」。"""
    c, conv, noon = lh.client(), uid(), datetime.now().astimezone().replace(hour=12, minute=0)
    lh.local.answers[LEARN] = {"habit": "没说几点的提醒都定在下午 3 点"}
    for what in ("给阳台的花浇水", "给楼道的花浇水"):
        rid = remind(lh, c, conv, f"明天提醒我{what}", what, "明天")
        talk(lh, c, conv, f"{what}这条就这一次放到下午三点，{rest}", [{"target": "r1", "action": "retime", "when": "下午三点", "once": flagged}])
        k = corrs(env)[-1]
        assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 15 and (k["action"], k["scope"], k["counts"]) == ("retime", "once", False)
        c.reminder(rid, status="done")
        lh.beat(noon)
    assert not learns(env) and not lh.local.asked(LEARN)


@pytest.mark.parametrize("rest", ["", *(f"，{x}" for x in THE_REST)])
def test_just_this_once_of_a_repeated_one(lh, env, rest):
    """重复的：就这一次的只挪这一次，规则不动；不看模型说没说是只这一次。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "每天早上八点提醒我吃药", "吃药", None, repeat="每天早上八点")
    talk(lh, c, conv, f"吃药就这一次放到下午三点{rest}", [{"target": "r1", "action": "retime", "when": "下午三点", "once": False}])
    k = corrs(env)[-1]
    assert (k["scope"], k["counts"]) == ("once", False) and head(env, rid)["repeat"]["text"].startswith("每天 08:00")
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 15


def both(lh, c, conv: str, text: str, what: str, when: str | None, repeat: str | None = None, plan: bool = False) -> None:
    """说一句：定查什么说是要提醒（plan：也说是在改）；认改动的把它当成改 r1 的时间，摘提醒的照样摘出一件。"""
    lh.local.remind, lh.local.correct = True, plan
    lh.local.answers |= {CORRECT: {"changes": [{"target": "r1", "action": "retime", "when": repeat or when, "what": None, "once": False, "reason": None}]},
                         ASKED: lambda p: {"reminders": [] if "已经改" in p else [{"what": what, "when": when, "deadline": False, "repeat": repeat, "until": None}]}}
    lh.cloud.answers.append(["好的。"])
    follow(c.send(conv, uid(), text))
    lh.local.remind, lh.local.correct, lh.local.answers[CORRECT], lh.local.answers[ASKED] = False, False, {"changes": []}, {"reminders": []}


def dues(lh, what: str) -> list[str]:
    """在用的、说这件事的每一条定在星期几几点。"""
    return [f"{datetime.fromtimestamp(x / 1000):%a %H:%M}" for x in lh.scalar("SELECT coalesce(json_agg(due_ms ORDER BY due_ms), '[]') FROM chat_reminders WHERE text = %s AND status = 'active'", what)]


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("same", [True, False])
@pytest.mark.parametrize("text", ["下周二提醒我练吉他", "练吉他下周二提醒我", "下周二下午三点练吉他，提前半小时提醒我"])
def test_a_new_request_never_moves_the_old_reminder(lh, env, text, same, plan):
    """「下周二提醒我练吉他」：周日的那条不动，另建一条；在哪个对话里说都一样。只是提到了它的，认改动的那一步不问。"""
    c, conv = lh.client(), uid()
    old = remind(lh, c, conv, "下周日提醒我练吉他", "练吉他", "下周日")
    was, asked = head(env, old), len(lh.local.asked(CORRECT))
    both(lh, c, conv if same else uid(), text, "练吉他", "下周二下午三点" if "三点" in text else "下周二", plan=plan)
    assert head(env, old)["due_ms"] == was["due_ms"] and not corrs(env) and len(dues(lh, "练吉他")) == 2, cloud_user(lh)
    assert "没动" not in cloud_user(lh) and (plan or "三点" in text or len(lh.local.asked(CORRECT)) == asked)


@pytest.mark.parametrize("text", ["下周日的练吉他改到下周二", "练吉他还是下周二吧", "练吉他挪到下周二，提醒我一声", "不是，下周二提醒我练吉他"])
def test_a_change_still_moves_it(lh, env, text):
    """说了改的：还是一条，换了日子。"""
    c, conv = lh.client(), uid()
    old = remind(lh, c, conv, "下周日提醒我练吉他", "练吉他", "下周日")
    both(lh, c, conv, text, "练吉他", "下周二", plan=True)
    assert [x[:3] for x in dues(lh, "练吉他")] == ["Tue"] and corrs(env)[-1]["target"]["id"] == old, cloud_user(lh)


def test_the_hour_he_adds_belongs_to_the_same_reminder(lh, env):
    """「下周日提醒我练吉他」以后说「下周日下午三点提醒我练吉他」：同一天，原来没说几点：还是那一条。"""
    c, conv = lh.client(), uid()
    remind(lh, c, conv, "下周日提醒我练吉他", "练吉他", "下周日")
    both(lh, c, conv, "下周日下午三点提醒我练吉他", "练吉他", "下周日下午三点")
    assert dues(lh, "练吉他") == ["Sun 15:00"], cloud_user(lh)


@pytest.mark.parametrize("same", [True, False])
def test_the_same_request_twice_is_one_reminder(lh, env, same):
    c, conv = lh.client(), uid()
    remind(lh, c, conv, "下周二提醒我练吉他", "练吉他", "下周二")
    both(lh, c, conv if same else uid(), "下周二提醒我练吉他", "练吉他", "下周二")
    assert len(dues(lh, "练吉他")) == 1, cloud_user(lh)


def test_another_daily_time_is_not_a_second_daily_reminder(lh, env):
    """每天九点的那条在，又说「每天早上八点提醒我量血压」：改它，不多一条每天的。说的是哪一天的一次：另建，每天的照旧。"""
    c, conv = lh.client(), uid()
    old = remind(lh, c, conv, "每天早上九点提醒我量血压", "量血压", None, repeat="每天早上九点")
    both(lh, c, conv, "每天早上八点提醒我量血压", "量血压", None, repeat="每天早上八点")
    assert len(dues(lh, "量血压")) == 1, cloud_user(lh)
    was = head(env, old)
    both(lh, c, conv, "后天下午三点提醒我量血压", "量血压", "后天下午三点")
    assert head(env, old)["due_ms"] == was["due_ms"] and len(dues(lh, "量血压")) == 2, cloud_user(lh)


ONE, ALL = ("浇花", "下午三点", "once"), ("量血压", "晚上八点半", "every")          # 说的哪一条、改到几点、记成什么


@pytest.mark.parametrize("flagged", [True, False])
@pytest.mark.parametrize("text, wants", [
    ("浇花就这一次放到下午三点，平常的不变，量血压以后都改到晚上八点半", [ONE, ALL]),
    ("量血压以后都改到晚上八点半，浇花就这一次放到下午三点，平常的不变", [ALL, ONE]),
    ("浇花放到下午三点，就这一次，量血压以后都改到晚上八点半", [ONE, ALL]),
    ("量血压以后都改到晚上八点半，浇花放到下午三点，就这一次", [ALL, ONE]),
    ("量血压以后都改到晚上八点半，浇花就这一次放到下午三点，别的照旧", [ALL, ONE]),
    ("浇花放到下午三点，量血压改到晚上八点半，就这一次", [ONE, ("量血压", "晚上八点半", "once")]),
    ("浇花放到下午三点，量血压改到晚上八点半，平常的不变", []),
])
def test_once_and_from_now_on_in_one_message_each_keep_their_own(lh, env, text, wants, flagged):
    """一句话里一处只这一次、一处以后都这样：各算各的，先说哪一处都一样。单说的一小句归它前面说过的，说了以后都这样的那一处除外。"""
    c, conv = lh.client(), uid()
    ids = {w: remind(lh, c, conv, f"每天早上八点提醒我{w}", w, None, repeat="每天早上八点") for w in ("浇花", "量血压")}
    talk(lh, c, conv, text, [{"target": {"量血压": "r1", "浇花": "r2"}[w], "action": "retime", "when": when, "once": flagged and scope == "once"} for w, when, scope in wants or [(*x[:2], "once") for x in (ONE, ALL)]])          # 后建的在前
    if not wants:                                       # 没说是哪一次：问他，哪一条都不改成以后都这样
        assert not corrs(env) and "没说清" in cloud_user(lh)
    got = {k["target"]["line"]: k for k in corrs(env)}
    for w, _, scope in wants:
        assert w in got and got[w]["scope"] == scope, (w, cloud_user(lh))
        assert head(env, ids[w])["repeat"]["text"].startswith("每天 08:00" if scope == "once" else "每天 20:30"), w


@pytest.mark.parametrize("flagged", [True, False])
@pytest.mark.parametrize("text", [
    "浇花就这一次放到下午三点，量血压以后都改到下午三点", "量血压以后都改到下午三点，浇花就这一次放到下午三点",
    "浇花那条，就这一次放到下午三点，量血压那条，以后都改到下午三点", "量血压那条，以后都改到下午三点，浇花那条，就这一次放到下午三点",
    "浇花放到下午三点，就这一次，平常的不变，量血压以后都改到下午三点", "量血压以后都改到下午三点，浇花放到下午三点，就这一次，平常的不变"])
def test_the_same_hour_does_not_mix_up_two_reminders(lh, env, text, flagged):
    """两条改到同一个钟点：认哪一截说的是哪一条，看名字，不看钟点。"""
    c, conv = lh.client(), uid()
    ids = {w: remind(lh, c, conv, f"每天早上八点提醒我{w}", w, None, repeat="每天早上八点") for w in ("浇花", "量血压")}
    both = [{"target": "r2", "action": "retime", "when": "下午三点", "once": flagged}, {"target": "r1", "action": "retime", "when": "下午三点"}]
    talk(lh, c, conv, text, both if text.index("浇花") < text.index("量血压") else both[::-1])
    assert {k["target"]["line"]: k["scope"] for k in corrs(env)} == {"浇花": "once", "量血压": "every"}, cloud_user(lh)
    assert [head(env, ids[w])["repeat"]["text"][:8] for w in ("浇花", "量血压")] == ["每天 08:00", "每天 15:00"]


@pytest.mark.parametrize("text", ["一条就这一次放到下午三点，一条以后都改到下午三点", "一条以后都改到下午三点，一条就这一次放到下午三点", "浇花呢，量血压以后都改到下午三点，那个就这一次放到下午三点"])
def test_which_one_is_only_once_is_asked_when_he_did_not_say(lh, env, text):
    """没说清哪一条是只这一次：问他，不把它改成以后都这样。"""
    c, conv = lh.client(), uid()
    ids = [remind(lh, c, conv, f"每天早上八点提醒我{w}", w, None, repeat="每天早上八点") for w in ("浇花", "量血压")]
    talk(lh, c, conv, text, [{"target": t, "action": "retime", "when": "下午三点"} for t in ("r2", "r1")])
    assert [k["target"]["line"] for k in corrs(env)] == ["量血压"] * ("量血压" in text), cloud_user(lh)
    assert [head(env, i)["repeat"]["text"][:8] for i in ids] == ["每天 08:00", "每天 15:00" if "量血压" in text else "每天 08:00"]


@pytest.mark.parametrize("text", ["浇花就这一次放到下午三点，平常的不变，量血压改到晚上八点半", "量血压改到晚上八点半，浇花就这一次放到下午三点，平常的不变"])
def test_only_the_one_he_called_once_is_not_counted(lh, env, text):
    """两条都是它定的几点：说了就这一次的那条不算数，另一条照样算。"""
    c, conv = lh.client(), uid()
    for w in ("浇花", "量血压"):
        remind(lh, c, conv, f"明天提醒我{w}", w, "明天")
    both = [{"target": "r2", "action": "retime", "when": "下午三点", "once": True}, {"target": "r1", "action": "retime", "when": "晚上八点半"}]
    talk(lh, c, conv, text, both)
    assert {k["target"]["line"]: (k["scope"], k["counts"]) for k in corrs(env)} == {"浇花": ("once", False), "量血压": (None, True)}, cloud_user(lh)


@pytest.mark.parametrize("text", ["吃药就这一次放到下午三点，以后都改到早上九点", "吃药以后都改到早上九点，就这一次放到下午三点"])
def test_once_and_from_now_on_for_the_same_reminder(lh, env, text):
    """同一条：这一次一个时间，以后另一个时间。只这一次的不把以后的也变成一次，以后的也不把这一次的变成每一次。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "每天早上八点提醒我吃药", "吃药", None, repeat="每天早上八点")
    both = [{"target": "r1", "action": "retime", "when": "下午三点", "once": True}, {"target": "r1", "action": "retime", "when": "早上九点", "once": False}]
    talk(lh, c, conv, text, both if text.index("三点") < text.index("九点") else both[::-1])
    assert {k["scope"] for k in corrs(env)} == {"once", "every"}, cloud_user(lh)
    assert head(env, rid)["repeat"]["text"].startswith("每天 09:00")


@pytest.mark.parametrize("repeat", [None, "每天早上八点"])
def test_the_rest_left_open_is_asked_about(lh, env, repeat):
    """「平常的也看着办」：平常的要不要改没说清，不动，问他。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, f"{repeat or '明天'}提醒我吃药", "吃药", None if repeat else "明天", repeat=repeat)
    was = head(env, rid)
    talk(lh, c, conv, "吃药这一次放到下午三点，平常的也看着办", [{"target": "r1", "action": "retime", "when": "下午三点", "once": True}])
    assert head(env, rid)["due_ms"] == was["due_ms"] and not corrs(env)


def cancelled(lh, c, conv: str, what: str, reason: str | None) -> None:
    """说起一件事，它自己记下一条跟进，他在 App 里取消，说了原因（或没说）。"""
    lh.local.answers[INFERRED] = {"followups": [{"segment": 0, "what": what, "when": "2040-01-02T09:00:00"}]}
    lh.cloud.answers.append(["好。"])
    follow(c.send(conv, uid(), f"说起{what}"))
    rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", what))
    lh.local.answers[INFERRED] = {"followups": []}
    c.call("PATCH", f"/v1/reminders/{rid}", {"status": "cancelled", **({"reason": reason} if reason else {})})


def read(lh) -> None:
    """他改的习惯文件读回了，本地模型也认过它管什么（入口里在后台做，这里等它做完）。"""
    lh.app.sync_memory()
    lh.app.fill_memory()


def fill_rules(by_line: dict[str, dict]):
    """填 values：都说没有要换的；习惯照 by_line 给 rule（没列的是 none）。"""
    def f(prompt: str) -> dict:
        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        out = []
        for x in body.splitlines():
            i, line = x.split("：", 1)
            rule = by_line.get(line, rules.NONE)
            kind = standing.BAN if rule["kind"] in ("hours", "daily") else standing.NEITHER if rule["kind"] == "none" else standing.DO
            scope = rule.get("on") or {}
            except_ = scope.get("but") or {}
            terms = {**standing.NONE, "kind": kind, "days": scope.get("days"), "about": scope.get("about"),
                     "except_days": except_.get("days"), "except_about": except_.get("about")}
            out.append({"id": i, "values": [], "rule": {k: rule.get(k) for k in rules.NONE}, "terms": terms})
        return {"lines": out}
    return f


def asked_record(env, what: str, due: datetime, fired: datetime | None = None, repeat: dict | None = None, conv: str = INBOX) -> str:
    """直接建一条明说的提醒（没有决定记录：命令行建的那种）。"""
    rid = str(uuid.uuid4())
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": conv, "text": what, "due_ms": ledger.ms(due), "tz": "Europe/London",
            "status": "active", "fired_ms": fired and ledger.ms(fired), "turn": None, "created_ms": ledger.now_ms() - 60_000,
            "origin": "asked", "when": None, "how": {}, "repeat": repeat, "seen": consent.pack(set())}, ledger.now_ms())], 1 << 20)
    return rid


# ───────────── A：你改了它定的 ─────────────

def test_app_changes_become_corrections_on_the_decision(lh, env):
    """App 里：到点以前改时间（挂在时间那条决定上，时间是我定的才算数）、取消（挂在为什么有这条上；你明说的不算它错，
    带原因）、撤销“记下了”（算数）；到点以后的推后、标完成、跳过下一次不算。“它替你定的”那一页决定下面写着你改了什么。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我交房租", "交房租", "明天")
    due = head(env, rid)["due_ms"]
    c.reminder(rid, due_ms=due + 3_600_000)
    (k,) = corrs(env)
    assert (k["action"], k["point"], k["basis"], k["counts"], k["where"]["by"], k["reminder_id"]) == (
        "retime", "time", "self", True, "app", rid)
    assert k["restore"]["due_ms"] == due and k["applied"]["due_ms"] == due + 3_600_000 and k["conversation_id"] == conv
    c.call("PATCH", f"/v1/reminders/{rid}", {"status": "cancelled", "reason": "已经交了"})
    k2 = corrs(env)[1]
    assert (k2["action"], k2["point"], k2["basis"], k2["counts"], k2["reason"]) == ("cancel", "remind", "said", False, "已经交了")
    ds = {d["point"]: d for d in c.decisions(reminder_id=rid)["decisions"]}
    assert [x["line"] for x in ds["remind"]["corrections"]] == ["你改了：取消了这条提醒（原因：已经交了），在 App 里"]
    assert ds["time"]["corrections"][0]["line"].startswith("你改了：时间从 ") and ds["time"]["corrections"][0]["counts"]
    # 跟进：我自己要跟进的，取消算数
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["加油。"])
    follow(c.send(conv, uid(), "明天面试"))
    fid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    c.reminder(fid, status="cancelled")
    k3 = corrs(env)[2]
    assert (k3["action"], k3["point"], k3["basis"], k3["counts"], k3["reason"]) == ("cancel", "followup", "self", True, None)
    # 不算的：到点以后推后、标完成、重复的跳过下一次、到点后推后这一次
    now = datetime.now().astimezone()
    late = asked_record(env, "喝水", now - timedelta(minutes=5), fired=now - timedelta(minutes=5))
    c.reminder(late, due_ms=ledger.ms(now + timedelta(minutes=10)))
    c.reminder(late, status="done")
    every = asked_record(env, "吃药", now + timedelta(hours=2), repeat=when.cli_repeat("daily", now + timedelta(hours=2), None))
    c.reminder(every, skip="next", due_ms=ledger.ms(now + timedelta(hours=2)))
    fired = asked_record(env, "伸懒腰", now + timedelta(days=1), fired=now - timedelta(minutes=1),
                         repeat=when.cli_repeat("daily", now - timedelta(minutes=1), None))
    c.reminder(fired, due_ms=ledger.ms(now + timedelta(minutes=10)))
    assert len(corrs(env)) == 3
    with pytest.raises(ApiError) as e:
        c.call("PATCH", f"/v1/reminders/{rid}", {"status": "done", "reason": "x"})
    assert e.value.status == 400


def test_memory_undo_and_file_edits_become_corrections(lh, env):
    """撤销“记下了”、在文件里改、删它记下的（你说的）：各一条更正，算数，挂在记下它的那条决定上；
    你亲手写的那几行改了不算。"""
    c = lh.client()
    conv, _ = say(lh, c, "记住我妈叫王芳，我对花生过敏，以后邮件都用英文回",
                  [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物")), fact("对花生过敏", "健康"), habit("邮件都用英文回")])
    c.undo("f2")
    (k,) = corrs(env)
    assert (k["action"], k["point"], k["counts"], k["memory_id"], k["before"], k["where"]["by"]) == (
        "undo", "remember", True, "f2", "对花生过敏", "app")
    hfile, afile = Path(lh.settings.habits), Path(lh.settings.about_me)
    hfile.write_text(hfile.read_text().replace("邮件都用英文回 ^h1", "工作邮件用英文回 ^h1") + "- 回答简短一点\n")
    lh.app.sync_memory()
    afile.write_text(afile.read_text().replace("- 妈妈叫王芳 ^f1\n", ""))
    lh.app.sync_memory()
    hfile.write_text(hfile.read_text().replace("回答简短一点 ^h2", "回答都简短一点 ^h2"))   # 你亲手写的：不算
    lh.app.sync_memory()
    ks = corrs(env)
    assert [(x["action"], x["memory_id"], x["where"]["by"], x["counts"]) for x in ks[1:]] == [
        ("edit", "h1", "file", True), ("remove", "f1", "file", True)]
    assert (ks[1]["before"], ks[1]["after"]) == ("邮件都用英文回", "工作邮件用英文回")
    ds = {d["memory_id"]: d for d in c.decisions(conversation_id=conv)["decisions"] if d["point"] == "remember"}
    assert ds["h1"]["corrections"][0]["line"] == "你改了：在文件里把「邮件都用英文回」改成「工作邮件用英文回」"
    assert ds["f1"]["corrections"][0]["line"] == "你改了：在文件里删掉了这一行"
    assert ds["f2"]["corrections"][0]["line"] == "你改了：撤销了这一条，在 App 里"


def test_editing_a_line_or_dropping_a_habit_is_only_recorded(lh, env):
    """改记下的一句、去掉记下的一句、去掉一条习惯、撤回：都记成更正，几次也不问“以后都这样吗”（记什么、写什么没有习惯管得到）。点了又撤回的不算。"""
    c = lh.client()
    say(lh, c, "我在学法语，家里养了只猫，车位在 B2，以后邮件都用英文回，提醒写短一点",
        [fact("在学法语", "工作和学习"), fact("养了只猫", "其他"), fact("车位在 B2", "其他"), habit("邮件都用英文回"), habit("提醒写短一点")])
    lh.local.answers[LEARN] = sees("记事")
    c.rewrite("f1", "在学法语，每周二上课")
    c.rewrite("f2", "养了只猫，叫团子")
    c.rewrite("h1", None)
    c.rewrite("h2", None)
    c.rewrite("f3", None)
    c.rewrite("f3", "车位在 B2")
    about = Path(lh.settings.about_me)
    about.write_text(re.sub(r"- 车位在 B2 .*\n", "", about.read_text()))
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0))
    assert [(k["action"], k["memory_id"], k["counts"], k["status"]) for k in corrs(env)] == [
        ("edit", "f1", True, "done"), ("edit", "f2", True, "done"), ("remove", "h1", True, "done"), ("remove", "h2", True, "done"),
        ("remove", "f3", True, "undone"), ("remove", "f3", True, "done")]
    assert lh.local.asked(LEARN) == []


def test_chat_cancel_retime_undo_and_the_undo_button(lh, env):
    """对话里“那个提醒不用了”：给模型看这个对话里还在的提醒（r1…），取消对的那一条，那一轮下面“改了”，云端从备注里知道；
    “撤销”改回原来的。模型报一个没给它看过的编号：什么都不改。没说清是哪一条：不改，请云端问他。改时间照 when.py。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我交房租", "交房租", "明天")
    due = head(env, rid)["due_ms"]
    got = talk(lh, c, conv, "那个提醒不用了，我已经交了", [{"target": "r1", "action": "cancel", "when": None, "reason": "我已经交了"}])
    p = lh.local.asked(CORRECT)[-1]
    assert "r1：提醒「交房租」（" in p and "你明说要提醒的" in p and "他这次说的：\n<<<\n那个提醒不用了，我已经交了\n>>>" in p
    assert head(env, rid)["status"] == "cancelled"
    (k,) = corrs(env)
    assert (k["action"], k["point"], k["counts"], k["reason"], k["where"]["turn"]) == ("cancel", "remind", False, "我已经交了", 2)
    items = [i["correction"] for i in c.sync("0")["items"] if i["type"] == "correction"]
    assert [(i["line"], i["status"], i["turn"]) for i in items][-1][1:] == ("done", 2)
    assert items[-1]["line"].startswith("取消了提醒「交房租」（")
    assert found(cloud_user(lh), "改了：取消了提醒「交房租」")
    assert explain(c, conv, 2)["改"][1].startswith("改了：取消了提醒「交房租」")
    assert found(cloud_user(lh), "备注里写着“改了”的才是真的改了")
    # 撤销：改回去
    back = c.correction(k["correction_id"], status="undone")
    assert back["status"] == "undone" and head(env, rid)["status"] == "active" and head(env, rid)["due_ms"] == due
    assert c.correction(k["correction_id"], status="undone")["status"] == "undone"          # 再点一次：原样
    # 模型报了没给它看过的编号：不动
    talk(lh, c, conv, "那个不用了", [{"target": "r9", "action": "cancel", "when": None, "reason": None}])
    assert head(env, rid)["status"] == "active" and len(corrs(env)) == 1
    # 记下的事不能 cancel、提醒不能 undo：不动
    talk(lh, c, conv, "撤销吧", [{"target": "r1", "action": "undo", "when": None, "reason": None}])
    assert head(env, rid)["status"] == "active" and len(corrs(env)) == 1
    # 没说清是哪一条：不动，程序自己问，不经云端
    n = len(lh.cloud.bodies)
    (ask, line) = asks(talk(lh, c, conv, "那个不用了", [{"target": None, "action": "cancel", "when": None, "reason": None}]))
    assert head(env, rid)["status"] == "active" and ask == "你要取消的是这一条吗？还没动。" and line.startswith("交房租：") and len(lh.cloud.bodies) == n
    # 改到下午三点：没说哪天的照那条提醒原来那天
    talk(lh, c, conv, "改成下午三点", [{"target": "r1", "action": "retime", "when": "下午三点", "reason": None}])
    new = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
    old = datetime.fromtimestamp(due / 1000).astimezone()
    assert (new.date(), new.hour, new.minute) == (old.date(), 15, 0)
    k2 = corrs(env)[-1]
    assert (k2["action"], k2["point"], k2["basis"], k2["counts"]) == ("retime", "time", "self", True)
    # 摘出的时间不是他的原话：不动
    talk(lh, c, conv, "改一下时间", [{"target": "r1", "action": "retime", "when": "下午四点", "reason": None}])
    assert len(corrs(env)) == 2 and found(cloud_user(lh), "没说清改到什么时候（摘出的时间不是他的原话），没动")
    # 改完以后又在 App 里改过：撤销回 409
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 60_000)
    with pytest.raises(ApiError) as e:
        c.correction(k2["correction_id"], status="undone")
    assert e.value.status == 409


def reword(target: str, what: str | None, reason: str | None = None) -> dict:
    return {"target": target, "action": "reword", "what": what, "when": None, "reason": reason}


def test_chat_reword_keeps_the_reminder_and_only_changes_its_text(lh, env):
    """“买鸡蛋那条改成买牛奶”：同一条提醒，编号、时间、状态都不变，只换内容；挂在为什么有这条的决定上（你明说的，不算它错），
    那一轮下面“改了”，云端从备注里知道，撤销改回去。改成一样的：什么都不写。没说改成什么：不动，请云端问他。没有多建提醒。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    was = head(env, rid)
    talk(lh, c, conv, "买鸡蛋那条改成买牛奶，鸡蛋家里还有", [reword("r1", "买牛奶", "鸡蛋家里还有")])
    assert head(env, rid) == {**was, "text": "买牛奶"}
    assert lh.scalar("SELECT json_agg(text) FROM chat_reminders") == ["买牛奶"]
    (k,) = corrs(env)
    assert (k["action"], k["point"], k["basis"], k["counts"], k["reason"], k["where"]["turn"]) == (
        "reword", "remind", "said", False, "鸡蛋家里还有", 2)
    assert (k["before"], k["after"], k["applied"], k["restore"]) == ("买鸡蛋", "买牛奶", {"text": "买牛奶"}, {"text": "买鸡蛋"})
    items = [i for i in c.sync("0")["items"] if i["type"] in ("correction", "reminder")]
    assert [i["correction"]["line"] for i in items if i["type"] == "correction"] == ["提醒「买鸡蛋」改成「买牛奶」"]
    assert [i["reminder"]["text"] for i in items if i["type"] == "reminder"][-1] == "买牛奶"
    assert found(cloud_user(lh), "改了：提醒「买鸡蛋」改成「买牛奶」")
    assert explain(c, conv, 2)["改"][1] == "改了：提醒「买鸡蛋」改成「买牛奶」"
    (d,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "remind"]
    assert [x["line"] for x in d["corrections"]] == ["你改了：内容从「买鸡蛋」改成「买牛奶」（原因：鸡蛋家里还有），在对话里说的"]
    env.project()                                     # 更正记录不进检索（里面存着改前、改后的内容）
    assert lh.scalar("SELECT count(*) FROM search_docs WHERE kind = 'chat.correction'") == 0
    # 改成和现在一样的：不写；没说改成什么：不动，请云端问
    talk(lh, c, conv, "就是买牛奶那条", [reword("r1", "买牛奶")])
    talk(lh, c, conv, "买牛奶那条的内容改一下", [reword("r1", None)])
    assert head(env, rid)["text"] == "买牛奶" and len(corrs(env)) == 1
    assert found(cloud_user(lh), "他要改「买牛奶」这条提醒的内容，但没说改成什么，没动。请问他改成什么")
    assert explain(c, conv, 4)["改"][1] == "你要改之前定的，但没说改成什么，没动，先问你"
    back = c.correction(k["correction_id"], status="undone")
    assert back["status"] == "undone" and head(env, rid) == was
    # 又改过：撤销回 409
    talk(lh, c, conv, "买鸡蛋那条改成买豆浆", [reword("r1", "买豆浆")])
    talk(lh, c, conv, "买豆浆那条再加上油条", [reword("r1", "买豆浆和油条")])
    with pytest.raises(ApiError) as e:
        c.correction(corrs(env)[1]["correction_id"], status="undone")
    assert e.value.status == 409 and head(env, rid)["text"] == "买豆浆和油条"


def test_chat_reword_and_retime_in_one_message_undo_separately(lh, env):
    """“改成明天下午三点给中介打”：同一条提醒两处改动，各一条更正，都做成；撤销哪一处，另一处都还在。"""
    c = lh.client()
    conv = uid()
    both = [reword("r1", "给中介打电话"), {"target": "r1", "action": "retime", "what": None, "when": "下午三点", "reason": None}]
    for order, undone, left in ((both, "reword", "给房东打电话"), (both[::-1], "retime", "给中介打电话")):
        rid = remind(lh, c, conv, "明天提醒我给房东打电话", "给房东打电话", "明天")
        due = head(env, rid)["due_ms"]
        talk(lh, c, conv, "房东那条改成下午三点给中介打", order)
        new = head(env, rid)["due_ms"]
        assert head(env, rid)["text"] == "给中介打电话" and datetime.fromtimestamp(new / 1000).hour == 15
        ks = {k["action"]: k for k in corrs(env)[-2:]}
        assert {a: k["point"] for a, k in ks.items()} == {"reword": "remind", "retime": "time"}
        turn = ks["reword"]["where"]["turn"]
        assert len([x for x in explain(c, conv, turn)["改"] if x.startswith("改了：")]) == 2
        c.correction(ks[undone]["correction_id"], status="undone")
        h = head(env, rid)
        assert (h["text"], h["due_ms"], h["status"]) == (left, new if undone == "reword" else due, "active")
        other = next(k for a, k in ks.items() if a != undone)
        c.correction(other["correction_id"], status="undone")
        h = head(env, rid)
        assert (h["text"], h["due_ms"]) == ("给房东打电话", due)
        c.reminder(rid, status="cancelled")


def test_a_message_that_changes_a_reminder_does_not_build_it_again(lh, env):
    """“明天提醒我买鸡蛋那条，改成买牛奶”：话里有“提醒我”，也摘一次提醒，但先等改完，把改了什么写给它看，那条不再建一遍；
    同一句里另外要提醒的照常建。这一句没改什么的，提示词里没有那一段。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    assert "已经照他说的改好了" not in lh.local.asked(ASKED)[-1]
    lh.local.answers[ASKED] = lambda p: {"reminders": [
        {"what": "交水费", "when": "后天", "deadline": False, "repeat": None, "until": None},
        *([] if "改好了：\n<<<\n- 提醒「买鸡蛋」改成「买牛奶」\n>>>" in p else
          [{"what": "买牛奶", "when": "明天", "deadline": False, "repeat": None, "until": None}])]}
    talk(lh, c, conv, "明天提醒我买鸡蛋那条，改成买牛奶，后天再提醒我交水费", [reword("r1", "买牛奶")])
    assert sorted(lh.scalar("SELECT json_agg(text) FROM chat_reminders")) == ["买牛奶", "交水费"]
    assert head(env, rid)["text"] == "买牛奶"
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.asked' ORDER BY seq DESC LIMIT 1") == "asked-7+fixed1"


def test_chat_reword_of_a_repeating_reminder_and_of_a_followup(lh, env):
    """重复的提醒改内容：规则、下一次不变，之后每次说新的。跟进改内容算你纠正了它（我自己记的），进每周的数；
    说了原因、又改第二次，都不问“以后都这样吗”。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "每天早上8点提醒我吃药", "吃药", "早上8点", repeat="每天")
    was = head(env, rid)
    talk(lh, c, conv, "吃药那条改成吃维生素", [reword("r1", "吃维生素")])
    assert head(env, rid) == {**was, "text": "吃维生素"} and was["repeat"]["text"] == "每天 08:00"
    c.call("PATCH", f"/v1/reminders/{rid}", {"status": "cancelled"})
    for i, (what, new) in enumerate((("报告写完了没有", "PPT 做完了没有"), ("合同签了没有", "合同寄出去了没有"))):
        lh.local.answers[INFERRED] = {"followups": [{"what": what, "when": "明天上午"}]}
        lh.cloud.answers.append(["好。"])
        follow(c.send(conv, uid(), f"说起{what}"))
        fid = lh.wait(lambda w=what: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", w))
        lh.local.answers[INFERRED] = {"followups": []}
        talk(lh, c, conv, f"{what[:2]}那条改成问{new}", [reword("r1", new, "说的是这个")])          # 后台记的，没列给他看过：他说出是哪一条
        k = corrs(env)[-1]
        assert (head(env, fid)["text"], k["action"], k["point"], k["basis"], k["counts"]) == (
            new, "reword", "followup", "self", True)
    assert c.decisions()["week"]["corrected"] == 2
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0))
    assert lh.local.asked(LEARN) == [] and learns(env) == [] and proactive(env, "learn") == []


def retimed(target: str, when_said: str, once: bool = False) -> dict:
    return {"target": target, "action": "retime", "when": when_said, "once": once}


def test_chat_retime_of_a_repeating_reminder_changes_every_time(lh, env):
    """「每天 08:00」吃药，“改到九点”：以后每一次都改，备注和“改了”写清从什么改成什么、下一次是哪天；撤销连规则一起改回。
    又改过一次的，前一次撤销不了（409）。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "每天早上8点提醒我吃药", "吃药", "早上8点", repeat="每天")
    was = head(env, rid)
    talk(lh, c, conv, "吃药改到九点", [retimed("r1", "九点")])
    p = lh.local.asked(CORRECT)[-1]
    assert "r1：提醒「吃药」（每天 08:00，下一次 " in p
    h = head(env, rid)
    assert h["repeat"]["text"] == "每天 09:00" and datetime.fromtimestamp(h["due_ms"] / 1000).strftime("%H:%M") == "09:00"
    after = when.next_time(h["repeat"], h["tz"], datetime.fromtimestamp(h["due_ms"] / 1000).astimezone())
    assert ledger.ms(after) - h["due_ms"] == 86_400_000                               # 之后每天都是 9 点
    (k,) = corrs(env)
    assert (k["action"], k["scope"], k["point"], k["before"], k["after"]) == ("retime", "every", "time", "每天 08:00", "每天 09:00")
    assert found(cloud_user(lh), "改了：提醒「吃药」从「每天 08:00」改成「每天 09:00」。下一次：")
    assert explain(c, conv, 2)["改"][1] == "改了：提醒「吃药」从「每天 08:00」改成「每天 09:00」"
    (item,) = [i["correction"] for i in c.sync("0")["items"] if i["type"] == "correction"]
    assert item["line"] == "提醒「吃药」从「每天 08:00」改成「每天 09:00」"
    assert [i["reminder"]["repeat"]["text"] for i in c.sync("0")["items"] if i["type"] == "reminder"][-1] == "每天 09:00"
    talk(lh, c, conv, "还是八点半吧", [retimed("r1", "八点半")])
    with pytest.raises(ApiError) as e:
        c.correction(k["correction_id"], status="undone")
    assert e.value.status == 409 and head(env, rid)["repeat"]["text"] == "每天 08:30"
    c.correction(corrs(env)[1]["correction_id"], status="undone")
    assert head(env, rid) == h
    c.correction(k["correction_id"], status="undone")
    assert head(env, rid) == was
    assert len(reminders(env)) == 1


def test_chat_retime_and_skip_only_this_time(lh, env):
    """明说只这一次的：只挪那一次，规则、以后照旧；往前挪了的，原来那个钟点不再响。只这一次不用了：跳过它，整条还在。撤销都改回来。
    只这一次的改动不算它定错了。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "每天晚上8点提醒我练琴", "练琴", "晚上8点", repeat="每天")
    was = head(env, rid)
    first = datetime.fromtimestamp(was["due_ms"] / 1000).astimezone()
    for text, ch, said, due in (
            ("就这一次，练琴晚一个小时", retimed("r1", "晚一个小时", once=True), "这一次改到", first + timedelta(hours=1)),
            ("练琴这次不用提醒", {"target": "r1", "action": "cancel", "when": None, "once": True}, "跳过", first + timedelta(days=1))):
        talk(lh, c, conv, text, [ch])
        h = head(env, rid)
        assert (h["status"], h["repeat"]["text"], h["due_ms"]) == ("active", "每天 20:00", ledger.ms(due))
        assert when.next_time(h["repeat"], h["tz"], due) == (first if said == "这一次改到" else due) + timedelta(days=1)
        k = corrs(env)[-1]
        assert (k["action"], k["scope"], k["counts"]) == (("retime", "once", False) if said == "这一次改到" else ("skip", None, False))
        line = explain(c, conv, k["where"]["turn"])["改"][1]
        assert line.startswith("改了：提醒「练琴」" + said) and line.endswith("，以后还是每天 20:00")
        c.correction(k["correction_id"], status="undone")
        assert head(env, rid) == was
    # 没认出是哪一次：不动，请云端问
    talk(lh, c, conv, "练琴这两天不用提醒", [{"target": "r1", "action": "cancel", "when": None, "once": True}])
    assert head(env, rid) == was and found(cloud_user(lh), "他说「练琴」有的不用提醒，但没认出是哪几次（这一句里还说了「这两天」，没用上），没动。请问他是只有哪天的不用，还是以后都不用")


def test_the_clear_part_is_done_now_and_the_rest_waits_for_his_word(lh, env):
    """没说是只这一次还是以后都这样：说到的那一次当场改，告诉他改了哪一次，程序接着说别的照旧、要都这样怎么说，不问他。他照着那一整句说：
    以后每一次都改，挪过的那一次不再挪。他不接这个话：以后的都不动，也不再提。不用提醒的也一样。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "每天晚上8点提醒我练琴", "练琴", "晚上8点", repeat="每天")
    said = talk(lh, c, conv, "明天的练琴改到九点", [retimed("r1", "九点")])["end"]["message"]["text"]
    assert said == "好的。\n\n别的几次照旧。以后每次都要这样，就说：练琴的提醒以后改到每天 21:00"          # 程序照原样说的，不靠回答的模型转述
    h, tomorrow = head(env, rid), datetime.now().astimezone() + timedelta(days=1)
    at = lambda h, n: [t.strftime("%d %H:%M") for t in ringing(h, n)]          # noqa: E731
    want = f"{tomorrow:%d} 21:00"
    assert h["repeat"]["text"] == "每天 20:00" and want in at(h, 3) and f"{tomorrow:%d} 20:00" not in at(h, 3)
    assert found(cloud_user(lh), "没说到的几次都照旧，没替他改以后的") and found(cloud_user(lh), "不要问他")
    a = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")
    assert a["unclear"] == [] and [m["rest"] for m in a["made"]] == [True]
    k = corrs(env)[-1]
    assert (k["scope"], k["counts"]) == ("once", False) and learns(env) == []              # 只这一次的不当成习惯
    talk(lh, c, conv, "今天有点累")                                                        # 不接这个话：以后的不动，不再提
    assert head(env, rid) == h and env.scalar("SELECT payload->'local_note' FROM records WHERE kind = 'audit.correct' AND payload->>'turn' = '3'") == correct.NOTHING_DONE
    talk(lh, c, conv, "练琴的提醒以后改到每天 21:00", [retimed("r1", "每天 21:00")])
    h = head(env, rid)
    assert h["repeat"]["text"] == "每天 21:00" and len(corrs(env)) == 2 and at(h, 3).count(want) == 1
    said = talk(lh, c, conv, "后天的练琴不用提醒了", [{"target": "r1", "action": "cancel", "when": None}])["end"]["message"]["text"]
    h, after = head(env, rid), tomorrow + timedelta(days=1)
    assert h["status"] == "active" and want in at(h, 3) and f"{after:%d} 21:00" not in at(h, 3)
    assert said.endswith("别的几次照旧。以后都不用了，就说：以后不用提醒我练琴了")
    talk(lh, c, conv, "以后不用提醒我了", [{"target": "r1", "action": "cancel", "when": None}])
    assert head(env, rid)["status"] == "cancelled"


def test_a_message_that_mentions_a_reminder_is_looked_at(lh, env):
    """定查什么没判出来、话里也没有“改成”这类字：提到了还在等的提醒就去认一次；没提到的不去。留底、“答的过程”写明为什么看。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    talk(lh, c, conv, "今天天气怎么样", plan=False)
    assert lh.local.asked(CORRECT) == []
    talk(lh, c, conv, "鸡蛋后天下午三点再买", [retimed("r1", "后天下午三点")], plan=False)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 15
    assert lh.scalar("SELECT payload->>'because' FROM records WHERE kind = 'audit.correct'") == "mention"
    assert explain(c, conv, 3)["改"][0] == "看了你是不是在改我之前定的：话里提到了还在等的提醒"
    talk(lh, c, conv, "刚才那条提醒还在吧", plan=False)                     # 指着说的也看
    assert len(lh.local.asked(CORRECT)) == 2
    c.reminder(rid, status="cancelled")
    talk(lh, c, conv, "鸡蛋放冰箱能放多久", plan=False)                     # 没有还在等的了：不看
    assert len(lh.local.asked(CORRECT)) == 2


@pytest.mark.parametrize("text, line, yes", [
    ("房东那边我不打了", "给房东打电话", True), ("例会换到周二了", "开例会", True), ("明天的药晚点吃", "吃药", True),
    ("PPT 不做了", "PPT 做完了没有", True), ("提醒我一下明天的事情", "明天买鸡蛋", False), ("给我讲个笑话", "给房东打电话", False),
    ("下午天气怎么样", "下午取快递", False)])
def test_what_counts_as_mentioning(text, line, yes):
    assert correct.mentions(text, line) is yes


def test_chat_changes_a_reminder_from_another_conversation(lh, env):
    """在新对话里改别处建的提醒（对话里说的、口述备忘里听出来的都算）：这个对话里的排前面，别处的写明是别处建的；更正记在说改动的
    这个对话这一轮，“撤销”照常。只说“刚才那个”、话里没提到它的：模型指了别处的也不动，程序问他是不是这一条。"""
    c = lh.client()
    a, b = uid(), uid()
    eggs = remind(lh, c, a, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    was = head(env, eggs)
    ask, line = asks(talk(lh, c, b, "刚才那个不用了", [{"target": "r1", "action": "cancel", "when": None}]))
    assert "r1：提醒「买鸡蛋」（" in lh.local.asked(CORRECT)[-1] and "，别的对话里建的\n" in lh.local.asked(CORRECT)[-1]
    assert head(env, eggs) == was and corrs(env) == []
    assert ask == "你要取消的是这一条吗？还没动。" and line.startswith("买鸡蛋：")
    here = remind(lh, c, b, "后天提醒我取快递", "取快递", "后天")
    talk(lh, c, b, "买鸡蛋那条改成买牛奶", [reword("r2", "买牛奶")])
    listed = lh.local.asked(CORRECT)[-1].split("\n还能改的（", 1)[1].split("\n<<<\n", 1)[1].split("\n>>>", 1)[0].splitlines()
    assert [x[:9] for x in listed] == ["r1：提醒「取快递", "r2：提醒「买鸡蛋"] and [x.endswith("别的对话里建的") for x in listed] == [False, True]
    assert head(env, eggs) == {**was, "text": "买牛奶"} and head(env, here)["text"] == "取快递"
    (k,) = corrs(env)
    assert (k["conversation_id"], k["where"]["conversation_id"], k["where"]["turn"]) == (a, b, 3)
    (item,) = [i["correction"] for i in c.sync("0")["items"] if i["type"] == "correction"]
    assert (item["conversation_id"], item["turn"], item["line"]) == (b, 3, "提醒「买鸡蛋」改成「买牛奶」")
    assert explain(c, b, 3)["改"][1:] == ["前面问了你一条提醒怎么改，这一句本地模型看成「在答，要改」", "改了：提醒「买鸡蛋」改成「买牛奶」"]          # 前面问的是取消哪一条，这一句自己说全了：照它改
    c.correction(k["correction_id"], status="undone")
    assert head(env, eggs) == was
    # 两条都说得通：不动，问他，列出像是哪几条
    remind(lh, c, a, "明天提醒我取快递单", "取快递单", "明天")
    ask, *lines = asks(talk(lh, c, b, "快递那个取消", [{"target": None, "action": "cancel", "when": None}]))
    assert ask.startswith("你要取消的是哪一条？都还没动") and {x.split("：")[0][3:] for x in lines} >= {"取快递", "取快递单"} and len(corrs(env)) == 1
    talk(lh, c, b, "先聊点别的")
    # 模型自己挑了一条的也一样；他把那条说全了，就是那条
    ask, *lines = asks(talk(lh, c, b, "快递那个取消", [{"target": "r1", "action": "cancel", "when": None}]))
    assert ask.startswith("你要取消的是哪一条？都还没动") and [x.split("：")[0][3:] for x in lines] == ["取快递单", "取快递"] and len(corrs(env)) == 1
    talk(lh, c, b, "取快递那个取消", [{"target": "r1", "action": "cancel", "when": None}])
    assert head(env, here)["status"] == "cancelled" and len(corrs(env)) == 2


@pytest.mark.parametrize("text, target, when, more, just, rival", [
    ("快递那个取消", "取快递", None, [], [], ["寄快递给表弟"]),                          # 只说了快递，两条都是
    ("快递那条改到五点", "取快递", "五点", [], [], ["寄快递给表弟"]),                    # 新时间不帮着认是哪条
    ("取快递那个不用了", "取快递", None, [], [], []),                                    # 说全了
    ("给表弟的快递不用了", "寄快递给表弟", None, [], [], []),                            # 有另一条没有的字
    ("六点的快递不用了", "取快递", None, [], [], []),                                    # 说了几点的：那条不是六点
    ("快递那两个都取消", "取快递", None, ["寄快递给表弟"], [], []),                      # 两条都要改
    ("快递那个不用了", "取快递", None, [], ["取快递"], []),                          # 刚说到的只有这一条
    ("快递那个不用了", "寄快递给表弟", None, [], ["取快递"], ["取快递"]),            # 刚说到的是另一条
    ("快递那个不用了", "取快递", None, [], ["取快递", "寄快递给表弟"], ["寄快递给表弟"]),      # 两条都刚说到
    ("六点的快递不用了", "寄快递给表弟", None, [], ["寄快递给表弟"], ["取快递"]),    # 刚说到的那条不是六点
    ("刚才说的快递那个不用了", "取快递", None, [], [], ["寄快递给表弟"]),            # 只有「刚才」两个字，记录里都不是刚说到的
    ("那个不用了", "取快递", None, [], [], []),                                          # 没说是什么事：这里不比，pointed 判
    ("鸡蛋不用买了", "买鸡蛋", None, [], [], []),
    ("买鸡蛋那条取消", "买鸡蛋", None, [], [], []),                                      # 说全了这条，那条没有
    ("鸡蛋那条取消", "买鸡蛋", None, [], [], ["买鸡蛋和牛奶"]),
])
def test_two_reminders_that_fit_his_words_equally(text, target, when, more, just, rival):
    """模型指了一条，照他的话另一条一样说得通：不动，问他。照记录刚说到的（just）只有模型指的这一条：就是它。"""
    texts = {"r1": "取快递", "r2": "买鸡蛋", "r3": "寄快递给表弟", "r4": "买鸡蛋和牛奶", "r5": "交电费"}
    if text == "鸡蛋不用买了":
        del texts["r4"]
    due = {k: ledger.ms(datetime(2026, 12, 9, 18 if k == "r1" else 20).astimezone()) for k in texts}      # 取快递是六点的
    shown = {k: {"kind": "chat.reminder", "p": {"reminder_id": k, "status": "active", "text": t, "due_ms": due[k], "origin": "asked", "repeat": None}, "here": k in ("r1", "r2")}
             for k, t in texts.items()}
    ids = {t: k for k, t in texts.items()}
    found_ = [{"target": ids[t], "action": "retime" if when else "cancel", "what": None, "when": when, "which": None, "once": False, "reason": None}
              for t in (target, *more)]
    by = correct.Near([[x["p"] for x in shown.values() if x["p"]["text"] in just]])
    assert [p["text"] for p in correct.rivals(text, found_[0], shown, found_, by, datetime(2026, 12, 9, 14, 20).astimezone())] == rival


def test_the_list_of_reminders_is_capped(lh, env):
    """最多给它看 20 条、这个对话里的 12 条：超过的，话里提到的先留，再按这个对话里后建的、别处快到点的。响过的只看这个对话里的。"""
    now = datetime.now().astimezone()
    conv = uid()
    lh.client()
    for i in range(16):
        asked_record(env, f"别处的事{i:02d}号", now + timedelta(days=30 - i))
    asked_record(env, "别处响过的", now - timedelta(hours=1), fired=now - timedelta(hours=1))
    for i in range(15):
        asked_record(env, f"这里的事{i:02d}号", now + timedelta(days=1), conv=conv)
    asked_record(env, "这里响过的", now - timedelta(hours=1), fired=now - timedelta(hours=1), conv=conv)
    asked_record(env, "交物业费", now + timedelta(days=300))
    lh.app.catch_up()
    with env.pool.connection() as conn:
        got = [(p["text"], here) for p, here in correct.waiting(conn, conv, "物业费那条不用了")]
        assert [t for t, here in got if here] == ["这里响过的", *(f"这里的事{i:02d}号" for i in range(14, 3, -1))]
        assert [t for t, here in got if not here] == [*(f"别处的事{i:02d}号" for i in range(15, 8, -1)), "交物业费"]


def test_pending_time_waits_for_the_change(lh, env):
    """上一轮在等补时间，这一轮说的是改以前的一条：摘提醒等改完再摘，把改了什么写给它看，不再建一遍。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": "交水费", "when": None, "deadline": False, "repeat": None, "until": None}]}
    lh.cloud.answers.append(["什么时候？"])
    follow(c.send(conv, uid(), "提醒我交水费"))
    lh.local.remind = False
    lh.local.answers[ASKED] = lambda p: {"reminders": [] if "改好了：\n<<<\n- 提醒「买鸡蛋」改成「买牛奶」\n>>>" in p else [
        {"what": "买牛奶", "when": "明天", "deadline": False, "repeat": None, "until": None}]}
    talk(lh, c, conv, "明天买鸡蛋那条，改成买牛奶", [reword("r1", "买牛奶")])
    assert "交水费" in lh.local.asked(ASKED)[-1]                          # 等着补的照旧写给它看
    assert lh.scalar("SELECT json_agg(text) FROM chat_reminders") == ["买牛奶"] and head(env, rid)["text"] == "买牛奶"


def test_erasing_the_turn_the_memo_or_the_conversation_takes_the_rewording(lh, env):
    """彻底删除：从改它的那一轮起删（--turns）、删它出自的那条口述备忘、删整个对话：更正记录里改前、改后的内容都不留。
    只删了改它的那一轮：提醒是前面那一轮建的，还在，内容是改过以后的。"""
    from test_secretary import MEMO
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    c = lh.client()
    now = datetime.now().astimezone()

    def erased(scope: erase.Scope) -> None:
        erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
        lh.app.catch_up()

    def kept(word: str, *kinds: str) -> int:
        return env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE %s"
                          " AND (%s::text[] = '{}' OR kind = ANY(%s))", f"%{word}%", list(kinds), list(kinds))
    # 从改它的那一轮起：第 2 轮用到的资料被删，加 --turns
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我买鸡蛋", "买鸡蛋", "明天")
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    talk(lh, c, conv, "买鸡蛋那条改成买牛奶", [reword("r1", "买牛奶")])
    lh.local.keywords = []
    (k,) = corrs(env)
    cursor = c.sync("0")["cursor"]
    erased(erase.Scope(datetime.fromisoformat("2026-12-01T07:59:00+00:00"), datetime.fromisoformat("2026-12-01T08:01:00+00:00"),
                       source="iphone:notes", turns=True))
    assert corrs(env) == [] and kept("买牛奶", CORRECTION, "audit.correct", "chat.message", "gateway.turn") == 0
    (gone,) = [i["erased"] for i in c.sync(cursor)["items"] if i["type"] == "erased"]
    assert gone["corrections"] == [k["correction_id"]] and gone["reminders"] == []
    assert head(env, rid)["text"] == "买牛奶"
    with pytest.raises(ApiError) as e:
        c.correction(k["correction_id"], status="undone")
    assert e.value.status == 410
    # 整个对话
    talk(lh, c, conv, "买牛奶那条改成买豆浆", [reword("r1", "买豆浆")])
    assert len(corrs(env)) == 1
    erased(erase.Scope(conversation=conv))
    assert [kept(w) for w in ("买鸡蛋", "买牛奶", "买豆浆")] == [0, 0, 0]
    # 口述备忘里建的提醒，在“秘书”对话里改的：删那条备忘
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
    t = now - timedelta(hours=1)
    ext, _ = upload(lh, c, ["明天下午三点去看牙"], t)
    transcribe_all(lh)
    screened(lh, ext)
    talk(lh, c, INBOX, "那条改成去洗牙", [reword("r1", "去洗牙")])
    (k,) = corrs(env)
    assert (k["action"], k["point"], k["counts"], k["memo"]["ext_id"]) == ("reword", "heard", True, ext)
    erased(erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:voice"))
    assert corrs(env) == [] and kept("去看牙", CORRECTION, REMINDER, DECISION) == 0 and kept("去洗牙", CORRECTION, REMINDER) == 0


def test_chat_undo_of_a_recorded_entry(lh, env):
    """“撤销那条”：撤销在这个对话里记下的那条（它换掉过的回来），App 里点“撤销”再让它回来。不在这里记下的不给模型看。说完不对又说了别的（“我只是出差”）：
    不撤，问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "我住在伦敦", [fact("住在伦敦", "住处和联系方式", ("伦敦", "地点"))])
    say(lh, c, "我搬到迪兹伯里了", [fact("住在迪兹伯里", "住处和联系方式", ("迪兹伯里", "地点"), replaces="f1")], conv)
    say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])            # 别的对话
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不是这个意思，我只是出差", [{"target": "f2", "action": "undo", "when": None, "reason": "只是出差"}])
    assert heads(env)["f2"]["status"] == "active" and corrs(env) == []
    talk(lh, c, conv, "撤销那条，我随口说的", [{"target": "f2", "action": "undo", "when": None, "reason": "随口说的"}])
    p = lh.local.asked(CORRECT)[-1]
    assert "f2：记下的关于你：住在迪兹伯里" in p and "f3" not in p
    h = heads(env)
    assert (h["f1"]["status"], h["f2"]["status"]) == ("active", "removed")
    (k,) = corrs(env)
    assert (k["action"], k["counts"], k["reason"], k["restore"]) == ("undo", True, "随口说的", {"reactivated": ["f1"]})
    assert found(cloud_user(lh), "改了：撤销了记下的「住在", r"<地点\d+>」") and "迪兹伯里" not in cloud_user(lh)
    c.correction(k["correction_id"], status="undone")
    h = heads(env)
    assert (h["f1"]["status"], h["f2"]["status"]) == ("replaced", "active")
    assert "- 住在迪兹伯里 ^f2" in Path(lh.settings.about_me).read_text()


@pytest.mark.parametrize("said", ["那条别记了", "刚才记的不要了", "撤销那条"])
@pytest.mark.parametrize("between", [None, "明天天气怎么样", "我住在伦敦"])
def test_that_one_is_only_what_the_exchange_before_recorded(lh, env, said, between):
    """「那条别记了」：上一轮刚记下的，当场撤；中间说了别的，哪怕这个对话里只记过它一条，也先问他是不是它，没动；他答「对」才撤。上一轮记下的是另一条，指的就是那一条，旧的不动。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    if between:
        say(lh, c, between, [fact("住在伦敦", "住处和联系方式", ("伦敦", "地点"))] if "住" in between else [], conv)
    lh.local.answers[REMEMBER] = {"items": []}
    there = "f2" if between and "住" in between else "f1"
    talk(lh, c, conv, said, [{"target": there, "action": "undo", "when": None, "reason": None}])
    asks = between == "明天天气怎么样"
    assert {k: v["status"] for k, v in heads(env).items()} == {**({"f1": "active", "f2": "active"} if there == "f2" else {"f1": "active"}), **({} if asks else {there: "removed"})}
    assert bool(found(cloud_user(lh), "要不要撤销「对花生过敏」？")) == asks
    if asks:
        talk(lh, c, conv, "对，撤销", [{"target": "f1", "action": "undo", "when": None, "reason": None}])
        assert heads(env)["f1"]["status"] == "removed"


# ───────────── B：问“以后都这样吗” ─────────────

def ten(days: int = 0, minutes: int = 0) -> datetime:
    """今天（几天以后）上午 10 点，心跳在时段里。"""
    return datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=days, minutes=minutes)


def looked(env) -> list[dict]:
    """看过的每一处改动的留底，先看的在前。"""
    return env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'audit.learn' AND erased_by IS NULL")


def on(day: int) -> str:
    """下一个星期几（0 是周一，不是今天）是几月几号：说「周三」分不清是哪一周的。"""
    d = datetime.now().astimezone() + timedelta(days=1)
    while d.weekday() != day:
        d += timedelta(days=1)
    return f"{d.month}月{d.day}号"


def past(days: set[int], n: int) -> list[int]:
    """最近 n 个星期几（days 里的）是几天以前。"""
    now = datetime.now().astimezone()
    return [i for i in range(1, 60) if (now - timedelta(days=i)).weekday() in days][:n]


def moved(lh, env, c, what: str, hours: float, day: str | None = None) -> str:
    """说一条没说几点的提醒（没写哪天的是周六），到点以前往后挪几小时，不说原因。交这个费那个费的，本机模型认得是一类事（交钱）。"""
    day = day or on(5)
    lh.local.answers[LEARN] = sees("交钱", "^交")
    rid = remind(lh, c, uid(), f"{day}提醒我{what}", what, day)
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + int(hours * 3_600_000))
    return rid


def sees(about: str | None = None, of: str = "$^", kind: str = "pattern", until: str | None = None, on: str | None = None, but: str | None = None):
    """本机模型看出来的：这几处是哪一类事；列给它的几处里，名字对得上 of 的也是这一类。"""
    return lambda prompt: {"kind": kind, "about": about, "same": [i for i, x in re.findall(r"^([cdk]\d+)：([^；]+)；", prompt, re.M) if re.search(of, x)], "until": until, "on": on, "but": but}


def work(prompt: str) -> dict:
    """眼下看的是取消了的跟进：工作上；是交钱的提醒：交钱。"""
    return (sees("工作上") if "周报" in prompt else sees("交钱", "^交"))(prompt)


TEN = "周六交钱的提醒，没说几点的都定在上午 10 点"


def test_a_reason_makes_a_proposal_and_a_yes_makes_a_habit(lh, env):
    """取消它自己记下的跟进、说了原因：心跳时问。“是”：记成习惯（学来的）、写进文件、写一条决定，说一句以后有什么不一样；再答一样的原样，答不一样的 409。"""
    c = lh.client()
    cancelled(lh, c, uid(), "周报写完了吗", "工作上的事不用跟进")
    lh.local.answers[LEARN] = sees("工作上")
    lh.beat(ten())
    p = lh.local.asked(LEARN)[-1]
    assert "周报写完了吗" in p and "他说的原因：工作上的事不用跟进" in p and "别的几处（编号" not in p and "他已经定下的习惯" not in p
    (m,) = proactive(env, "learn")
    assert m["text"] == "你取消了“周报写完了吗”的跟进，说“工作上的事不用跟进”。以后都这样吗：「周报写完了吗」的事不用跟进（是：以后照这一句，别的事照旧。只这一次：不记，以后照旧。想换个范围或说法：改一下再记，自己写。）"
    assert m["conversation_id"] == INBOX
    (ln,) = learns(env)
    assert (ln["status"], ln["message_id"], ln["point"], ln["action"], ln["about"], ln["of"]) == (
        "asked", m["message_id"], "followup", "cancel", "followup/cancel", [corrs(env)[0]["correction_id"]])
    sync = c.sync("0")["items"]
    assert [i["learn"]["status"] for i in sync if i["type"] == "learn"] == ["asked"]
    assert [i["message"]["learn_id"] for i in sync if i["type"] == "message" and i["message"].get("learn_id")] == [ln["learn_id"]]
    got = c.learn(ln["learn_id"], answer="yes")
    assert (got["status"], got["habit_id"], got["effect"]) == ("yes", "h1", "记下了，以后我自己要跟进什么，先看这一条")
    e = heads(env)["h1"]
    assert (e["line"], e["origin"]["by"], e["origin"]["learn_id"], e["origin"]["correction_id"]) == (
        "「周报写完了吗」的事不用跟进", "learned", ln["learn_id"], ln["correction_id"])
    assert "- 「周报写完了吗」的事不用跟进 ^h1" in Path(lh.settings.habits).read_text()
    (d,) = [d for d in c.decisions(conversation_id=INBOX)["decisions"] if d["point"] == "remember"]
    assert (d["basis"], d["memory_id"], d["message_id"]) == ("said", "h1", m["message_id"])
    assert c.learn(ln["learn_id"], answer="yes") == got                         # 再答一样的：原样
    with pytest.raises(ApiError) as err:
        c.learn(ln["learn_id"], answer="no")
    assert err.value.status == 409


def test_two_moved_alike_make_a_rule(lh, env):
    """没说原因的，别的一件事也改到一模一样的钟点、模型说是一类的才问，中间隔着别的改动也找得到；有一样的才问一次模型，那一句由程序写。答“是”当场管着程序：说一句以后有什么不一样，下一条就照它定。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    lh.beat(ten())
    assert proactive(env, "learn") == [] and looked(env)[-1]["skipped"] == "第一次，没说原因"
    moved(lh, env, c, "买牛奶", 9, on(2))                    # 改到 18:00：不是一样的
    cancelled(lh, c, uid(), "周报写完了吗", None)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten(minutes=30))
    (m,) = proactive(env, "learn")
    assert m["text"] == f"你把周六的“交房租”从 09:00 改到 10:00，又把周六的“交水费”从 09:00 改到 10:00。以后都这样吗：{TEN}（是：以后照这一句，不只是「交房租」、「交水费」，凡是「交钱」的事都算；别的事、别的日子的还照上午 9 点。只这一次：不记，以后照旧。想换个范围或说法：改一下再记，自己写。）"
    assert len(lh.local.asked(LEARN)) == 1 and [x["skipped"] for x in looked(env)] == [learn.FIRST, None, learn.FIRST]          # 买牛奶的那一处是同一样，等这张答了再看
    (ln,) = learns(env)
    assert ln["about"] == "rule:time" and ln["model"]
    got = c.learn(ln["learn_id"], answer="yes")
    assert got["effect"] == "记下了，以后周六交钱的事，没说几点的提醒定在 10:00" and heads(env)["h1"]["rule"] == {"kind": "time", "at": "10:00", "on": {"days": [5], "about": "交钱"}}
    rid = remind(lh, c, uid(), f"{on(5)}提醒我交电费", "交电费", on(5), topics=[{"id": "h1", "fits": "是"}])
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 10


def test_a_move_the_program_has_no_default_for_is_not_asked(lh, env):
    """改的是哪一天的，说了几点的（你明说的），改到两样钟点的：不问。"""
    c = lh.client()
    for what, hours in (("交房租", 24), ("交水费", 24), ("买牛奶", 2), ("寄快递", 9)):
        moved(lh, env, c, what, hours)
    rid = remind(lh, c, uid(), "明天下午三点提醒我开会", "开会", "明天下午三点")
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 3_600_000)
    lh.beat(ten())
    assert proactive(env, "learn") == [] and lh.local.asked(LEARN) == []
    assert [x["skipped"] for x in looked(env)] == [learn.FIRST] * 2 + ["不是程序那几样默认定的，或者改的是哪一天"] * 2


def test_changing_the_same_one_twice_is_one_change(lh, env):
    """同一条改了两次：算最后改成的那一次，不当成两次。"""
    c = lh.client()
    rid = moved(lh, env, c, "交房租", 1)
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 60_000)
    lh.beat(ten())
    assert proactive(env, "learn") == [] and [x["skipped"] for x in looked(env)] == [learn.FIRST, "同一条后来又改了一次"]


def test_what_he_turned_down_is_not_asked_again(lh, env):
    """一类的答过“不是”的：那一类哪一天、改到几点都不再问；别的一类照常问。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten())
    (ln,) = learns(env)
    got = c.learn(ln["learn_id"], answer="no")
    assert (got["status"], got["habit_id"], got["effect"]) == ("no", None, "只这一次，没记。以后还照上午 9 点，不再问这个")
    moved(lh, env, c, "交电费", 1)
    moved(lh, env, c, "交燃气费", 1)
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1 and [x["skipped"] for x in looked(env)][-2:] == [learn.APART] * 2
    moved(lh, env, c, "交话费", 11, on(6))
    moved(lh, env, c, "交网费", 11, on(6))
    lh.beat(ten(minutes=60))
    assert len(learns(env)) == 1
    moved(lh, env, c, "洗车", 3, on(6))
    moved(lh, env, c, "洗被子", 3, on(6))
    lh.local.answers[LEARN] = sees("洗东西", "^洗")
    lh.beat(ten(minutes=90))
    assert [x["line"] for x in learns(env)] == [TEN, "周日洗东西的提醒，没说几点的都定在中午 12 点"]


def test_an_open_card_only_holds_back_the_next_one(lh, env):
    """一次还在问：后来的同一样改动先不看，也不写成看过了；一周没答就当没答（不当“不是”），把攒下的一起再问。过期的那张还能点。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten())
    moved(lh, env, c, "交电费", 1)
    cancelled(lh, c, uid(), "周报写完了吗", "工作上的事不用跟进")          # 别的一样照常问
    lh.local.answers[LEARN] = work
    lh.beat(ten(minutes=30))
    assert [x["line"] for x in learns(env)] == [TEN, "「周报写完了吗」的事不用跟进"] and len(looked(env)) == 3
    lh.beat(ten(6))
    assert len(learns(env)) == 2 and len(looked(env)) == 3
    lh.beat(ten(8))
    first, _, again = learns(env)
    assert again["line"] == TEN and len(again["of"]) == 3 and "交电费" in again["because"] and first["status"] == "asked"
    lh.beat(ten(16))
    assert len(learns(env)) == 3                                            # 没有新的改动：不接着催
    assert c.learn(first["learn_id"], answer="yes")["effect"] == "记下了，以后周六交钱的事，没说几点的提醒定在 10:00"


def test_cancelling_the_same_kind_of_thing(lh, env):
    """没说原因的取消：以前的几处都给模型看，它说哪几处和这一次是一类的才问，问的话里引那几处；它说没有一类的不问。"""
    c = lh.client()
    cancelled(lh, c, uid(), "周报写完了吗", None)
    cancelled(lh, c, uid(), "水管修好了吗", None)
    lh.local.answers[LEARN] = sees("修东西")
    lh.beat(ten())
    assert [x["skipped"] for x in looked(env)] == [learn.APART, learn.FIRST] and learns(env) == []
    cancelled(lh, c, uid(), "合同寄了吗", None)
    lh.local.answers[LEARN] = sees("工作上", "^周报")
    lh.beat(ten(minutes=30))
    p = lh.local.asked(LEARN)[-1]
    # 编号来自投影，标题相同也可以是不同对象。模型引用实际给出的编号。
    shown = re.findall(r"^(c\d+)：([^；]+)；记下了，到时候回头问你：\2；", p, re.M)
    assert {i for i, _ in shown} == {"c1", "c2"} and {line for _, line in shown} == {"周报写完了吗", "水管修好了吗"}
    (m,) = proactive(env, "learn")
    assert m["text"] == "你取消了“周报写完了吗”的跟进，又取消了“合同寄了吗”的跟进。以后都这样吗：工作上的事不用跟进（是：以后照这一句，不只是「周报写完了吗」、「合同寄了吗」，凡是「工作上」的事都算；别的事照旧。只这一次：不记，以后照旧。想换个范围或说法：改一下再记，自己写。）"
    assert c.learn(m["learn_id"], answer="no")["status"] == "no"
    # 模型说只是那一次的不问；说过不是的几句给模型看；改一下再记
    lh.local.answers[LEARN] = sees(kind="once")
    cancelled(lh, c, uid(), "搬家搬完了吗", "那天我不在家")
    lh.beat(ten(minutes=60))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == learn.WHY["once"]
    lh.local.answers[LEARN] = sees("家里")
    cancelled(lh, c, uid(), "灯修好了吗", "家里的事我自己记得")
    lh.beat(ten(minutes=90))
    assert "他已经定下的习惯、说过不是他习惯的几句。说的是同一类事的，about 用里面写那一类的几个字：\n<<<\n- 工作上的事不用跟进\n>>>" in lh.local.asked(LEARN)[-1]
    third = learns(env)[-1]
    got = c.learn(third["learn_id"], answer="edit", line="家里修东西的事不用跟进")
    assert (got["status"], got["line"]) == ("edited", "家里修东西的事不用跟进")
    assert "- 家里修东西的事不用跟进 ^h1" in Path(lh.settings.habits).read_text()
    with pytest.raises(ApiError) as err:
        c.call("PATCH", f"/v1/learn/{third['learn_id']}", {"answer": "edit"})
    assert err.value.status == 400


def eight(lh, c) -> None:
    """记着一条管着没说几点的习惯：早上 8 点。"""
    lh.local.answers[FILL] = fill_rules({EIGHT: {**rules.NONE, "kind": "time", "at": "08:00"}})
    c.remember("habit", EIGHT)
    read(lh)


EIGHT = "没说几点的提醒定在早上 8 点"


@pytest.mark.parametrize("how, left, effect", [("yes", ["h1"], "留着，还照它办"), ("no", [], "去掉了，以后不照它办"), ("edit", ["h2"], "记下了，以后没说几点的提醒定在 10:00")])
def test_a_habit_whose_times_he_keeps_changing(lh, env, how, left, effect):
    """照他的习惯定的，他改了两次，改到的不一样：问的是那条习惯，说出是哪一条：留着、去掉、改成他写的（当场换过来）。每周的数里不算它自己定的。
    后来周六的两条都改到一样的钟点：问的是周六，留着的那一条不动。"""
    c = lh.client()
    eight(lh, c)
    moved(lh, env, c, "交房租", 2)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.AGAINST
    moved(lh, env, c, "交水费", 4)
    lh.beat(ten(minutes=30))
    (ln,) = learns(env)
    (m,) = proactive(env, "learn")
    assert (ln["about"], ln["habit_id"], ln["line"]) == ("habit:h1", "h1", EIGHT)
    assert m["text"] == (f"照你的习惯「{EIGHT}」定的，你把周六的“交房租”从 08:00 改到 10:00，又把周六的“交水费”从 08:00 改到 12:00。"
                         f"这条习惯还照着办吗：{EIGHT}（是：留着；不是：去掉；改一下再记：改成你要的）")
    got = c.learn(ln["learn_id"], **({"answer": how} if how != "edit" else {"answer": how, "line": "没说几点的提醒都定在上午 10 点"}))
    hs = heads(env)
    assert got["effect"] == effect and [i for i, e in hs.items() if e["status"] == "active"] == left
    if how == "edit":
        assert (hs["h1"]["status"], hs["h1"]["replaced_by"], hs["h2"]["rule"]) == ("replaced", "h2", {"kind": "time", "at": "10:00"})
    for what in ("交电费", "交燃气费"):
        moved(lh, env, c, what, 3)
    lh.beat(ten(minutes=60))
    assert [(x["about"], x["line"][:2]) for x in learns(env)] == [("habit:h1", "没说"), ("rule:time", "周六")]
    start = decisions.week_start(datetime.now().astimezone())
    with env.pool.connection() as conn:
        assert len(corrections.counted(conn, start, start + timedelta(days=8))) == (2 if how == "no" else 0)


@pytest.mark.parametrize("text, how", [("对", "yes"), ("是的，以后都这样", "yes"), ("不用了", "no"), ("不是，就这一次", "no"),
                                      ("对吗？", None), ("以后都这样吗", None), ("对，顺便帮我查一下天气", None), ("她说对", None)])
def test_a_typed_answer_right_after_the_question(lh, env, text, how):
    """在“秘书”对话里紧接着那一问，整句只是答应、只是说不：算答了，回答里说一句以后有什么不一样。问着说的、还说了别的：不算。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten(-1))                                                          # 昨天问的：他这一句的时刻是真的现在
    talk(lh, c, INBOX, text)
    (ln,) = learns(env)
    assert (ln["status"], [e["line"] for e in heads(env).values()]) == ({"yes": "yes", "no": "no", None: "asked"}[how], [TEN] if how == "yes" else [])
    note = {"yes": f"- 他在答我问的「{TEN}」：记下了，以后周六交钱的事，没说几点的提醒定在 10:00。", "no": "只这一次，没记。以后还照上午 9 点，不再问这个。", None: ""}[how]
    assert note in turn_note(env, INBOX, 1) and (ln["answered"] or {}).get("turn") == (1 if how else None)


def turn_note(env, conv: str, turn: int) -> str:
    return env.scalar("SELECT coalesce(payload->>'local_note', '') FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY t_captured DESC, seq DESC LIMIT 1", f"{conv}/{turn}")


def test_one_yes_after_two_questions_moves_neither(lh, env):
    """一连问了两次、他只说了一声「对」：不猜是哪一次，都不动，说一声。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    cancelled(lh, c, uid(), "周报写完了吗", "工作上的事不用跟进")
    lh.local.answers[LEARN] = work
    lh.beat(ten(-1))
    talk(lh, c, INBOX, "对")
    assert [x["status"] for x in learns(env)] == ["asked", "asked"] and heads(env) == {}
    assert f"- 他只说了「对」，没认准答的是哪一问，都没动：" in turn_note(env, INBOX, 1)


def test_a_yes_said_later_or_elsewhere_is_not_an_answer(lh, env):
    """别的对话里的“对”、中间又说过别的话的“对”：不是在答那一问。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten(-1))
    for conv, text in ((uid(), "对"), (INBOX, "今天有点累"), (INBOX, "对")):
        talk(lh, c, conv, text)
    assert [x["status"] for x in learns(env)] == ["asked"] and heads(env) == {}


def rang(lh, env, c, what: str, to: str | None, day: int = 1, how: str = "只说了哪天：取上午 9 点", habit: str | None = None, hour: int = 9) -> str:
    """一条没说几点、定在 hour 点的提醒，几天以前响了；他推后到那天的 to（None：没推）。"""
    due = (datetime.now().astimezone() - timedelta(days=day)).replace(hour=hour, minute=0, second=0, microsecond=0)
    rid = asked_record(env, what, due, due)
    with env.pool.connection() as conn:
        p = {**ledger.head(conn, REMINDER, rid)["payload"], "how": {"said": "明天", "rule": how, "filled": [{"what": "time", "hm": f"{hour:02d}:00"}], **({"habit": {"id": habit}} if habit else {})}}
        conn.execute("ALTER TABLE records DISABLE TRIGGER USER")
        conn.execute("UPDATE records SET payload = %s WHERE ext_id = %s", (json.dumps(p), rid))
        conn.execute("ALTER TABLE records ENABLE TRIGGER USER")
    if to:
        h, m = map(int, to.split(":"))
        c.reminder(rid, due_ms=ledger.ms(due.replace(hour=h, minute=m)))
    return rid


def next_week() -> datetime:
    return decisions.week_start(datetime.now().astimezone()) + timedelta(days=7, hours=10)


@pytest.mark.weekly
def test_put_off_to_the_same_time_twice_makes_one_proposal(lh, env):
    """响了以后往后推，同一件事推到一模一样的钟点两次才提一句，一周数一次；没有新的推后不再提。推后本身不算“你改了”。推到别的钟点的写在卡片上，周日推的那条不在问的那几天里。"""
    c = lh.client()
    for i, (to, day) in enumerate(zip(("10:40", "10:20", "10:40", "20:00", None), [*past({2}, 3), *past({6}, 2)])):
        rang(lh, env, c, "吃药" if i < 4 else "量血压", to, day=day)
    lh.beat(ten())                                                            # 上周的数：这一次数推后的
    (ln,) = learns(env)
    assert (ln["line"], ln["about"], len(ln["of"]), ln["correction_id"]) == ("周三吃药的提醒，没说几点的都定在上午 10 点 40 分", "rule:time", 4, None)
    assert ln["because"].startswith("响了以后，你把周三的“吃药”推到 10:40，又把周三的“吃药”推到 10:40。另外几次不一样：你把周") and "把周日的“吃药”推到 20:00" in ln["because"] and "推到 10:20" in ln["because"]
    (w,) = env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'audit.weekly'")
    assert w["pushed"] == [{"about": "rule:time", "kind": "time", "habit": None, "n": 4, "day": 0, "to": ["10:20", "10:40", "10:40", "20:00"]}]
    lh.beat(ten(minutes=30))
    lh.beat(next_week())
    assert len(learns(env)) == 1 and corrs(env) == [] and lh.local.asked(LEARN) == []
    assert c.learn(ln["learn_id"], answer="yes")["effect"] == "记下了，以后周三吃药的事，没说几点的提醒定在 10:40"


@pytest.mark.weekly
@pytest.mark.parametrize("tos", [("10:30", "10:40"), ("10:30", "14:00", "20:00"), ("09:10", "09:10", "09:10")], ids=["差几分钟", "推到三样钟点", "几件不相干的"])
def test_put_off_without_a_pattern(lh, env, tos):
    """推到的钟点不一样的；几件不一样的事推到一样的钟点、模型说不出是一类的：不问。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for i, to in enumerate(tos):
        rang(lh, env, c, f"第 {i} 件", to, day=i + 1)
    lh.beat(ten())
    assert learns(env) == []


@pytest.mark.weekly
def test_putting_off_what_a_habit_set_asks_about_the_habit(lh, env):
    """照习惯定的几条平日、周末都往后推，找不出比那条习惯更窄的：问那条习惯。"""
    c = lh.client()
    eight(lh, c)
    lh.local.answers[LEARN] = sees()
    for i, day in enumerate([*past({1, 2, 3}, 3), *past({5, 6}, 2)]):
        rang(lh, env, c, f"第 {i} 件", "10:00", day=day, how="只说了哪天：按你的习惯取 08:00", habit="h1", hour=8)
    lh.beat(ten())
    (ln,) = learns(env)
    assert (ln["about"], ln["habit_id"], ln["line"]) == ("habit:h1", "h1", EIGHT) and ln["because"].startswith(f"照你的习惯「{EIGHT}」定的，响了以后，这样的你改了 5 次，最近三次：你把周")


@pytest.mark.weekly
def test_a_habit_he_said_to_keep_is_not_asked_about_again(lh, env):
    """照他的习惯定的几条他总往后推，问过、他说留着：下一周又推了几条，不再问。那条习惯改过字以后，是另一句，照问。"""
    c = lh.client()
    eight(lh, c)
    lh.local.answers[LEARN] = sees()

    def pushed(week: int) -> None:
        for i, day in enumerate([*past({1, 2, 3}, 3), *past({5, 6}, 2)]):
            rang(lh, env, c, ("晒被子", "理发", "寄信", "还书", "擦窗", "修自行车", "买灯泡", "倒垃圾", "洗鞋", "剪草")[5 * week - 5 + i], "10:00", day=day, how="只说了哪天：按你的习惯取 08:00", habit="h1", hour=8)
    pushed(1)
    lh.beat(ten())
    assert "留着" in c.learn(learns(env)[0]["learn_id"], answer="yes")["effect"]
    pushed(2)
    lh.beat(next_week())
    assert [x["status"] for x in learns(env)] == ["yes"]


@pytest.mark.parametrize("hours", [1.25, 11])
def test_no_to_a_kind_covers_every_time(lh, env, hours):
    """他说过交钱的事不用都这样：又有两件挪到 10:15、20:00，那一类不再问。"""
    c = lh.client()
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten())
    c.learn(learns(env)[0]["learn_id"], answer="no")
    moved(lh, env, c, "交电费", hours)
    moved(lh, env, c, "交燃气费", hours)
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1, [x["line"] for x in learns(env)]


def test_the_same_box_filled_the_same_way_twice(lh, env):
    """同一格两次改成同一值，两笔更正仍可回看。未绑定办事对象时须由本人明确记入习惯。"""
    c = lh.client()

    def refilled(name: str, value: str) -> None:
        t, eid = ledger.now_ms(), f"2026-12-2{len(corrs(env))}-101010"
        d = decisions.record("fill", f"「{name}」填了「靠窗」", "self", "我猜的", by="model", conversation_id=None, errand={"id": eid, "step": f"{eid}/3"},
                             detail={"site": "train.example", "title": "订票", "cell": name, "asked": None, "value": "靠窗", "exact": False}, t_ms=t)
        k = corrections.of_errand({"ext_id": d["ext_id"], "payload": d["payload"]}, {"group": None, "on": name, "site": "train.example", "value": value, "cites": [{"line": "换一个"}]}, {"id": eid, "step": f"{eid}/5"}, t)
        lh.app.write([d, k], since=None)
        env.w.upload([{"source": "mac:errand", "kind": "errand.said", "ext_id": f"{eid}/s1", "t_event_ms": t, "payload": {"errand": eid, "said": "帮我订去里士满的票"}}])
    refilled("座位", "靠走道")
    refilled("餐食", "素食")
    lh.beat(ten())
    assert learns(env) == []
    refilled("座位", "靠走道")
    lh.beat(ten(minutes=30))
    assert learns(env) == [] and lh.local.asked(LEARN) == [] and heads(env) == {}
    seats = [d for x in corrs(env) for d in c.decisions(errand_id=x["errand"]["id"])["decisions"] if "座位" in d["chose"]]
    assert len(seats) == 2
    assert all(len(d["corrections"]) == 1 and "从「靠窗」改成「靠走道」" in d["corrections"][0]["line"] for d in seats)
    line = "在 train.example 办事时「座位」填「靠走道」"
    saved = c.remember("habit", line)
    assert saved["line"] == heads(env)[saved["id"]]["line"] == line


def test_erasing_an_earlier_change_takes_the_question_that_quoted_it(lh, env):
    """那一问引着几处改动：哪一处跟着它的提醒彻底删了，那一问、问的消息都跟着删。"""
    c = lh.client()
    conv = uid()
    rid = remind(lh, c, conv, f"{on(5)}提醒我交房租", "交房租", on(5))
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 3_600_000)
    moved(lh, env, c, "交水费", 1)
    lh.beat(ten())
    assert "交房租" in learns(env)[0]["because"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    assert learns(env) == [] and env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE '%%交房租%%'") == 0


def test_clock_and_lead_round_trip_through_storage():
    for kind, (a, b) in {**rules.RANGE, "followup": (0, 23)}.items():
        for at in (f"{h:02d}:{m:02d}" for h in range(a, b + 1) for m in (0, 15, 30)):
            assert rules.known(json.loads(json.dumps({"kind": kind, "at": at}))) == {"kind": kind, "at": at}
    for n in (1, 2, 3, 12, 24, 48, 24 * 7):
        assert rules.known(json.loads(json.dumps({"kind": "lead", "n": n}))) == {"kind": "lead", "n": n}


@pytest.mark.parametrize("how", ["yes", "edit"])
def test_what_is_already_written_down_is_not_written_twice(lh, env, how):
    """问了以后、答以前，他自己在文件里写下了一字不差的一句：答“是”、改成这一句，指到在用的那一条，文件里不多一行，不另写决定。
    那一条去掉了再答：记新的一条（下一次问）。差一个字的不算一样。"""
    c, line = lh.client(), "「周报写完了吗」的事不用跟进"
    day = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0)
    file = Path(lh.settings.habits)

    def asked_about(what: str, at: datetime) -> dict:
        """他取消了一条跟进、说了原因：心跳问他“以后都这样吗：「what」的事不用跟进”。"""
        cancelled(lh, c, uid(), what, "我自己记着")
        lh.local.answers[LEARN] = sees()
        lh.beat(at)
        return next(x for x in learns(env) if x["line"] == f"「{what}」的事不用跟进")

    def reply(ln: dict, text: str) -> dict:
        return c.learn(ln["learn_id"], **({"answer": "yes"} if how == "yes" else {"answer": "edit", "line": text}))
    one = asked_about("周报写完了吗", day)
    file.write_text(f"- {line}\n- {line}了\n")
    got = reply(one, line)
    assert (got["status"], got["habit_id"], got["line"]) == ({"yes": "yes", "edit": "edited"}[how], "h1", line)
    assert reply(one, line) == got                                        # 再点一次：原样
    assert [(e["id"], e["line"], e["origin"]["by"]) for e in heads(env).values()] == [("h1", line, "written"), ("h2", f"{line}了", "written")]
    assert file.read_text().count(f"- {line} ^") == 1
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'remember'") == 0
    # 在用的才算：去掉了的那一条不自己回来，答“是”记新的一条
    two = asked_about("合同寄了吗", day + timedelta(minutes=30))
    file.write_text(file.read_text() + "- 「合同寄了吗」的事不用跟进\n")
    lh.app.sync_memory()
    file.write_text(re.sub(r"- 「合同寄了吗」的事不用跟进 \^h3\n", "", file.read_text()))
    assert reply(two, "「合同寄了吗」的事不用跟进")["habit_id"] == "h4"
    assert [(i, heads(env)[i]["status"]) for i in ("h3", "h4")] == [("h3", "removed"), ("h4", "active")]


def test_learn_respects_the_daily_count(lh, env):
    """问的消息和跟进、清单的消息合起来每天最多 3 条：满了留到第二天。"""
    c = lh.client()
    day = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
    for i in range(3):
        inferred(env, f"第 {i} 件事", day - timedelta(minutes=10 + i))
    moved(lh, env, c, "交房租", 1)
    moved(lh, env, c, "交水费", 1)
    lh.beat(day)
    assert len(proactive(env, "followup")) == 3 and proactive(env, "learn") == []
    assert [x["status"] for x in learns(env)] == ["pending"]
    lh.beat(day + timedelta(days=1))
    assert [x["status"] for x in learns(env)] == ["asked"]


# ───────────── C：习惯管程序的默认值 ─────────────

def test_habits_govern_the_default_clock(lh, env):
    """“没说几点的提醒定在 8 点”的习惯（亲手写的，填值时认出 rule）：没说几点的提醒定在 8:00，时间那条决定的依据是 habit、
    指到它；习惯删了：回到 9:00，依据 self。说出来的习惯“记下了”那一行写它管到了什么；两条定同一样，新的换掉旧的。"""
    c = lh.client()
    hfile = Path(lh.settings.habits)
    hfile.write_text("- 没说几点的提醒都定在早上 8 点\n")
    lh.local.answers[FILL] = fill_rules({"没说几点的提醒都定在早上 8 点": {"kind": "time", "at": "08:00", "start": None,
                                                                    "end": None, "n": None}})
    read(lh)
    conv = uid()
    rid = remind(lh, c, conv, "明天提醒我交房租", "交房租", "明天")
    assert heads(env)["h1"]["rule"] == {"kind": "time", "at": "08:00"}
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone().strftime("%H:%M") == "08:00"
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "habit" and {"kind": "chat.habit", "id": "h1"} in [{k: r[k] for k in ("kind", "id")} for r in t["refs"]]
    assert "按你的习惯「没说几点的提醒都定在早上 8 点」定了 08:00" in t["why"]
    assert [h["rule"] for h in env.r.get("/v1/memory/habits")["habits"]] == ["以后没说几点的提醒定在 8:00"]
    hfile.write_text(re.sub(r"(?m)^- .*\n", "", hfile.read_text()))            # 每一行都删了，版次那一行留着
    rid2 = remind(lh, c, conv, "后天提醒我交水费", "交水费", "后天")
    assert datetime.fromtimestamp(head(env, rid2)["due_ms"] / 1000).astimezone().strftime("%H:%M") == "09:00"
    (t2,) = [d for d in c.decisions(reminder_id=rid2)["decisions"] if d["point"] == "time"]
    assert (t2["basis"], t2["why"]) == ("self", "你说“后天”，没说几点，我定了上午 9:00")
    # 说出来的：“记下了”写管到了什么；再说一条定同一样的，旧的被换掉
    seven = {"kind": "time", "at": "07:00", "start": None, "end": None, "n": None}
    say(lh, c, "以后没说几点的提醒都定在 7 点", [{**habit("没说几点的提醒都定在 7 点"), "rule": seven}], conv)
    assert found(cloud_user(lh), "记下了（你的习惯）：没说几点的提醒都定在 7 点（以后没说几点的提醒定在 7:00）")
    six = {**seven, "at": "06:30"}
    say(lh, c, "算了，以后没说几点的都定在六点半", [{**habit("没说几点的提醒定在六点半"), "rule": six}], conv)
    h = heads(env)
    assert (h["h2"]["status"], h["h2"]["replaced_by"], h["h3"]["status"]) == ("replaced", "h3", "active")
    rid3 = remind(lh, c, conv, "大后天提醒我交电费", "交电费", "大后天")
    assert datetime.fromtimestamp(head(env, rid3)["due_ms"] / 1000).astimezone().strftime("%H:%M") == "06:30"


def test_deadline_reminders_and_the_lead_habit(lh, env):
    """说的是截止（明天下午五点前）：提前 1 小时，时间那条决定依据 self、写出截止读成了几点；有“截止的事提前两小时”的习惯（填值时认出
    rule lead）：提前 2 小时，依据 habit、指到它。没有「前」字、模型说是截止的（最晚明天下午五点）一样；只说哪天的写到日子，
    只说时段的写明取了开始的时刻。"""
    c = lh.client()
    conv = uid()
    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
    cut = when.day_time(tomorrow, datetime.now())
    rid = remind(lh, c, conv, "明天下午五点前把发票交了", "交发票", "明天下午五点前")
    due = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
    assert (due.date() - datetime.now().astimezone().date()).days == 1 and due.strftime("%H:%M") == "16:00"
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert (t["basis"], t["why"]) == ("self", f"你说“明天下午五点前”，截止是 {cut}，我定在提前 1 小时")
    rid = remind(lh, c, conv, "最晚明天下午五点把合同寄出去，提醒我", "寄合同", "明天下午五点", deadline=True)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone() == tomorrow - timedelta(hours=1)
    assert head(env, rid)["how"]["deadline_by"] == "最晚" and head(env, rid)["how"]["whole"] == "最晚明天下午五点"
    rid = remind(lh, c, conv, "后天之前把房租交了，提醒我", "交房租", "后天之前")
    day = tomorrow + timedelta(days=1)
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["why"] == (f"你说“后天之前”，截止是 {when.day_name(day, datetime.now())}，"
                        "我定在前一天；没说几点，我定了上午 9:00")
    rid = remind(lh, c, conv, "明天晚上前把衣服收了，提醒我", "收衣服", "明天晚上前")
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "self" and t["why"] == (f"你说“明天晚上前”，截止是 {when.day_time(tomorrow.replace(hour=18), datetime.now())}"
                                                 "（只说了时段，取开始的时刻），我定在提前 1 小时")
    rid = remind(lh, c, conv, "下周之内把发票寄出去，提醒我", "寄发票", "下周之内", deadline=True)
    sunday = (datetime.now().astimezone() + timedelta(days=13 - datetime.now().astimezone().weekday())).date()
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "self" and t["why"] == (f"你说“下周之内”，截止是 {when.day_name(sunday, datetime.now())}"
                                                 "（说的是一段日子，取最后一天），我定在前一天；没说几点，我定了上午 9:00")
    rid = remind(lh, c, conv, "三天之内把合同签了，提醒我", "签合同", "三天之内", deadline=True)
    end = (datetime.now().astimezone() + timedelta(days=3)).date()
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["why"] == (f"你说“三天之内”，截止是 {when.day_name(end, datetime.now())}"
                        "（从现在算），我定在前一天；没说几点，我定了上午 9:00")
    rid = remind(lh, c, conv, "每周五下午三点前交周报，提醒我", "交周报", "下午三点前", repeat="每周五")
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["chose"].startswith("定成每周五 14:00，下一次") and t["why"] == "你说“每周五下午三点前”，截止是每周五 15:00，我定在提前 1 小时"
    Path(lh.settings.habits).write_text("- 截止的事提前两小时提醒我\n")
    lh.local.answers[FILL] = fill_rules({"截止的事提前两小时提醒我": {"kind": "lead", "at": None, "start": None, "end": None,
                                                                 "n": 2}})
    read(lh)
    rid2 = remind(lh, c, conv, "明天下午五点前给王医生回电话", "给王医生回电话", "明天下午五点前")
    assert heads(env)["h1"]["rule"] == {"kind": "lead", "n": 2}
    due = datetime.fromtimestamp(head(env, rid2)["due_ms"] / 1000).astimezone()
    assert due.strftime("%H:%M") == "15:00"
    (t,) = [d for d in c.decisions(reminder_id=rid2)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "habit" and {"kind": "chat.habit", "id": "h1"} in [{k: r[k] for k in ("kind", "id")} for r in t["refs"]]
    assert t["why"] == f"你说“明天下午五点前”，截止是 {cut}，按你的习惯「截止的事提前两小时提醒我」提前 2 小时"
    assert [h["rule"] for h in env.r.get("/v1/memory/habits")["habits"]] == ["以后有截止的事提前 2 小时提醒你"]


def test_habits_govern_the_window_and_the_daily_count(lh, env):
    """主动消息的时段、每天几条：有习惯照习惯（压住的决定依据 habit、指到它），没有照默认（依据 self）。"""
    c = lh.client()
    hfile = Path(lh.settings.habits)
    hours = {"kind": "hours", "at": None, "start": 8, "end": 22, "n": None}
    once = {"kind": "daily", "at": None, "start": None, "end": None, "n": 1}
    lh.local.answers[FILL] = fill_rules({"只在 8 到 22 点找我": hours, "每天最多找我一次": once})
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "那件事怎么样了？", "alert": "那件事"}
    day = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    inferred(env, "面试怎么样了", day.replace(hour=21, minute=10))
    lh.beat(day.replace(hour=21, minute=30))                 # 默认 9–21 点：不干活
    assert proactive(env, "followup") == []
    hfile.write_text("- 只在 8 到 22 点找我\n")
    lh.beat(day.replace(hour=21, minute=30))
    assert len(proactive(env, "followup")) == 1
    beat = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.beat' ORDER BY seq DESC LIMIT 1")
    assert beat["limits"] == {"hours": [8, 22], "hours_habit": "h1", "daily": 3, "daily_habit": None}
    # 22:10 到点：等到第二天 8:00 才说，压住的那条依据是习惯
    late = inferred(env, "体检怎么样了", day.replace(hour=22, minute=10))
    lh.beat((day + timedelta(days=1)).replace(hour=8))
    (w,) = [d for d in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.decision'")
            if d["point"] == "held" and d["reminder_id"] == late]
    assert (w["basis"], w["detail"]["hours"]) == ("habit", [8, 22])
    assert w["why"].endswith("22:10 就该说，按你的习惯「只在 8 到 22 点找我」")
    # 每天一条：第二条压住，依据是习惯；习惯删了：回到 3 条、依据 self
    hfile.write_text(hfile.read_text() + "- 每天最多找我一次\n")
    d3 = day + timedelta(days=3)
    a, b = inferred(env, "第一件", d3.replace(hour=9)), inferred(env, "第二件", d3.replace(hour=9, minute=5))
    lh.beat(d3.replace(hour=10))
    sent = {m["reminder_id"] for m in proactive(env, "followup")}
    assert a in sent and b not in sent
    (q,) = [d for d in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.decision'")
            if d["point"] == "held" and d["reminder_id"] == b]
    assert q["basis"] == "habit" and q["why"].endswith("今天已经说满 1 条，按你的习惯「每天最多找我一次」")
    hfile.write_text(re.sub(r"(?m)^- .*\n", "", hfile.read_text()))            # 每一行都删了，版次那一行留着
    lh.beat(d3.replace(hour=10, minute=30))
    assert b in {m["reminder_id"] for m in proactive(env, "followup")}


# ───────────── D：每周的数 ─────────────

@pytest.mark.weekly
def test_weekly_number(lh, env):
    """上周它自己定了几处（分开数）、你改了几处，这一周第一次心跳发在“秘书”对话里（不一定是星期一）；只发一次；都是 0 不发。
    “它替你定的”那一页最上面是这一周到现在的两个数。"""
    c = lh.client()
    today = datetime.now().astimezone()
    monday = decisions.week_start(today) + timedelta(days=21, hours=9)     # 三周后的星期一：上周、上上周都在这一周以后，和这一周的数分开
    last = monday - timedelta(days=7)
    t = ledger.ms(last + timedelta(days=1, hours=3))
    recs = [decisions.record(p, "x", basis, "y", by="code", conversation_id=INBOX, t_ms=t) for p, basis in (
        ("heard", "self"), ("heard", "self"), ("followup", "self"), ("time", "self"), ("held", "self"), ("closed", "found"),
        ("told", "found"), ("remind", "said"), ("time", "said"), ("time", "habit"))]
    recs.append(decisions.record("time", "x", "self", "y", by="code", conversation_id=INBOX,
                                 t_ms=ledger.ms(last - timedelta(days=1))))   # 上上周：不算
    recs.append(ledger.record(CORRECTION, "k1", {"correction_id": "k1", "decision_id": None, "counts": True, "status": "done", "basis": "self",
                                                 "created_ms": t, "action": "cancel", "point": None, "reason": None}, t))
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, recs, 1 << 20)
    lh.beat(monday + timedelta(days=2))                       # 星期一、二没开机：星期三开机，照发上周的
    (m,) = proactive(env, "weekly")
    assert m["text"] == (f"上周（{last.month} 月 {last.day} 日–{(last + timedelta(days=6)).month} 月 "
                         f"{(last + timedelta(days=6)).day} 日）我自己定了 7 处（听出来的提醒 2、跟进 1、自己定的时间 1、"
                         "压住没说 1、悄悄标完成 1、看清单后告诉你的 1），你改了 1 处。每一处在“它替你定的”里能看到。")
    lh.beat(monday + timedelta(days=2, minutes=30))
    lh.beat(monday + timedelta(days=4))
    assert len(proactive(env, "weekly")) == 1
    lh.beat(monday + timedelta(days=7))                       # 这一周什么都没定：不发，只留底
    assert len(proactive(env, "weekly")) == 1
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.weekly'") == 2
    # 这一周的两个数（钟拨回现在，不然这句话成了三周前说的）
    lh.now = None
    rid = remind(lh, c, uid(), "明天提醒我交房租", "交房租", "明天")
    c.reminder(rid, status="cancelled")
    wk = c.decisions()["week"]
    assert wk["mine"]["time"] == 1 and wk["mine_total"] == 1 and wk["corrected"] == 0
    assert wk["from_ms"] == ledger.ms(decisions.week_start(datetime.now().astimezone()))


# ───────────── E：取消了的跟进不再建 ─────────────

def test_cancelled_followup_is_not_made_again(lh, env):
    """找跟进的提示词不带取消了的（有没有取消过都一字不差）；找出了跟进、又有取消了的：另问一次哪几条是同一件事，是的不建，
    不是的照建；一字不差的程序直接不建。"""
    c = lh.client()
    conv = uid()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["加油。"])
    follow(c.send(conv, uid(), "明天面试"))
    rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    first = lh.local.asked(INFERRED)[-1]
    assert "他取消了" not in first and first == followups.INFER.format(
        now=first.split("现在是 ", 1)[1].split("（他那边的时间）", 1)[0], history="", text="明天面试", active="（没有）",
        buckets="、".join(when.BUCKETS))
    assert lh.local.asked(SAME) == []                          # 还没有取消过的：不问
    c.reminder(rid, status="cancelled")
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试结果出来了吗", "when": "后天上午"},
                                                {"what": "体检报告拿到没有", "when": "三天后"}]}
    lh.local.answers[SAME] = {"same": ["n1"]}
    lh.cloud.answers.append(["好。"])
    follow(c.send(conv, uid(), "后天还有一轮面试，下午去体检"))
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") == 2)
    p = lh.local.asked(INFERRED)[-1]
    assert p == followups.INFER.format(                       # 有取消过的，找跟进的提示词也一字不差
        now=p.split("现在是 ", 1)[1].split("（他那边的时间）", 1)[0], history="这个对话里他前面说过的：\n<<<\n- 明天面试\n>>>\n",
        text="后天还有一轮面试，下午去体检", active="（没有）", buckets="、".join(when.BUCKETS))
    s = lh.local.asked(SAME)[-1]
    assert "<<<\n- 面试怎么样了\n>>>" in s and "n1：面试结果出来了吗\nn2：体检报告拿到没有" in s
    assert [r["text"] for r in reminders(env) if r["origin"] == "inferred" and r["status"] == "active"] == ["体检报告拿到没有"]
    rec = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.inferred' ORDER BY seq DESC LIMIT 1")
    assert rec["prompt"] == "inferred-6+same3" and rec["same"]["dropped"] == ["面试结果出来了吗"]
    assert [f["what"] for f in rec["found"]] == ["面试结果出来了吗", "体检报告拿到没有"]
    # 一字不差的：程序不建（模型说不是同一件事也一样）
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.local.answers[SAME] = {"same": []}
    lh.cloud.answers.append(["好。"])
    follow(c.send(conv, uid(), "下周还有一轮面试"))
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") == 3)
    assert lh.scalar("SELECT count(*) FROM chat_reminders WHERE origin = 'inferred' AND status = 'active'") == 1


def test_without_habit_rules_or_cancellations_prompts_are_unchanged():
    """没有习惯、没有取消过的：找跟进、口述备忘找跟进用原来的提示词；没说几点照旧 9 点；填关于你的值用原来的。"""
    now = datetime(2026, 12, 9, 14, 20).astimezone()
    assert memos.infer_prompt(now, "明天面试", "（没有）", None) == memos.MEMO_INFER.format(
        now=when.day_time(now), history="", text="明天面试", active="（没有）", buckets="、".join(when.BUCKETS), names="")
    assert "取消" not in followups.INFER + followups.INFER_H + memos.MEMO_INFER + memos.MEMO_INFER_H
    assert followups.check_same({"same": ["n2"]}, 2) == {1}
    with pytest.raises(Exception):
        followups.check_same({"same": ["n3"]}, 2)
    w = when.parse("明天", now)
    assert w.due.hour == 9 and "habit" not in w.how and w.how["rule"] == "只说了哪天：取上午 9 点"
    assert followups.version("inferred-2", []) == "inferred-2"


# ───────────── 又说一遍、8090 读回、删除 ─────────────

def test_repeat_adds_a_version_and_erasing_either_conversation_keeps_the_other(lh, env):
    """在 A 说了、又在 B 说了一遍：加一版，来源是 B 那句。删 A：还剩 B 的；删 B：回到 A 的。"""
    c = lh.client()
    a, _ = say(lh, c, "我妈叫王芳", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))])
    b, _ = say(lh, c, "我妈叫王芳，记一下", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))])
    x, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    y, _ = say(lh, c, "我花生过敏", [fact("对花生过敏", "健康", same="f2")])
    assert heads(env)["f1"]["origin"]["conversation_id"] == b
    for scope in (erase.Scope(conversation=a), erase.Scope(conversation=y)):
        erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["origin"]["conversation_id"]) == ("active", b)
    assert (h["f2"]["status"], h["f2"]["origin"]["conversation_id"]) == ("active", x)
    about = Path(lh.settings.about_me).read_text()
    assert "- 妈妈叫王芳 ^f1" in about and "- 对花生过敏 ^f2" in about


def test_8090_reads_the_files_back_before_using_memory(lh, env, tmp_path):
    """8090 的问答（/v1/gateway/ask）和两个读接口：用记忆以前读回两个文件（同一个函数、同一把锁）。"""
    Path(lh.settings.habits).write_text("- 回答都简短一点\n")
    habits = env.r.get("/v1/memory/habits")["habits"]
    assert [(h["id"], h["line"], h["origin"], h["values_filled"]) for h in habits] == [("h1", "回答都简短一点", "你亲手写的", False)]
    Path(lh.settings.about_me).write_text("- 住在曼城\n")
    assert [f["line"] for f in env.r.get("/v1/memory/facts")["facts"]] == ["住在曼城"]
    Path(lh.settings.about_me).write_text("- 住在曼城 ^f1\n- 对花生过敏\n")
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "你好", "entities": []}
    cloud.answers.append(["好的。"])
    evs = gw_ask(env, chat(env), "你好")
    assert evs[-1]["type"] == "done"
    f2 = env.scalar("SELECT seq FROM records WHERE kind = 'chat.fact' AND ext_id = 'f2'")
    turn = env.scalar("SELECT min(seq) FROM records WHERE kind = 'gateway.turn'")
    assert f2 and f2 < turn                                   # 读回在这一轮开始以前


def test_erase_takes_corrections_and_learns_and_says_where_an_entry_was_said(lh, env):
    """删对话：在那里改的、挂在那里决定上的更正一起删，问“以后都这样吗”的那次和消息也删（学来的习惯留着）；同步里列出来。
    删一条记住的事：预演说它是在哪个对话哪一轮说的、那句话不跟着删、要一起删用哪个命令。"""
    c = lh.client()
    conv = uid()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["加油。"])
    follow(c.send(conv, uid(), "明天面试"))
    fid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    lh.local.answers[INFERRED] = {"followups": []}
    talk(lh, c, conv, "这个别跟进了，面试的事我自己有数",
         [{"target": "r1", "action": "cancel", "when": None, "reason": "面试的事我自己有数"}])
    (k,) = corrs(env)
    assert (k["point"], k["counts"]) == ("followup", True)
    lh.local.answers[LEARN] = sees("面试")
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0) + timedelta(days=1))
    (ln,) = learns(env)
    (asked,) = proactive(env, "learn")
    assert asked["text"].startswith("你取消了“面试怎么样了”的跟进，说“面试的事我自己有数”。以后都这样吗：")
    c.learn(ln["learn_id"], answer="yes")
    env.project()
    quoted = "SELECT count(*) FROM {} WHERE {} LIKE '%%我自己有数%%'"
    assert env.scalar(quoted.format("search_docs", "body")) > 0
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, erase.Scope(conversation=conv), env.ctx.blobs))
    assert rep["records"]["chat.correction"] == 1 and rep["records"]["chat.learn"] == 1 and rep["records"]["audit.learn"] == 1
    assert rep["learned"] == ["h1"]
    assert "从这段对话里的改动学来的习惯 1 条（h1），不跟着删；要删：local-helper erase memory 编号" in erase.text(rep)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None,
                  memory_files=lh.app.memory_files())
    assert corrs(env) == [] and learns(env) == []
    # 引的原话（消息、问的那次、更正、那一轮）都清掉了：总账里、全文检索里都没有
    assert env.scalar(quoted.format("records", "erased_by IS NULL AND payload::text")) == 0
    assert env.scalar(quoted.format("search_docs", "body")) == 0
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL"
                     " AND payload->>'reason' = 'learn'") == 0
    assert heads(env)["h1"]["status"] == "active"
    (gone,) = [i["erased"] for i in c.sync(cursor)["items"] if i["type"] == "erased"]
    assert gone["corrections"] == [k["correction_id"]] and gone["learns"] == [ln["learn_id"]]
    assert ln["message_id"] in gone["messages"]
    # 删一条记住的事：说清那句话在哪
    conv2, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, erase.Scope(memory="f1"), env.ctx.blobs))
    assert rep["said"] == [{"conversation_id": conv2, "turn": 1}] and "learned" not in rep
    assert (f"你说它的那句话还留在对话 {conv2} 第 1 轮里（不跟着删）；要连那句话一起删：local-helper erase conversation "
            f"--id {conv2}（整个对话）") in erase.text(rep)
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, erase.Scope(conversation=conv2), env.ctx.blobs))
    assert rep["learned"] == [] and "学来的习惯" not in erase.text(rep)


@pytest.mark.parametrize("kind,at", [("morning", "10:00"), ("time", "08:00"), ("afternoon", "16:00"), ("time", "06:30"), ("evening", "21:00")])
def test_a_habit_keeps_the_selected_clock(kind, at):
    assert rules.check({**rules.NONE, "kind": kind, "at": at}) == {"kind": kind, "at": at}
    assert rules.check({**rules.NONE, "kind": kind, "at": at, "start": 8}) is None


def test_the_deadline_line_the_program_writes_is_read_as_a_rule():
    """程序写的那一句（「有截止的事提前 3 小时提醒」），认得出是提前多久；几天、几小时都一样。不然他答了「是」，截止的事照旧按默认的提醒。"""
    for line, n in (("有截止的事提前 3 小时提醒", 3), ("有截止的事提前 1 小时提醒", 1), ("有截止的事提前两天提醒", 48), ("有截止的事提前 5 天提醒", 120)):
        assert rules.check({"kind": "lead", "n": n}) == {"kind": "lead", "n": n}, line


@pytest.mark.parametrize("line, start, end, want", [
    ("只在晚上十点到凌晨两点找我", 22, 2, "晚上"), ("晚上十点到早上六点可以找我", 22, 6, "晚上"), ("主动找我只在九点到二十一点", 9, 21, "白天"),
    ("晚上 10 点到早上 8 点别找我", 8, 22, "白天"), ("早上八点以前、晚上十点以后别给我发消息", 8, 22, "白天"),
    ("晚上 8 点到 12 点找我", 20, 24, "晚上"),
    ("无效", 26, 22, None), ("无效", 20, -1, None), ("无效", 20, 20, None),
])
def test_hours_may_cross_midnight_but_never_flip(line, start, end, want):
    got = rules.check({"kind": "hours", "at": None, "start": start, "end": end, "n": None})
    assert got == (want and {"kind": "hours", "start": start, "end": end})
    if want:
        assert [rules.within((start, end), h) for h in (23, 12)] == [want == "晚上", want == "白天"]


@pytest.mark.parametrize("line, want", [
    ("九点以后别找我", {"end": 21}), ("晚上九点以后别找我", {"end": 21}), ("21点以后不要找我", {"end": 21}), ("九点半以后别吵我", {"end": 21}), ("晚上十二点以后别找我", {"end": 24}), ("别在晚上十点以后找我", {"end": 22}),
    ("下午三点以后别找我", {"end": 15}), ("早上八点以前别找我", {"start": 8}), ("八点前别打扰我", {"start": 8}), ("早上八点半以前别找我", {"start": 9}), ("以后都十点以后再找我", {"start": 10}), ("早上八点以后可以找我", {"start": 8}), ("十点以后才能找我", {"start": 10}),
    ("只在晚上九点以前找我", {"end": 21}), ("主动消息晚上十点以后别发", {"end": 22}),
    ("周末九点以后别找我", {"end": 21, "on": {"days": [5, 6]}}),
    # 说不清是哪个钟点、加了别的条件、只说那一天、在问：不认
    *((x, None) for x in ("十二点以后别找我", "三点以后别找我", "凌晨一点以后别找我", "早上九点以后别找我", "晚上九点以前别找我", "七点以后找我", "九点以后可以找我了", "十点以后找我", "晚上九点以后可以找我了", "晚上九点以前找我", "今晚九点以后别找我",
                          "要是下雨九点以后别找我", "九点以后别找我了吗", "他说九点以后别找他", "九点以后别找我也行"))])
def test_only_one_side_of_the_hours_is_said(line, want):
    """只说了一头的：只记那一头。没说上午下午的照平常的意思（九点以后别找，是晚上）；说不清的不认。"""
    raw = {"kind": "hours", **want} if want else rules.NONE
    assert rules.check(raw) == (want and {"kind": "hours", **want})


def test_one_side_is_filled_from_the_window_in_force():
    """只说了一头的，另一头照默认的；说全了两头的一条还在用的，取严的。两头都不许了，哪个钟点都不行。"""
    def hours(*said: dict) -> tuple[int, int]:
        return rules.window([{"id": f"h{n}", "line": "", "rule": {"kind": "hours", **x}} for n, x in enumerate(said, 1)], (9, 21), datetime(2026, 12, 9).date())[0]
    whole = {"start": 8, "end": 22}
    for said, want in (([{"end": 21}], (9, 21)), ([{"end": 23}], (9, 23)), ([{"start": 8}], (8, 21)), ([{"start": 8}, {"end": 22}], (8, 22)), ([whole, {"end": 21}], (8, 21)), ([{"end": 21}, whole], (8, 21)),
                       ([whole, {"end": 23}], (8, 22)), ([{"start": 22, "end": 2}, {"end": 21}], (0, 2)), ([{"start": 14, "end": 22}, {"end": 12}], (0, 0)), ([{"start": 12}, {"end": 12}], (0, 0))):
        assert hours(*said) == want, said
    assert not any(rules.within((12, 12), h) for h in range(24))


def test_hours_across_midnight_let_the_heartbeat_through():
    day = datetime(2027, 3, 3, 0, 30).astimezone()
    assert [heartbeat.in_window((22, 2), day.replace(hour=h)) for h in (0, 1, 2, 12, 21, 22, 23)] == [True, True, False, False, False, True, True]
    assert rules.describe({"kind": "hours", "start": 22, "end": 2}) == "以后只在 22 点到第二天 2 点主动找你"
    lead = {"kind": "lead", "at": None, "start": None, "end": None}
    for n in (2, 24, 48):
        assert rules.check({**lead, "n": n}) == {"kind": "lead", "n": n}
    for n in (0, -1, 24 * 31 + 1):
        assert rules.check({**lead, "n": n}) is None
    fu = {**rules.NONE, "kind": "followup"}
    for part, code in rules.PART.items():
        assert rules.check({**fu, "part": part}) == {"kind": "followup", "part": code}
        assert rules.check({**fu, "at": "20:00", "part": part}) is None
    for at in ("20:00", "08:00", "15:30"):
        assert rules.check({**fu, "at": at}) == {"kind": "followup", "at": at}
    assert rules.check(fu) is None
    assert rules.describe({"kind": "followup", "part": "evening"}) == "以后跟进的事放在晚上问你"
    assert rules.describe({"kind": "followup", "at": "20:00"}) == "以后跟进的事定在 20:00 问你"


def test_followup_time_from_the_habit():
    """跟进什么时候问（rules.Ways.followup、when.bucket）：先照模型挑的档算，再取不早于它的第一个习惯钟点；时段照“只说了上午 /
    下午 / 晚上的提醒定在几点”的习惯，没有就 9、15、20 点。没有这条习惯：和原来一样。"""
    zone = when.zone("Europe/London")
    now = datetime(2026, 12, 9, 14, 20, tzinfo=zone)
    def h(i, rule):
        return {"id": i, "kind": "chat.habit", "line": f"习惯{i}", "rule": rule}
    def asks(*hs):
        a, b, way, part = rules.clocks(list(hs)).followup(now.date())
        return (a, b, way.habit and way.habit["id"], part and part.habit and part.habit["id"])
    morning, evening = h("h1", {"kind": "followup", "part": "morning"}), h("h1", {"kind": "followup", "part": "evening"})
    assert asks() == asks(h("h2", {"kind": "time", "at": "08:00"})) == (None, None, None, None)
    assert asks(morning) == (9, 0, "h1", None) and asks(evening) == (20, 0, "h1", None)
    late = h("h2", {"kind": "evening", "at": "21:30"})
    assert asks(evening, late) == (21, 30, "h1", "h2") and asks(h("h1", {"kind": "followup", "at": "10:15"})) == (10, 15, "h1", None)
    def due(name, *hs):
        return f"{when.bucket(name, now, rules.clocks(list(hs))).due:%m-%d %H:%M}"
    assert due("明天晚上", morning) == "12-11 09:00"          # 不往前挪：明天晚上之后的第一个上午 9 点
    assert due("明天上午", morning) == "12-10 09:00"          # 已经在钟点上：不动
    assert due("今晚", morning) == "12-10 09:00"
    assert due("明天上午", evening) == "12-10 20:00" and due("一周后", evening) == "12-16 20:00"
    assert due("明天上午", evening, late) == "12-10 21:30"
    w = when.bucket("明天晚上", now, rules.clocks([morning]))
    assert w.how == {"said": "明天晚上", "rule": "明天晚上：1 天后 20 点；按你的习惯取不早于它的第一个 09:00", "filled": [],
                     "bucket_due": "2026-12-10T20:00:00+00:00", "followup_habit": {"id": "h1"}}
    assert when.bucket("明天晚上", now, None).how == {"said": "明天晚上", "rule": "明天晚上：1 天后 20 点", "filled": []}
    p = {"reminder_id": "r1", "conversation_id": "c1", "turn": 1, "text": "面试怎么样了", "due_ms": ledger.ms(w.due),
         "tz": "Europe/London", "origin": "inferred", "when": "明天晚上", "how": w.how, "repeat": None, "model": "m",
         "prompt": "inferred-4", "created_ms": ledger.ms(now)}
    _, t = decisions.of_reminder(p, message_id="m1", said_ms=ledger.ms(now), habit=morning, habits=[morning])
    t = t["payload"]
    assert (t["chose"], t["basis"]) == ("定在 12 月 11 日（星期五）09:00", "habit")
    assert t["why"] == "你没说什么时候问，我挑了“明天晚上”（12 月 10 日（星期四）20:00）；按你的习惯「习惯h1」定在 12 月 11 日（星期五）09:00"
    assert [r["id"] for r in t["refs"]][1:] == ["h1"]                    # 模型也说照它办的：不再指一遍
    w2 = when.bucket("明天上午", now, rules.clocks([evening, late]))
    _, t2 = decisions.of_reminder({**p, "due_ms": ledger.ms(w2.due), "when": "明天上午", "how": w2.how},
                                  message_id="m1", said_ms=ledger.ms(now), habits=[evening, late])
    assert t2["payload"]["why"].endswith("按你的习惯「习惯h1」定在 12 月 10 日（星期四）21:30（这个时段按你的习惯「习惯h2」是 21:30）")
    assert [r["id"] for r in t2["payload"]["refs"]][1:] == ["h1", "h2"]
    w3 = when.bucket("明天上午", now)
    _, t3 = decisions.of_reminder({**p, "due_ms": ledger.ms(w3.due), "when": "明天上午", "how": w3.how},
                                  message_id="m1", said_ms=ledger.ms(now))
    assert (t3["payload"]["basis"], t3["payload"]["why"]) == ("self", "你没说什么时候问，我挑了“明天上午”")


def test_followup_habit_in_chat_and_in_a_memo(lh, env):
    """对话里、口述备忘里推断的跟进都照“跟进什么时候问”的习惯：时刻落在习惯的钟点上，时间那条决定依据 habit、指到它。
    程序照办的习惯不进本地模型的提示词（memory.for_model）：在用的全是这种，提示词、留底的版本和没有习惯时一字不差；
    发给云端的那一段照样带上。"""
    from test_secretary import MEMO
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    c = lh.client()
    Path(lh.settings.habits).write_text("- 跟进的事都放在晚上问\n")
    lh.local.answers[FILL] = fill_rules({"跟进的事都放在晚上问": {**rules.NONE, "kind": "followup", "part": "晚上"}})
    read(lh)
    conv = uid()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["加油。"])
    t0 = datetime.now().astimezone()
    follow(c.send(conv, uid(), "明天面试，记得提醒我"))         # 带「提醒我」：也摘一次提醒（看它的提示词）
    rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.asked'"))
    assert heads(env)["h1"]["rule"] == {"kind": "followup", "part": "evening"}
    first = when.bucket("明天上午", t0)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone() == first.due.replace(hour=20)
    (t,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "habit" and {"kind": "chat.habit", "id": "h1"} in [{k: r[k] for k in ("kind", "id")} for r in t["refs"]]
    assert "；按你的习惯「跟进的事都放在晚上问」定在 " in t["why"]
    assert [h["rule"] for h in env.r.get("/v1/memory/habits")["habits"]] == ["以后跟进的事放在晚上问你"]
    for kind, plain in ((ASKED, "你在帮一个人记下他要你到点提醒的事"), (INFERRED, "你在帮一个人留意以后该回头跟进的事")):
        p = lh.local.asked(kind)[-1]
        assert p.startswith(plain) and "他定下的习惯" not in p and "h1" not in p
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.inferred' ORDER BY seq DESC LIMIT 1") \
        == followups.INFER_VERSION
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.asked' ORDER BY seq DESC LIMIT 1") == "asked-7"
    assert found(cloud_user(lh), "他的习惯（他要你照着办的）：", r"\\n- 跟进的事都放在晚上问")
    # 口述备忘
    lh.local.answers[MEMO] = {"reminders": []}
    lh.local.answers[INFERRED] = {"followups": [{"what": "体检报告出来没有", "when": "一周后", "said": "下周一体检"}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["今天开完会了", "下周一体检，要空腹"], t)
    transcribe_all(lh)
    screened(lh, ext)
    mid = lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred' AND text = '体检报告出来没有'")
    said = t + timedelta(seconds=6)
    assert head(env, mid)["due_ms"] == ledger.ms(when.bucket("一周后", said).due.replace(hour=20))
    (t,) = [d for d in c.decisions(reminder_id=mid)["decisions"] if d["point"] == "time"]
    assert t["basis"] == "habit" and "按你的习惯「跟进的事都放在晚上问」" in t["why"]
    assert all("他定下的习惯" not in p for p in lh.local.asked(MEMO) + lh.local.asked(INFERRED))
    assert lh.scalar("SELECT payload->'prompts' FROM records WHERE kind = 'audit.memo' ORDER BY seq DESC LIMIT 1") == [
        memos.PROMPT_VERSION, memos.MEMO_INFER_VERSION]
    # 再加一条程序不管的习惯：只带它，编号照旧
    Path(lh.settings.habits).write_text("- 跟进的事都放在晚上问 ^h1\n- 跟我说话都用英文\n")
    lh.local.answers[INFERRED] = {"followups": []}
    lh.cloud.answers.append(["OK."])
    follow(c.send(conv, uid(), "下周二面试"))
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") == 2)
    p = lh.local.asked(INFERRED)[-1]
    assert "他定下的习惯" in p and "：跟我说话都用英文" in p and "跟进的事都放在晚上问" not in p
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.inferred' ORDER BY seq DESC LIMIT 1") \
        == followups.INFER_VERSION + "+" + memory.HABITS_VERSION


def test_correct_prompt_and_checks(lh, env):
    """由签名请求限制可改对象，模型取得当前编号和版本，执行层保留原决定。"""
    from test_secretary_again import put

    rid, _ = put(lh, env, "交房租", repeat=None)
    mid, text = uid(), "房东那条换成买牛奶"
    pages = []

    def choose(prompt):
        data = json.loads(prompt.splitlines()[-1])["input"]
        assert data["user"] == text and data["source"] == mid and data["permissions"]["targets"] == [rid]
        if "page" not in data:
            return dict(actions=[], question=None, read=dict(resource="reminders", ids=[rid]))
        item, = data["page"]["items"]
        assert item["id"] == rid and item["text"] == "交房租"
        pages.append(item)
        return dict(actions=[dict(tool="rename", target=rid, version=item["version"], text=" 买牛奶 ")], question=None)

    lh.local.plan = choose
    scope = dict(tools=["rename"], targets=[rid], local_only=True)
    assert follow(lh.client().send(uid(), mid, text, scope=scope))["end"]["type"] == "done"
    assert head(env, rid)["text"] == " 买牛奶 " and len(pages) == 1 and not lh.cloud.bodies
    one = dict(tool="rename", target=rid, version=pages[0]["version"], text=" 买牛奶 ")
    batch = LocalBatch.model_validate(dict(actions=[one]))
    assert batch.actions[0].text == " 买牛奶 "
    assert lh.local.moves[-3:] == [call("catalog.read", dict(resource="reminders", ids=[rid])),
                                  apply(dict(actions=[one])), terminal("finish")]
    for bad in ({**one, "tool": "delete"}, {**one, "version": None}, {**one, "once": None}):
        with pytest.raises(ValidationError):
            LocalBatch.model_validate(dict(actions=[bad]))
    assert memory.FILL_HABITS_SCHEMA != memory.FILL_SCHEMA
