"""秘书这边“先读、（问模型、等 Apple）、再写”的每一处：读过的东西在写以前被彻底删了，写的时候要认出来，一个字都不写回去；
他自己的事（要的提醒、要记的事）重新读一遍再做，不跟着丢。假模型在回答以前先把东西删掉（删除已经提交），再照删以前看到的答：
和真的一样，是晚到的回答。真的 uvicorn + 真的数据库。数据全是编的。"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from late import Job, everywhere, settled, stop
from test_secretary import (ASKED, CHECK, CORRECT, FOLLOWUP, INFERRED, JUDGE, LEARN, MEMO, REMEMBER, Lh, uid)
from test_secretary_erase import erase_conversation, heard, holding, the_memo, turn
from test_secretary_learn import corrs, learns, remind, retimed, sees
from test_secretary_proactive import proactive

from local_helper import erase
from local_helper.secretary import HABIT, INBOX, cli, correct, followups, heartbeat, ledger, memory, push
from local_helper.secretary.client import ApiError, follow

WORD = "阿波罗"
LINE = f"{WORD}的事都提前一天说"


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def keep(lh, line: str = LINE) -> str:
    """记一条习惯（本地模型的提示词都带着它），返回编号。"""
    e = memory.add(lh.app.memory_files(), HABIT, line, {"by": "app", "device_id": lh.client().device_id})
    memory.sync(lh.app.memory_files())
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    return e["id"]


def forget(lh, mid: str) -> None:
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(memory=mid), by="测试", screenpipe=None, memory_files=lh.app.memory_files())


def once(doing):
    """doing 只做一次。"""
    def f(*a, _done=[]):   # noqa: B006
        if not _done:
            _done.append(1)
            doing()
    return f


def late(lh, marker: str, doing, first, then) -> list[str]:
    """本地模型第一次被问到 marker 那一步：先做 doing（删，做完了），再回 first（照删以前看到的答）；以后问到都回 then。
    返回问过的提示词（跟着变）。"""
    asked: list[str] = []

    def answer(prompt: str) -> dict:
        asked.append(prompt)
        if len(asked) > 1:
            return then
        assert WORD in prompt, "它这次没读到要删的那句"
        doing()
        return first
    lh.local.answers[marker] = answer
    return asked


def first_erase(monkeypatch, owner, name: str, doing) -> None:
    """owner.name 第一次被调以前先做 doing：没有模型调用的，读和写之间也隔着一会儿。"""
    real, go = getattr(owner, name), once(doing)

    def wrapped(*a, **kw):
        go()
        return real(*a, **kw)
    monkeypatch.setattr(owner, name, wrapped)


def said(lh, c, text: str, **plan) -> dict:
    """说一句，答完（或者因为用到的刚被删了，停下）。plan：定查什么判断要提醒、要记、在改。"""
    for k in ("remind", "remember", "correct"):
        setattr(lh.local, k, plan.get(k, False))
    lh.cloud.answers.append(["好的。"])
    got = follow(c.send(plan.get("conv") or uid(), uid(), text))
    for k in ("remind", "remember", "correct"):
        setattr(lh.local, k, False)
    lh.cloud.answers.clear()
    return got


def reminder_texts(lh) -> list[str]:
    lh.app.catch_up()
    return lh.scalar("SELECT coalesce(json_agg(text ORDER BY due_ms), '[]') FROM chat_reminders WHERE status = 'active'")


def nowhere(lh, word: str = WORD) -> None:
    """总账里没删的记录、投影表、两个记忆的文件里都没有这几个字。"""
    lh.env.project()
    assert holding(lh.env, word) == {}
    assert everywhere(lh.env, [word]) == {}
    for f in (lh.settings.about_me, lh.settings.habits, lh.settings.dictionary):
        assert not Path(f).exists() or word not in Path(f).read_text(), f


# ───────────── 一轮对话里的：摘提醒、记事、认改动、找跟进 ─────────────

def test_a_reminder_is_read_again_and_still_made(lh, env):
    """摘提醒时给模型看了一条习惯，这一会儿那条习惯删了：照它抄出来的不写；他要的提醒重新摘一遍，照样建好。"""
    c = lh.client()
    h = keep(lh)
    one = {"what": "交水费", "when": "明天下午三点", "repeat": None, "until": None, "deadline": False, "habit": None}
    asked = late(lh, ASKED, lambda: forget(lh, h), {"reminders": [{**one, "what": f"交水费（{LINE}）", "habit": h}]}, {"reminders": [one]})
    said(lh, c, "明天下午三点提醒我交水费", remind=True)
    assert len(asked) == 2 and WORD not in asked[1]
    assert reminder_texts(lh) == ["交水费"]
    nowhere(lh)


def test_a_followup_is_looked_for_again(lh, env):
    """答完以后找跟进也一样。"""
    c = lh.client()
    h = keep(lh)
    asked = late(lh, INFERRED, lambda: forget(lh, h), {"followups": [{"what": f"{WORD}的面试怎么样了", "when": "明天上午", "habit": h}]},
                 {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]})
    said(lh, c, "下午有个面试")
    lh.wait(lambda: reminder_texts(lh))
    assert len(asked) == 2 and WORD not in asked[1] and reminder_texts(lh) == ["面试怎么样了"]
    assert set(holding(env, WORD)) <= {"gateway.turn"}          # 删以前就答完的那一轮带着习惯发出去过，留着（docs/删除.md）


def test_what_he_said_is_still_remembered(lh, env):
    """从他的话里记事时给模型看了记着的事，这一会儿其中一条删了：抄着它的不记；他说的重新摘一遍，照样记下。"""
    c = lh.client()
    h = keep(lh)
    asked = late(lh, REMEMBER, lambda: forget(lh, h),
                 {"items": [{"type": "habit", "line": f"邮件都用英文回，{LINE}", "section": None, "values": [], "same": None, "replaces": h}]},
                 {"items": [{"type": "habit", "line": "邮件都用英文回", "section": None, "values": [], "same": None, "replaces": None}]})
    said(lh, c, "以后邮件都用英文回", remember=True)
    assert len(asked) == 2 and WORD not in asked[1]
    with env.pool.connection() as conn:
        assert [e["line"] for e in memory.active(conn)] == ["邮件都用英文回"]
    nowhere(lh)


def test_a_change_is_read_again_and_still_made(lh, env):
    """认他在改哪一条时给模型看了别的对话里的一条提醒，这一会儿那个对话删了：照它改的字不写；他要改的重新认一遍，照样改好。"""
    c = lh.client()
    other, conv = uid(), uid()
    remind(lh, c, other, f"后天提醒我接{WORD}", f"接{WORD}", "后天")
    remind(lh, c, conv, "明天提醒我交水费", "交水费", "明天")
    change = {"target": "r1", "action": "reword", "once": False, "when": None, "reason": None}
    asked = late(lh, CORRECT, lambda: erase_conversation(env, other), {"changes": [{**change, "what": f"接{WORD}、交电费"}]},
                 {"changes": [{**change, "what": "交电费"}]})
    said(lh, c, "交水费那条改成交电费", correct=True, conv=conv)
    assert len(asked) == 2 and WORD not in asked[1]
    assert reminder_texts(lh) == ["交电费"] and [x["action"] for x in corrs(env)] == ["reword"]
    nowhere(lh)


def test_changes_already_made_are_not_made_twice(lh, env, monkeypatch):
    """一句话改两处，第一处写好了、第二处写以前别的东西删了：改过的不再改一遍，第二处没动，备注里请云端问他。"""
    c = lh.client()
    other, conv = uid(), uid()
    remind(lh, c, other, f"后天提醒我接{WORD}", f"接{WORD}", "后天")
    remind(lh, c, conv, "明天提醒我交水费", "交水费", "明天")
    remind(lh, c, conv, "明天提醒我倒垃圾", "倒垃圾", "明天")
    lh.local.answers[CORRECT] = {"changes": [{**retimed("r2", "后天上午十点"), "what": None, "reason": None},
                                             {"target": "r1", "action": "cancel", "once": False, "what": None, "when": None, "reason": None}]}
    real, n = lh.app.write, []

    def write(recs, **kw):
        if any(r["kind"] == "chat.correction" for r in recs):
            n.append(1)
            if len(n) == 2:
                erase_conversation(env, other)
        return real(recs, **kw)
    monkeypatch.setattr(lh.app, "write", write)
    notes = []
    real_note = correct.Fix.note
    monkeypatch.setattr(correct.Fix, "note", lambda self: notes.append(real_note(self)) or notes[-1])
    said(lh, c, "交水费改到后天上午十点，倒垃圾取消", correct=True, conv=conv)
    assert [x["action"] for x in corrs(env)] == ["retime"] and len(lh.local.asked(CORRECT)) == 1
    assert notes[-1].startswith("- 刚才已经改了：") and "没来得及做，没动" in notes[-1] and correct.NOT_CHECKED not in notes[-1]


# ───────────── 后台的：口述备忘、到点的跟进、看清单、学、判断名字 ─────────────

def test_a_memo_is_screened_again(lh, env):
    c = lh.client()
    h = keep(lh)
    one = {"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None, "deadline": False, "habit": None}
    asked: list[str] = []

    def answer(prompt: str) -> dict:
        asked.append(prompt)
        if len(asked) == 1:
            assert WORD in prompt
            forget(lh, h)
            return {"reminders": [{**one, "what": f"去看牙（{LINE}）", "habit": h}]}
        return {"reminders": [one]}
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr, lh.local.answers[MEMO] = FakeAsr(), answer
    ext, _ = upload(lh, c, ["明天下午三点去看牙"], datetime.now().astimezone() - timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, ext)
    assert len(asked) == 2 and WORD not in asked[1] and reminder_texts(lh) == ["去看牙"]
    nowhere(lh)


def test_a_due_followup_waits_for_the_next_beat(lh, env):
    c = lh.client()
    due = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    lh.local.answers[INFERRED] = {"followups": [{"segment": 0, "what": "面试怎么样了", "when": due.isoformat()}]}
    assert said(lh, c, "下午有个面试")["end"]["type"] == "done"
    lh.wait(lambda: reminder_texts(lh))
    lh.local.answers[INFERRED] = {"followups": []}
    h = keep(lh)
    fine = {"done": False, "message": "面试怎么样了？", "alert": "面试", "habit": None}
    late(lh, FOLLOWUP, lambda: forget(lh, h), {**fine, "message": f"面试怎么样了？{LINE}", "habit": h}, fine)
    rid, now = env.scalar("SELECT reminder_id FROM chat_reminders"), due + timedelta(hours=1)
    lh.now = now
    assert followups.handle(lh.app, rid, now, partial(heartbeat.limits, lh.app)) == "skipped"
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('audit.followup', 'chat.proactive') AND erased_by IS NULL") == 0
    assert followups.handle(lh.app, rid, now, partial(heartbeat.limits, lh.app)) == "sent"
    assert [m["text"] for m in proactive(env, "followup")] == ["面试怎么样了？"]
    nowhere(lh)


def test_a_checklist_item_waits_for_the_next_beat(lh, env, tmp_path):
    from local_helper.secretary.checklist import TEMPLATE
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n"))
    h = keep(lh)
    fine = {"tell": True, "message": "快递到驿站了。", "alert": "快递到了", "habit": None}
    late(lh, CHECK, lambda: forget(lh, h), {**fine, "message": f"快递到了。{LINE}", "habit": h}, fine)
    day = datetime.now().astimezone().replace(hour=12)
    lh.beat(day)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.check'") == 0 and proactive(env) == []
    lh.beat(day + timedelta(minutes=30))
    assert [m["text"] for m in proactive(env)] == ["快递到驿站了。"]
    nowhere(lh)


def cancelled_twice(lh, c) -> str:
    """两个对话各有一条推断的跟进，都取消了，没说原因（第二次才问“以后都这样吗”）。返回前一个对话。"""
    convs = []
    for what in (f"{WORD}的事怎么样了", "搬家搬完了吗"):
        convs.append(uid())
        lh.local.answers[INFERRED] = {"followups": [{"what": what, "when": "明天上午"}]}
        said(lh, c, f"说起{what}", conv=convs[-1])
        rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", what))      # noqa: B023
        lh.local.answers[INFERRED] = {"followups": []}
        c.call("PATCH", f"/v1/reminders/{rid}", {"status": "cancelled"})
        if len(convs) == 1:
            lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    return convs[0]


def test_a_habit_is_not_drafted_from_an_erased_change(lh, env):
    """归纳“以后都这样吗”时给模型看了上一次的改动，这一会儿那个对话删了：什么都不写；下次心跳重新看（只剩一次，不问）。"""
    c = lh.client()
    first = cancelled_twice(lh, c)
    late(lh, LEARN, lambda: erase_conversation(env, first), {"kind": "pattern", "about": WORD, "same": ["c1"], "until": None}, sees()(""))
    day = datetime.now().astimezone().replace(hour=10, minute=0)
    lh.beat(day + timedelta(minutes=30))
    assert learns(env) == [] and proactive(env, "learn") == []
    lh.beat(day + timedelta(minutes=60))
    assert env.scalar("SELECT payload->>'skipped' FROM records WHERE kind = 'audit.learn' AND erased_by IS NULL"
                      " ORDER BY seq DESC LIMIT 1") == "第一次，没说原因"
    nowhere(lh)


def test_the_question_about_a_habit_is_not_asked_once_it_is_gone(lh, env, monkeypatch):
    """归纳好了、还没发的“以后都这样吗”，读出来以后、发以前，它的由来删了：不发。"""
    c = lh.client()
    first = cancelled_twice(lh, c)
    lh.local.answers[LEARN] = sees(WORD, ".")
    second = env.scalar("SELECT conversation_id FROM chat_reminders WHERE text = '搬家搬完了吗'")
    first_erase(monkeypatch, lh.app, "say", lambda: [erase_conversation(env, x) for x in (first, second)])
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0) + timedelta(minutes=30))
    assert proactive(env, "learn") == [] and learns(env) == []
    nowhere(lh)


@pytest.mark.parametrize("malformed", [False, True])
def test_a_name_read_before_the_erase_is_not_written_after_it(lh, env, malformed):
    """一批名字先列出来、再一个一个问模型：问第一个的时候第二个的原文删了，两个都不写，第二个不再判。模型答得不合格式的（先当隐私记下）也一样。"""
    from test_secretary_names import answers, judged, seen, words
    seen(env, "松果科技", "周五约了松果科技", n=3)
    seen(env, WORD, f"周六约了{WORD}", day=10)
    unsure = (lambda prompt: {"what": "x"}) if malformed else answers({})
    go = once(lambda: erase.execute(env.pool, env.ctx.blobs, erase.Scope(
        datetime.fromisoformat("2026-12-10T07:00:00+00:00"), datetime.fromisoformat("2026-12-10T09:00:00+00:00"),
        source="iphone:notes"), by="测试", screenpipe=None))
    lh.local.answers[JUDGE] = lambda prompt: go() or unsure(prompt)
    lh.judge()
    assert judged(env, WORD) == judged(env, "松果科技") == [] and not {WORD, "松果科技"} & set(words(lh).counted)


# ───────────── 写在问完云端、等完 Apple 以后的 ─────────────

def test_a_turn_that_carries_an_erased_habit_is_not_written(lh, env):
    """云端正在答，这一轮发出去的话里带着的一条习惯删了：答的不写，只记没答完；里面没有那一条。"""
    c = lh.client()
    h = keep(lh)
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, uid(), "今天天气怎么样")
    for ev in stream:
        if ev["type"] == "delta":
            break
    assert WORD in json.dumps(lh.cloud.bodies[-1], ensure_ascii=False)
    forget(lh, h)
    gate.set()
    assert follow(stream)["end"]["error"] == "material_erased"
    p = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1")
    assert (p["status"], p["error_code"]) == ("failed", "material_erased") and "前半句" not in str(p)
    nowhere(lh)


@pytest.mark.parametrize("replies", [[(200, None)], [(503, "ServiceUnavailable")], [(400, "BadDeviceToken")], [(429, "TooManyRequests"), (200, None)]],
                         ids=["到了", "没发出去", "令牌作废", "等一会儿再试"])
def test_a_push_receipt_after_the_message_is_erased(lh, env, monkeypatch, replies):
    """Apple 还没回，这条消息删了：回执照记（哪台设备、回了什么），不带标题、正文和消息的编号。"""
    monkeypatch.setattr(push, "RING_WAITS", (0.2,))
    c = lh.client()
    c.push_token("ab" * 32)

    class ErasedMeanwhile(list):
        def pop(self, i=-1):
            erase_conversation(env, INBOX)
            return super().pop(i)
    lh.apns.replies = ErasedMeanwhile(replies)
    cli.remind(env.pool, lh.settings, f"接{WORD}", within="1s")
    status = replies[0][0]
    (p,) = lh.wait(lambda: env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'push.sent' AND erased_by IS NULL"))
    assert (p["status"], p["reason"], p["device_id"], p["erased"]) == (status, replies[0][1], c.device_id, True)
    assert not {"alert_title", "alert_body", "message_id"} & set(p)
    lh.wait(lambda: not lh.app.pusher.tasks)
    assert len(lh.apns.got) == 1                                 # 等着再试的不再试
    nowhere(lh)


def test_a_push_receipt_while_the_erase_commits(lh, env, monkeypatch):
    """查完“删了没有”、还没写回执的那一刻删：删除要等它写完，写好的回执跟着删。"""
    c = lh.client()
    c.push_token("ab" * 32)
    gate = stop(monkeypatch, ledger, "append", when=lambda conn, blobs, dev, recs, n: recs[0]["kind"] == "push.sent")
    cli.remind(env.pool, lh.settings, f"接{WORD}", within="1s")
    gate.reached()
    job = Job(erase_conversation, env, INBOX)
    settled(env, job)
    gate.go.set()
    job.done()
    lh.wait(lambda: not lh.app.pusher.tasks)
    nowhere(lh)


def test_an_interrupted_turn_is_closed_without_what_was_erased(lh, env, monkeypatch):
    """入口重启时补写“没答完”，读了那一轮、还没写，它里面抄着的一条提醒删了：补写的那一版里没有它的字。"""
    c = lh.client()
    _, t = heard(lh, c, f"陪{WORD}看牙")
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{**retimed("r1", "后天下午四点"), "what": None, "reason": None}]}
    hold = threading.Event()
    lh.cloud.answers.append(["前半句", hold, "后半句"])
    stream = c.send(INBOX, uid(), "那条提醒改到后天下午四点")
    for ev in stream:
        if ev["type"] == "delta":
            break
    assert WORD in turn(env, INBOX, 1)["local_note"]
    gate = stop(monkeypatch, ledger, "turn_head", after=True)
    closing = Job(lh.app.recover)
    gate.reached()
    job = Job(erase.execute, env.pool, env.ctx.blobs, the_memo(t), by="测试", screenpipe=None)
    settled(env, job)
    gate.go.set()
    closing.done()
    job.done()
    hold.set()
    follow(stream)
    time.sleep(0.2)
    assert turn(env, INBOX, 1)["error_code"] == "interrupted"
    nowhere(lh)


def test_undoing_a_change_that_is_gone(lh, env, monkeypatch):
    """App 里点“撤销这处改动”，读出来以后、写以前，说这句话的对话删了：回 410，不出错，什么都不写回去。"""
    c = lh.client()
    a, b = uid(), uid()
    rid = remind(lh, c, a, "明天提醒我交水费", "交水费", "明天")
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "reword", "what": f"接{WORD}", "when": None, "once": False, "reason": None}]}
    said(lh, c, f"交水费那条改成接{WORD}", correct=True, conv=b)
    (k,) = corrs(env)
    first_erase(monkeypatch, lh.app, "write", lambda: erase_conversation(env, b))
    with pytest.raises(ApiError) as e:
        c.call("PATCH", f"/v1/corrections/{k['correction_id']}", {"status": "undone"})
    assert (e.value.status, e.value.body["error"]) == (410, "erased")
    assert corrs(env) == [] and rid
