"""Recovery drills on isolated synthetic records. No real APNs delivery."""
from datetime import timedelta

import pytest
from test_agent_kernel import accepted, uid
from test_secretary import Lh, lh, revoke

from local_helper.secretary import changes as batch_ops
from local_helper.secretary import AUDIT_CHECK, HABIT, heartbeat, ledger, memory, period


def test_preserve_unknown_dependency_and_existing_manual_watch(lh):
    """Can also run unchanged on releases without the new scheduler or protocol."""
    run, _ = accepted(lh, lh.client().device_id)
    origin = dict(by="said", message_id=run.message_id, conversation_id=run.conversation, turn=run.turn)
    files = lh.app.memory_files()
    t = ledger.now_ms()
    newer = dict(kind="任务依赖", watch=dict(
        task_ids=[uid()], match="all", delay_days=3, zone="UTC", paused=False, notice="完成后通知",
        owner=run.device_id, issued_by=run.message_id, id=uid(), since=0, created_ms=t, once=True, every_minutes=30))
    legacy = dict(kind="告诉他", on=None, but=None)
    with memory.locked(files.pool) as conn:
        with memory.writing(conn):
            memory.append(files, conn, [
                memory.new(HABIT, key, line, None, [], origin, origin, origin, t, terms=spec, hush=True)
                for key, line, spec in (("h1", "项目完成通知", newer), ("h2", "今天的手写关注", legacy))
            ])
        memory.publish(files, conn)
    memory.sync(files)
    with lh.env.pool.connection() as conn:
        assert [item.id for item, _ in heartbeat.watched(conn)] == ["h2"]
        assert memory.head(conn, HABIT, "h1")["terms"] == newer
        assert memory.head(conn, HABIT, "h2")["terms"] == legacy
        assert memory.head(conn, HABIT, "h1")["hush"] is True
    lh.beat()
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'item_id'='h1'", AUDIT_CHECK)


@pytest.mark.parametrize("phase", ["triggered", "notified"])
@pytest.mark.parametrize("failure", ["rollback", "ack_lost"])
def test_transaction_boundary_reconciliation(lh, env, monkeypatch, tmp_path, phase, failure):
    from test_stage4_dependencies import add, current, decision, sent, start
    from local_helper.secretary import kernel, watches

    c, ids = start(lh, monkeypatch)
    key = add(lh, c, decision(ids, delay=0))
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    entry = current(lh, key)
    original_verify, original_write = batch_ops.verify, lh.app.write

    def transaction(conn, records, *args, **kwargs):
        original_verify(conn, records, *args, **kwargs)
        if failure == "rollback" and any(r["payload"].get("phase") == phase for r in records):
            raise RuntimeError("simulated rollback")

    def response(records, *args, **kwargs):
        result = original_write(records, *args, **kwargs)
        if failure == "ack_lost" and any(r["payload"].get("phase") == phase for r in records):
            raise RuntimeError("simulated ack_lost")
        return result

    def count(h, state):
        return h.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'item_id'=%s"
                        " AND payload->>'phase'=%s AND erased_by IS NULL", AUDIT_CHECK, key, state)

    with monkeypatch.context() as m:
        m.setattr(batch_ops, "verify", transaction)
        m.setattr(lh.app, "write", response)
        with pytest.raises(RuntimeError, match="simulated " + failure):
            watches.poll(lh.app, entry, lh.now)
    assert count(lh, "triggered") == int(phase == "notified" or failure == "ack_lost")
    assert count(lh, "notified") == sent(lh) == int(phase == "notified" and failure == "ack_lost")
    lh.stop()
    restored = Lh(env, tmp_path)
    try:
        restored.now = lh.now
        monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(restored.now))
        monkeypatch.setattr(period, "today", lambda: restored.now.date())
        for _ in range(2):
            restored.beat(restored.now + timedelta(minutes=30))
        assert count(restored, "triggered") == count(restored, "notified") == sent(restored) == 1
    finally:
        restored.stop()


@pytest.mark.parametrize("why", ["revoked", "edited"])
def test_restart_after_revocation_or_new_version(lh, env, monkeypatch, tmp_path, why):
    from test_stage4_dependencies import LINE, add, current, decision, sent, start
    from local_helper.contracts import Conflict
    from local_helper.secretary import watches

    c, ids = start(lh, monkeypatch)
    key = add(lh, c, decision(ids))
    before = current(lh, key)
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    assert watches.poll(lh.app, before, lh.now) is False
    if why == "edited":
        c.rewrite(key, "交付说明有变更", LINE)
    else:
        revoke(lh.env, c.device_id)
    lh.stop()
    restored = Lh(env, tmp_path)
    try:
        restored.now = lh.now + timedelta(days=4)
        monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(restored.now))
        monkeypatch.setattr(period, "today", lambda: restored.now.date())
        with pytest.raises(Conflict, match="stale_watch" if why == "edited" else "revoked"):
            watches.poll(restored.app, before, restored.now)
        restored.beat()
        assert not sent(restored)
        with env.pool.connection() as conn:
            entry = memory.head(conn, HABIT, key)
            assert not watches.state(conn, entry, restored.now, restored.app.s)["runnable"]
    finally:
        restored.stop()
