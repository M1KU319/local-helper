"""一轮有了结果（答完了、没答完），告诉过他没有（server._tell、consent.untold）：记在总账里，入口什么时候停都不丢、不说两遍。没答完、要办的已经办了的，
不叫他再说一遍，也不说成两条。点了发的重答见 test_reanswer_told.py。真的 uvicorn + 真的数据库 + 参考客户端；模型、云端、Apple 是假服务。话全是编的。"""

from __future__ import annotations

import threading
import time

import httpx
import pytest
from test_secretary import ASKED, Lh, cut_off, lh, uid  # noqa: F401
from test_secretary_consent import chat, lh as consenting  # noqa: F401
from test_secretary_proactive import proactive

from local_helper import erase
from local_helper.projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from local_helper.secretary import CONVERSATION, GATEWAY, MESSAGE, SERVER, ledger, server, told
from local_helper.secretary.client import ApiError, follow


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(server, "HEARD", 1.0)


def restart(env, tmp_path, c, wait: float = 1.8) -> list[str]:  # noqa: F811
    """再起来一次，等 wait 秒。返回这一次推给他的每一句。"""
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        time.sleep(wait)
        return [c.open_push(x["body"])["body"] for x in again.apns.got]
    finally:
        again.stop()


def marks(env) -> list[dict]:
    return env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'audit.told' AND ext_id LIKE '%%/%%'")


def reminds(lh, *what: str) -> None:  # noqa: F811
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": w, "when": "明天上午9点", "repeat": None, "until": None} for w in what]}


# ───────────── 入口停过 ─────────────

def test_a_turn_cut_by_two_restarts_is_told(lh, env, tmp_path, monkeypatch):  # noqa: F811
    """答到一半入口重启，十秒里又重启一次：起来以后还说，只说一次。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lh.app._accept(c.device_id, conv, uid(), "明早九点叫我给酒店打电话", "Europe/London", None)      # 写下了，还没答
    lh.stop()
    with monkeypatch.context() as m:
        m.setattr(server, "HEARD", 60.0)
        assert restart(env, tmp_path, c, 0.5) == []
    assert restart(env, tmp_path, c) == [told.UNANSWERED]
    assert restart(env, tmp_path, c) == []


@pytest.mark.parametrize("seen", [False, True])
@pytest.mark.parametrize("answered", [True, False])
def test_a_restart_right_after_a_turn_ended_does_not_lose_it(lh, env, tmp_path, monkeypatch, answered, seen):  # noqa: F811
    """手机没了信号，连接看着还在；这一轮有了结果，还在等它来取，入口就停了：起来以后接着说，只说一次。停以前它取到了的，不说。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lh.cloud.answers.append(["慢慢的", "回答"] if answered else httpx.Response(503, text="busy"))
    with monkeypatch.context() as m:
        m.setattr(server, "HEARD", 60.0)
        gate = threading.Event()
        lh.cloud.answers[-1:] = [["慢慢的", gate, "回答"]] if answered else [["慢慢的", gate, httpx.ReadError("编的：断了")]]
        hanging = c.send(conv, uid(), "讲个故事")
        next(hanging)
        gate.set()
        lh.wait(lambda: not lh.app.running)
        if seen:
            c.sync(c.sync("0")["cursor"])
            assert lh.wait(lambda: marks(env))[0]["heard"] is True
        lh.stop()
        hanging.close()
    assert lh.apns.got == []
    assert restart(env, tmp_path, c) == ([] if seen else ["慢慢的回答" if answered else told.UNANSWERED])
    assert restart(env, tmp_path, c) == []


@pytest.mark.parametrize("answered", [True, False])
def test_a_push_apple_refused_is_not_told(lh, env, tmp_path, answered):  # noqa: F811
    """推送了，Apple 说这会儿不行，等着再送的时候入口停了：起来以后再推。送到了的那台不再送。"""
    c, two, conv, gate = lh.client(), lh.client(), uid(), threading.Event()
    c.push_token("ab" * 32)
    two.push_token("cd" * 32)
    lh.app.pusher.wait_5xx = 60.0
    first = min((c, two), key=lambda x: x.device_id)                      # 先推给编号小的那台
    lh.apns.replies = [(200, None), (503, "ServiceUnavailable")]
    lh.cloud.answers.append(["半句", gate, "后半句"] if answered else ["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), "讲个故事")
    gate.set()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'") == 2)
    ok = env.scalar("SELECT payload->>'device_id' FROM records WHERE kind = 'push.sent' AND payload->>'status' = '200'")
    assert ok in (first.device_id, two.device_id, c.device_id) and marks(env) == []
    lh.stop()
    left = c if ok == two.device_id else two
    assert restart(env, tmp_path, left) == ["半句后半句" if answered else told.UNANSWERED]
    assert len(marks(env)) == 1
    assert restart(env, tmp_path, left) == []


def test_what_ended_before_this_was_kept_is_not_told(env, tmp_path):
    """装上这一版以前的轮次没有记过说没说：不说。"""
    conv, mid, t = uid(), uid(), ledger.now_ms()
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [
            ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "以前"}, t),
            ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": "以前问的", "turn": 1, "tz": "Europe/London"}, t)], 1 << 20)
        ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record(TURN, f"{conv}/1", {
            "conversation": conv, "turn": 1, "status": "done", "answered_by": "cloud", "question": "以前问的", "answer": "旧的回答", "codes": []}, t,
            source=GW_SOURCE)], 1 << 20)
    first = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    c = first.client()
    c.push_token("ab" * 32)
    first.stop()
    assert first.apns.got == [] == restart(env, tmp_path, c)


def test_a_scrubbed_answer_is_not_told_again(consenting, env, tmp_path):  # noqa: F811
    """说过了的一轮，后来擦掉了几个字（彻底删了别的东西）、写了新的一版：还是那个结果，起来以后不再说。"""
    lh = consenting  # noqa: F811
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    chat(lh, c, conv, "随便说一句", cloud=["编的回答"])
    c.sync(c.sync("0")["cursor"])
    lh.wait(lambda: marks(env))
    with env.pool.connection() as conn:
        h = ledger.turn_head(conn, conv, 1)
        again = erase._again({**h, "tz_offset_min": 0}, {**h["payload"], "answer": "编的"})
        ledger.append(conn, env.ctx.blobs, h["device_id"], [again], 1 << 20)
        assert ledger.turn_head(conn, conv, 1)["seq"] > h["seq"]
    lh.stop()
    assert restart(env, tmp_path, c) == []


# ───────────── 没答完，要办的已经办了 ─────────────

def test_an_unanswered_turn_that_did_it_does_not_ask_him_to_repeat(lh, env):  # noqa: F811
    """提醒建好了，云端断了：推给手机的、Mac 上弹的是同一句，说已经办了。另说的那一句（made）不单独弹。"""
    c, conv, gate = lh.client(), uid(), threading.Event()
    c.push_token("ab" * 32)
    reminds(lh, "给酒店打电话")
    lh.cloud.answers.append(["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), "明天上午9点提醒我给酒店打电话")
    gate.set()
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    (m,) = proactive(env, "made")
    assert push["body"] == m["summary"] == "这一轮没答完，要办的已经办了" and "不用再说一遍" in m["text"]
    assert c.banner(f"{conv}/1")["body"] == push["body"]
    assert [i["message"]["quiet"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"]["reason"] == "made"] == [True]
    time.sleep(0.5)
    assert len(lh.apns.got) == 1


def test_the_mac_waits_until_it_is_known_what_was_done(lh, env, monkeypatch):  # noqa: F811
    """这一轮已经记成没答完，还在等筛提醒的那一步停下：Mac 这时问写什么，等它做完再说，不会先叫他再说一遍。"""
    c, conv, gate = lh.client("macos"), uid(), threading.Event()
    reminds(lh, "给酒店打电话")
    lh.cloud.answers.append(httpx.Response(503, text="busy"))
    real = server.Entrance.unanswered
    monkeypatch.setattr(server.Entrance, "unanswered", lambda *a: gate.wait(20) and real(*a))
    stream = c.send(conv, uid(), "明天上午9点提醒我给酒店打电话")
    threading.Thread(target=lambda: follow(stream), daemon=True).start()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND payload->>'status' = 'failed'"))
    threading.Timer(0.5, gate.set).start()
    assert c.banner(f"{conv}/1")["body"] == "这一轮没答完，要办的已经办了"


def test_what_a_turn_he_stopped_had_done_is_told_by_itself(lh, env):  # noqa: F811
    """他自己点了停止，提醒已经建了：这一轮没有别的一条会弹，说办了什么的那一句照常弹。"""
    c, conv, gate = lh.client("macos"), uid(), threading.Event()
    reminds(lh, "给酒店打电话")
    lh.cloud.answers.append(["半句", gate, "后半句"])
    stream = c.send(conv, uid(), "明天上午9点提醒我给酒店打电话")
    assert next(ev for ev in stream if ev["type"] == "delta")
    c.cancel(conv, 1)
    gate.set()
    assert follow(stream)["end"]["error"] == "cancelled"
    with pytest.raises(ApiError):
        c.banner(f"{conv}/1")
    lh.wait(lambda: proactive(env, "made"))
    assert [i["message"]["quiet"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"]["reason"] == "made"] == [False]


def test_after_a_restart_too_he_hears_that_it_was_done(lh, env, tmp_path):  # noqa: F811
    """提醒建好了、还没答完入口就停了：起来以后头一句就说已经办了。"""
    c, conv, mid, rid, t = lh.client(), uid(), uid(), uid(), ledger.now_ms()
    c.push_token("ab" * 32)
    lh.app._accept(c.device_id, conv, mid, "明天上午9点提醒我给酒店打电话", "Europe/London", None)
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("chat.reminder", rid, {
            "reminder_id": rid, "conversation_id": conv, "text": "给酒店打电话", "due_ms": t + 86_400_000, "tz": "Europe/London", "status": "active",
            "fired_ms": None, "turn": 1, "created_ms": t, "origin": "asked", "repeat": None}, t)], 1 << 20)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        assert [m["text"] for m in proactive(env, "made")]                    # 开着门以前就说好了：App 一来取就有，问写什么也是这一句
        c.url = again.url
        assert c.banner(f"{conv}/1")["body"] == "这一轮没答完，要办的已经办了"
        assert c.open_push(again.wait(lambda: again.apns.got)[0]["body"])["body"] == "这一轮没答完，要办的已经办了"
    finally:
        again.stop()
