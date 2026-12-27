"""One signed series, one explicitly replaced first occurrence, actual delivery through the scheduler."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from test_agent_kernel import accepted, commit, head, plan
from test_secretary import lh, uid  # noqa: F401
from test_secretary_again import move, put
from test_secretary_proactive import fired
from test_stage3_actions import counts, rename

from local_helper.contracts import Conflict, Schedule
from local_helper.secretary import AUDIT_CORRECT, ledger, retime, tools, when
from local_helper.secretary.client import follow

DAY = timedelta(days=1)
ZONE = "Europe/London"


def edit(h, rid, nominal, first, *, until=None):
    requested = move(h, rid, nominal, "daily")
    if first is not None:
        requested["schedule"]["first_at"] = first.isoformat()
    if until is not None:
        requested["schedule"]["until"] = until.isoformat()
    return requested


@pytest.mark.parametrize("exception", [False, True])
def test_signed_first_of_series(lh, env, exception):
    c, conv, mid = lh.client(), uid(), uid()
    rid, due = put(lh, env, "校对稿件", 24 + 14 - datetime.now(when.zone(ZONE)).hour)
    original = head(lh, rid)["payload"]
    nominal = due.replace(hour=9)
    first = nominal + timedelta(hours=int(exception))
    requested = edit(lh, rid, nominal, first if exception else None)
    # Feed the raw wire decision. This also exercises a frozen protocol lacking first_at.
    lh.local.plan = dict(actions=[requested], question=None)
    lh.cloud.answers.append(["收到"])
    question = "明天那次改到上午十点，以后每天上午九点" if exception else "从明天起每天上午九点"
    event = follow(c.send(conv, mid, question))
    with env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    assert event["end"]["type"] == "done" and audit["result"]["code"] == "ok", audit["result"]
    assert event["text"] == event["end"]["message"]["text"]
    effect, = audit["outcome"]["effects"]
    assert effect["id"] == rid and effect["tool"] == "move"
    assert audit["found"][0]["raw"]["args"]["actions"][0]["schedule"].get("first_at") == requested["schedule"].get("first_at")
    changed = head(lh, rid)
    p = changed["payload"]
    assert counts(lh, rid) == (2, 1)
    assert p["reminder_id"] == rid and p["due_ms"] == ledger.ms(first)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    assert when.next_time(p["repeat"], p["tz"], first) == nominal + DAY
    if exception:
        assert f"EXDATE:{nominal:%Y%m%dT%H%M%S}" in p["repeat"]["rule"]
        assert f"RDATE:{first:%Y%m%dT%H%M%S}" in p["repeat"]["rule"]
    assert follow(c.send(conv, mid, question))["text"] == event["text"]
    assert counts(lh, rid) == (2, 1) and head(lh, rid) == changed
    for _ in range(2):
        assert c.correction(effect["correction"], status="undone")["status"] == "undone"
    restored = head(lh, rid)["payload"]
    assert (restored["due_ms"], restored["repeat"]) == (original["due_ms"], original["repeat"])
    assert counts(lh, rid) == (3, 2)  # One applied correction and one immutable undo event.
    assert "09:00" in event["text"] and first.strftime("%Y-%m-%d %H:%M") in event["text"]


def test_scheduler_delivers_replacement_then_two_regular_occurrences_exactly_once(lh, env, monkeypatch):
    c = lh.client()
    rid, due = put(lh, env, "核对数量", 48)
    at = due.replace(hour=9)
    first, last = at.replace(hour=10), at + 2 * DAY
    action = edit(lh, rid, at, first, until=last)
    lh.local.plan = plan(action).model_dump()
    lh.cloud.answers.append(["收到"])
    event = follow(c.send(uid(), uid(), "核对数量，后天十点，以后每天九点，至第四天"))
    assert event["end"]["type"] == "done"
    cur = head(lh, rid)["payload"]
    assert cur["due_ms"] == ledger.ms(first) and cur["repeat"]["until_ms"] == ledger.ms(last)
    synced = [item["reminder"] for item in c.sync("0")["items"] if item["type"] == "reminder"]
    assert {item["id"] for item in synced} == {rid}
    assert synced[-1]["due_ms"] == ledger.ms(first) and "09:00" in synced[-1]["repeat"]["text"]
    for t, n, nxt in ((at, 0, first), (first, 1, at + DAY), (at + DAY, 2, last),
                      (last, 3, None), (last + DAY, 3, None)):
        monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(t))
        for _ in range(2):
            assert lh.app.fire_due() == (ledger.ms(nxt) if nxt else None)
            sent = fired(env)
            assert len(sent) == n
            assert all(m["reminder_id"] == rid and m["text"] == "提醒：核对数量" for m in sent)
            p = head(lh, rid)["payload"]
            assert p["status"] == ("active" if nxt else "done")
            assert p["due_ms"] == ledger.ms(nxt or last)
            assert p["repeat"] == cur["repeat"]
    assert counts(lh, rid) == (5, 1)


def test_skip_replaced_occurrence_then_change_one_more(lh, env):
    c = lh.client()
    rid, due = put(lh, env, "检查书名", 52)
    at, first = due.replace(hour=9), due.replace(hour=7)
    commit(lh, accepted(lh, c.device_id), plan(edit(lh, rid, at, first)))
    for _ in range(2):
        row = c.reminder(rid, skip="next", due_ms=ledger.ms(first))["reminder"]
        assert row["due_ms"] == ledger.ms(at + DAY)
    assert counts(lh, rid) == (3, 1)
    current = head(lh, rid)["payload"]
    assert when.next_time(current["repeat"], ZONE, first - DAY) == at + DAY
    second = at + DAY + timedelta(minutes=40)
    commit(lh, accepted(lh, c.device_id), plan(move(lh, rid, second)))
    p = head(lh, rid)["payload"]
    assert p["due_ms"] == ledger.ms(second)
    assert when.next_time(p["repeat"], ZONE, first - DAY) == second
    assert when.next_time(p["repeat"], ZONE, second) == at + 2 * DAY


def test_competing_series_edits_and_atomic_conflict(lh, env):
    c = lh.client()
    rid, due = put(lh, env, "原件", 50)
    at = due.replace(hour=9)
    turn = accepted(lh, c.device_id)
    before = head(lh, rid)
    with pytest.raises(Conflict, match="occurrence_exists"):
        commit(lh, turn, plan(rename(lh, rid), edit(lh, rid, at, at + DAY)))
    assert counts(lh, rid) == (1, 0) and head(lh, rid) == before
    firsts = [at.replace(hour=h) for h in (7, 10)]
    proposals = [(accepted(lh, c.device_id), plan(edit(lh, rid, at, t))) for t in firsts]

    def apply(request):
        try:
            return commit(lh, *request).code
        except Conflict as e:
            return e.result.code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(apply, proposals))
    assert sorted(results) == ["ok", "stale"]
    i = results.index("ok")
    assert commit(lh, *proposals[i]).code == "replayed"
    assert counts(lh, rid) == (2, 1)
    p = head(lh, rid)["payload"]
    assert p["due_ms"] == ledger.ms(firsts[i]) and p["text"] == "原件"
    assert when.next_time(p["repeat"], ZONE, firsts[i]) == at + DAY


def timing(at, first_at, repeat="daily", until=None, zone=ZONE):
    return tools.schedule(Schedule(at=at, first_at=first_at, repeat=repeat, until=until, zone=zone),
                          datetime(2026, 1, 1, tzinfo=when.zone(zone)))


@pytest.mark.parametrize("at,first,repeat,next_at", [
    ("2027-03-27T09:00", "2027-03-27T10:00", "daily", "2027-03-28T09:00+01:00"),
    ("2027-10-30T09:00", "2027-10-30T08:00", "daily", "2027-10-31T09:00+00:00"),
    ("2027-03-26T09:00", "2027-03-28T10:00", "weekdays", "2027-03-29T09:00+01:00"),
    ("2027-04-05T09:00", "2027-04-04T07:00Z", "weekly:1,3", "2027-04-07T09:00+01:00"),
    ("2027-01-31T09:00", "2027-02-01T09:00", "monthly", "2027-02-28T09:00+00:00"),
    ("2027-03-27T01:30", "2027-03-27T01:00", "daily", "2027-03-28T02:30+01:00"),
    ("2027-10-31T00:30", "2027-10-31T01:30+01:00", "daily", "2027-11-01T00:30+00:00"),
    ("2027-01-31T09:00", "2027-01-31T09:10", "15m", "2027-01-31T09:15+00:00"),
])
def test_first_exception_preserves_nominal_clock(at, first, repeat, next_at):
    result = timing(at, first, repeat)
    assert result.due.timestamp() == tools.instant(first, when.zone(ZONE)).timestamp()
    assert when.next_time(result.repeat, ZONE, result.due - DAY).timestamp() == result.due.timestamp()
    assert when.next_time(result.repeat, ZONE, result.due).isoformat(timespec="minutes") == next_at


@pytest.mark.parametrize("at,first,repeat,until,code", [
    ("2027-02-20T09:00", "2027-02-20T10:00", None, None, "first_without_recurrence"),
    ("2027-02-20T09:00", "2027-02-20T10:00", "daily", "2027-02-20T09:59", "invalid_until"),
    ("2027-02-20T09:00", "2027-02-21T09:01", "daily", None, "invalid_first"),
    ("2027-02-20T09:00", "2027-02-21T09:00", "daily", None, "occurrence_exists"),
    ("2027-02-20T09:00", "2027-02-20T12:00:00.100", "daily", None, "invalid_first"),
    ("2027-02-20T09:00", "2027-02-20", "daily", None, "invalid_first"),
    ("2027-02-20T09:00", "2025-02-19T09:01", "daily", None, "past"),
    ("2027-03-28T09:00", "2027-03-28T01:30", "daily", None, "nonexistent_time"),
    ("2027-10-31T09:00", "2027-10-31T01:30", "daily", None, "ambiguous_time"),
    ("2027-10-31T09:00", "2027-10-31T01:30+00:00", "daily", None, "invalid_first"),
    ("2027-10-31T01:00+01:00", "2027-10-31T01:10+01:00", "30m", None, "invalid_first"),
])
def test_invalid_exception_is_never_silently_shifted(at, first, repeat, until, code):
    with pytest.raises(Conflict, match=code):
        timing(at, first, repeat, until)


def test_dst_normalization_must_not_exceed_cutoff_for_old_rules():
    zone = when.zone(ZONE)
    first = datetime(2027, 3, 27, 1, 30, tzinfo=zone)
    end = datetime(2027, 3, 28, 2, 15, tzinfo=zone)
    daily = when.cli_repeat("daily", first, end)
    # Sunday 01:30 is normally pushed to 02:30, which is after the explicit 02:15 cutoff.
    assert when.next_time(daily, ZONE, first) is None


def test_dst_skip_cannot_restore_an_expired_rule():
    zone = when.zone(ZONE)
    w = timing("2027-03-27T01:30", "2027-03-27T07:15", until="2027-03-28T02:15")
    p = dict(due_ms=ledger.ms(w.due), repeat=w.repeat, fired_ms=None)
    assert retime.skip_next(p, datetime(2027, 3, 26, tzinfo=zone)) == {"status": "done"}


def test_create_exception_and_undo_after_actual_delivery(lh, env, monkeypatch):
    c = lh.client()
    nominal = (datetime.now(when.zone(ZONE)) + 3 * DAY).replace(hour=9, minute=0, second=0, microsecond=0)
    first = nominal.replace(hour=10)
    created = dict(tool="remind", text="首发", schedule=dict(at=nominal.isoformat(), zone=ZONE, repeat="daily",
                                                           first_at=first.isoformat(), until=None))
    out = commit(lh, accepted(lh, c.device_id), plan(created))
    rid = out.evidence["effects"][0]["id"]
    original = head(lh, rid)["payload"]
    assert original["due_ms"] == ledger.ms(first) and original["when"] == first.isoformat()
    assert when.next_time(original["repeat"], ZONE, first) == nominal + DAY
    earlier = nominal.replace(hour=8)
    result = commit(lh, accepted(lh, c.device_id), plan(edit(lh, rid, nominal, earlier)))
    correction = result.evidence["effects"][0]["correction"]
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(earlier))
    assert lh.app.fire_due() == ledger.ms(nominal + DAY)
    assert len(fired(env)) == 1
    # Restore after the original first occurrence is already past.
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(first + timedelta(minutes=1)))
    assert c.correction(correction, status="undone")["status"] == "undone"
    restored = head(lh, rid)["payload"]
    assert restored["repeat"] == original["repeat"]
    assert restored["due_ms"] == ledger.ms(nominal + DAY)
    assert lh.app.fire_due() == ledger.ms(nominal + DAY) and len(fired(env)) == 1


def test_signed_series_replans_after_a_competing_skip(lh, env):
    client, other = lh.client(), lh.client("macos", "合成并发设备")
    rid, original = put(lh, env, "读校样", 24 + 14 - datetime.now(when.zone(ZONE)).hour)
    tomorrow = original.replace(hour=9)
    first_request = edit(lh, rid, tomorrow, tomorrow.replace(hour=10))
    attempts = []

    def decide(_):
        attempts.append(head(lh, rid)["seq"])
        if len(attempts) == 1:
            other.reminder(rid, skip="next", due_ms=ledger.ms(original))
            return plan(first_request).model_dump()
        assert head(lh, rid)["payload"]["due_ms"] == ledger.ms(original + DAY)
        return plan(edit(lh, rid, tomorrow + DAY, (tomorrow + DAY).replace(hour=11))).model_dump()

    conv = uid()
    lh.local.plan = decide
    lh.cloud.answers.append(["收到"])
    event = follow(client.send(conv, uid(), "下一次例外，其后九点"))
    assert event["end"]["type"] == "done"
    with env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    assert [item["result"]["code"] for item in audit["found"]] == ["stale", "ok"]
    assert len(attempts) == 2 and audit["found"][0]["refresh"]["version"] == attempts[1] > attempts[0]
    assert counts(lh, rid) == (3, 1)
    changed = head(lh, rid)["payload"]
    assert changed["due_ms"] == ledger.ms((tomorrow + DAY).replace(hour=11))
    assert when.next_time(changed["repeat"], ZONE, original - DAY) == (tomorrow + DAY).replace(hour=11)
    assert when.next_time(changed["repeat"], ZONE, (tomorrow + DAY).replace(hour=11)) == tomorrow + 2 * DAY


def test_exception_in_different_zone_and_legacy_snooze():
    # Cross midnight in New York on the spring transition. The replacement has an explicit UTC offset.
    zone = "America/New_York"
    w = timing("2027-03-13T23:45", "2027-03-14T05:15Z", zone=zone)
    assert w.due.isoformat(timespec="minutes") == "2027-03-14T00:15-05:00"
    assert when.next_time(w.repeat, zone, w.due).isoformat(timespec="minutes") == "2027-03-14T23:45-04:00"
    # Legacy explicit manual postponements (RDATE) remain distinct from the RRULE cutoff.
    first = datetime(2027, 4, 1, 8, tzinfo=when.zone(ZONE))
    p = dict(due_ms=ledger.ms(first), repeat=when.cli_repeat("daily", first, first), fired_ms=None)
    postponed = retime.postpone(p, ledger.ms(first + DAY), first - DAY)
    assert postponed["due_ms"] == ledger.ms(first + DAY)
    assert when.next_time(postponed["repeat"], ZONE, first) == first + DAY


def test_undo_does_not_keep_a_due_date_from_the_abandoned_rule(lh, env, monkeypatch):
    c = lh.client()
    old = (datetime.now(when.zone(ZONE)) + 2 * DAY).replace(hour=9, minute=0, second=0, microsecond=0)
    scheduled = dict(tool="remind", text="核对索引", schedule=dict(
        at=old.isoformat(), zone=ZONE, repeat="daily", until=old.isoformat()))
    effect = commit(lh, accepted(lh, c.device_id), plan(scheduled)).evidence["effects"][0]
    rid = effect["id"]
    original = head(lh, rid)["payload"]
    changed = commit(lh, accepted(lh, c.device_id), plan(move(lh, rid, old + DAY, "daily")))
    cid = changed.evidence["effects"][0]["correction"]
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(old) + 1000)
    assert c.correction(cid, status="undone")["status"] == "undone"
    restored = head(lh, rid)["payload"]
    assert restored["repeat"] == original["repeat"]
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(old + DAY))
    assert lh.app.fire_due() is None and not fired(env)
    assert restored["status"] == "done" and restored["done_by"] == "repeat_end"
    assert restored["due_ms"] == ledger.ms(old) and not restored["fired_ms"]
