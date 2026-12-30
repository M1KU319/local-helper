"""The retention preview against the real service, the scoped views and a test database (LOCAL_HELPER_TEST_DSN). All data is invented.

How the numbers are put together, and what is refused, is covered without a database in tests/test_retention.py."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import psycopg
import pytest
from late import Job, settled
from test_coverage import KIND, OTHER, SOURCE, H, T, at, said, span
from test_coverage_ledger import attached, reader, seed, state, visit
from testdb import CLOUD, DSN, LAN

from local_helper import auth, authorization, cli, coverage, erase, retention
from local_helper.authorization import ACCESS, ALLOW, ANALYZE, ANY, COLLECT, HERE, RETAIN, REVOKE
from local_helper.blobstore import blob_key
from local_helper.config import Settings
from local_helper.erase import Scope


def decide(env, source, activity, party, effect):
    with env.pool.connection() as conn:
        authorization.decide(conn, source, activity, party, effect)


def email_record(_writer, raw: bytes):
    digest = sha(raw)
    return (item("email", digest, (raw, "original"), source="mail:test"),
            {digest: (raw, "message/rfc822")})


def seed_old_indexes(env):
    """Only archived legacy rows, without calling any projector or model."""
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, body, tokens)"
                     " SELECT source_id, kind, ext_id, 0, seq, t_event, 'synthetic', ''::tsvector FROM records"
                     " WHERE NOT gone AND (source_id = 'mail:test' OR payload ? 'text') ORDER BY t_captured DESC, seq DESC ON CONFLICT DO NOTHING")
        conn.execute("INSERT INTO chunks (source_id, kind, ext_id, record_seq, ordinal, t_event, text, text_sha256, space)"
                     " SELECT source_id, kind, ext_id, record_seq, 0, t_event, 'synthetic', repeat('a', 64), 'legacy' FROM search_docs"
                     " WHERE NOT EXISTS (SELECT FROM chunks WHERE chunks.record_seq = search_docs.record_seq)")


def ask(env, **over) -> retention.Preview:
    return retention.run(env.pool, env.ctx.blobs, reader(env), **over)


def plain(p: retention.Preview) -> dict:
    out = p.model_dump(mode="json")
    del out["coverage"]["as_of"]
    return out


def deliver(env, *records: dict, files: tuple[bytes, ...] = ()) -> None:
    seed(env, *records, blobs={sha(f): (f, "text/plain") for f in files})


def sha(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def path(env, raw: bytes) -> Path:
    return env.ctx.blobs.root / blob_key(sha(raw))


def of_kind(kind: str, *args, **over) -> dict:
    return {**attached(*args, **over), "kind": kind}


def usage(p: retention.Preview, source: str, kind: str = KIND) -> retention.Usage:
    u, = [u for u in p.usage if (u.source, u.kind) == (source, kind)]
    return u


def parties(env, activity: str) -> list[str]:
    """Every one that has an approval for it. Analysis has three destinations here (testdb.approve)."""
    with env.pool.connection() as conn:
        return [r["party"] for r in conn.execute("SELECT DISTINCT party FROM permissions WHERE activity = %s AND effect = 'allow' ORDER BY party", (activity,))]


def withdraw_analysis(env, *but: str) -> None:
    """At every destination but these. Without one that is left, no model may work on any source."""
    for party in set(parties(env, ANALYZE)) - set(but):
        decide(env, ANY, ANALYZE, party, REVOKE)


def left_out(p: retention.Preview) -> list[tuple]:
    return [(s.name, s.older_records, s.left_out.files, s.left_out.recorded_bytes) for s in p.scenarios]


def test_a_shared_file_is_stored_once(env):
    """In two items, in both versions of one, and in another source. What is on disk is counted here on its own."""
    media, own = b"m" * 5000, b"n" * 700
    deliver(env, attached("a", SOURCE, sha(media)), attached("b", SOURCE, sha(media), sha(own)), files=(media, own))
    deliver(env, attached("a", SOURCE, sha(media), t_captured_ms=visit("a")["t_captured_ms"] + 1, payload={"text": "two"}), attached("x", OTHER, sha(media)), files=(media,))
    p = ask(env)
    whole = p.groups[-1]
    stored = [f.stat() for f in (env.ctx.blobs.root / "blobs").rglob("*") if f.is_file()]
    assert (whole.references, whole.referenced_bytes, whole.files, whole.recorded_bytes) == (5, 4 * 5000 + 700, 2, 5700)
    assert (whole.files, whole.recorded_bytes) == (p.coverage.files, p.coverage.file_bytes) == (len(stored), sum(s.st_size for s in stored))
    assert whole.stored.bytes == sum(s.st_blocks * 512 for s in stored) and whole.lacking == 0
    one, two = usage(p, SOURCE), usage(p, OTHER)
    assert (one.references, one.referenced_bytes, one.batches) == (4, 15700, 2) and (two.references, two.referenced_bytes, two.batches) == (1, 5000, 1)
    assert p.batches.batches == 2 and p.batches.stored.basis == "unknown" and p.batches.lines.bytes == one.lines.bytes + two.lines.bytes > 0
    records = {(c.source, c.kind): c.records for c in p.coverage.items}
    assert {(u.source, u.kind): (u.originals.present, records[u.source, u.kind]) for u in p.usage} == {(SOURCE, KIND): (2, 2), (OTHER, KIND): (1, 1)}


def test_what_is_held_of_the_original(env):
    """A letter whose file is gone leaves its words in the index. Another one, never indexed, leaves nothing."""
    (first, one), (second, two) = (email_record(env.w, raw) for raw in (b"Subject: a\n\nsynthetic blue folder", b"Subject: b\n\nsynthetic red folder"))
    seed(env, first, blobs=one)
    seed_old_indexes(env)
    seed(env, second, blobs=two)
    note, kept, frame = b"attachment", b"kept", b"frame"
    deliver(env, attached("a", SOURCE, sha(note), sha(kept)), visit("b"), attached("gone", SOURCE, sha(note), gone=True), of_kind("screen.frame", "f", "mac:screen", sha(frame)),
            files=(note, kept, frame))
    mail = first["source"]
    assert usage(ask(env), mail, "email").originals == retention.Originals(present=2)
    for raw in (*(x for x, _ in one.values()), *(x for x, _ in two.values()), note):
        path(env, raw).unlink()
    with env.pool.connection() as conn:
        conn.execute("UPDATE records SET image_erased_by = seq WHERE kind = 'screen.frame'")
    p = ask(env)
    assert usage(p, mail, "email").originals == retention.Originals(derived_only=1, missing=1)
    assert usage(p, SOURCE).originals == retention.Originals(present=1, partial=1)
    assert usage(p, "mac:screen", "screen.frame").originals == retention.Originals(partial=1)
    assert p.groups[-1].lacking == 3 and p.groups[-1].files == 5


def item(kind: str, ext_id: str, *files: tuple[bytes, str], hour: int = -1, text: str | None = None, **over) -> dict:
    """files: (bytes, role). Without text its entry holds no word that could be found."""
    return {**visit(ext_id, hour, payload={"text": text} if text else {}, blobs=[{"sha256": sha(f), "role": role} for f, role in files], **over), "kind": kind}


@pytest.mark.parametrize("kind", [k for k in retention.FILE_ONLY if k != "screen.video"])
def test_an_item_that_is_a_file_needs_that_file(env, kind):
    """The service accepts it without one, or with something else only. What an older version had is not the original of the current one."""
    raw, other, lost = b"Subject: a\n\nsynthetic blue folder", b"other", b"lost"
    here, beside, gone = (raw, "original"), (other, "attachment"), (lost, "attachment")
    later = dict(t_captured_ms=visit("x")["t_captured_ms"] + 1)
    deliver(env, item(kind, "none"), item(kind, "none, but text", text="synthetic"), item(kind, "only another", beside), item(kind, "only another, but text", beside, text="synthetic"),
            item(kind, "earlier", here), item(kind, "here", here), item(kind, "here, once more"), item(kind, "here, without the other", here, gone),
            item(kind, "deleted there", hour=-1, gone=True), files=(raw, other, lost))
    deliver(env, item(kind, "earlier", **later), item(kind, "here, once more", here, **later), files=(raw,))
    seed_old_indexes(env)
    path(env, lost).unlink()
    p = ask(env)
    assert usage(p, SOURCE, kind).originals == retention.Originals(present=2, partial=1, derived_only=2, missing=3)
    assert [c.records for c in p.coverage.items] == [8]


def test_a_recording_is_its_file(env):
    """The service refuses one without its file (ingest.py), so only a file that was lost can be missing."""
    raw = b"synthetic video"
    deliver(env, {**item("screen.video", "v", (raw, "original")), "payload": {"frames": []}}, files=(raw,))
    assert usage(ask(env), SOURCE, "screen.video").originals == retention.Originals(present=1)
    path(env, raw).unlink()
    assert usage(ask(env), SOURCE, "screen.video").originals == retention.Originals(missing=1)


def test_an_item_that_need_not_have_a_file_is_present_without_one(env):
    """Its entry is the original. A file of its current version has to be there all the same, one of an older version does not."""
    lost, kept = b"lost", b"kept"
    kinds = ("example.new", "note", "screen.elements", "screen.frame", "share")
    deliver(env, *(r for k in kinds for r in (item(k, "words"), item(k, "without it", (lost, "original")), item(k, "older", (lost, "original")))), files=(lost,))
    deliver(env, *(item(k, "older", (kept, "original"), t_captured_ms=visit("x")["t_captured_ms"] + 1) for k in kinds), files=(kept,))
    path(env, lost).unlink()
    assert {u.kind: u.originals for u in ask(env).usage} == dict.fromkeys(kinds, retention.Originals(present=2, partial=1))


@pytest.mark.parametrize("kind", ["folder", "link"])
def test_what_stands_in_place_of_a_file_is_not_the_file(env, tmp_path, kind):
    """It has the length that the ledger has. The link even leads to the same bytes, outside of the store."""
    (tmp_path / "empty").mkdir()
    raw, whole = b"m" * max(1, (tmp_path / "empty").stat().st_size), b"another letter"
    deliver(env, item("email", "a", (raw, "original")), item("email", "b", (whole, "original")), files=(raw, whole))
    assert usage(ask(env), SOURCE, "email").originals == retention.Originals(present=2)
    path(env, raw).rename(tmp_path / "aside.bin")
    path(env, raw).mkdir() if kind == "folder" else path(env, raw).symlink_to(tmp_path / "aside.bin")
    p = ask(env)
    assert usage(p, SOURCE, "email").originals == retention.Originals(present=1, missing=1)
    assert (p.groups[-1].files, p.groups[-1].lacking, p.groups[-1].stored.bytes) == (2, 1, path(env, whole).stat().st_blocks * 512)


@pytest.mark.parametrize("lost,loss", [({"n": 2}, True), ({"n": 0, "unknown": True}, None), ({"n": 1, "unproven": 1}, None), ("broken", None), (None, False)])
def test_what_is_stated_is_about_the_streams_of_one_kind(env, lost, loss):
    """One source, two streams: the frames can be read, the recordings cannot. A loss without a number that holds is not a loss that was stated."""
    source, reach = "mac:screen", dict(reach_ms=T - 5 * H)
    seed(env, of_kind("screen.frame", "f", source), of_kind("screen.layout", "l", source), cursors={source: {
        "frames": {"id": 1, "observed": said(kind="screen.frame", **reach)},
        "videos": {"id": 1, "observed": said(kind="screen.video", result="failed", read_ms=None, **reach), "lost": lost}}})
    got = {u.kind: (u.again.state, u.again.since, u.again.loss_stated) for u in ask(env, source=source).usage}
    assert got == {"screen.frame": ("stated", at(-5), False), "screen.video": ("not_now", None, loss), "screen.layout": ("unknown", None, False)}


def test_text_that_may_not_be_read_is_not_told(env):
    """A model wrote the transcript. Once none may work on the source, the memo is told like one that never had any text."""
    deliver(env, item("voice.memo", "m"))
    assert usage(ask(env), SOURCE, "voice.memo").originals == retention.Originals(missing=1)
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, body, tokens)"
                     " SELECT source_id, 'voice.transcript', ext_id, 0, seq, t_event, 'synthetic', 'synthetic'::tsvector FROM records WHERE kind = 'voice.memo'")
    assert usage(ask(env), SOURCE, "voice.memo").originals == retention.Originals(derived_only=1)
    withdraw_analysis(env)
    assert usage(ask(env), SOURCE, "voice.memo").originals == retention.Originals(missing=1)


def test_scenarios_and_filters(env):
    """Old, new, both, one that a note of another source keeps, and one that lies outside of the part that is asked for."""
    old, new, both, mixed = b"1", b"22", b"333", b"4444"
    frame = lambda x, hour, *files: of_kind("screen.frame", x, "mac:screen", *map(sha, files), hour=hour)      # noqa: E731
    deliver(env, frame("f1", -30, old, both, mixed), frame("f2", -3, new, both), attached("n", SOURCE, sha(mixed), hour=-30), files=(old, new, both, mixed))
    assert left_out(ask(env)) == [("keep_everything", 0, 0, 0)]
    assert left_out(ask(env, keep=[at(-10), at(5)])) == [("keep_everything", 0, 0, 0), ("screen_and_tool_since", 1, 1, 1), ("everything_since", 2, 2, 5),
                                                          ("screen_and_tool_since", 2, 3, 6), ("everything_since", 3, 4, 10)]
    assert left_out(ask(env, source="mac:screen", keep=[at(5)]))[-1] == ("everything_since", 2, 3, 6)             # the note keeps `mixed` although nobody asked about it
    assert left_out(ask(env, start=at(-40), end=at(-10), keep=[at(5)]))[-1] == ("everything_since", 2, 2, 5)      # the later frame keeps `both`
    assert left_out(ask(env, start=at(-5), keep=[at(-10)]))[-1] == ("everything_since", 0, 0, 0)
    early, late = (ask(env, start=at(a), end=at(b)).groups[-1] for a, b in ((-40, -10), (-10, 0)))
    assert (early.recorded_bytes, late.recorded_bytes, ask(env).groups[-1].recorded_bytes) == (8, 5, 10)          # `both` is in each
    for part in ({}, dict(start=at(-40), end=at(-10)), dict(start=at(-10), end=at(0)), dict(start=at(5))):       # every question and the coverage report choose the same
        p = ask(env, **part)
        assert (p.groups[-1].files, p.groups[-1].recorded_bytes) == (p.coverage.files, p.coverage.file_bytes) and len(p.coverage.items) == 2
        for c in p.coverage.items:
            alone = ask(env, source=c.source, kinds=[c.kind], **part)
            held = sum(usage(alone, c.source, c.kind).originals.model_dump().values())
            assert (alone.groups[-1].files, alone.groups[-1].recorded_bytes, alone.groups[-1].records, held) == (c.files, c.file_bytes, c.records, c.records)
    assert env.scalar("SELECT count(*) FROM blobs") == 4 and all(path(env, f).exists() for f in (old, new, both, mixed))


def test_what_the_source_states_is_not_what_is_held(env):
    raw = b"synthetic"
    state(env, records=[attached("a", SOURCE, sha(raw), hour=-3), attached("b", SOURCE, sha(raw), hour=-9)], blobs={sha(raw): (raw, "text/plain")}, reach_ms=said()["tried_ms"] - 5 * 3_600_000)
    path(env, raw).unlink()
    p = ask(env, keep=[at(0)])
    u = usage(p, SOURCE)
    assert (u.originals.partial, u.again.state, u.again.since) == (2, "stated", at(-5))
    assert (p.scenarios[-1].left_out.files, p.scenarios[-1].left_out.lacking) == (1, 1)


OLD, NEW = b"12345678", b"abc"


@pytest.mark.parametrize("gaps", [[], [span(-4, -2, state="lost", n=1)]], ids=["no loss stated", "a loss stated"])
@pytest.mark.parametrize("then,older,files", [("unchanged", 1, (OLD,)), ("changed", 1, (OLD, NEW)), ("deleted", 0, (OLD,)), ("in use", 1, ())])
def test_what_a_source_states_is_about_no_file(env, then, older, files, gaps):
    """The source goes back far enough for the item. It may have changed or deleted it, or lost it. No number depends on the statement, and none says
    what could be fetched again. in use: a newer item has both files."""
    first = attached("x", SOURCE, sha(OLD), hour=-3)
    deliver(env, first, files=(OLD,))
    later = dict(hour=-3, t_captured_ms=first["t_captured_ms"] + 1)
    if then in ("changed", "in use"):
        deliver(env, attached("x", SOURCE, sha(NEW), **later), files=(NEW,))
    if then == "deleted":
        deliver(env, attached("x", SOURCE, gone=True, **later))
    if then == "in use":
        deliver(env, attached("y", SOURCE, sha(OLD), sha(NEW), hour=1), files=(OLD, NEW))

    def told() -> tuple[dict, retention.Again]:
        p = ask(env, keep=[at(0)])
        assert left_out(p)[-1] == ("everything_since", older, len(files), sum(map(len, files)))
        out = plain(p)
        out["coverage"]["items"][0].pop("scans")
        out["usage"][0].pop("again")
        return out, usage(p, SOURCE).again
    silent, unknown = told()
    assert (unknown.state, unknown.since, unknown.loss_stated) == ("unknown", None, False)
    state(env, reach_ms=T - 8 * H, ranges=[span(-8, 0)], gaps=gaps)
    numbers, again = told()
    assert numbers == silent and (again.state, again.since, again.loss_stated) == ("stated", at(-8), bool(gaps))


def test_nothing_shows_that_a_hidden_source_exists(env):
    """The same file, more records, its own statement, its own rows in the index. The preview is the same as before it arrived."""
    media, secret = b"m" * 5000, b"secret"
    state(env, records=[attached("a", SOURCE, sha(media), hour=-30)], blobs={sha(media): (media, "text/plain")})
    seed_old_indexes(env)
    for s in (OTHER, "mac:never-seen"):
        decide(env, s, ACCESS, reader(env), REVOKE)
    asked = [{}, dict(keep=[at(-10), at(5)]), dict(source=SOURCE, keep=[at(5)]), dict(start=at(-40), end=at(-20)), dict(kinds=["example.none"])]
    alone = [plain(ask(env, **q)) for q in asked]
    deliver(env, *(attached(f"h{n}", OTHER, sha(media), sha(secret), hour=-30) for n in range(4)), files=(media, secret))
    seed_old_indexes(env)
    assert [plain(ask(env, **q)) for q in asked] == alone
    refused = []
    for s in (OTHER, "mac:never-seen"):
        with pytest.raises(ValueError) as e:
            ask(env, source=s)
        refused.append(str(e.value))
    assert refused[0] == refused[1]
    decide(env, OTHER, ACCESS, reader(env), ALLOW)
    p = ask(env, keep=[at(5)])                                                       # the control
    assert p.groups[-1].references == 9 and usage(p, OTHER).references == 8
    decide(env, OTHER, ACCESS, reader(env), REVOKE)
    deliver(env, attached("mixed", SOURCE, sha(media)), *(visit(f"m{n}", source=OTHER) for n in range(9)), files=(media,))
    p = ask(env)                                                                     # one batch of both: neither its size nor that it is shared
    assert (p.batches.batches, p.batches.stored.basis) == (2, "unknown") and OTHER not in p.model_dump_json()


def test_what_models_wrote_needs_the_permission_to_analyze(env):
    deliver(env, visit("a"))
    seed_old_indexes(env)
    got = {d.name: d for d in ask(env).derived}
    assert got.keys() == {*retention.DERIVED, *retention.BY_MODEL}
    assert got["search_docs"].rows == env.scalar("SELECT count(*) FROM search_docs") and got["screen_summaries"].rows == 0
    withdraw_analysis(env)
    got = {d.name: d.rows for d in ask(env).derived}
    assert all(got[t] is None for t in retention.BY_MODEL) and all(got[t] is not None for t in retention.DERIVED)


# ───────────── one moment, and nothing written ─────────────

def between(env, monkeypatch, then) -> None:
    """then() happens once, after the first count and before the other questions."""
    count, done = coverage.report, []

    def counted(*args, **kw):
        out = count(*args, **kw)
        if not done:
            done.append(then())
        return out
    monkeypatch.setattr(coverage, "report", counted)


def test_a_batch_that_arrives_meanwhile_is_in_no_number(env, monkeypatch):
    one, two = b"one", b"two"
    deliver(env, attached("a", SOURCE, sha(one)), files=(one,))
    before = plain(ask(env, keep=[at(0)]))
    between(env, monkeypatch, lambda: deliver(env, attached("b", SOURCE, sha(two)), files=(two,)))
    assert plain(ask(env, keep=[at(0)])) == before
    monkeypatch.undo()
    assert ask(env).groups[-1].files == 2


@pytest.mark.parametrize("then", [
    lambda env: decide(env, SOURCE, ACCESS, reader(env), REVOKE), withdraw_analysis,
    lambda env: erase.execute(env.pool, env.ctx.blobs, Scope(at(-31), at(-29), source=OTHER), by="test"),
], ids=["access withdrawn", "analysis withdrawn", "erased"])
def test_a_change_meanwhile_withholds_the_preview(env, monkeypatch, then):
    deliver(env, visit("a"), visit("x", -30, source=OTHER))
    assert ask(env).usage                                                            # the control
    between(env, monkeypatch, lambda: then(env))
    with pytest.raises(ValueError, match="run it again") as e:
        ask(env)
    assert SOURCE not in str(e.value) and OTHER not in str(e.value)


@pytest.mark.parametrize("left", [HERE, LAN, CLOUD])
def test_analysis_that_is_withdrawn_in_part_withholds_nothing(env, monkeypatch, left):
    """What models wrote may be read while a model at any destination may still work on the source (authorization.Rules.analyzed)."""
    deliver(env, visit("a"), visit("x", source=OTHER))
    seed_old_indexes(env)
    control = plain(ask(env))
    assert {d["name"]: d["rows"] for d in control["derived"]}["chunks"] == env.scalar("SELECT count(*) FROM chunks") > 0
    between(env, monkeypatch, lambda: withdraw_analysis(env, left))
    assert plain(ask(env)) == control
    assert plain(ask(env)) == control                             # the next one starts with a single destination
    between(env, monkeypatch, lambda: withdraw_analysis(env))     # and loses it
    with pytest.raises(ValueError, match="run it again") as e:
        ask(env)
    assert not [x for x in (SOURCE, OTHER, left) if x in str(e.value)]
    assert {d.name: d.rows for d in ask(env).derived}["chunks"] is None


# ───────────── the device, until the preview is handed over ─────────────

def revoking(conn, device: str, wait: str = "3s") -> None:
    """Without a commit: the first statement opened the transaction. wait: for a lock, then it fails."""
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (wait,))
    auth.revoke_device(conn, device)


def revoke(env, device: str, wait: str = "3s") -> None:
    with env.pool.connection() as conn:
        revoking(conn, device, wait)


def someone_else(env) -> str:
    with env.pool.connection() as conn:
        return auth.create_device(conn, "another", "server")


def is_revoked(env, device: str) -> bool:
    return env.scalar("SELECT revoked_at IS NOT NULL FROM devices WHERE device_id = %s", device)


def at_the_final_decision(monkeypatch, then) -> None:
    """then() happens once: everything was counted, the device was looked up again, and the decisions are about to be loaded again."""
    preview, load, armed = retention.preview, authorization.load, []

    def counted(*args):
        out = preview(*args)
        armed.append(then)
        return out

    def loaded(conn):
        while armed:
            armed.pop()()
        return load(conn)
    monkeypatch.setattr(retention, "preview", counted)
    monkeypatch.setattr(authorization, "load", loaded)


def test_a_device_cannot_be_revoked_between_the_final_decision_and_its_end(env, monkeypatch):
    deliver(env, visit("a"))
    control, mine, other, tried = plain(ask(env)), reader(env), someone_else(env), []

    def meanwhile() -> None:
        revoke(env, other)                                        # has a row of its own, and waits for nothing
        with pytest.raises(psycopg.errors.LockNotAvailable):
            revoke(env, mine, "450ms")
        tried.append((is_revoked(env, other), is_revoked(env, mine)))
    at_the_final_decision(monkeypatch, meanwhile)
    assert plain(ask(env)) == control and tried == [(True, False)]
    monkeypatch.undo()
    revoke(env, mine)                                             # the preview was handed over: nothing holds the device any more
    with pytest.raises(ValueError, match="no such device"):
        ask(env)


def test_the_count_does_not_hold_the_device(env, monkeypatch):
    """Revoking waits for nothing while the numbers are put together, and the final decision sees it."""
    deliver(env, visit("a"))
    control, mine, other = plain(ask(env)), reader(env), someone_else(env)
    between(env, monkeypatch, lambda: revoke(env, other))
    assert plain(ask(env)) == control                             # the control
    between(env, monkeypatch, lambda: revoke(env, mine))
    with pytest.raises(ValueError, match="no such device") as e:
        ask(env)
    assert is_revoked(env, mine) and SOURCE not in str(e.value)


@pytest.mark.parametrize("ends", ["commit", "rollback"])
def test_a_revocation_under_way_is_waited_for(env, ends):
    """It changed the row and is not committed. The final decision waits for it, and goes by how it ended."""
    deliver(env, visit("a"))
    control, mine = plain(ask(env)), reader(env)
    with env.pool.connection() as conn:
        revoking(conn, mine)
        asked = Job(ask, env)
        assert not settled(env, asked)
        getattr(conn, ends)()
        if ends == "rollback":
            assert plain(asked.done()) == control
        else:
            with pytest.raises(ValueError, match="no such device"):
                asked.done()


HIDDEN = "mac:example-closed"


def for_an_hour(env, source: str, activity: str) -> None:
    """The user's approval, for every party that has one now. It is the most specific one, so nothing general replaces it afterwards."""
    approved = parties(env, activity)
    with env.pool.connection() as conn:
        for party in approved:
            expires = authorization.load(conn).at + timedelta(hours=1)
            if activity == ANALYZE:  # 只模拟旧库尚未到期的决定。5.5 不再签发。
                conn.execute("INSERT INTO permissions (source, activity, party, effect, expires) VALUES (%s, %s, %s, 'allow', %s)",
                             (source, activity, party, expires))
            else:
                authorization.decide(conn, source, activity, party, ALLOW, expires)


def time_passes(monkeypatch) -> None:
    """Two hours, for every later check. No decision is made."""
    load = authorization.load
    monkeypatch.setattr(authorization, "load", lambda conn: replace(now := load(conn), at=now.at + timedelta(hours=2)))


@pytest.mark.parametrize("source,activity,given", [
    *((SOURCE, a, False) for a in (ACCESS, ANALYZE, COLLECT, RETAIN)),
    (OTHER, ACCESS, False), (OTHER, ANALYZE, False),              # it keeps the file, and could be part of a summary
    (OTHER, COLLECT, True), (OTHER, RETAIN, True), *((HIDDEN, a, True) for a in (ACCESS, ANALYZE, COLLECT, RETAIN)),
])
def test_an_approval_that_runs_out_meanwhile_withholds_what_rests_on_it(env, monkeypatch, source, activity, given):
    """The preview is about SOURCE. OTHER may be read and holds the same file. HIDDEN may not be read."""
    raw = b"synthetic"
    deliver(env, *(attached("a", s, sha(raw), hour=-30) for s in (OTHER, HIDDEN)), files=(raw,))
    state(env, records=[attached("a", SOURCE, sha(raw), hour=-30)], blobs={sha(raw): (raw, "text/plain")}, reach_ms=said()["tried_ms"] - 5 * 3_600_000)
    seed_old_indexes(env)
    decide(env, HIDDEN, ACCESS, reader(env), REVOKE)
    for_an_hour(env, source, activity)
    about = dict(source=SOURCE, keep=[at(5)])
    control = ask(env, **about)
    chunks = {d.name: d.rows for d in control.derived}["chunks"]
    assert chunks == env.scalar("SELECT count(*) FROM chunks WHERE source_id = %s", SOURCE)
    assert control.coverage.items[0].collecting is True and usage(control, SOURCE).again.state == "stated" and left_out(control)[-1] == ("everything_since", 1, 0, 0)
    between(env, monkeypatch, lambda: time_passes(monkeypatch))
    if given:
        assert plain(ask(env, **about)) == plain(control)
        return
    with pytest.raises(ValueError, match="run it again") as e:
        ask(env, **about)
    assert not [x for x in (SOURCE, OTHER, HIDDEN, activity) if x in str(e.value)]


def test_a_summary_rests_on_every_source_it_was_written_from(env, monkeypatch):
    """The one of an hour with a frame of OTHER. Once OTHER may not be analyzed, the scoped view hides it (sql/036), although nobody asked about OTHER."""
    deliver(env, of_kind("screen.frame", "f", "mac:screen"), of_kind("screen.frame", "g", OTHER))
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks, entities, model, prompt, took_ms)"
                     " VALUES ('mac:screen', 'hour', %s, %s, '2026-12-09', 0, 1, 'x', 'synthetic', '[]', '{}', 'm', 'p', 0)", (at(-2), at(0)))

    def summaries() -> int | None:
        return {d.name: d.rows for d in ask(env, source="mac:screen").derived}["screen_summaries"]
    for_an_hour(env, OTHER, ANALYZE)
    assert summaries() == 1
    between(env, monkeypatch, lambda: time_passes(monkeypatch))
    with pytest.raises(ValueError, match="run it again"):
        summaries()
    assert summaries() == 0                                       # the next one: hidden, and mac:screen itself may still be analyzed


def test_a_decision_meanwhile_that_changes_nothing_here_withholds_nothing(env, monkeypatch):
    deliver(env, visit("a"), visit("h", source=HIDDEN))
    decide(env, HIDDEN, ACCESS, reader(env), REVOKE)
    control = plain(ask(env))
    between(env, monkeypatch, lambda: decide(env, HIDDEN, COLLECT, HERE, REVOKE))
    assert plain(ask(env)) == control


def test_the_database_refuses_to_write(env, monkeypatch):
    deliver(env, visit("a"))
    monkeypatch.setattr(retention, "preview", lambda conn, *_: conn.execute("INSERT INTO public.tombstones (source_id, kind, ext_id) VALUES ('s', 'k', 'x')"))
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        ask(env)
    monkeypatch.undo()
    assert ask(env).usage and env.scalar("SELECT count(*) FROM tombstones") == 0     # and the connection is not left like that
    deliver(env, visit("b"))


def test_the_command(env, monkeypatch, capsys):
    raw = b"synthetic"
    deliver(env, attached("a", SOURCE, sha(raw), hour=-30), of_kind("errand.page", "p", "mac:errand", sha(raw), hour=-3), files=(raw,))
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: Settings(dsn=DSN, blob_dir=str(env.ctx.blobs.root))))
    assert cli.main(["retention", "--device", reader(env), "--keep-since", at(-10).isoformat()]) == 0
    got = json.loads(capsys.readouterr().out)
    assert [g["records"] for g in got["groups"]] == [0, 1, 1, 2] and [s["left_out"]["files"] for s in got["scenarios"]] == [0, 0, 0]
    assert cli.main(["retention", "--device", "dev_none"]) == 1
