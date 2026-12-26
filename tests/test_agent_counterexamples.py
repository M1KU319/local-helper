"""Synthetic adversarial observations independent of historical capability prompts."""
from datetime import datetime

import pytest

from local_helper.contracts import Conflict, Schedule
from local_helper.secretary import tools
from test_agent_kernel import accepted, commit, create, head, lh, plan, schedule


def test_empty_cutoff_does_not_grant_forever():
    spec = Schedule.model_validate(dict(schedule(repeat="daily"), until=""))
    with pytest.raises(Conflict, match="invalid_time"):
        tools.schedule(spec, datetime.fromisoformat("2039-01-01T00:00Z"))


def test_same_label_and_clock_but_distinct_instants(lh):
    """An explicitly disambiguated second occurrence must not alias the first."""
    device = lh.client().device_id
    instants = ["2040-11-04T01:30:00-04:00", "2040-11-04T01:30:00-05:00"]
    actions = [dict(create("双生信标"), schedule=dict(schedule(at), zone="America/New_York"))
               for at in instants]
    result = commit(lh, accepted(lh, device, "🔷 ① ②"), plan(*actions))
    first, second = [row["id"] for row in result.evidence["effects"]]
    assert first != second
    for key, at in zip((first, second), instants):
        assert head(lh, key)["payload"]["due_ms"] == int(datetime.fromisoformat(at).timestamp() * 1000)
    original = head(lh, first)
    turn = accepted(lh, device, "②")
    decision = plan(dict(tool="cancel", target=second, version=turn[1].versions[second]))
    commit(lh, turn, decision)
    assert head(lh, second)["payload"]["status"] == "cancelled"
    assert head(lh, first)["seq"] == original["seq"]


@pytest.mark.parametrize("ban_first", [True, False])
def test_current_ban_is_atomic_in_both_orders(lh, ban_first):
    device = lh.client().device_id
    ban = dict(tool="remember", kind="ban", line="测试静默约束", deny=["remind"],
               replaces=None, version=None, starts=None, ends=None)
    turn = accepted(lh, device)
    batch = [ban, create()] if ban_first else [create(), ban]
    with pytest.raises(Conflict, match="forbidden") as err:
        commit(lh, turn, plan(*batch))
    assert err.value.result.retryable is False
    assert lh.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.habit','chat.reminder')") == 0


def test_snapshot_cannot_address_a_later_target_with_guessed_current_version(lh):
    device = lh.client().device_id
    earlier = accepted(lh, device)
    inserted = commit(lh, accepted(lh, device), plan(create("刚出现的对象")))
    rid = inserted.evidence["effects"][0]["id"]
    version = head(lh, rid)["seq"]
    with pytest.raises(Conflict, match="not_found"):
        commit(lh, earlier, plan(dict(tool="cancel", target=rid, version=version)))
    assert head(lh, rid)["seq"] == version
