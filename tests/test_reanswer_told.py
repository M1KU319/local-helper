"""他点了“发”、这一轮发给云端重答（server.resend）：成没成都告诉他。点的那台设备还在同步，就是看到了，不推送；走开了，推一条，夜里也推：是他刚点的，不是后台的毛病。
真的 uvicorn + 真的数据库 + 参考客户端；模型、云端、Apple 是假服务。话全是编的。"""

from __future__ import annotations

import threading
import time
from datetime import datetime

import httpx
import pytest
from test_secretary import Lh, uid
from test_secretary_consent import card, chat, click, head, held_back, lh  # noqa: F401
from test_secretary_erase import erase_conversation
from test_secretary_learn import learns
from test_secretary_proactive import proactive

from local_helper import gateway
from local_helper.secretary import consent, ledger, server
from local_helper.vision import ModelUnavailable


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(server, "HEARD", 1.0)


def caught_up(c) -> None:
    """App 连着：取到最新的，带着新的游标再来。"""
    c.sync(c.sync("0")["cursor"])


def asked(lh, c, conv: str) -> str:  # noqa: F811
    """先只在本机答的一轮，他看着它答完。返回那张卡片的编号。"""
    n = len(learns(lh.env))
    chat(lh, c, conv, "我的降压药还剩几天")
    caught_up(c)
    lid = card(lh, n + 1)["learn_id"]
    caught_up(c)
    return lid


def ends(lh, c, monkeypatch, conv: str, lid: str, how: str) -> str:  # noqa: F811
    """点“这次发”，等它有结果（how）。返回该推给他的那一句。"""
    with monkeypatch.context() as m:
        if how == "答好了":
            lh.cloud.answers.append(["吃到", "下周三。"])
        elif how == "云端断了":
            lh.cloud.answers.append(httpx.Response(503, text="busy"))
        elif how == "点了又收回":
            go = held_back(lh, m)
        elif how == "本机模型断了":
            def down(*a, **k):
                raise ModelUnavailable("编的：连不上")
            m.setattr(gateway.Gateway, "resend", down)
        click(lh, c, lid, "once")
        if how == "点了又收回":
            c.set_consent("health", False)
            go.set()
        lh.wait(lambda: not lh.app.resending)
    if how == "答好了":
        assert head(lh.env, conv, 1)["answered_by"] == "cloud"
        return "吃到下周三。"
    assert head(lh.env, conv, 1)["answered_by"] == "local" and "没做成" in proactive(lh.env, "cloud")[-1]["text"]
    return consent.NOT_RESENT


HOWS = ["答好了", "云端断了", "点了又收回", "本机模型断了"]


@pytest.mark.parametrize("hour", [12, 22])
@pytest.mark.parametrize("how", HOWS)
def test_he_left_and_is_told_how_it_ended(lh, env, monkeypatch, how, hour):  # noqa: F811
    """点完就锁了手机：成没成都推一条，夜里也推，同一天第二次也推。"""
    lh.now = datetime.now().astimezone().replace(hour=hour, minute=0)
    c = lh.client()
    c.push_token("ab" * 32)
    for n in (1, 2)[:1 if how == "点了又收回" else 2]:              # 收回了就是这一类不发，下一轮没有卡片可点
        conv = uid()
        body = ends(lh, c, monkeypatch, conv, asked(lh, c, conv), how)
        lh.wait(lambda: len(lh.apns.got) >= n)
        push = c.open_push(lh.apns.got[-1]["body"])
        assert (push["type"], push["conversation_id"], push["message_id"], push["body"]) == ("answer", conv, f"{conv}/1", body)
        time.sleep(1.5)
        assert len(lh.apns.got) == n


@pytest.mark.parametrize("how", HOWS)
def test_he_is_watching_and_the_phone_stays_quiet(lh, env, monkeypatch, how):  # noqa: F811
    """在 Mac 上点的，看着它答完：手机不响。"""
    lh.now = datetime.now().astimezone().replace(hour=12, minute=0)
    phone, mac, conv = lh.client(), lh.client("macos", "Mac mini"), uid()
    phone.push_token("ab" * 32)
    lid = asked(lh, mac, conv)
    ends(lh, mac, monkeypatch, conv, lid, how)
    caught_up(mac)
    time.sleep(1.5)
    assert lh.apns.got == []


@pytest.mark.parametrize("back, hours", [(True, 0), (False, 0), (False, 30)])
def test_a_reanswer_cut_by_a_restart_is_told(lh, env, tmp_path, monkeypatch, back, hours):  # noqa: F811
    """发出去了还没答完，入口重启（停了一会儿、停了一天多）：不替他补发。App 回来同步到了的不推，没回来的推；再重启一次不再说。"""
    c, conv, hold = lh.client(), uid(), threading.Event()
    c.push_token("ab" * 32)
    lid = asked(lh, c, conv)
    lh.cloud.answers.append([hold, "吃到"])
    with monkeypatch.context() as m:
        m.setattr(consent, "reopen", lambda *a: None)               # 进程没了：后面的事都没做
        m.setattr(server, "HEARD", 60.0)
        click(lh, c, lid, "once")
        lh.wait(lambda: lh.cloud.calls == 1)
        m.setattr(gateway.Gateway, "_write", lambda *a: 0)
        hold.set()
        lh.wait(lambda: not lh.app.resending)
        lh.stop()
    assert head(env, conv, 1)["resent"]["state"] == "sending" and lh.apns.got == []
    if hours:
        monkeypatch.setattr(ledger, "now_ms", lambda: int(time.time() * 1000) + hours * 3_600_000)
    for told in (not back, False):
        again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
        c.url = again.url
        try:
            if back:
                caught_up(c)
            time.sleep(1.5)
            assert [c.open_push(x["body"])["body"] for x in again.apns.got] == [consent.NOT_RESENT] * told
        finally:
            again.stop()
    assert head(env, conv, 1)["resent"]["state"] == "interrupted" and learns(env)[0]["status"] == "asked"


@pytest.mark.parametrize("seen", [False, True])
@pytest.mark.parametrize("how", HOWS)
def test_a_restart_right_after_the_result_does_not_lose_it(lh, env, tmp_path, monkeypatch, how, seen):  # noqa: F811
    """有了结果，还在等点的那台设备来取，入口就停了：起来以后接着说，只说一次。停以前那台设备取到了的，它没再连回来也不说。"""
    lh.now = datetime.now().astimezone().replace(hour=12, minute=0)
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lid = asked(lh, c, conv)
    with monkeypatch.context() as m:
        if not seen:
            m.setattr(server, "HEARD", 60.0)
        body = ends(lh, c, m, conv, lid, how)
        if seen:
            caught_up(c)
            lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.told' AND payload->>'heard' = 'true'") == 2)      # 本机答的那一次、重答的这一次
        lh.stop()
    assert lh.apns.got == []
    for n in (0 if seen else 1, 0):
        again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
        try:
            time.sleep(1.8)
            assert [c.open_push(x["body"])["body"] for x in again.apns.got] == [body] * n
        finally:
            again.stop()


def test_a_push_apple_refused_is_told_after_a_restart(lh, env, tmp_path, monkeypatch):  # noqa: F811
    """推送了，Apple 说这会儿不行，等着再送的时候入口停了：起来以后再推，只推一次。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lid = asked(lh, c, conv)
    lh.app.pusher.wait_5xx, lh.apns.replies = 60.0, [(503, "ServiceUnavailable")]
    body = ends(lh, c, monkeypatch, conv, lid, "答好了")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'"))
    lh.stop()
    for n in (1, 0):
        again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
        try:
            time.sleep(1.8)
            assert [c.open_push(x["body"])["body"] for x in again.apns.got] == [body] * n
        finally:
            again.stop()


def test_nothing_is_told_after_a_restart_about_a_turn_erased_since(lh, env, tmp_path, monkeypatch):  # noqa: F811
    """有了结果、还没告诉他，这个对话就彻底删了：起来以后不说。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    lid = asked(lh, c, conv)
    with monkeypatch.context() as m:
        m.setattr(server, "HEARD", 60.0)
        ends(lh, c, m, conv, lid, "答好了")
        lh.stop()
    erase_conversation(env, conv)
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        time.sleep(1.8)
        assert again.apns.got == []
    finally:
        again.stop()


@pytest.mark.parametrize("how", HOWS)
def test_what_the_mac_writes_about_a_reanswer(lh, env, monkeypatch, how):  # noqa: F811
    """在 Mac 上点的、已经走开了：那台 Mac 自己弹（手机不响），写的和推送一样。没重答成的弹在卡片那一条上。"""
    mac, conv = lh.client("macos", "Mac mini"), uid()
    lid = asked(lh, mac, conv)
    body = ends(lh, mac, monkeypatch, conv, lid, how)
    assert mac.banner(f"{conv}/1" if how == "答好了" else proactive(env, "cloud")[-1]["message_id"])["body"] == body
    quiet = [i["message"]["quiet"] for i in mac.sync("0")["items"] if i["type"] == "message" and i["message"]["reason"] == "job_failed"]
    assert quiet == [True] * (how == "云端断了")                       # “秘书”对话里另说的一句：弹的是卡片，它不再弹
