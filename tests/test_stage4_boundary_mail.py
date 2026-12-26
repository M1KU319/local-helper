"""Independent B1 challenge. Same envelope labels do not identify an authorized thread."""
from datetime import timedelta

import pytest

from test_secretary import Lh, lh
from test_stage4_mail import NOW, mail, sent, setup, submit
from local_helper.secretary import AUDIT_CHECK, HABIT, memory, period, watches


@pytest.mark.parametrize("withdraw", [False, True])
def test_night_arrival_authority_and_duplicate_after_restart(lh, env, tmp_path, monkeypatch, withdraw):
    c, spec = setup(lh, monkeypatch)
    c.push_token("6a" * 32)
    mail(lh, "archive", NOW - timedelta(days=5), "me@example.org", None)
    audit, _ = submit(lh, c, spec)
    effect, = audit["outcome"]["effects"]
    assert effect["watch"] == "registered"
    key = effect["id"]
    mail(lh, "wrong", NOW + timedelta(minutes=7), reply="<archive@example.org>")
    mail(lh, "late-archive", NOW - timedelta(minutes=20))
    mail(lh, "other-copy", NOW + timedelta(minutes=8), source="mail:unapproved")
    lh.beat(NOW + timedelta(hours=1))
    assert not sent(lh) and not lh.apns.got
    night = NOW.replace(hour=22)
    mail(lh, "parcel", night)
    lh.beat(night + timedelta(minutes=30))
    assert not sent(lh) and not lh.apns.got
    with env.pool.connection() as conn:
        before = watches.state(conn, memory.head(conn, HABIT, key), night, lh.app.s)
        assert not before["notified"] and not before["triggered"]
    grants = () if withdraw else lh.app.s.mail_watch_grants
    lh.stop()
    restored = Lh(env, tmp_path, mail_watch_grants=grants)
    try:
        restored.now = NOW + timedelta(days=1)
        monkeypatch.setattr(period, "today", lambda: restored.now.date())
        reads = []
        blob = restored.app.ctx.blobs.get_bytes

        def observe(ref):
            reads.append(ref)
            return blob(ref)

        monkeypatch.setattr(restored.app.ctx.blobs, "get_bytes", observe)
        # Same message, different delivery bytes, after restarting the application.
        mail(restored, "parcel", night + timedelta(minutes=1))
        restored.beat(restored.now)
        mail(restored, "parcel", night + timedelta(minutes=2))
        restored.beat(NOW + timedelta(days=1, hours=1))
        expected = int(not withdraw)
        assert sent(restored) == expected
        if expected:
            restored.wait(lambda: len(restored.apns.got) == 1)
        assert len(restored.apns.got) == expected
        assert bool(reads) is not withdraw
        with env.pool.connection() as conn:
            current = memory.head(conn, HABIT, key)
            actual = watches.state(conn, current, restored.now, restored.app.s)
            assert actual["notified"] is not withdraw and actual["triggered"] is not withdraw
            assert not actual["runnable"]
            if withdraw:
                assert actual["reason"] == "mail_unauthorized"
            marks = conn.execute("SELECT payload FROM records WHERE kind=%s AND payload->>'phase'='notified'",
                                 (AUDIT_CHECK,)).fetchall()
            assert len(marks) == expected
            assert all("正文" not in str(mark) for mark in marks)
        assert not restored.cloud.bodies
    finally:
        restored.stop()
