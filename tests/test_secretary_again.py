"""同一句话不办两遍、只听懂一半不动手：没答完又重发、点停止、改的时候那条刚变了、反着说、上一轮没说清这一轮补。
真的 uvicorn + 真的数据库；模型、云端是假的，话全是编的。"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from test_secretary import ASKED, CORRECT, Lh, uid
from test_secretary_learn import head
from test_secretary_proactive import outgoing_user as sent, proactive, reminders

from local_helper.secretary import REMINDER, SERVER, consent, ledger, when
from local_helper.secretary.client import follow

RENT = "明天上午九点提醒我交房租"


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.local.remind = True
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


def put(lh, env, text: str = "吃药", hours: int = 3, repeat: str | None = "每天",
        conv: str | None = None) -> tuple[str, datetime]:
    """直接建一条在等的（整点，today + hours 小时）。"""
    now = datetime.now().astimezone(when.zone("Europe/London"))
    due = (now + timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
    w = when.repeating(repeat, f"{due:%H:%M}", None, now) if repeat else when.When(due)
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


# ───────────── 没答完，又发一遍 ─────────────

def test_sent_again_after_a_failed_turn(lh, env, cloud_down):
    """提醒建好了，云端没答出来：告诉他已经建了，不推送。他又发一遍：不再建，备注里写已经有了；再另说一件，照建。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lh.local.answers[ASKED] = items(("交房租", "明天上午九点"))
    cloud_down(True)
    assert follow(c.send(conv, uid(), RENT))["end"]["type"] == "error"
    (m,) = lh.wait(lambda: proactive(env, "made"))
    assert m["conversation_id"] == conv and m["turn"] == 1 and "建了提醒「交房租」" in m["text"] and "不用再说一遍" in m["text"]
    cloud_down(False)
    lh.cloud.answers += [["好"], ["好"]]
    follow(c.send(conv, uid(), RENT + " "))
    assert len(reminders(env)) == 1 and len(lh.local.asked(ASKED)) == 1
    assert "已经有了（上一轮建的），没再建" in outgoing_user(lh)
    follow(c.send(conv, uid(), RENT))                                 # 上一轮答完了，又说一遍：也不会有两条一样的
    assert len(reminders(env)) == 1 and "已经有了，没再建" in outgoing_user(lh)
    assert len(proactive(env, "made")) == 1 and lh.apns.got == []


def test_sent_again_after_it_was_changed_elsewhere(lh, env, cloud_down):
    """没答完的那一轮建的提醒，他在别的对话里改了字、说了别告诉别人；又把原话发一遍：备注里引着的是改过的字，出自那一轮，只在本机答。"""
    c, conv, other = lh.client(), uid(), uid()
    lh.local.answers[ASKED] = items(("交房租", "明天上午九点"))
    cloud_down(True)
    follow(c.send(conv, uid(), RENT))
    cloud_down(False)
    del lh.local.answers[ASKED]
    follow(c.send(other, uid(), "交房租那天去青栎公司谈跳槽，别告诉别人"))
    with env.pool.connection() as conn:
        p = reminders(env)[0]
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, p["reminder_id"], {
            **p, "text": "去青栎公司谈跳槽", "seen": consent.pack(consent.unpack(p["seen"]) | {(other, 1)})}, ledger.now_ms())], 1 << 20)
    env.project()
    n = lh.cloud.calls
    follow(c.send(conv, uid(), RENT))
    with env.pool.connection() as conn:
        got = ledger.turn_head(conn, conv, 2)["payload"]
    assert "已经有了（上一轮建的），没再建" in got["local_note"] and "跳槽" in got["local_note"]
    assert (got["stay"], got["answered_by"], lh.cloud.calls) == ("past", "local", n)


def test_a_change_sent_again_moves_once(lh, env, cloud_down):
    """「晚一个小时」，没答出来，又发一遍：只晚一个小时。"""
    c, conv = lh.client(), uid()
    rid, due = put(lh, env, "交房租", 48, None)
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes({"when": "晚一个小时"})
    cloud_down(True)
    follow(c.send(conv, uid(), "交房租那个晚一个小时"))
    lh.wait(lambda: proactive(env, "made"))
    cloud_down(False)
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "交房租那个晚一个小时"))
    assert head(env, rid)["due_ms"] == ledger.ms(due + timedelta(hours=1))
    assert "刚才已经改了" in outgoing_user(lh) and len(lh.local.asked(CORRECT)) == 1


@pytest.mark.parametrize("step", [ASKED, CORRECT])
def test_stopped_while_it_is_being_worked_out(lh, env, step):
    """问模型的那一会儿点了停止：连接马上断开，什么都不写，模型后来答了也不写。"""
    c, conv, gate, out = lh.client(), uid(), threading.Event(), {}
    rid, due = put(lh, env)
    lh.local.remind, lh.local.correct = step == ASKED, step == CORRECT
    lh.local.answers[ASKED], lh.local.answers[CORRECT] = items(("交房租", "明天上午九点")), changes({"when": "晚一个小时"})
    lh.local.hold = (step, gate)
    text = RENT if step == ASKED else "吃药那个晚一个小时"
    th = threading.Thread(target=lambda: out.update(follow(c.send(conv, uid(), text))))
    th.start()
    lh.wait(lambda: lh.local.asked(step))
    c.cancel(conv, 1)
    gate.set()
    th.join(15)
    time.sleep(0.5)
    assert out["end"]["error"] == "cancelled" and head(env, rid)["due_ms"] == ledger.ms(due)
    assert [r["text"] for r in reminders(env)] == ["吃药"] and proactive(env) == []


# ───────────── 只听懂一半，不动 ─────────────

def test_one_unclear_item_does_not_take_the_others_with_it(lh, env):
    c = lh.client()
    lh.local.answers[ASKED] = items(("关火", "睡觉前"), ("交房租", "明天上午九点"), ("交表", "2月30号"))
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "睡觉前叫我关火，明天上午九点提醒我交房租，2月30号提醒我交表"))
    note = outgoing_user(lh)
    assert [r["text"] for r in reminders(env)] == ["交房租"] and "没听懂「睡觉前」" in note and "2 月没有 30 号" in note
    assert "Traceback" not in note and "Error" not in note and proactive(env) == []


@pytest.mark.parametrize("second", [("早上8点", "每天"), ("早上8点", None)])
def test_what_was_missing_is_filled_in_next_turn(lh, env, second):
    """「每天提醒我吃药」问几点，答「早上8点」：每天 08:00，不是只响一次。模型把「每天」又写一遍、没写，都一样。"""
    c, conv = lh.client(), uid()
    lh.local.answers[ASKED] = items(("吃药", None, "每天"))
    lh.cloud.answers += [["几点？"], ["好"]]
    follow(c.send(conv, uid(), "每天提醒我吃药"))
    assert reminders(env) == [] and "没说几点" in outgoing_user(lh)
    lh.local.remind, lh.local.answers[ASKED] = False, items(("吃药", *second))
    follow(c.send(conv, uid(), "早上8点"))
    (r,) = reminders(env)
    assert r["repeat"]["text"] == "每天 08:00"


@pytest.mark.parametrize("text, ch, why", [
    ("吃药先别取消", {"action": "cancel"}, "别取消"),
    ("吃药那个不用推迟", {"when": "晚一个小时"}, "不用推迟"),
    ("吃药取消了吗", {"action": "cancel"}, "取消了吗"),
    ("后天那次吃药不用提醒，睡觉前那次也不用", {"action": "cancel", "which": "睡觉前那次"}, "睡觉前"),
    ("吃药改到开完会", {"when": "开完会"}, "开完会"),
])
def test_nothing_moves_when_he_did_not_ask_for_it(lh, env, text, ch, why):
    c = lh.client()
    rid, _ = put(lh, env)
    was = head(env, rid)
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes(ch)
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), text))
    assert head(env, rid) == was and why in outgoing_user(lh) and "没动" in outgoing_user(lh)


def test_a_named_day_never_cancels_the_whole_series(lh, env):
    """「明天那次吃药不用提醒了」，模型说不是只这一次：也只跳过那一次。"""
    c = lh.client()
    rid, due = put(lh, env, hours=26)
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes({"action": "cancel", "which": "明天那次"})
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "明天那次吃药不用提醒了"))
    h = head(env, rid)
    day = datetime.now().astimezone(due.tzinfo).date() + timedelta(days=1)
    assert h["status"] == "active" and "EXDATE" in h["repeat"]["rule"]
    left, t = [], datetime.now().astimezone()
    for _ in range(3):
        t = when.next_time(h["repeat"], "Europe/London", t)
        left.append(t.date())
    assert day not in left


def test_two_changes_to_one_reminder_in_a_sentence(lh, env):
    """「明天那次改到上午10点，以后都改到上午9点」：两处都做，或者说清哪一处没做。"""
    c = lh.client()
    rid, due = put(lh, env, hours=26)
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes({"when": "上午10点", "which": "明天那次", "once": True}, {"when": "上午9点"})
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "吃药明天那次改到上午10点，以后都改到上午9点"))
    note = outgoing_user(lh)
    assert note.count("- 改了：") + note.count("没动") + note.count("没改成") == 2, note
    assert head(env, rid)["repeat"]["text"].startswith("每天 09:00") or "没动" in note


def test_changed_elsewhere_while_it_is_being_worked_out(lh, env):
    """问模型的那一会儿，他在另一台上跳过了这一次：不盖上去，备注里写没改成。"""
    c, gate = lh.client(), threading.Event()
    rid, due = put(lh, env)
    lh.local.remind, lh.local.correct, lh.local.hold = False, True, (CORRECT, gate)
    to = "上午10点" if due.hour != 10 else "上午11点"                  # 和现在的时刻一样就不是改了
    lh.local.answers[CORRECT] = changes({"when": to})
    lh.cloud.answers.append(["好"])
    th = threading.Thread(target=lambda: follow(c.send(uid(), uid(), f"吃药以后都改到{to}")))
    th.start()
    lh.wait(lambda: lh.local.asked(CORRECT))
    lh.client("macos", "另一台").reminder(rid, skip="next", due_ms=ledger.ms(due))
    was = head(env, rid)
    gate.set()
    th.join(15)
    assert head(env, rid) == was and "没改成" in outgoing_user(lh)


def test_a_change_to_what_it_already_is(lh, env):
    c = lh.client()
    rid, due = put(lh, env, "交房租", 48, None)
    was = head(env, rid)
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes({"when": f"{due.month}月{due.day}号{due:%H:%M}"})
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), f"交房租改到{due.month}月{due.day}号{due:%H:%M}"))
    assert head(env, rid) == was and "本来就是这样，没动" in outgoing_user(lh)
