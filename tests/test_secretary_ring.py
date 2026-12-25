"""到点响、在 App 里点（跳过、推迟、完成、取消）、推送没送成再送（docs/秘书后台.md「明说的提醒」、docs/秘书接口.md 第 3.4、4.4 节）。
真的 uvicorn + 真的数据库 + 参考客户端；APNs 是假服务。话全是编的。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from test_secretary import KEY_ID, TEAM, TOPIC, Lh
from test_secretary_proactive import proactive, reminders

from local_helper.secretary import INBOX, REMINDER, SERVER, heartbeat, ledger, push, retime, when
from local_helper.secretary.client import ApiError

LONDON = ZoneInfo("Europe/London")


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def make(env, text: str, due: datetime, **more) -> str:
    rid = str(uuid.uuid4())
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": INBOX, "text": text, "due_ms": ledger.ms(due), "tz": when.local_zone(), "status": "active",
            "fired_ms": None, "turn": None, "created_ms": ledger.now_ms(), "origin": "asked", "repeat": None, **more}, ledger.now_ms())], 1 << 20)
    return rid


def head(env, rid: str) -> dict:
    return env.scalar("SELECT payload FROM records WHERE kind = 'chat.reminder' AND ext_id = %s ORDER BY t_captured DESC, seq DESC LIMIT 1", rid)


def versions(env, rid: str) -> int:
    return env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder' AND ext_id = %s", rid)


def tomorrow(h: int, mi: int = 0, days: int = 1) -> datetime:
    return (datetime.now().astimezone() + timedelta(days=days)).replace(hour=h, minute=mi, second=0, microsecond=0)


def after(p: dict, now: datetime, n: int) -> list[str]:
    """照这条提醒现在的样子，接下来 n 次在什么时候响：先是 due_ms，响过以后照规则往后排（和 Entrance._fire 一样）。"""
    out, t = [], datetime.fromtimestamp(p["due_ms"] / 1000, now.tzinfo)
    while t is not None and len(out) < n:
        out.append(f"{t:%m-%d %H:%M}")
        t = when.next_time(p["repeat"], str(now.tzinfo), t)
    return out


# ───────────── 在 App 里点：来两遍、两台设备各点一次 ─────────────

def test_skip_only_the_one_on_screen(lh, env):
    """跳过的是他在界面上看到的那一次：同一个请求又来一遍、另一台设备也点了、那一次已经不是下一次了，都不再跳一次。"""
    c, d = lh.client(), lh.client("macos", "测试 Mac")
    first = tomorrow(8)
    rid = make(env, "吃药", first, repeat=when.cli_repeat("daily", first, None))
    seen = ledger.ms(first)
    out = c.reminder(rid, skip="next", due_ms=seen)["reminder"]
    assert (out["due_ms"], out["status"], out["skipped_ms"]) == (ledger.ms(tomorrow(8, days=2)), "active", seen)
    n = versions(env, rid)
    assert c.reminder(rid, skip="next", due_ms=seen)["reminder"] == out == d.reminder(rid, skip="next", due_ms=seen)["reminder"]
    assert versions(env, rid) == n
    with pytest.raises(ApiError) as e:                       # 没说是哪一次：不猜
        c.reminder(rid, skip="next")
    assert e.value.status == 400
    for bad in (None, "x", 1.5, True, -1, 1 << 60):
        with pytest.raises(ApiError) as e:
            c.call("PATCH", f"/v1/reminders/{rid}", {"skip": "next", "due_ms": bad})
        assert e.value.status == 400
    assert versions(env, rid) == n
    # 跳过以后照规则往后排，跳过的那次不会又冒出来
    assert after(head(env, rid), first, 2) == [f"{tomorrow(8, days=k):%m-%d %H:%M}" for k in (2, 3)]
    # 整条取消了：再跳也不动
    c.reminder(rid, status="cancelled")
    assert d.reminder(rid, skip="next", due_ms=out["due_ms"])["reminder"]["status"] == "cancelled"


def test_skipping_the_last_one_ends_it(lh, env):
    c = lh.client()
    first = tomorrow(8)
    rid = make(env, "吃药", first, repeat=when.cli_repeat("daily", first, first + timedelta(hours=1)))
    assert c.reminder(rid, skip="next", due_ms=ledger.ms(first))["reminder"]["status"] == "done"


def test_the_same_press_twice(lh, env):
    """完成、取消、推迟各来两遍：和一遍一样，不多写一版，也不多记一条更正。"""
    c, d = lh.client(), lh.client("macos", "测试 Mac")
    now = datetime.now().astimezone().replace(microsecond=0)
    rung = {"fired_ms": ledger.ms(now - timedelta(minutes=1))}
    daily = when.cli_repeat("daily", now - timedelta(minutes=1), None)
    corrections = "SELECT count(*) FROM records WHERE kind = 'chat.correction'"
    for more in ({}, {"repeat": daily}):
        due = now + timedelta(days=1) - timedelta(minutes=1) if more else now - timedelta(minutes=1)
        for want in ({"status": "done"}, {"status": "cancelled"}, {"due_ms": ledger.ms(now + timedelta(minutes=30))}):
            rid = make(env, "喝水", due, **rung, **more)
            one = c.reminder(rid, **want)["reminder"]
            n, k = versions(env, rid), env.scalar(corrections)
            assert n == 2 and one == c.reminder(rid, **want)["reminder"] == d.reminder(rid, **want)["reminder"], want
            assert (versions(env, rid), env.scalar(corrections)) == (n, k), want


def test_a_late_postpone_does_not_ring_again(lh, env):
    """推迟的请求晚到了一遍，那时推迟的那一次已经响过：不再响一遍。"""
    c = lh.client()
    now = datetime.now().astimezone().replace(microsecond=0)
    for more in ({}, {"repeat": when.cli_repeat("daily", now - timedelta(minutes=1), None)}):
        rid = make(env, "伸懒腰", now + timedelta(days=1) if more else now - timedelta(minutes=1), fired_ms=ledger.ms(now - timedelta(minutes=1)), **more)
        to = ledger.now_ms() + 700
        c.reminder(rid, due_ms=to)
        lh.wait(lambda: head(env, rid)["fired_ms"])
        said = len(proactive(env, "reminder"))
        out = c.reminder(rid, due_ms=to)["reminder"]
        assert out["fired_ms"] and len(proactive(env, "reminder")) == said
        time.sleep(0.5)
        assert len(proactive(env, "reminder")) == said


# ───────────── 推迟重复的提醒：只影响那一次 ─────────────

NOW = datetime(2026, 12, 9, 14, 20, tzinfo=LONDON)            # 星期三


def every(rule: str, first: datetime, **p) -> dict:
    r = when.cli_repeat(rule, first, None)
    return {"text": "吃药", "tz": "Europe/London", "status": "active", "due_ms": ledger.ms(first), "fired_ms": None, "repeat": r, **p}


def at(d: int, h: int, mi: int = 0) -> datetime:
    return datetime(2026, 12, d, h, mi, tzinfo=LONDON)


def rung(p: dict, t: datetime) -> dict:
    """在 t 响了一次以后的样子（和 Entrance._fire 一样推进）。"""
    nxt = when.next_time(p["repeat"], p["tz"], t)
    return {**p, "fired_ms": ledger.ms(t), **({"due_ms": ledger.ms(nxt)} if nxt else {"status": "done", "done_by": "repeat_end"})}


def press(p: dict, t: datetime, **want) -> dict:
    return {**p, **retime.pressed(p, want, t)}


def test_postponing_the_one_that_rang_leaves_the_rest_alone():
    p = rung(every("12h", at(9, 8)), at(9, 8))               # 早晚 8 点的药，早上 8 点那次响了
    q = press(p, at(9, 8, 5), due_ms=ledger.ms(at(10, 9)))   # 「明天上午 9 点」
    assert after(q, at(9, 9), 5) == ["12-09 20:00", "12-10 08:00", "12-10 09:00", "12-10 20:00", "12-11 08:00"]
    q = press(p, at(9, 8, 5), due_ms=ledger.ms(at(9, 8, 15)))      # 「10 分钟后」
    assert after(q, at(9, 9), 3) == ["12-09 08:15", "12-09 20:00", "12-10 08:00"]


def test_moving_the_next_one_moves_only_that_one():
    p = every("daily", at(9, 20))
    assert after(press(p, NOW, due_ms=ledger.ms(at(9, 18))), NOW, 3) == ["12-09 18:00", "12-10 20:00", "12-11 20:00"]
    late = press(p, NOW, due_ms=ledger.ms(at(10, 21)))       # 挪到明天的那次以后：原来那次不再响，明天的照响
    assert after(late, NOW, 3) == ["12-10 20:00", "12-10 21:00", "12-11 20:00"]
    # 又挪了一次（另一台设备）：换成新的时刻，不是再加一次
    assert after(press(press(p, NOW, due_ms=ledger.ms(at(9, 18))), NOW, due_ms=ledger.ms(at(9, 19))), NOW, 2) == ["12-09 19:00", "12-10 20:00"]


def test_postponing_twice_and_after_done():
    p = rung(every("daily", at(8, 8)), at(9, 8))
    a = press(p, at(9, 8, 1), due_ms=ledger.ms(at(9, 8, 11)))
    b = press(a, at(9, 8, 2), due_ms=ledger.ms(at(9, 9)))    # 改主意：一小时后
    assert after(b, NOW, 2) == ["12-09 09:00", "12-10 08:00"]
    c = rung(b, at(9, 9))                                    # 响了，再推一次
    assert after(press(c, at(9, 9, 1), due_ms=ledger.ms(at(9, 9, 30))), NOW, 2) == ["12-09 09:30", "12-10 08:00"]
    # 响过、标了完成的：再改时间，挪的是还没响的下一次
    d = press(p, at(9, 8, 1), status="done")
    assert after(press(d, at(9, 8, 2), due_ms=ledger.ms(at(10, 10))), NOW, 2) == ["12-10 10:00", "12-11 08:00"]


def test_skipping_the_next_one_leaves_the_one_that_rang():
    """今天那一次响了、还没标完成，跳过明天那一次：今天的还是等着标，标得上；后天照响。"""
    p = rung(every("daily", at(9, 8)), at(9, 8))
    q = press(p, at(9, 8, 1), skip="next", due_ms=p["due_ms"])
    assert (retime.waiting(q), q.get("done_ms"), q["skipped_ms"], after(q, NOW, 2)) == (True, None, ledger.ms(at(10, 8)), ["12-11 08:00", "12-12 08:00"])
    assert press(q, at(9, 8, 2), skip="next", due_ms=p["due_ms"]) == q               # 同一下又送了一遍
    done = press(q, at(9, 8, 3), status="done")
    assert not retime.waiting(done) and done["due_ms"] == q["due_ms"]
    # 标过完成的再跳：完成的时刻不变
    assert press(done, at(9, 8, 4), skip="next", due_ms=done["due_ms"])["done_ms"] == done["done_ms"]


def test_the_last_one_can_be_postponed_and_finished():
    p = every("daily", at(9, 8))
    p["repeat"] = when.cli_repeat("daily", at(9, 8), at(9, 9))
    p = rung(p, at(9, 8))
    assert p["status"] == "done"
    q = press(p, at(9, 8, 1), due_ms=ledger.ms(at(9, 8, 30)))
    assert (q["status"], q["done_by"], after(q, NOW, 3)) == ("active", None, ["12-09 08:30"])
    assert rung(q, at(9, 8, 30))["status"] == "done"
    assert press(p, at(9, 8, 1), status="done")["done_ms"] == ledger.ms(at(9, 8, 1))


# ───────────── 夏令时：一次都不少，也不会从此不响 ─────────────

@pytest.mark.parametrize("rule, first, want", [
    # 2026-10-25 伦敦 1 点到 2 点走两遍：1 点半那次只响一次
    ("daily", datetime(2026, 10, 24, 1, 30), ["10-24 01:30 +0100", "10-25 01:30 +0100", "10-26 01:30 +0000", "10-27 01:30 +0000"]),
    ("daily", datetime(2026, 10, 24, 8, 0), ["10-24 08:00 +0100", "10-25 08:00 +0000", "10-26 08:00 +0000"]),
    # 2027-03-28 伦敦没有 1 点半：那天在 2 点半响，第二天回到 1 点半
    ("daily", datetime(2027, 3, 27, 1, 30), ["03-27 01:30 +0000", "03-28 02:30 +0100", "03-29 01:30 +0100"]),
])
def test_clock_changes(rule, first, want):
    p = every(rule, first.replace(tzinfo=LONDON))
    got = [first.replace(tzinfo=LONDON)]
    while len(got) < len(want):
        nxt = when.next_time(p["repeat"], "Europe/London", got[-1])
        assert nxt is not None and nxt.timestamp() > got[-1].timestamp()
        got.append(nxt)
    assert [f"{t:%m-%d %H:%M %z}" for t in got] == want


# ───────────── 到点：一条坏的不挡别的；晚了写上原定的时刻 ─────────────

def test_one_that_cannot_ring_does_not_stop_the_others(lh, env, monkeypatch):
    say, bad = lh.app.say, ["坏的那条"]

    def broken(conv, reason, text, *a, **kw):
        if bad and bad[0] in text:
            raise RuntimeError("编的")
        return say(conv, reason, text, *a, **kw)
    monkeypatch.setattr(lh.app, "say", broken)
    now = datetime.now().astimezone()
    one, two = make(env, "坏的那条", now - timedelta(seconds=3)), make(env, "好的那条", now - timedelta(seconds=2))
    lh.wait(lambda: head(env, two)["fired_ms"])
    lh.wait(lambda: proactive(env, "job_failed"))
    assert head(env, one)["fired_ms"] is None and [m["text"] for m in proactive(env, "reminder")] == ["提醒：好的那条"]
    (told,) = proactive(env, "job_failed")
    assert "到点了没发成" in told["text"] and "编的" not in told["text"]
    bad.clear()                                              # 好了：下一次照响
    lh.app.fire_due()
    lh.wait(lambda: head(env, one)["fired_ms"])


def test_a_late_one_says_when_it_was_due(lh, env):
    due = datetime.now().astimezone() - timedelta(hours=3)
    make(env, "交房租", due)
    make(env, "买牛奶", datetime.now().astimezone() - timedelta(seconds=5))
    lh.wait(lambda: len(proactive(env, "reminder")) == 2)
    assert {m["text"] for m in proactive(env, "reminder")} == {f"提醒：交房租（原定 {when.day_time(due, datetime.now())}）", "提醒：买牛奶"}


# ───────────── 推送没送成 ─────────────

@pytest.fixture()
def quick(monkeypatch):
    monkeypatch.setattr(push, "RING_WAITS", (0.2,))


def sent(env) -> list[dict]:
    return env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'push.sent'")


def test_a_ring_is_pushed_until_it_gets_through(lh, env, quick):
    """断网、Apple 出 5xx：到点的提醒接着送，送成了就停，手机上只留一条（apns-collapse-id）；别的主动消息不重送。"""
    c = lh.client()
    c.push_token("ab" * 32)
    ok, tries = lh.apns.handle, []

    def flaky(request):
        tries.append(request.headers.get("apns-collapse-id"))
        if len(tries) == 1:
            raise httpx.ConnectError("断网")
        return httpx.Response(503, json={"reason": "ServiceUnavailable"}) if len(tries) < 4 else ok(request)
    lh.app.apns._http["sandbox"]._transport.handler = flaky
    make(env, "吃药", datetime.now().astimezone())
    lh.wait(lambda: lh.apns.got)
    time.sleep(0.6)
    (m,) = proactive(env, "reminder")
    assert len(tries) == 4 and set(tries) == {m["message_id"]} and len(lh.apns.got) == 1
    lh.wait(lambda: [x["status"] for x in sent(env)][-1:] == [200])
    # 别的主动消息：连不上就算了
    tries.clear()
    lh.now = datetime.now().astimezone().replace(hour=12)                # 后台的毛病只在平常找他的时段里推送
    lh.app.failed("编的", "编的毛病", since=None, seen=set())
    lh.wait(lambda: tries)
    time.sleep(0.6)
    assert tries == [None]


@pytest.mark.parametrize("how", ["done", "cancelled", "postponed"])
def test_pushing_stops_when_he_has_dealt_with_it(lh, env, quick, how):
    c = lh.client()
    c.push_token("ab" * 32)
    tries = []

    def down(request):
        tries.append(1)
        raise httpx.ConnectError("断网")
    lh.app.apns._http["sandbox"]._transport.handler = down
    rid = make(env, "吃药", datetime.now().astimezone())
    lh.wait(lambda: tries)
    c.reminder(rid, **({"due_ms": ledger.now_ms() + 3_600_000} if how == "postponed" else {"status": how}))
    time.sleep(0.3)
    n = len(tries)
    time.sleep(0.8)
    assert len(tries) == n


def test_pushing_ends_after_half_an_hour(lh, env, monkeypatch):
    monkeypatch.setattr(push, "RING_WAITS", (0.1,))
    monkeypatch.setattr(push, "RING_FOR", 2.0)          # 机器忙的时候也来得及再送几次
    c = lh.client()
    c.push_token("ab" * 32)
    tries = []

    def down(request):
        tries.append(time.monotonic())
        raise httpx.ConnectError("断网")
    lh.app.apns._http["sandbox"]._transport.handler = down
    make(env, "吃药", datetime.now().astimezone())
    lh.wait(lambda: tries)
    time.sleep(3)
    n = len(tries)
    time.sleep(0.6)
    assert 2 <= len(tries) == n
    assert {x["status"] for x in sent(env)} == {None}
    monkeypatch.setattr("local_helper.secretary.heartbeat.RING_FOR", 2.0)
    heartbeat.beat(lh.app, datetime.now().astimezone() + timedelta(minutes=1), force=True)
    assert any("没发到手机" in m["text"] for m in proactive(env, "job_failed"))


def test_a_ring_not_pushed_before_a_restart_is_pushed_after(lh, env, quick):
    """推送排在内存里：响了、还没送成一次，入口就停了。再起来接着送；送到过的那台、别的主动消息、已经处理了的、半小时以前响的不送。"""
    c, d = lh.client(), lh.client(name="另一台")
    c.push_token("ab" * 32)
    d.push_token("cd" * 32)
    ok = lh.apns.handle

    def half(request):                                       # 只有第一台送得到
        if ("cd" * 32) in str(request.url):
            raise httpx.ConnectError("断网")
        return ok(request)
    lh.app.apns._http["sandbox"]._transport.handler = half
    make(env, "吃药", datetime.now().astimezone())
    lh.wait(lambda: lh.apns.got)
    over = make(env, "办完了的", datetime.now().astimezone())
    lh.wait(lambda: len(proactive(env, "reminder")) == 2)
    c.reminder(over, status="done")
    lh.wait(lambda: len(sent(env)) >= 2)
    lh.server.should_exit = True
    lh.thread.join(10)
    lh.apns.got.clear()
    lh.app.apns = push.Apns(TEAM, TOPIC, {"sandbox": (KEY_ID, str(lh.tmp / "AuthKey_TEST.p8"))}, transport=httpx.MockTransport(ok))
    lh.start()
    lh.wait(lambda: lh.apns.got)
    time.sleep(0.5)
    first = next(m for m in proactive(env, "reminder") if "吃药" in m["text"])
    assert [("cd" * 32 in g["url"], g["headers"]["apns-collapse-id"]) for g in lh.apns.got] == [(True, first["message_id"])]
    assert len(proactive(env, "reminder")) == 2              # 只是推送再送，消息没有多一条
