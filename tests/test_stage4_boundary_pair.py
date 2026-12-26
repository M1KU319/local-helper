"""B2 independent composition. Two distinct task IDs share the same title and schedule."""
from datetime import timedelta
import pytest

from test_agent_kernel import create, head
from test_authority import issue
from test_secretary import lh
from test_stage4_dependencies import add, current, decision, sent, start
from local_helper.secretary import REMINDER, ledger, watches


@pytest.mark.parametrize("withdraw", [False, True])
def test_completion_pair_in_reverse_order(lh, monkeypatch, withdraw):
    c, _ = start(lh, monkeypatch, count=0)
    first, second = [issue(lh, c.device_id, create("报表联签"))[0]["id"] for _ in range(2)]
    assert first != second
    assert head(lh, first)["payload"]["due_ms"] == head(lh, second)["payload"]["due_ms"]
    key = add(lh, c, decision([first, second], line="两份联签都结束后通知我", delay=0))
    lh.now += timedelta(minutes=20)
    c.reminder(second, status="done")
    c.reminder(second, status="done")
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND ext_id=%s "
                     "AND device_id=%s AND payload->>'status'='done'", REMINDER, second, c.device_id) == 1
    lh.beat()
    assert not sent(lh)
    if withdraw:
        c.reminder(second, due_ms=ledger.ms(lh.now + timedelta(days=5)))
        c.reminder(second, status="cancelled")
    lh.now += timedelta(minutes=40)
    c.reminder(first, status="done")
    lh.beat()
    lh.beat(lh.now + timedelta(hours=1))
    assert sent(lh) == int(not withdraw)
    entry = current(lh, key)
    with lh.env.pool.connection() as conn:
        state = watches.state(conn, entry, lh.now, lh.app.s)
    assert state["notified"] is not withdraw
    if withdraw:
        assert not state["runnable"] and state["reason"] == "dependency_cancelled"
    assert not lh.cloud.bodies
