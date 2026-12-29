"""吊销和防重放卡在请求中间时（docs/秘书接口.md 第 1.6、2.5 节）：正文拖着不发完、办到一半、刚要登记连接的时候。
真的 uvicorn + 真的数据库 + 参考客户端，请求直接在套接字上发，好停在正文中间。话全是编的。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import threading
import time

import httpx
import pytest
from conftest import note
from test_secretary import Lh, lh, revoke, uid  # noqa: F401 —— lh 是夹具

from local_helper import auth
from local_helper.secretary import cli
from local_helper.secretary.client import OuterError, follow
from local_helper.secretary.server import SEEN, WINDOW


class Held:
    """一个请求：头发完，正文留着最后 10 个字节不发。"""

    def __init__(self, lh: Lh, raw: bytes, headers: dict):      # noqa: F811
        known, passed = lh.app._known, threading.Event()

        def once(*args):
            out = known(*args)
            passed.set()
            return out
        lh.app._known = once
        self.tail = raw[-10:]
        self.s = socket.create_connection(("127.0.0.1", lh.port))
        self.s.settimeout(10)
        self.s.sendall(("POST /lh HTTP/1.1\r\nHost: x\r\nConnection: close\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                        + f"content-length: {len(raw)}\r\n\r\n").encode() + raw[:-10])
        assert passed.wait(10)                                  # 入口查过设备、正在等正文
        lh.app._known = known

    def finish(self) -> bytes:
        """发完，收下整个回答。"""
        self.s.sendall(self.tail)
        out = b""
        while b := self.s.recv(65536):
            out += b
        self.s.close()
        return out


@pytest.fixture()
def at(env, tmp_path):
    """入口的钟可以拨：at.shift 是拨快几秒。"""
    shift = [0.0]
    h = Lh(env, tmp_path, clock=lambda: time.time() + shift[0])
    h.shift = shift
    yield h
    h.stop()


def flagged(lh: Lh) -> bool:      # noqa: F811
    return any(x.revoked for xs in lh.app.listeners.values() for x in xs)


# ───────────── 吊销 ─────────────

@pytest.mark.parametrize("what", ["读", "写", "接着收"])
def test_a_request_finished_after_the_revocation_does_nothing(lh, env, what):      # noqa: F811
    c, d, conv, gate = lh.client(), lh.client(name="另一台"), uid(), threading.Event()
    lh.cloud.answers.append(["头一段", gate, "后来的"])
    stream = d.send(conv, uid(), "编的：周五带护照")
    for ev in stream:
        if ev["type"] == "delta":
            break
    raw, headers, _, _ = c.seal(*{
        "读": ("GET", "/v1/sync", {"after": "0"}),
        "写": ("POST", "/v1/messages", {"conversation_id": uid(), "message_id": uid(), "text": "编的：吊销以后才发完的"}),
        "接着收": ("GET", f"/v1/conversations/{conv}/turns/1/events", {"after": -1})}[what])
    x, n = Held(lh, raw, headers), env.scalar("SELECT count(*) FROM records")
    revoke(env, c.device_id)
    assert x.finish().startswith(b"HTTP/1.1 401")
    assert env.scalar("SELECT count(*) FROM records") == n
    gate.set()
    assert follow(stream)["end"]["type"] == "done"               # 别的设备照常


@pytest.mark.parametrize("path, slow", [("/v1/sync", "_sync"), ("/v1/decisions", "_decisions")])
def test_a_device_revoked_while_its_answer_is_made_does_not_get_it(lh, env, monkeypatch, path, slow):      # noqa: F811
    c, real, inside, go = lh.client(), getattr(lh.app, slow), threading.Event(), threading.Event()
    cli.remind(env.pool, lh.settings, "编的：交周报", at="2027-01-05T09:00")

    def held(*args):
        out = real(*args)
        inside.set()
        assert go.wait(10)
        return out
    monkeypatch.setattr(lh.app, slow, held)
    got = {}

    def ask():
        try:
            got["out"] = c.call("GET", path, {"after": "0"} if slow == "_sync" else {})
        except OuterError as e:
            got["status"] = e.status
    t = threading.Thread(target=ask)
    t.start()
    assert inside.wait(10)
    revoke(env, c.device_id)
    try:
        lh.wait(lambda: flagged(lh))
    finally:
        go.set()
        t.join(10)
    assert got == {"status": 401}


def test_a_device_revoked_just_before_its_stream_starts_gets_none_of_it(lh, env, monkeypatch):      # noqa: F811
    """查过了、还没开始答的那一下吊销：那时断开的是登记过的连接，这一条也要在里面。"""
    c, d, conv, gate = lh.client(), lh.client(name="另一台"), uid(), threading.Event()
    lh.cloud.answers.append(["头一段", gate, "后来的"])
    stream = d.send(conv, uid(), "编的")
    for ev in stream:
        if ev["type"] == "delta":
            break
    route, cut, done = lh.app.route, lh.app.cut_revoked, asyncio.Event()

    async def cut_and_say():
        await cut()
        done.set()

    async def late(caller, env_, reply, receive):
        if caller.keyid == c.device_id:
            await asyncio.to_thread(revoke, env, c.device_id)
            await done.wait()
        await route(caller, env_, reply, receive)
    monkeypatch.setattr(lh.app, "cut_revoked", cut_and_say)
    monkeypatch.setattr(lh.app, "route", late)
    try:
        with pytest.raises(OuterError) as e:
            next(c.events(conv, 1))
        assert e.value.status == 401
    finally:
        gate.set()
        follow(stream)


def test_the_entrance_exits_when_it_cannot_tell_who_was_revoked(lh, env, monkeypatch):      # noqa: F811
    """吊销的通知到了、数据库却查不成：不当成断开了，整个进程退出（连接全断），launchd 再拉起来。"""
    c = lh.client()

    def broken(*_):
        raise RuntimeError("编的：连接池满了")
    monkeypatch.setattr(lh.app, "_revoked", broken)
    revoke(env, c.device_id)
    lh.wait(lambda: lh.died)


# ───────────── 防重放 ─────────────

def skipped(at: Lh, env) -> tuple[bytes, dict, object]:
    """一个“跳过下一次”的请求：（正文，头，现在的到点日子）。"""
    c = at.client()
    p = cli.remind(env.pool, at.settings, "编的：倒垃圾", at="2027-01-05T09:00", repeat="daily", tz="Europe/London")
    at.app.catch_up()
    raw, headers, _, _ = c.seal("PATCH", f"/v1/reminders/{p['reminder_id']}", {"skip": "next", "due_ms": p["due_ms"]})
    return raw, headers, lambda: env.scalar("SELECT to_char(to_timestamp(due_ms / 1000) AT TIME ZONE 'Europe/London', 'MM-DD') AS d"
                                            " FROM chat_reminders WHERE reminder_id = %s", p["reminder_id"])


def test_a_replay_whose_body_is_held_back_past_the_window_is_refused(at, env):
    raw, headers, due = skipped(at, env)
    assert httpx.post(at.url, content=raw, headers=headers).status_code == 200 and due() == "01-06"
    x = Held(at, raw, headers)                                   # 头在时间窗里
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM seen_requests")                # 拖到记着它的那一行也过期了
    at.shift[0] = WINDOW + 1
    assert x.finish().startswith(b"HTTP/1.1 408")
    assert due() == "01-06"


def test_a_replay_that_waits_for_the_database_past_the_window_is_refused(at, env, monkeypatch):
    raw, headers, due = skipped(at, env)
    assert httpx.post(at.url, content=raw, headers=headers).status_code == 200
    admit = at.app._admit

    def slow(*args):
        at.shift[0] = WINDOW + 1
        with env.pool.connection() as conn:
            conn.execute("DELETE FROM seen_requests")
        return admit(*args)
    monkeypatch.setattr(at.app, "_admit", slow)
    assert httpx.post(at.url, content=raw, headers=headers).status_code == 408
    assert due() == "01-06"


def test_a_request_is_remembered_for_as_long_as_it_could_be_replayed(at, env):
    """设备的钟快到头：同一个请求在时间窗里能来两次，中间隔得最久。记着它的那一行这时还在；再过一会儿就删了。"""
    c = at.client()
    raw, headers, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"}, created=int(time.time()) + WINDOW - 1)
    assert httpx.post(at.url, content=raw, headers=headers).status_code == 200
    at.shift[0] = 2 * WINDOW - 3
    r = httpx.post(at.url, content=raw, headers=headers)
    assert r.status_code == 401
    at.shift[0] = SEEN + 5
    c.offset_ms = int(at.shift[0] * 1000)
    c.hello()
    assert env.scalar("SELECT count(*) FROM seen_requests") == 1   # 只剩刚才这个 hello


@pytest.mark.parametrize("path, table", [("/v1/blobs/sha256:", "blobs"), ("/v1/batches/sha256:", "batches")])
def test_a_token_revoked_while_a_body_is_being_sent_stores_nothing(env, path, table):
    """8090 也一样：正文收完再查一次令牌。"""
    with env.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的采集端", "server")
        token = auth.create_token(conn, dev, ["write"])
    h = {"Authorization": f"Bearer {token}", "Local-Helper-Source": "iphone:notes"}

    data = json.dumps(note("n1", "编的一条")).encode()

    def body():
        yield data[:10]
        with env.pool.connection() as conn:
            auth.revoke_device(conn, dev)
        yield data[10:]
    assert env.http.put(path + hashlib.sha256(data).hexdigest(), content=body(), headers=h).status_code == 401
    assert env.scalar(f"SELECT count(*) FROM {table}") == 0
