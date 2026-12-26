"""状态和实际提交必须一致。签名客户端、合成旧记录和受控 Mac 时钟。"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_authority import remember
from test_secretary import Lh, lh, uid
from test_secretary_memory import mem_items
from test_stage3_memory import check_remind, signed

from local_helper.contracts import Conflict
from local_helper.secretary import HABIT, INBOX, heartbeat, ledger, memory, period, standing
from local_helper.secretary.client import ApiError


def at(day, hour, minute=0, zone="Asia/Tokyo"):
    return datetime(2030, 1, day, hour, minute, tzinfo=ZoneInfo(zone))


def original(h, rule, mid="h1", *, deny=None):
    files = h.app.memory_files()
    origin = {"by": "said", "conversation_id": uid(), "turn": 1}
    old = memory.new(HABIT, mid, "合成条款" + mid, None, [], origin, origin, {"by": "fill"}, ledger.now_ms(),
                     rule=rule, hush=False, terms={"kind": standing.BAN, "deny": deny})
    with memory.locked(files.pool) as conn:
        with memory.writing(conn):
            memory.append(files, conn, [old])
        memory.publish(files, conn)


def submit(h, allowed):
    def count():
        return h.scalar("SELECT count(*) FROM records WHERE kind='chat.proactive' AND payload->>'reason'='heartbeat'")

    def send():
        h.app.say(INBOX, "heartbeat", "合成通知", "合成摘要", since=None, seen=set())

    before = count()
    if allowed:
        send()
    else:
        with pytest.raises(Conflict, match="forbidden"):
            send()
    assert count() == before + int(allowed)


def view(h, c, key, *, today, daily, window):
    e, = [x for x in c.memory() if x["id"] == key]
    state = e.get("ban_state")
    assert state is not None, e["ban"]
    assert state["today"] is today and state["local_date"] == h.now.date().isoformat()
    assert state["zone"] == h.now.tzinfo.key
    assert state["checked_ms"] == ledger.ms(h.now) < state["valid_until_ms"] <= ledger.ms(h.now) + 300_000
    actual = heartbeat.limits(h.app, h.now.date())
    assert state["daily"] == actual.daily == daily
    assert state["in_window"] == heartbeat.in_window(actual.window, h.now) == window
    assert state["window"] == {"start": actual.window[0], "end": actual.window[1]}
    same = [x for x in mem_items(c) if x["id"] == key]
    assert same and same[-1] == e
    assert all("ban_state" not in x for x in same[:-1])   # 历史版本不能冒充刚核验过
    return e


@pytest.mark.parametrize("day,quota", [(7, 0), (8, 3)])  # 周一、周二
def test_legacy_weekday_quota_commit_control(lh, monkeypatch, day, quota):
    lh.now = at(day, 12)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "daily", "n": 0, "on": {"days": [0]}})
    assert heartbeat.limits(lh.app, lh.now.date()).daily == quota
    submit(lh, bool(quota))
    ban, = c.memory()
    assert ban["ban"]["applicability"] == "active" and ban["ban"]["weekdays"] == [0]


def test_monday_limit_and_tuesday_recovery_survive_restart(lh, env, tmp_path, monkeypatch):
    c = lh.client()
    lh.now = at(7, 23, 59)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    original(lh, {"kind": "daily", "n": 0, "on": {"days": [0]}})
    before = view(lh, c, "h1", today=True, daily=0, window=False)
    assert before["ban_state"]["valid_until_ms"] <= ledger.ms(at(8, 0))
    submit(lh, False)
    lh.stop()
    again = Lh(env, tmp_path)
    try:
        c.url = again.url
        again.now = at(8, 10)
        monkeypatch.setattr(period, "today", lambda: again.now.date())
        after = view(again, c, "h1", today=False, daily=3, window=True)
        assert before["ban"] == after["ban"]
        submit(again, True)
    finally:
        again.stop()


@pytest.mark.parametrize("zone,day,quota", [("Asia/Tokyo", 8, 3), ("America/Los_Angeles", 7, 0)])
def test_same_instant_different_host_days(lh, monkeypatch, zone, day, quota):
    lh.now = at(8, 2, zone="UTC").astimezone(ZoneInfo(zone))
    assert lh.now.day == day
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "daily", "n": 0, "on": {"days": [0]}})
    submit(lh, bool(quota))
    view(lh, c, "h1", today=not quota, daily=quota, window=9 <= lh.now.hour < 21)


def test_overnight_window_and_actual_intersection(lh, monkeypatch):
    c = lh.client()
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    lh.now = at(7, 20)
    original(lh, {"kind": "hours", "start": 22, "end": 6})
    for day, hour, inside in [(7, 21, False), (7, 22, True), (8, 1, True), (8, 6, False)]:
        lh.now = at(day, hour)
        submit(lh, inside)
        view(lh, c, "h1", today=True, daily=3, window=inside)
    original(lh, {"kind": "hours", "start": 23, "end": 4}, "h2")
    lh.now = at(8, 5)
    submit(lh, False)
    assert view(lh, c, "h1", today=True, daily=3, window=False)["ban_state"]["window"] == {"start": 23, "end": 4}


def test_calendar_change_expiry_and_owner_revocation(lh, monkeypatch):
    lh.now = at(7, 13)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    name = "合成上限"
    mid = signed(lh, c, remember(name, "ban", rule={"kind": "daily", "n": 0}))
    line = period.mark(name, date(2030, 1, 8), date(2030, 1, 9))
    reply = c.rewrite(mid, line, name)
    assert reply == view(lh, c, mid, today=False, daily=3, window=True)
    for day, status, quota in [(7, "pending", 3), (8, "active", 0), (9, "expired", 3)]:
        lh.now = at(day, 13)
        submit(lh, bool(quota))
        assert view(lh, c, mid, today=not quota, daily=quota, window=True)["ban"]["applicability"] == status
    second = signed(lh, c, remember(name + "乙", "ban", rule={"kind": "daily", "n": 0}))
    submit(lh, False)
    with pytest.raises(ApiError) as err:
        c.call("PATCH", "/v1/memory/" + second, {"seen": name + "乙", "line": None, "ban_state": {"today": False}})
    assert err.value.status == 400
    submit(lh, False)
    removed = c.rewrite(second, None, name + "乙")
    assert removed == view(lh, c, second, today=False, daily=3, window=True)
    assert removed["ban"]["applicability"] == "revoked"
    submit(lh, True)


@pytest.mark.parametrize("month,day,utc_hour,next_hour", [(3, 10, 6, 3), (11, 3, 5, 1)])
def test_dst_boundary_never_reuses_previous_hour(lh, monkeypatch, month, day, utc_hour, next_hour):
    zone = ZoneInfo("America/New_York")
    end = datetime(2030, month, day, utc_hour, 59, 59, tzinfo=ZoneInfo("UTC"))
    lh.now = end.astimezone(zone)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "hours", "start": 1, "end": 2})
    before = view(lh, c, "h1", today=True, daily=3, window=True)
    submit(lh, True)
    lh.now = (end + timedelta(seconds=1)).astimezone(zone)
    assert lh.now.hour == next_hour
    assert before["ban_state"]["valid_until_ms"] == ledger.ms(lh.now)
    view(lh, c, "h1", today=True, daily=3, window=next_hour == 1)
    submit(lh, next_hour == 1)


def test_limit_weekdays_do_not_suspend_an_independent_tool_ban(lh, monkeypatch):
    lh.now = at(8, 12)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "daily", "n": 0, "on": {"days": [0]}}, deny=["remind"])
    e = view(lh, c, "h1", today=True, daily=3, window=True)
    assert e["ban_state"]["limit_today"] is False and e["ban"]["deny"] == ["remind"]
    check_remind(lh, c.device_id, blocked=True)
    submit(lh, True)


def test_disjoint_windows_have_no_open_hour(lh, monkeypatch):
    lh.now = at(7, 12)
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "hours", "start": 10, "end": 13})
    original(lh, {"kind": "hours", "start": 16, "end": 19}, "h2")
    e = view(lh, c, "h2", today=True, daily=3, window=False)
    assert e["ban_state"]["window"] == {"start": 0, "end": 0}
    submit(lh, False)
