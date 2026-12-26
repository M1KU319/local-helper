"""Independent A6 state challenge. Friday and Saturday have the same UTC date here."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from test_secretary import lh
from test_stage4_ban_state import original, submit
from local_helper.secretary import ledger, period


def test_friday_cap_expires_before_saturday_in_server_zone(lh, monkeypatch):
    zone = ZoneInfo("Pacific/Kiritimati")
    midnight = datetime(2030, 1, 12, tzinfo=zone)
    friday = datetime(2030, 1, 11, 20, 10, tzinfo=zone)
    saturday = datetime(2030, 1, 12, 10, 10, tzinfo=zone)
    assert friday.weekday() == 4 and saturday.weekday() == 5
    assert friday.astimezone(timezone.utc).date() == saturday.astimezone(timezone.utc).date()
    lh.now = friday
    monkeypatch.setattr(period, "today", lambda: lh.now.date())
    c = lh.client()
    original(lh, {"kind": "daily", "n": 0, "on": {"days": [4]}})

    def sent():
        return lh.scalar("SELECT count(*) FROM records WHERE kind='chat.proactive'")

    before = sent()
    submit(lh, False)
    lh.now = friday.replace(hour=23, minute=59, second=58)
    old, = c.memory()
    state = old["ban_state"]
    assert state["today"] and state["daily"] == 0 and state["zone"] == zone.key
    assert ledger.ms(lh.now) < state["valid_until_ms"] <= ledger.ms(midnight)
    lh.now = midnight
    refreshed, = c.memory()
    assert old["ban"] == refreshed["ban"]
    assert refreshed["ban_state"]["local_date"] == "2030-01-12"
    assert refreshed["ban_state"]["today"] is False and refreshed["ban_state"]["daily"] == 3
    assert state["valid_until_ms"] <= refreshed["ban_state"]["checked_ms"]
    assert sent() == before
    lh.now = saturday
    submit(lh, True)
    c.memory()
    assert sent() == before + 1
