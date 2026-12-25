"""一轮有了结果（答完了、没答完），告诉过他没有（server._tell、consent.untold）：记在总账里，入口什么时候停都不丢、不说两遍。没答完、要办的已经办了的，
不叫他再说一遍，也不说成两条；只办了一些的，不说成都办了。点了发的重答见 test_reanswer_told.py。真的 uvicorn + 真的数据库 + 参考客户端；模型、云端、Apple 是假服务。话全是编的。"""

from __future__ import annotations

import re
import threading
import time

import httpx
import pytest
from test_secretary import ASKED, CORRECT, REMEMBER, Lh, cut_off, lh, uid  # noqa: F401
from test_secretary_again import changes, cloud_down, items, put  # noqa: F401
from test_secretary_consent import chat, lh as consenting  # noqa: F401
from test_secretary_proactive import proactive

from local_helper import erase
from local_helper.projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from local_helper.secretary import CONVERSATION, GATEWAY, MESSAGE, SERVER, ledger, push, server, told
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


def offline(lh, tries: list, until: int = 1 << 30):  # noqa: F811
    """连不上 Apple，第 until 次起连上了。tries：每一次的 apns-collapse-id。"""
    ok = lh.apns.handle

    def flaky(request):
        tries.append(request.headers.get("apns-collapse-id"))
        if len(tries) < until:
            raise httpx.ConnectError("编的：没有网")
        return ok(request)
    lh.app.apns._http["sandbox"]._transport.handler = flaky


@pytest.mark.parametrize("answered", [True, False])
def test_a_result_is_pushed_once_the_network_is_back(lh, env, tmp_path, monkeypatch, answered):  # noqa: F811
    """推的时候没有网：不算告诉过，过一会儿再推，推到了才算，手机上只留一条。"""
    monkeypatch.setattr(push, "AWAY_WAIT", 0.5)
    c, conv, gate, tries = lh.client(), uid(), threading.Event(), []
    c.push_token("ab" * 32)
    offline(lh, tries, 3)
    lh.cloud.answers.append(["半句", gate, "后半句"] if answered else ["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), "讲个故事")
    gate.set()
    lh.wait(lambda: len(tries) == 2)
    assert marks(env) == []
    (m,) = lh.wait(lambda: marks(env))
    assert m["heard"] is False and tries == [f"{conv}/1"] * 3
    assert [c.open_push(x["body"])["body"] for x in lh.apns.got] == ["半句后半句" if answered else told.UNANSWERED]
    lh.stop()
    assert restart(env, tmp_path, c) == []


@pytest.mark.parametrize("why", ["没有网", "Apple 不收"])
def test_a_result_no_phone_got_is_still_to_be_told(lh, env, tmp_path, monkeypatch, why):  # noqa: F811
    """断电以后 Mac 先起来，路由器还没好；Apple 说证书不对：一台手机都没收到，不算告诉过。再起来接着推，推到了就不再说。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lh.app._accept(c.device_id, conv, uid(), "明早九点叫我给酒店打电话", "Europe/London", None)      # 写下了，还没答
    lh.stop()

    async def lost(*a, **k):
        return (None, "ConnectError: 没有网") if why == "没有网" else (403, "BadCertificate")
    with monkeypatch.context() as m:
        m.setattr(push.Apns, "post", lost)
        assert restart(env, tmp_path, c) == []
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'") == 1 and marks(env) == []
    assert restart(env, tmp_path, c) == [told.UNANSWERED]
    assert restart(env, tmp_path, c) == []


@pytest.mark.parametrize("why", ["没有网", "Apple 不收"])
def test_he_opened_the_app_before_the_push_got_through(lh, env, tmp_path, monkeypatch, why):  # noqa: F811
    """推不到的这一阵里他自己打开 App 看到了：不再推，以后起来也不说。"""
    monkeypatch.setattr(push, "AWAY_WAIT", 0.8)
    c, conv, gate, tries = lh.client(), uid(), threading.Event(), []
    c.push_token("ab" * 32)
    if why == "没有网":
        offline(lh, tries)
    else:
        lh.apns.replies = [(403, "BadCertificate")]
    lh.cloud.answers.append(["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), "讲个故事")
    gate.set()
    lh.wait(lambda: tries or lh.apns.got)
    time.sleep(0.4)
    assert marks(env) == []
    c.sync(c.sync("0")["cursor"])
    assert lh.wait(lambda: marks(env))[0]["heard"] is True
    n = len(tries) + len(lh.apns.got)
    time.sleep(1.2)
    assert len(tries) + len(lh.apns.got) == n
    lh.stop()
    assert restart(env, tmp_path, c) == []


@pytest.mark.parametrize("seen", [True, False])
def test_a_sentence_that_was_never_started_is_told_like_the_others(lh, env, tmp_path, seen):  # noqa: F811
    """头一句写下了、没跑起来，他又说了一句，再点重发头一句：断了。他看到了：以后起来不再说。没等看到就走了：推一条，只推一次。"""
    c, conv, mid = lh.client(), uid(), uid()
    c.push_token("ab" * 32)
    lh.app._accept(c.device_id, conv, mid, "编的第一句", "Europe/London", None)
    lh.cloud.answers.append(["第二句的回答"])
    follow(c.send(conv, uid(), "编的第二句"))
    c.sync(c.sync("0")["cursor"])
    lh.wait(lambda: marks(env))
    assert follow(c.send(conv, mid, "编的第一句"))["end"]["error"] == "interrupted"
    if seen:
        c.sync(c.sync("0")["cursor"])
    lh.wait(lambda: len(marks(env)) == 2)
    assert [c.open_push(x["body"])["body"] for x in lh.apns.got] == [told.UNANSWERED] * (not seen)
    follow(c.send(conv, mid, "编的第一句"))                                 # 再点一次：不是新的结果
    time.sleep(1.5)
    lh.stop()
    assert len(lh.apns.got) == (not seen) and restart(env, tmp_path, c) == []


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

ALL, SOME = "这一轮没答完，要办的 1 件已经办了", "这一轮没答完，办了 1 件，别的可能没办。打开看看"


def gone(prompt: str) -> httpx.Response:
    return httpx.Response(503, text="down")


def one_of_two(prompt: str) -> dict:
    """认改动：看牙那条取消，另一条没说清是哪一条。"""
    return changes({"action": "cancel", "target": re.search(r"(r\d+)[^\n]*看牙", prompt)[1]}, {"action": "cancel", "target": None})


@pytest.mark.parametrize("what", ["没说几点", "模型断了", "记的时候断了", "没说清改哪条"])
def test_a_turn_that_did_only_some_of_it_says_so(lh, env, what):  # noqa: F811
    """他说了两件，办了一件，云端断了：推给手机的、Mac 上弹的都不说成都办了，对话里写着还有什么没办。"""
    c, conv, gate, did = lh.client(), uid(), threading.Event(), "建了提醒「给酒店打电话」"
    c.push_token("ab" * 32)
    lh.local.remind, lh.local.answers[ASKED] = True, items(("给酒店打电话", "明天上午9点"))
    if what == "没说几点":
        said, rest = "明天上午9点提醒我给酒店打电话，还有提醒我交房租", "有 1 条提醒没建，要的话再说一下哪天几点"
        lh.local.answers[ASKED] = items(("给酒店打电话", "明天上午9点"), ("交房租", None))
    elif what == "模型断了":
        put(lh, env, "看牙", 48, None)
        said, did, rest = "看牙取消吧，明天下午3点提醒我去接孩子", "取消了", "没看完这句话里有没有要提醒的，有就再说一遍"
        lh.local.correct, lh.local.answers[CORRECT], lh.local.answers[ASKED] = True, changes({"action": "cancel"}), gone
    elif what == "记的时候断了":
        said, rest = "明天上午9点提醒我给酒店打电话，记住我住酒店要高楼层", "没看完这句话里有没有要记住的，有就再说一遍"
        lh.local.remember, lh.local.answers[REMEMBER] = True, gone
    else:
        put(lh, env, "看牙", 48, None), put(lh, env, "交房租", 48, None), put(lh, env, "交房租", 72, None)
        said, did, rest = "看牙取消吧，交房租那条也取消", "取消了", "有 1 处要改的没动，要你再说一遍怎么改"
        lh.local.remind, lh.local.correct, lh.local.answers[CORRECT] = False, True, one_of_two
    lh.cloud.answers.append(["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), said)
    gate.set()
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    (m,) = proactive(env, "made")
    assert did in m["text"] and m["text"].endswith(f"还没办的：{rest}。")
    assert push["body"] == m["summary"] == c.banner(f"{conv}/1")["body"] == SOME


def test_what_was_left_the_first_time_is_still_left_when_he_repeats_it(lh, env, cloud_down):  # noqa: F811
    """头一遍取消了一条、另一条没说清、要新建的没看成；原话再说一遍，这次建好了，又没答完：没说清的那一处还是没办，不说成都办了。"""
    c, conv, text = lh.client(), uid(), "看牙取消吧，交房租那条也取消，明天下午3点提醒我去接孩子"
    put(lh, env, "看牙", 48, None), put(lh, env, "交房租", 48, None), put(lh, env, "交房租", 72, None)
    lh.local.remind = lh.local.correct = True
    lh.local.answers[ASKED], lh.local.answers[CORRECT] = gone, one_of_two
    cloud_down(True)
    follow(c.send(conv, uid(), text))
    lh.local.answers[ASKED] = items(("去接孩子", "明天下午3点"))
    follow(c.send(conv, uid(), text))
    one, two = proactive(env, "made")
    assert "取消了" in one["text"] and "看牙" in one["text"] and "要改的没动" in one["text"] and "有没有要提醒的" in one["text"]
    assert "建了提醒「去接孩子」" in two["text"] and two["text"].endswith("还没办的：有 1 处要改的没动，要你再说一遍怎么改。") and two["summary"] == SOME


def test_an_unanswered_turn_that_did_it_does_not_ask_him_to_repeat(lh, env):  # noqa: F811
    """提醒建好了，云端断了：推给手机的、Mac 上弹的是同一句，说已经办了几件。另说的那一句（made）不单独弹。"""
    c, conv, gate = lh.client(), uid(), threading.Event()
    c.push_token("ab" * 32)
    reminds(lh, "给酒店打电话")
    lh.cloud.answers.append(["半句", gate, httpx.ReadError("编的：断了")])
    cut_off(c, conv, uid(), "明天上午9点提醒我给酒店打电话")
    gate.set()
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    (m,) = proactive(env, "made")
    assert push["body"] == m["summary"] == ALL and "不用再说一遍" in m["text"] and "还没办的" not in m["text"]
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
    assert c.banner(f"{conv}/1")["body"] == ALL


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


@pytest.mark.parametrize("sent", [True, False])
def test_after_a_restart_too_he_hears_that_it_was_done(lh, env, tmp_path, sent):  # noqa: F811
    """提醒建好了、还没答完入口就停了：起来以后头一句就说已经办了。停在发给云端以后：总账里记着看完了哪几步，说都办了；停在那以前：不知道
    还有没有别的，不说都办了。"""
    c, conv, mid, rid, t = lh.client(), uid(), uid(), uid(), ledger.now_ms()
    c.push_token("ab" * 32)
    lh.app._accept(c.device_id, conv, mid, "明天上午9点提醒我给酒店打电话", "Europe/London", None)
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("chat.reminder", rid, {
            "reminder_id": rid, "conversation_id": conv, "text": "给酒店打电话", "due_ms": t + 86_400_000, "tz": "Europe/London", "status": "active",
            "fired_ms": None, "turn": 1, "created_ms": t, "origin": "asked", "repeat": None}, t), ledger.record("audit.asked", f"{conv}/1", {
                "conversation": conv, "turn": 1, "again": [], "pending_out": [], "unclear": [], "error": None}, t)], 1 << 20)
        if sent:
            ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record(TURN, f"{conv}/1", {
                "conversation": conv, "turn": 1, "status": "sent", "question": "x", "codes": [], "cloud_called": True, "outgoing": {"model": "m", "messages": []},
                "remind_check": {"ran": True, "because": "plan", "correct": None, "remember": None}}, t, source=GW_SOURCE)], 1 << 20)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        assert [m["text"] for m in proactive(env, "made")]                    # 开着门以前就说好了：App 一来取就有，问写什么也是这一句
        c.url = again.url
        assert c.banner(f"{conv}/1")["body"] == (ALL if sent else SOME)
        assert c.open_push(again.wait(lambda: again.apns.got)[0]["body"])["body"] == (ALL if sent else SOME)
    finally:
        again.stop()
