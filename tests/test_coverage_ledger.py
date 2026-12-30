"""The coverage a reader gets, from the real question to a test database (LOCAL_HELPER_TEST_DSN), the scoped views and the real decisions.

How a report is put together, and what withholds it, is covered without a database in tests/test_coverage.py. All data is invented.
New records come in through the service. What it no longer takes, and what only the iPhone sends, is written into the ledger here (seed)."""

from __future__ import annotations

import json
import threading
from hashlib import sha256
from uuid import uuid4

import pytest
from test_coverage import KIND, OTHER, SOURCE, H, T, at, hours, said, span

from local_helper import auth, authorization, capture, coverage, ingest
from local_helper.authorization import ACCESS, ALLOW, COLLECT, HERE, RETAIN, REVOKE
from local_helper.blobstore import blob_key
from local_helper.client import Client, UploadError

MAC, WINDOWS = "mac:activity", "windows:activity"
INTERVAL, GAP, NOTE = (MAC, capture.INTERVAL), (MAC, capture.GAP), ("mac:manual", capture.NOTE)
MEMO, VISIT = ("iphone:voice", capture.VOICE), ("iphone:location", capture.VISIT)


# ───────────── records ─────────────

def record(pair: tuple[str, str], start: float, end: float | None, payload: dict, **over) -> dict:
    """Hours after T."""
    ms = {"t_event_ms": int(T + start * H), **({} if end is None else {"t_event_end_ms": int(T + end * H)})}
    return {"source": pair[0], "kind": pair[1], "ext_id": str(uuid4()), **ms, "t_captured_ms": T, "payload": payload, **over}


def active(start: float, end: float, app: str = "com.example.editor", source: str = MAC) -> dict:
    return record((source, capture.INTERVAL), start, end, {"app": app, "actor": "unknown"})


def gap(start: float, end: float, reason: str, source: str = MAC) -> dict:
    return record((source, capture.GAP), start, end, {"reason": reason})


def note(start: float, text: str = "synthetic") -> dict:
    return record(NOTE, start, None, {"text": text})


def memo(start: float, raw: bytes, end: float | None = None, **over) -> dict:
    name = str(uuid4())
    return record(MEMO, start, end, {"duration_s": 3, "stop": "user"}, ext_id=name,
                  blobs=[{"sha256": sha256(raw).hexdigest(), "role": "original", "mime": "audio/aac", "name": f"{name}.aac"}], **over)


def deleted(r: dict, **over) -> dict:
    """The phone says that this recording was deleted there."""
    return {k: r[k] for k in ("source", "kind", "ext_id", "t_event_ms", "t_captured_ms")} | {"gone": True, "payload": {}, **over}


def stay(came: int, left: int | None = None, **over) -> dict:
    """A visit. The phone reports it when it arrives, and again under the same id when it leaves."""
    ms = {"arrival_ms": T + came * H, **({} if left is None else {"departure_ms": T + left * H})}
    return record(VISIT, came, left, {"lat": 1.5, "lon": 2.5, "accuracy_m": 20, **ms}, ext_id=str(T + came * H), **over)


def visit(ext_id: str, hour: int = -1, source: str = SOURCE, **over) -> dict:
    """What an older collector sent."""
    t = T + hour * H
    return {"source": source, "kind": KIND, "ext_id": ext_id, "t_event_ms": t, "t_captured_ms": t, "payload": {"text": "one"}, **over}


def attached(ext_id: str, source: str, *shas: str, hour: int = -1, **over) -> dict:
    return visit(ext_id, hour, source=source, blobs=[{"sha256": s, "role": "attachment"} for s in shas], **over)


# ───────────── the archive ─────────────

def device(env, client) -> str:
    return env.scalar("SELECT device_id FROM tokens WHERE token_sha256 = %s", sha256(client.headers["Authorization"].removeprefix("Bearer ").encode()).hexdigest())


def reader(env) -> str:
    return device(env, env.r)


def another(env) -> Client:
    """A second Mac."""
    with env.pool.connection() as conn:
        return Client(token=auth.create_token(conn, auth.create_device(conn, "synthetic", "macos"), ["write"]), http=env.http)


def decide(env, source: str, activity: str, effect: str) -> None:
    party = reader(env) if activity == ACCESS else HERE
    with env.pool.connection() as conn:
        authorization.decide(conn, source, activity, party, effect)


def seed(env, *records: dict, blobs: dict | None = None, cursors: dict | None = None, by: str | None = None) -> list[int]:
    """Into the ledger, past the service, as it was stored when it still took these. by: the device, if it is not the reader."""
    by, head = by or reader(env), {"local_helper_batch": 1, "created_ms": T, "seed": str(uuid4()), **({"cursors": cursors} if cursors else {})}
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        for sha, (raw, mime) in (blobs or {}).items():
            env.ctx.blobs.put_bytes(blob_key(sha), raw)
            ingest.register_blob(conn, sha, len(raw), mime)
        return ingest.append_records(conn, env.ctx.blobs, by, [head, *records], 1 << 20)


def state(env, source: str = SOURCE, records=(), blobs=None, *, stream: str = "history", **over) -> None:
    """An older collector delivered these and stated what it had read."""
    seed(env, *records, blobs=blobs, cursors={source: {stream: {"id": 1, "observed": said(**over)}}})


def erased(env, seq: int) -> None:
    """What an erasure leaves (sql/028): its own record, and the row without its content."""
    by, = seed(env, {"source": "local-helper", "kind": ingest.ERASE, "ext_id": str(uuid4()), "t_event_ms": T, "payload": {}})
    with env.pool.connection() as conn:
        conn.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = %s WHERE seq = %s", (by, seq))


def seq(env, r: dict) -> int:
    return env.scalar("SELECT max(seq) FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s", r["source"], r["kind"], r["ext_id"])


def told(env, *pairs: tuple[str, str], start: float | None = None, end: float | None = None, meanwhile=None) -> coverage.Report | str:
    """As the service does it: scoped to the reader, for the new pairs it may read and whatever else is held, or for these only, and the last check
    under the ledger lock. meanwhile: what happens between the two. Returns why the report was withheld, if it was."""
    who = reader(env)
    with env.pool.connection() as conn:
        since = conn.execute("SELECT coalesce(max(seq), 0) AS n FROM public.records").fetchone()["n"]
        rules = authorization.as_reader(conn, who)
        may = {p for p in capture.PAIRS if rules.refusal(p[0], ACCESS, who) is None}
        out = coverage.report(conn, list(pairs) or sorted(may | set(coverage.known(conn))), rules, *(None if h is None else at(h) for h in (start, end)))
        if meanwhile:
            t = threading.Thread(target=meanwhile)
            t.start(), t.join()
        conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
        return coverage.withheld(conn, out, authorization.load(conn), who, since) or out


def one(env, pair: tuple[str, str], **window) -> coverage.Coverage:
    item, = told(env, pair, **window).items
    return item


def missed(item: coverage.Coverage) -> list[tuple]:
    return [(*h, g.reason, g.cause) for h, g in zip(hours(item.gaps), item.gaps, strict=True)]


@pytest.fixture(autouse=True)
def allowed(env):
    """The user lets every source here in, the two older ones too, and lets this reader see them."""
    for source in sorted({s for s, _ in capture.PAIRS} | {SOURCE, OTHER}):
        for activity in (COLLECT, RETAIN, ACCESS):
            decide(env, source, activity, ALLOW)


# ───────────── what is held, and what is unknown ─────────────

def test_the_new_pairs_are_told_before_anything_arrived(env):
    out = told(env)
    assert [(i.source, i.kind) for i in out.items] == sorted(capture.PAIRS) and (out.files, out.file_bytes, out.truncated) == (0, 0, False)
    assert {(i.state, i.records, i.received, len(i.observed), len(i.gaps), len(i.devices)) for i in out.items} == {("unknown", 0, None, 0, 0, 0)}
    env.w.upload([note(-1)])
    assert {(i.source, i.kind) for i in told(env).items if i.state != "unknown"} == {NOTE}           # one note says nothing about the others


def test_a_note_is_recorded_and_covers_no_time(env):
    env.w.upload([first := note(-3), record(("mac:manual", capture.CORRECTION), -2, None, {"text": "synthetic", "target": first["ext_id"]})])
    for pair in (NOTE, ("mac:manual", capture.CORRECTION)):
        item = one(env, pair)
        assert (item.state, item.collecting, item.records, item.observed, item.gaps, item.scans) == ("recorded", True, 1, [], [], [])
        assert item.devices == [device(env, env.w)] and item.captured == at(0) and item.received is not None


def test_activity_gaps_and_the_time_in_between(env):
    """Two programs one after the other are one range. A restart is a failed recording, a locked screen is not. From -4 to -3 nobody recorded."""
    env.w.upload([active(-9, -8), active(-8, -6, "example.exe"), gap(-6, -5, "restart"), active(-5, -4), gap(-3, -2, "locked"), gap(-2, -1, "idle"), gap(-2, 0, "offline")])
    seen, gaps = one(env, INTERVAL), one(env, GAP)
    assert hours(seen.observed) == [(-9, -6), (-5, -4)] and seen.gaps == [] and seen.records == 3
    assert missed(gaps) == [(-6, -5, "restart", "failed"), (-3, -2, "locked", "inactive"), (-2, -1, "idle", "inactive"), (-2, 0, "offline", "failed")]
    assert gaps.observed == [] and gaps.records == 4 and seen.latest_event == at(-5)
    assert one(env, (WINDOWS, capture.INTERVAL)).state == one(env, (WINDOWS, capture.GAP)).state == "unknown"      # another computer is not this one


@pytest.mark.parametrize("start,end,read,gaps,records", [
    (None, None, [(-9, -5), (-3, 0)], [(-5, -3)], 2),
    (-8, -6, [(-8, -6)], [], 0),                                  # inside of one that began before
    (-9, -5, [(-9, -5)], [], 1),                                  # the start is included, the end is not
    (-6, -4, [(-6, -5)], [(-5, -4)], 0),
    (-5, -3, [], [(-5, -3)], 0),
    (-3.5, -2.5, [(-3, -2.5)], [(-3.5, -3)], 1),
    (0, 9, [], [], 0), (-99, -9, [], [], 0),                      # they only touch
    (None, -4, [(-9, -5)], [(-5, -4)], 1), (-4, None, [(-3, 0)], [(-4, -3)], 1),
])
def test_a_part_of_the_time_cuts_what_reaches_into_it(env, start, end, read, gaps, records):
    env.w.upload([active(-9, -5), gap(-5, -3, "unavailable"), active(-3, 0)])
    seen, lost = told(env, INTERVAL, GAP, start=start, end=end).items
    assert (hours(seen.observed), seen.records) == (read, records) and missed(lost) == [(*g, "unavailable", "failed") for g in gaps]
    assert (seen.state, lost.state, seen.latest_event) == ("recorded", "recorded", at(-3))           # of the whole stream


def test_what_two_devices_recorded_is_never_joined(env):
    """Overlapping, adjoining and equal times of two Macs stay apart. Those of one Mac are joined as before."""
    second = another(env)
    env.w.upload([active(-9, -7), active(-7, -6), active(-4, -3), active(-2, -1), gap(-9, -8, "idle"), gap(-8, -6, "idle"), gap(-3, -2, "idle")])
    second.upload([active(-8, -5), active(-5, -4), active(-2, -1), gap(-7, -5, "idle"), gap(-5, -4, "idle"), gap(-3, -2, "idle")])
    a, b = device(env, env.w), device(env, second)
    by_device = lambda item: sorted((*h, r.device) for h, r in zip(hours(item.observed + item.gaps), item.observed + item.gaps, strict=True))      # noqa: E731
    seen, gaps = told(env, INTERVAL, GAP).items
    assert by_device(seen) == sorted([(-9, -6, a), (-4, -3, a), (-2, -1, a), (-8, -4, b), (-2, -1, b)])
    assert by_device(gaps) == sorted([(-9, -6, a), (-3, -2, a), (-7, -4, b), (-3, -2, b)]) and {g.reason for g in gaps.gaps} == {"idle"}
    assert seen.devices == gaps.devices == sorted([a, b]) and (seen.records, gaps.records) == (7, 6)
    assert by_device(one(env, INTERVAL, start=-7, end=-6.5)) == sorted([(-7, -6.5, a), (-7, -6.5, b)])                 # and in a part of the time


def test_what_arrives_late_or_twice(env):
    first, late = active(-2, -1), active(-9, -8)
    env.w.upload([first])
    env.w.upload([first, late]), env.w.upload([late])
    item = one(env, INTERVAL)
    assert (item.records, hours(item.observed), item.latest_event) == (2, [(-9, -8), (-2, -1)], at(-2))


def test_a_refused_batch_changes_nothing(env):
    env.w.upload([active(-2, -1)])
    before = one(env, INTERVAL)
    with pytest.raises(UploadError):
        env.w.upload([active(-5, -4), active(-4, -3, "/private/example.app")])
    assert one(env, INTERVAL) == before


def test_a_visit_covers_time_once_it_has_ended(env):
    """The current version counts, and only it."""
    seed(env, stay(-9), stay(-3))
    assert (one(env, VISIT).records, one(env, VISIT).observed) == (2, [])
    seed(env, stay(-9, -6, t_captured_ms=T + H))
    item = one(env, VISIT)
    assert (item.records, hours(item.observed), item.captured) == (2, [(-9, -6)], at(1))


def test_a_new_version_takes_the_time_of_the_old_one_with_it(env):
    """An item counts where its current version begins, with the files of every version, and lasts only as long as that one says."""
    raw = b"synthetic"
    sha = sha256(raw).hexdigest()
    seed(env, attached("a", SOURCE, sha, hour=-9, t_event_end_ms=T - 7 * H), blobs={sha: (raw, "text/plain")})
    seed(env, visit("a", -3, t_event_end_ms=T - 2 * H))
    count = lambda *part: (lambda i: (i.records, i.files, hours(i.observed)))(one(env, (SOURCE, KIND), start=part[0], end=part[1]))      # noqa: E731
    assert count(-10, -5) == (0, 0, []) and count(-5, 0) == count(None, None) == (1, 1, [(-3, -2)])
    seed(env, visit("a", -3, gone=True, payload={}))
    assert count(None, None) == (0, 1, [])                        # deleted there. Its file is still held
    seed(env, visit("b", -3, t_event_end_ms=T - 4 * H), visit("c", -3, t_event_end_ms=T - 3 * H))
    assert count(None, None) == (2, 1, [])                        # an older source could send an end before the beginning, or at it


def test_a_recording_deleted_on_the_phone_is_only_a_file(env):
    """Its time, its device and when it came are not told any more, only what another recording says. The file is, until it is erased here."""
    with env.pool.connection() as conn:
        phone = auth.create_device(conn, "synthetic", "ios")
    stays, goes = b"synthetic recording", b"another one"
    first, second = memo(-9, stays, -8), memo(-3, goes, -2, t_captured_ms=T + H)
    marker = deleted(second, t_captured_ms=T + 2 * H)
    for r in (first, second, marker):
        capture.validate(r)
    seed(env, first, blobs={sha256(stays).hexdigest(): (stays, "audio/aac")})
    alone = one(env, MEMO)
    recording, = seed(env, second, blobs={sha256(goes).hexdigest(): (goes, "audio/aac")}, by=phone)
    both = one(env, MEMO)
    assert (both.records, hours(both.observed), both.devices) == (2, [(-9, -8), (-3, -2)], sorted([reader(env), phone]))
    assert (both.captured, both.latest_event, both.files) == (at(1), at(-3), 2) and both.received > alone.received
    gone, = seed(env, marker, by=phone)
    after = one(env, MEMO)
    assert (after.files, after.file_bytes) == (2, len(stays) + len(goes)) and phone not in after.model_dump_json()
    assert after.model_copy(update={"files": 1, "file_bytes": len(stays)}) == alone
    assert (one(env, MEMO, start=-5).files, one(env, MEMO, start=-5).records) == (1, 0)
    erased(env, seq(env, first))
    only = one(env, MEMO)
    assert (only.state, only.records, only.files, only.file_bytes) == ("recorded", 0, 1, len(goes))              # nothing current, and still held
    assert (only.observed, only.devices, only.captured, only.received, only.latest_event) == ([], [], None, None, None)
    erased(env, recording), erased(env, gone)
    assert (one(env, MEMO).state, one(env, MEMO).files) == ("unknown", 0)


def test_more_ranges_than_fit(env):
    n = coverage.SPANS + 5
    env.w.upload([active(-2 * i - 1, -2 * i) for i in range(n)])
    item = one(env, INTERVAL)
    assert (item.records, len(item.observed), item.left_out) == (n, coverage.SPANS, 5)
    assert hours(item.observed) == [(-2 * i - 1, -2 * i) for i in reversed(range(coverage.SPANS))]                      # the newest, in order
    rest = one(env, INTERVAL, end=-2 * coverage.SPANS + 1)
    assert (len(rest.observed), rest.left_out) == (5, 0)          # a shorter time shows the others


# ───────────── files ─────────────

def test_the_same_file_counts_once(env):
    same, other = b"synthetic recording", b"another one"
    blobs = {sha256(x).hexdigest(): (x, "audio/aac") for x in (same, other)}
    seed(env, memo(-3, same), memo(-2, same), memo(-1, other), blobs=blobs)
    seed(env, attached("a", SOURCE, sha256(same).hexdigest()))
    out = told(env, MEMO, (SOURCE, KIND))
    recordings, old = out.items
    assert (recordings.records, recordings.files, recordings.file_bytes) == (3, 2, len(same) + len(other)) and (old.files, old.file_bytes) == (1, len(same))
    assert (out.files, out.file_bytes) == (2, len(same) + len(other))
    assert told(env, MEMO, start=-3, end=-1).files == 1 and recordings.observed == []                # nobody said when a recording ended


# ───────────── who is told, and what is still let in ─────────────

def test_a_source_that_is_not_let_in_any_more_keeps_what_is_held(env):
    env.w.upload([active(-2, -1)])
    decide(env, MAC, COLLECT, REVOKE), decide(env, WINDOWS, RETAIN, REVOKE)
    held, never = one(env, INTERVAL), one(env, (WINDOWS, capture.INTERVAL))
    assert (held.state, held.collecting, held.records, hours(held.observed)) == ("not_allowed", False, 1, [(-2, -1)])
    assert (never.state, never.collecting, never.records) == ("not_allowed", False, 0)
    with pytest.raises(UploadError):
        env.w.upload([active(-1, 0)])
    assert one(env, INTERVAL) == held


def test_an_older_source_is_read_and_not_taken_in(env):
    """Its own statement is still told, with what it says is missing. What it states about a kind that holds nothing makes that one known."""
    state(env, records=[visit("a", -3)], ranges=[span(-9, 0)], gaps=[span(-5, -4, state="lost", n=2)], available=7)
    seed(env, cursors={OTHER: {"history": {"id": 1, "observed": said(result="no_access", read_ms=None)}}})
    old, silent = (one(env, (s, KIND), start=-6, end=0) for s in (SOURCE, OTHER))
    (scan,), (failed,) = old.scans, silent.scans
    assert (old.state, old.collecting, old.records, old.observed, old.devices) == ("excluded", True, 1, [], [reader(env)])
    assert hours(scan.observed) == [(-6, -5), (-4, 0)] and [(g.state, g.count) for g in scan.gaps] == [("lost", 2)] and scan.available == 7
    assert (silent.state, silent.records, failed.result, failed.observed) == ("excluded", 0, "no_access", None)
    assert {(SOURCE, KIND), (OTHER, KIND)} < {(i.source, i.kind) for i in told(env).items}
    with pytest.raises(UploadError):
        env.w.upload([visit("b")])
    assert one(env, (SOURCE, KIND)).records == 1


def test_nothing_shows_what_a_closed_source_holds(env):
    """The report is the same before and after it delivers: more records, a statement, and a file that another source has, too."""
    raw = b"synthetic recording"
    sha = sha256(raw).hexdigest()
    seed(env, memo(-3, raw), blobs={sha: (raw, "audio/aac")})
    for source in (WINDOWS, OTHER):
        decide(env, source, ACCESS, REVOKE)
    plain = lambda: told(env).model_dump(exclude={"as_of"})      # noqa: E731
    before = plain()
    assert {i["source"] for i in before["items"]} == {s for s, _ in capture.PAIRS} - {WINDOWS} and before["files"] == 1
    seed(env, active(-2, -1, source=WINDOWS), gap(-1, 0, "idle", source=WINDOWS))
    state(env, OTHER, [attached(f"h{i}", OTHER, sha) for i in range(4)], ranges=[span(-90, 0)], available=4)
    assert plain() == before
    decide(env, WINDOWS, ACCESS, ALLOW), decide(env, OTHER, ACCESS, ALLOW)                           # the control
    after = plain()
    assert len(after["items"]) == len(before["items"]) + 3 and after["files"] == 1


# ───────────── until it is handed over ─────────────

def test_a_batch_that_arrives_during_the_count_is_in_every_number_or_in_none(env):
    """It is stored as soon as the first question to the database is answered."""
    class Arriving:
        def __init__(self, conn):
            self.conn, self.arrived = conn, False

        def execute(self, sql, args=()):
            rows = self.conn.execute(sql, args).fetchall()
            if not self.arrived:
                self.arrived = True
                env.w.upload([active(-2, -1)])
            return iter(rows)

    def numbers(out: coverage.Report) -> tuple:
        item, = out.items
        return item.state, item.records, hours(item.observed), item.received is not None
    with env.pool.connection() as conn:
        rules = authorization.as_reader(conn, reader(env))
        assert numbers(coverage.report(Arriving(conn), [INTERVAL], rules)) == ("unknown", 0, [], False)
        assert numbers(coverage.report(conn, [INTERVAL], rules)) == ("recorded", 1, [(-2, -1)], True)      # the transaction did not stay at that moment


def test_what_happens_meanwhile_withholds_the_report(env):
    env.w.upload([kept := active(-2, -1)])
    assert told(env, INTERVAL, meanwhile=lambda: env.w.upload([active(-4, -3)])).items[0].records == 1      # the controls: a record that only arrives,
    assert told(env, INTERVAL, meanwhile=lambda: decide(env, WINDOWS, ACCESS, REVOKE)).items                # and a source it is not about
    assert told(env, INTERVAL, meanwhile=lambda: decide(env, MAC, ACCESS, REVOKE)) == "scope_denied"
    decide(env, MAC, ACCESS, ALLOW)
    assert told(env, NOTE, meanwhile=lambda: decide(env, NOTE[0], ACCESS, REVOKE)) == "scope_denied"        # it never delivered anything
    assert told(env, INTERVAL, meanwhile=lambda: erased(env, seq(env, kept))) == "erased"


def test_what_was_erased_is_in_no_number(env):
    env.w.upload([first := active(-9, -8), second := active(-2, -1), only := note(-3)])
    erased(env, seq(env, first)), erased(env, seq(env, only))
    item, empty = one(env, INTERVAL), one(env, NOTE)
    assert (item.records, hours(item.observed)) == (1, [(-2, -1)]) and second["ext_id"] not in item.model_dump_json()
    assert (empty.state, empty.records, empty.received, empty.devices) == ("unknown", 0, None, []) and "eras" not in empty.model_dump_json()
    seed(env, stay(-9), stay(-9, -6, t_captured_ms=T + H))
    erased(env, seq(env, stay(-9)))
    assert (one(env, VISIT).records, one(env, VISIT).observed) == (1, [])                                   # the version that is left is the current one


# ───────────── over HTTP ─────────────

def test_the_service_tells_the_same(env):
    env.w.upload([active(-9, -5), gap(-5, -3, "clock")])
    for source, kind in (INTERVAL, GAP):
        for start, end in ((None, None), (-6, -4)):
            asked = {k: None if h is None else at(h).isoformat() for k, h in (("from", start), ("to", end))}
            item, = env.r.get("/v1/coverage", source=source, kind=kind, **asked)["items"]
            assert coverage.Coverage.model_validate_json(json.dumps(item)) == one(env, (source, kind), start=start, end=end)


def asked(env, **params):
    return env.http.get("/v1/coverage", params=params, headers=env.r.headers)


def revoke(env) -> None:
    with env.pool.connection() as conn:
        auth.revoke_device(conn, reader(env))


@pytest.mark.parametrize("then,status", [
    (lambda env, kept: seed(env, active(-4, -3)), 200),                                              # the controls: a record that only arrives,
    (lambda env, kept: decide(env, WINDOWS, ACCESS, REVOKE), 200),                                   # and a source it is not about
    (lambda env, kept: decide(env, MAC, ACCESS, REVOKE), 403),
    (lambda env, kept: revoke(env), 401),
    (lambda env, kept: erased(env, seq(env, kept)), 409),
], ids=["a new record", "another source", "access withdrawn", "device revoked", "erased"])
def test_the_service_checks_again_after_the_count(env, monkeypatch, then, status):
    """It ends after everything was counted and before the last check. Then nothing of the report is handed over, only why."""
    env.w.upload([kept := active(-2, -1)])
    count, counted = coverage.report, []

    def report(*args, **kw):
        counted.append(count(*args, **kw))
        then(env, kept)
        return counted[-1]
    monkeypatch.setattr(coverage, "report", report)
    answer = asked(env, source=MAC, kind=INTERVAL[1])
    out, = counted
    assert answer.status_code == status and [i.records for i in out.items] == [1]                    # it was there to be told
    if status == 200:
        assert coverage.Report.model_validate_json(answer.text).model_dump() == out.model_dump()
    else:
        assert answer.json().keys() == {"detail"} and MAC not in answer.text


def test_a_hidden_source_and_one_that_is_not_there_get_the_same_answer(env):
    seed(env, visit("a", source=OTHER), active(-2, -1, source=WINDOWS))
    for source in (OTHER, WINDOWS):
        decide(env, source, ACCESS, REVOKE)
    absent = asked(env, source="mac:example-nobody")
    assert absent.status_code == 422
    for source in (OTHER, WINDOWS):                                                                  # an older one, and one of the new pairs
        hidden = asked(env, source=source)
        assert (hidden.status_code, hidden.content, hidden.headers) == (absent.status_code, absent.content, absent.headers)
        decide(env, source, ACCESS, ALLOW)
        assert sum(i["records"] for i in asked(env, source=source).json()["items"]) == 1             # the control: it was there


def test_a_pair_that_is_allowed_and_never_started_is_unknown(env):
    assert env.scalar("SELECT count(*) FROM sources WHERE source_id = %s", WINDOWS) == 0
    answer = asked(env, source=WINDOWS)
    assert answer.status_code == 200
    out = coverage.Report.model_validate_json(answer.text)
    assert [(i.kind, i.state, i.collecting, i.records) for i in out.items] == [(k, "unknown", True, 0) for k in (capture.GAP, capture.INTERVAL)]
    assert all((i.observed, i.gaps, i.scans, i.devices, i.received) == ([], [], [], [], None) for i in out.items)


def test_only_a_reader_is_told(env):
    env.w.upload([active(-2, -1)])
    status = lambda headers: env.http.get("/v1/coverage", params={"source": MAC}, headers=headers).status_code      # noqa: E731
    assert (status({}), status({"Authorization": "Bearer lh_none"}), status(env.w.headers), status(env.r.headers)) == (401, 401, 403, 200)


def test_a_late_pre_upgrade_recording_stays_retired(env):
    # An old server could store a new copy after the phone retired this ID.
    raw = b"retired"
    value = memo(-2, raw, -1, t_captured_ms=T + H)
    sha = sha256(raw).hexdigest()
    seed(env, deleted(value, t_captured_ms=T))
    seq, = seed(env, value, blobs={sha: (raw, "audio/aac")})
    assert not env.r.get("/v1/records", source="iphone:voice")["records"]
    assert env.http.get(f"/v1/records/{seq}", headers=env.r.headers).status_code == 404
    assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).status_code == 404
    item = one(env, MEMO)
    assert not item.records and not item.observed and item.files == 1
