"""A signed series across the half-hour autumn clock change on Lord Howe."""
from datetime import datetime, timedelta, timezone

from test_agent_kernel import head, lh, uid
from test_secretary_proactive import fired
from test_stage4_sources import audit, send
from local_helper.secretary import ledger


def test_once_at_ten_then_nine_through_fallback(lh, env, monkeypatch):
    c, conv, mid = lh.client(), uid(), uid()
    now = datetime(2030, 4, 4, 19, tzinfo=timezone.utc)
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(now))
    lh.now = now
    spec = dict(at="2030-04-05T09:00", first_at="2030-04-05T10:00", zone="Australia/Lord_Howe",
                repeat="daily", until="2030-04-07T09:00")
    action = dict(tool="remind", text="抄写潮尺", schedule=spec)
    lh.local.plan = dict(actions=[action], question=None)
    text = "豪勋爵岛，周五第一次十点抄潮尺，之后每天早九点，周日最后一次。"
    lh.cloud.answers.append(["收到"])
    first = send(c, conv, mid, text)
    result = audit(lh, conv)
    assert result["result"]["code"] == "ok", result["result"]
    rid = result["outcome"]["effects"][0]["id"]
    assert send(c, conv, mid, text)["text"] == first["text"]
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    instants = [datetime(2030, 4, 4, 23, tzinfo=timezone.utc),
                datetime(2030, 4, 5, 22, tzinfo=timezone.utc),
                datetime(2030, 4, 6, 22, 30, tzinfo=timezone.utc)]
    assert head(lh, rid)["payload"]["repeat"]["until_ms"] == ledger.ms(instants[-1])
    for index, occurrence in enumerate(instants):
        for now in (occurrence - timedelta(hours=1), occurrence - timedelta(milliseconds=1)):
            assert lh.app.fire_due() == ledger.ms(occurrence)
            assert len(fired(env)) == index
        now = occurrence
        for _ in range(2):
            lh.app.fire_due()
            events = fired(env)
            assert [e["reminder_id"] for e in events] == [rid] * (index + 1)
            assert [e["rang_ms"] for e in events] == [ledger.ms(t) for t in instants[:index+1]]
    now += timedelta(days=1)
    assert lh.app.fire_due() is None and len(fired(env)) == 3
    assert head(lh, rid)["payload"]["status"] == "done"
