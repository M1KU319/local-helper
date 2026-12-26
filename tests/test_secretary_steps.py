"""后台的活一步一步做（secretary/steps.py）：筛备忘、读办的事，做成的只落一次，没做成的再试，一条坏的不挡别的，试满了告诉他是哪一条；
答完以后没做完的收尾，入口再起来时补做；本地模型断没断，以真的问成一次为准。真的 uvicorn + 真的数据库；模型、云端是假的，话全是编的。"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from conftest import VISION_MODEL, serving
from test_secretary import FOLLOWUP, INFERRED, LEARN, MEMO, REMEMBER, Lh, uid
from test_secretary_memos import SOURCE, at, memo_messages, record, reminders, screened, transcribe_all, upload
from test_secretary_proactive import inferred, local, proactive
from test_voice import FakeAsr

from local_helper import erase
from local_helper.projections import errand as work
from local_helper.secretary import AUDIT_INFERRED, CONVERSATION, GATEWAY, INBOX, MESSAGE, REMINDER, SERVER, followups, ledger, server, steps
from local_helper.secretary.client import follow
from local_helper.vision import ModelUnavailable, Rejected, Vision

BAD = '{"followups": [{"what": "面'                         # 断在半截的回答


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


@pytest.fixture()
def now_again(monkeypatch):
    """没做成的马上再试。"""
    monkeypatch.setattr(steps, "AGAIN", 0.0)


def rent(when_said: str = "明天上午九点", what: str = "交房租") -> dict:
    return {"reminders": [{"type": 1, "what": what, "when": when_said, "repeat": None, "until": None}]}


def left(env) -> int:
    return env.scalar("SELECT count(*) FROM job_steps")


# ───────────── 口述备忘 ─────────────

def test_the_second_step_failing_keeps_what_the_first_made(lh, env, now_again):
    """找跟进一直答得不成样子：前一步摘出的提醒照建，只建一次；试 3 次就算了，说清是哪一条备忘；下一条照筛。"""
    c = lh.client()
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent(), BAD
    t = datetime.now().astimezone() - timedelta(hours=1)
    a, _ = upload(lh, c, ["明天上午九点提醒我交房租"], t)
    transcribe_all(lh)
    screened(lh, a)
    assert [r["text"] for r in reminders(lh)] == ["交房租"]
    assert len(lh.local.asked(MEMO)) == 1 and len(lh.local.asked(INFERRED)) == steps.TRIES
    (m,) = memo_messages(lh)
    assert m["reason"] == "memo" and "交房租" in m["text"] and "以后要跟进的事没找成（本地模型的回答格式不对，试了 3 次）" in m["text"]
    assert "面" not in m["text"].split("没找成")[1] and m["summary"] == "从口述备忘里记下了 1 件事，有一段没筛成"
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.memo'")
    assert audit["error"] and len(audit["made"]) == 1 and left(env) == 0
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent("后天上午九点", "体检"), {"followups": []}
    b, _ = upload(lh, c, ["后天上午九点提醒我体检"], t + timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, b)
    assert {r["text"] for r in reminders(lh)} == {"交房租", "体检"}


def test_a_step_that_works_the_second_time(lh, env, now_again):
    c = lh.client()
    tries = []
    lh.local.answers[MEMO] = lambda p: (tries.append(1), rent() if len(tries) > 1 else "半截")[1]
    ext, _ = upload(lh, c, ["明天上午九点提醒我交房租"], datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    screened(lh, ext)
    assert len(tries) == 2 and [r["text"] for r in reminders(lh)] == ["交房租"]
    (m,) = memo_messages(lh)
    assert "没筛成" not in m["text"]


@pytest.mark.parametrize("status", [400, 413, 422, 500])
def test_one_memo_the_model_refuses_does_not_hold_up_the_rest(lh, env, status):
    """第一条备忘一问就回 4xx（太长），或者只有它一问就 500：不算断线，先筛后面的；它试满 3 次，告诉他是哪一条。"""
    c = lh.client()
    lh.local.answers[MEMO] = lambda p: httpx.Response(status, text="context length exceeded /v1/x") if "太长的那一条" in p else rent()
    lh.local.answers[INFERRED] = lambda p: httpx.Response(status, text="x") if "太长的那一条" in p else {"followups": []}
    t = datetime.now().astimezone() - timedelta(hours=1)
    a, _ = upload(lh, c, ["太长的那一条"], t)
    transcribe_all(lh)
    lh.wait(lambda: left(env))
    b, _ = upload(lh, c, ["明天上午九点提醒我交房租"], t + timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, b)                                          # 坏的那条还在等下一次，后面的已经筛完了
    assert [r["text"] for r in reminders(lh)] == ["交房租"] and lh.scalar("SELECT count(*) FROM memo_screens WHERE ext_id = %s", a) == 0
    assert lh.app.model_down is None
    for _ in range(2 * steps.TRIES):                         # 每过几分钟再试一次，两步各试满
        with env.pool.connection() as conn:
            conn.execute("UPDATE job_steps SET tried_at = now() - interval '1 hour'")
        lh.app.screen_memos()
    screened(lh, a)
    assert len([p for p in lh.local.asked(MEMO) if "太长的那一条" in p]) == steps.TRIES
    m = memo_messages(lh)[-1]
    assert "没筛成" in m["text"] and "再跟我说一遍" in m["text"] and "context" not in m["text"] and m["memo"]["ext_id"] == a
    assert ("本地模型没答完这个请求" if status == 500 else "本地模型不收这个请求") in m["text"]


def test_the_model_going_down_halfway(lh, env, now_again):
    """第一步做完模型断了：停下，不算没做成过；回来以后只补第二步。"""
    c = lh.client()
    lh.local.answers[MEMO] = rent()
    gate = threading.Event()
    lh.local.hold = (INFERRED, gate)
    lh.local.answers[INFERRED] = lambda p: httpx.Response(503, text="down") if lh.local.down else {"followups": []}
    ext, _ = upload(lh, c, ["明天上午九点提醒我交房租"], datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    lh.wait(lambda: lh.local.asked(INFERRED))
    lh.local.down = True
    gate.set()
    lh.wait(lambda: lh.app.model_down)
    assert [r["text"] for r in reminders(lh)] == ["交房租"] and lh.scalar("SELECT count(*) FROM memo_screens") == 0
    assert env.scalar("SELECT json_agg(tries) FROM job_steps") == [0, 0]     # 认他说没说别往外说、摘提醒
    lh.local.down = False
    lh.app.screen_memos()
    screened(lh, ext)
    assert len(lh.local.asked(MEMO)) == 1 and len(reminders(lh)) == 1 and lh.app.model_down is None


def test_stopping_between_two_steps(lh, env, tmp_path):
    """第一步写完、第二步还没问完，入口停了：再起来只补第二步，提醒不会有两条。"""
    c = lh.client()
    lh.local.answers[MEMO] = rent()
    lh.local.answers[INFERRED] = lambda p: httpx.Response(503, text="down")
    ext, _ = upload(lh, c, ["明天上午九点提醒我交房租"], datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    lh.wait(lambda: left(env) and lh.local.asked(INFERRED))
    lh.stop()
    with env.pool.connection() as conn:
        conn.execute("UPDATE job_steps SET tried_at = now() - interval '1 hour'")
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        again.wait(lambda: again.scalar("SELECT count(*) FROM memo_screens WHERE ext_id = %s", ext))
        assert again.local.asked(MEMO) == [] and len(again.local.asked(INFERRED)) == 1
        assert [r["text"] for r in reminders(again)] == ["交房租"] and left(env) == 0
    finally:
        again.stop()


def test_a_half_screened_memo_sent_again_with_the_same_recording(lh, env):
    """筛到一半，手机又补送了一版（录音没变）：做过的那一步不再做。"""
    c = lh.client()
    lh.local.answers[MEMO] = rent()
    lh.local.answers[INFERRED] = BAD
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, sha = upload(lh, c, ["明天上午九点提醒我交房租"], t)
    transcribe_all(lh)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM job_steps WHERE NOT done") == 1)
    lh.local.answers[INFERRED] = {"followups": []}
    c.upload([{**record(ext, sha, t, note="编的"), "t_captured_ms": int(time.time() * 1000)}])
    env.project()
    transcribe_all(lh)
    screened(lh, ext)
    assert len(lh.local.asked(MEMO)) == 1 and len(reminders(lh)) == 1 and left(env) == 0


def test_erasing_a_half_screened_memo(lh, env):
    c = lh.client()
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent(what="编的：天王盖地虎"), BAD
    t = datetime.now().astimezone() - timedelta(hours=1)
    upload(lh, c, ["明天上午九点提醒我天王盖地虎"], t)
    transcribe_all(lh)
    lh.wait(lambda: left(env) == 3)                                          # 认他说没说别往外说、摘提醒、找跟进
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source=SOURCE), by="测试", screenpipe=None)
    lh.app.catch_up()
    assert left(env) == 0 and reminders(lh) == []
    lh.app.screen_memos()
    assert lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE '%%天王盖地虎%%'") == 0


def test_only_one_part_of_a_long_memo_fails(lh, env, now_again):
    c = lh.client()
    said = [f"第{i}段，" + "嗯" * 300 for i in range(20)]
    said[1], said[18] = "坏的那一块", "明天上午九点提醒我交房租"
    lh.local.answers[MEMO] = lambda p: "半截" if "坏的那一块" in p else rent() if "交房租" in p else {"reminders": []}
    ext, _ = upload(lh, c, said, datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    screened(lh, ext)
    (m,) = memo_messages(lh)
    assert [r["text"] for r in reminders(lh)] == ["交房租"] and m["text"].count("没筛成") == 1 and "第 1 分钟起的那一段里要提醒的没筛成" in m["text"]


def test_the_same_thing_said_in_two_memos(lh, env):
    """同样的事、同样的时刻，已经有一条在等着响：不再建，说已经有了。"""
    c = lh.client()
    lh.local.answers[MEMO] = rent()
    t = datetime.now().astimezone() - timedelta(hours=1)
    for k in range(2):
        ext, _ = upload(lh, c, ["明天上午九点提醒我交房租"], t + timedelta(minutes=k))
        transcribe_all(lh)
        screened(lh, ext)
    assert len(reminders(lh)) == 1 and "已经有了，没再建" in memo_messages(lh)[-1]["text"]


def test_other_times_in_the_memo_are_not_this_ones(lh, env):
    """一段里说好几件，各在各的时候：每一件只看自己那一句。后面那句在另一段里，也不算漏了字。"""
    c = lh.client()
    t = (datetime.now().astimezone() - timedelta(hours=1)).replace(microsecond=0)
    lh.local.answers[MEMO] = {"reminders": [{"type": 1, "what": "交水电费", "when": "明天上午十点", "repeat": None, "until": None},
                                            {"type": 2, "what": "复查", "when": "后天下午三点", "repeat": None, "until": None},
                                            {"type": 2, "what": "去看牙", "when": "下午四点", "repeat": None, "until": None}]}
    ext, _ = upload(lh, c, ["记一下明天上午十点交水电费", "后天下午三点复查", "大后天", "下午四点去看牙"], t)
    transcribe_all(lh)
    screened(lh, ext)
    got = {r["text"]: r["due_ms"] for r in reminders(lh)}
    assert got == {"交水电费": ledger.ms(at(t, 1, 10)), "复查": ledger.ms(at(t, 2, 15)), "去看牙": ledger.ms(at(t, 3, 16))}


# ───────────── 办的事 ─────────────

def said(env, text: str, k: int) -> int:
    """办事时他说的一句（编的）。"""
    t = ledger.now_ms()
    with env.pool.connection() as conn:
        return ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(work.SAID, f"2026-12-20-15301{k}/said/{k}", {
            "typed": text, "said": text}, t, source=work.SOURCE)], 1 << 20)[0]


def test_one_errand_line_that_cannot_be_read(lh, env, monkeypatch):
    lh.local.answers[REMEMBER] = lambda p: httpx.Response(400, text="too long") if "太长的一句" in p else {"items": [
        {"type": "fact", "line": "妈妈叫陈桂芳", "section": "家人和朋友", "values": [{"value": "陈桂芳", "type": "人物"}], "same": None,
         "replaces": None, "rule": None}]}
    lh.client()
    bad = said(env, "太长的一句", 1)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM job_steps WHERE record_seq = %s", bad))
    good = said(env, "我妈叫陈桂芳", 2)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM errand_seen WHERE record_seq = %s", good))
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.fact'") == 1 and lh.app.model_down is None
    assert env.scalar("SELECT count(*) FROM errand_seen WHERE record_seq = %s", bad) == 0 and proactive(env) == []
    monkeypatch.setattr(steps, "AGAIN", 0.0)
    lh.app.read_errands()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM errand_seen WHERE record_seq = %s", bad))
    (m,) = proactive(env, "job_failed")
    assert "办事时你说的一句，我试了 3 次都没能读（本地模型不收这个请求）" in m["text"] and "too long" not in m["text"] and "太长的一句" not in m["text"]
    assert left(env) == 0 and len(lh.local.asked(REMEMBER)) == 4


# ───────────── 答完以后没做完的收尾 ─────────────

def test_what_was_left_after_an_answer_is_done_on_restart(lh, env, tmp_path, monkeypatch):
    """答完了，找跟进以前入口停了：再起来补做一次；模型那时连不上，等它回来再补；补过的不再补。"""
    monkeypatch.setattr(server, "LEFT_WAIT", 0.2)
    c = lh.client()
    lh.cloud.answers += [["好"], ["好"]]
    conv = uid()
    cut = []
    with monkeypatch.context() as m:
        m.setattr(lh.app, "after", lambda *a, **kw: cut.append(1) or True)       # 第一轮答完就断了：收尾一步没做
        follow(c.send(conv, uid(), "后天下午面试"))
        lh.wait(lambda: cut)
    follow(c.send(conv, uid(), "随便问一句"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 1)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        again.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 2)
        (p,) = again.local.asked(INFERRED)
        assert "后天下午面试" in p
    finally:
        again.stop()
    third = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        time.sleep(0.5)
        assert third.local.asked(INFERRED) == []
    finally:
        third.stop()


def test_follow_ups_wait_for_the_model(lh, env, monkeypatch):
    """答完了，找跟进时本地模型断了：不记成做过了，回来以后补上。"""
    monkeypatch.setattr(server, "LEFT_WAIT", 0.2)
    c = lh.client()
    gate = threading.Event()
    lh.local.hold = (INFERRED, gate)
    lh.local.answers[INFERRED] = lambda p: httpx.Response(503, text="down") if lh.local.down else {
        "followups": [{"what": "面试怎么样了", "when": "两周后"}]}
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "后天下午面试"))
    lh.wait(lambda: lh.local.asked(INFERRED))
    lh.local.down = True
    gate.set()
    lh.wait(lambda: lh.app.model_down)
    time.sleep(0.5)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 0
    lh.local.down = False
    lh.wait(lambda: [r["text"] for r in reminders(lh)] == ["面试怎么样了"])
    time.sleep(0.5)
    assert len(reminders(lh)) == 1 and env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 1


def chunk(text: str, finish: str = "stop") -> str:
    """一个好好收了尾的流：写的就是 text。"""
    return "".join(f"data: {json.dumps(d)}\n\n" for d in ({"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]},
                                                           {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})) + "data: [DONE]\n\n"


@pytest.mark.parametrize("answer, times, why", [((400, "too long"), 1, "本地模型不收这个请求"), ((500, "x"), 3, "本地模型没答完这个请求"),
                                                ((200, chunk('{"followups": [{"what": "面', "length")), 3, "本地模型的回答断在半截"), ((200, chunk("")), 3, "本地模型的回答格式不对")])
def test_only_this_turns_follow_up_cannot_be_asked(lh, env, monkeypatch, answer, times, why):
    """模型好好的，就这一轮的找跟进问不成：不收的不再问，没答完的、回答不能用的当场再问；说一次是哪一种，不当成断线，也不一直重来。"""
    monkeypatch.setattr(server, "LEFT_WAIT", 0.1)
    c = lh.client()
    lh.local.answers[INFERRED] = lambda p: httpx.Response(answer[0], text=answer[1])
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "后天下午面试"))
    (m,) = lh.wait(lambda: proactive(env, "job_failed"))
    time.sleep(0.6)
    assert why in m["text"] and lh.app.model_down is None
    assert len(lh.local.asked(INFERRED)) == times and env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 1


BROKEN = {"断线": 'data: {"choices": [{"index": 0, "delta": {"content": "{"}}]}\n\n', "写到上限断了": chunk('{"followups": [{"what": "面', "length"), "空的": chunk(""), "半截 JSON": chunk('{"followups": [')}


@pytest.mark.parametrize("how", ["没有动静", "回 503", *BROKEN])
def test_one_broken_answer_does_not_lose_a_follow_up(lh, env, how):
    """找跟进答坏了一次（断了、回答不能用），再问又好了：跟进照样记下，没有什么要告诉他的。"""
    def once(p):
        if len(lh.local.asked(INFERRED)) > 1:
            return {"followups": [{"what": "面试怎么样了", "when": "两周后"}]}
        if how == "没有动静":
            raise httpx.ReadTimeout("x")
        return httpx.Response(503, text="restarting") if how == "回 503" else httpx.Response(200, text=BROKEN[how])
    lh.local.answers[INFERRED] = once
    lh.cloud.answers.append(["好"])
    follow(lh.client().send(uid(), uid(), "后天下午面试"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED))
    assert [r["text"] for r in reminders(lh)] == ["面试怎么样了"] and proactive(env, "job_failed") == []


@pytest.mark.parametrize("status, code", [("sent", None), ("failed", "cancelled"), ("failed", "bad_gateway")])
def test_a_turn_cut_short_by_a_restart_says_what_it_had_done(lh, env, tmp_path, status, code):
    """提醒建好了，云端还没答完入口就停了；或者记成没答完了、还没告诉他就停了：再起来告诉他建了什么，只说一次。补写的那一版只有一版。"""
    c, conv, mid, rid, t = lh.client(), uid(), uid(), uid(), ledger.now_ms()
    due = at(datetime.now().astimezone(), 1, 9)
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, c.device_id, [
            ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "交房租"}, t),
            ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": "明天上午九点提醒我交房租", "turn": 1,
                                         "tz": "Europe/London"}, t)], 1 << 20)
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": conv, "text": "交房租", "due_ms": ledger.ms(due), "tz": "Europe/London", "status": "active",
            "fired_ms": None, "turn": 1, "created_ms": t, "origin": "asked", "repeat": None}, t)], 1 << 20)
        ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record("gateway.turn", f"{conv}/1", {
            "conversation": conv, "turn": 1, "status": status, "error": code, "error_code": code, "cloud_called": True, "question": "x",
            "codes": [], "outgoing": {"model": "m", "messages": []}}, t, source="mac:gateway")], 1 << 20)
    lh.stop()
    for _ in range(2):
        again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
        try:
            again.wait(lambda: proactive(env, "made"))
            time.sleep(0.4)
            (m,) = proactive(env, "made")
            assert m["conversation_id"] == conv and "交房租" in m["text"] and "已经办了" in m["text"]
            assert env.scalar("SELECT json_agg(payload->>'error_code' ORDER BY seq) FROM records WHERE kind = 'gateway.turn'") == (
                [None, "interrupted"] if status == "sent" else [code])
        finally:
            again.stop()


def test_a_cancelled_reminder_is_not_announced_after_a_restart(lh, env, tmp_path):
    """没答完的那一轮建的提醒，他已经自己取消了：再起来不说“已经办了”。"""
    c, conv, rid = lh.client(), uid(), uid()
    due = at(datetime.now().astimezone(), 1, 9)
    lh.app.cloud._http._transport.handler = lambda r: httpx.Response(500, text="boom")
    follow(c.send(conv, uid(), "随便说一句"))
    with env.pool.connection() as conn:
        t = ledger.now_ms()
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": conv, "text": "交房租", "due_ms": ledger.ms(due), "tz": "Europe/London", "status": "cancelled",
            "fired_ms": None, "turn": 1, "created_ms": t, "origin": "asked", "repeat": None}, t)], 1 << 20)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        time.sleep(0.6)
        assert proactive(env, "made") == []
    finally:
        again.stop()


# ───────────── 跟进查重复 ─────────────

def test_old_rung_reminders_do_not_hide_what_is_waiting(lh, env):
    """30 条响过没点完成的旧事，1 条在等的跟进：模型看到的是在等的那条，同一件不再建。响过的不算，能再问一次。"""
    now = datetime.now().astimezone()
    recs = []
    for i in range(41):
        due = now - timedelta(days=50 - i) if i < 35 else now + timedelta(days=i)
        rid = uid()
        recs.append(ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": INBOX, "text": f"旧事{i}" if i < 40 else "面试怎么样了", "due_ms": ledger.ms(due),
            "tz": "Europe/London", "status": "active", "fired_ms": ledger.ms(due) if i < 35 else None, "turn": None,
            "created_ms": ledger.now_ms(), "origin": "asked", "repeat": None}, ledger.now_ms()))
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, recs, 1 << 20)
    lh.app.catch_up()
    with env.pool.connection() as conn:
        assert [r["text"] for r in followups.active(conn)] == [f"旧事{i}" for i in range(35, 40)] + ["面试怎么样了"]
    c = lh.client()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}, {"what": "旧事3", "when": "一周后"},
                                                {"what": "旧事3", "when": "两周后"}]}
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "后天有个面试"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED))
    lh.app.catch_up()
    texts = [r["text"] for r in reminders(lh)]
    assert texts.count("面试怎么样了") == 1 and texts.count("旧事3") == 2


# ───────────── 本地模型断没断 ─────────────

def test_a_model_that_only_answers_its_status_page_is_down(lh, env):
    """状态页是好的，一问就出错：半小时以后说断了，不会因为状态页是好的就当成好了；真的问成一次才说好了。"""
    t = local(2027, 3, 3, 10)
    lh.app.started, lh.now = t - timedelta(hours=5), t
    lh.local.broken = True
    c = lh.client()
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "随便问一句"))                # 这一问出了错：记着断了
    assert lh.app.model_down
    lh.beat(t + timedelta(minutes=10))
    assert lh.app.model_down and proactive(env, "job_failed") == []
    lh.beat(t + timedelta(minutes=45))
    assert len(proactive(env, "job_failed")) == 1
    lh.local.broken = False
    lh.beat(t + timedelta(minutes=75))
    assert lh.app.model_down is None and "好了" in proactive(env, "job_failed")[-1]["text"]


def test_one_bad_follow_up_does_not_hold_up_the_rest(lh, env):
    """到点的几条跟进里，有一条一问就 500：别的照常问他，模型不算断。"""
    c = lh.client()
    t = local(2027, 3, 3, 10)
    lh.app.started = t - timedelta(hours=5)
    inferred(env, "坏的那一条", t - timedelta(minutes=9))
    inferred(env, "面试怎么样了", t - timedelta(minutes=5))
    lh.local.answers[FOLLOWUP] = lambda p: httpx.Response(500, text="x") if "坏的那一条" in p else {
        "done": False, "message": "面试怎么样了？", "alert": "面试怎么样了"}
    lh.beat(t)
    assert [m["text"] for m in proactive(env, "followup")] == ["面试怎么样了？"] and lh.app.model_down is None


def test_one_change_that_cannot_be_asked_about_does_not_hold_up_the_rest(lh, env):
    """看改动要不要问“以后都这样吗”：前一处一问就出错，后一处照样问；出错的没当成看过了。"""
    c, conv = lh.client(), uid()
    lh.app.started = local(2027, 3, 3, 5)
    for what, why in (("坏的那一条", "工作上的事我自己记着"), ("水管修好了吗", "家里的事不用跟进")):
        lh.local.answers[INFERRED] = {"followups": [{"what": what, "when": "明天上午"}]}
        lh.cloud.answers.append(["好。"])
        follow(c.send(conv, uid(), f"说起{what}"))
        rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", what))
        c.reminder(rid, status="cancelled", reason=why)
    asked = []                                               # 第二处的提示词里也有第一处，分不开：第一次问的出错
    lh.local.answers[LEARN] = lambda p: asked.append(p) or (httpx.Response(500, text="x") if len(asked) == 1 else {"kind": "pattern", "about": "家里", "same": [], "until": None})
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1))
    assert [x["line"] for x in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.learn' AND payload->>'status' = 'asked'")] == [
        "「坏的那一条」的事不用跟进"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.learn'") == 1 and lh.app.model_down is None


@pytest.mark.parametrize("status, down", [(500, True), (503, True), (429, True), (409, True), (408, True), (401, True), (403, True), (404, True),
                                          (400, False), (413, False), (422, False)])
def test_which_answers_mean_the_model_is_down(status, down):
    """服务那边的错是断了（换哪个请求都一样）；别的 4xx 是这一个请求的错。"""
    v = Vision("http://x/v1", VISION_MODEL, transport=serving(lambda r: httpx.Response(status, text="x")))
    with pytest.raises(ModelUnavailable if down else Rejected):
        v.ask([{"type": "text", "text": "编的"}], 16, schema={"type": "object"})
