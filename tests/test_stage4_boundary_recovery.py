"""A committed notice loses its acknowledgement while a same-title series is still due."""
from datetime import timedelta

import pytest
from decision_fixture import apply, call, packet, terminal

from test_agent_kernel import create, head, plan
from test_erase_memory import wipe
from test_secretary import Lh, lh, revoke
from test_secretary_proactive import fired
from test_secretary_memory import ask
from test_stage4_retrieval import policy
from test_stage4_sources import audit
from test_stage4_dependencies import NOW, current, decision, seed, sent, start
from local_helper.contracts import Conflict
from local_helper.secretary import AUDIT_CHECK, ledger, period, watches


def test_cross_owner_recovery_and_erasure(lh, env, monkeypatch, tmp_path):
    other = lh.client()
    other.push_token("ab" * 32)
    owner, _ = start(lh, monkeypatch, count=0)
    title = "检视炉温记录"
    parent, = seed(lh, owner, create(title))
    series, = seed(lh, other, create(title, at="2030-03-09T00:00:00", repeat="daily"))
    due = NOW + timedelta(hours=1)
    assert parent != series and head(lh, series)["payload"]["due_ms"] == ledger.ms(due)
    policy(lh, context_mode="catalog")
    action = decision([parent], delay=0)
    lookup = call("catalog.read", dict(resource="reminders", ids=[parent]))
    change = apply(plan(action).model_dump())
    index = len(lh.local.moves)

    def choose(prompt):
        context = packet(prompt)["input"]
        assert not context["reminders"]
        if not context["steps"]:
            assert "page" not in context
            return lookup
        if context["steps"][-1]["name"] == "changes.apply":
            assert context["steps"][-1]["code"] == "ok"
            return terminal("finish")
        item, = context["page"]["items"]
        assert (item["id"], item["text"]) == (parent, title)
        return change

    lh.local.decision = choose
    conv, _ = ask(lh, owner, action["line"])
    assert lh.local.moves[index:] == [lookup, change, terminal("finish")]
    lh.local.decision = None
    result = audit(lh, conv)
    assert result["observed"] == [parent]
    assert [x["result"]["code"] for x in result["found"]] == ["read", "ok"]
    assert [x["raw"] for x in result["found"]] == [lookup, change]
    key = result["outcome"]["effects"][0]["id"]
    entry = current(lh, key)
    before = head(lh, parent)
    lh.now += timedelta(minutes=30)
    owner.reminder(parent, status="done")
    assert head(lh, parent)["seq"] > before["seq"] and before["payload"]["status"] == "active"

    write = lh.app.write

    def lost(records, *args, **kwargs):
        result = write(records, *args, **kwargs)
        if any(r["kind"] == AUDIT_CHECK and r["payload"].get("phase") == "notified" for r in records):
            raise RuntimeError("lost after notice commit")
        return result

    def phases():
        with env.pool.connection() as conn:
            return [r["phase"] for r in conn.execute(
                "SELECT payload->>'phase' AS phase FROM records WHERE kind=%s AND payload->>'item_id'=%s "
                "AND erased_by IS NULL ORDER BY seq", (AUDIT_CHECK, key))]

    with monkeypatch.context() as patch:
        patch.setattr(lh.app, "write", lost)
        with pytest.raises(RuntimeError, match="lost after notice commit"):
            watches.poll(lh.app, entry, lh.now)
    assert phases() == ["triggered", "notified"] and sent(lh) == 1
    assert not fired(env) and not lh.apns.got
    lh.stop()
    revoke(env, owner.device_id)

    again = Lh(env, tmp_path)
    try:
        again.now = due
        monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(again.now))
        monkeypatch.setattr(period, "today", lambda: again.now.date())
        with pytest.raises(Conflict, match="revoked"):
            watches.poll(again.app, entry, due)
        for _ in range(2):
            again.beat()
            assert again.app.fire_due() == ledger.ms(due + timedelta(days=1))
        assert phases() == ["triggered", "notified"] and sent(again) == 1
        ring, = fired(env)
        assert ring["reminder_id"] == series and ring["text"] == "提醒：" + title
        dispatch, = again.wait(lambda: again.apns.got)
        assert other.open_push(dispatch["body"])["message_id"] == ring["message_id"]
        assert head(again, parent)["payload"]["status"] == "done"
        assert head(again, series)["payload"]["fired_ms"] == ledger.ms(due)
        wipe(again, memory=key)
        assert not phases() and not sent(again)
        assert not current(again, key)
        again.beat(due + timedelta(hours=1))
        again.app.fire_due()
        assert not phases() and not sent(again) and fired(env) == [ring]
        assert again.apns.got == [dispatch]
    finally:
        again.stop()
