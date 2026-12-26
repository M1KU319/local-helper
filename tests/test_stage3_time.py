"""Calendar and all-or-none guarantees retained after retiring the phrase parser."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from local_helper.contracts import Conflict, Schedule
from local_helper.secretary import tools, when
from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan


def test_repeat_keeps_local_time_across_daylight_saving():
    london = ZoneInfo("Europe/London")
    schedule = Schedule(at="2027-03-27T08:00", zone=london.key, repeat="daily", until=None)
    first = tools.schedule(schedule, datetime(2027, 3, 26, 9, 0, tzinfo=london))
    times = [first.due]
    for _ in range(3):
        times.append(when.next_time(first.repeat, london.key, times[-1]))
    assert [f"{t.astimezone(london):%m-%d %H:%M}" for t in times] == [
        "03-27 08:00", "03-28 08:00", "03-29 08:00", "03-30 08:00",
    ]
    assert [t.utcoffset().total_seconds() / 3600 for t in times] == [0, 1, 1, 1]


def test_several_times_are_all_made_or_none(lh):
    """A second invalid local date cannot leave a partial daily routine."""
    device = lh.client().device_id
    morning = create("读表", at="2040-03-01T08:00", repeat="daily")
    invalid = create("读表", at="2040-02-30T20:00", repeat="daily")
    with pytest.raises(Conflict, match="invalid_time"):
        commit(lh, accepted(lh, device), plan(morning, invalid))
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder'") == 0
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    evening = create("读表", at="2040-03-01T20:00", repeat="daily")
    result = commit(lh, accepted(lh, device), plan(morning, evening))
    ids = {row["id"] for row in result.evidence["effects"]}
    assert len(ids) == 2
    rows = [head(lh, rid)["payload"] for rid in ids]
    assert {r["repeat"]["text"] for r in rows} == {"每天 08:00", "每天 20:00"}
    assert {datetime.fromtimestamp(r["due_ms"] / 1000, ZoneInfo(ZONE)).isoformat() for r in rows} == {
        "2040-03-01T08:00:00+08:00", "2040-03-01T20:00:00+08:00",
    }
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder'") == 2
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 2
