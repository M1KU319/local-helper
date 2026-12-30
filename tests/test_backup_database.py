"""What a backup reads from PostgreSQL itself (Refs #22): the views, functions and triggers of migration 036, the dictionary's copy,
and which lines of an erased batch may survive.

Only on the disposable test database of testdb.py. Whatever a test changes in tables and views happens in one transaction that is
rolled back: testdb.fresh compares only the schema public, so a changed public_visible would stay for the tests after it.
The rows of the batch test are made by the real ingest and the real erase, in the environment of conftest.py, which empties them.
test_backup.py holds the same rules without a database.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
import testdb
from conftest import ms, note
from psycopg.rows import dict_row
from test_erase_sealed import wipe
from testdb import DSN

from local_helper import authorization, backup, erase, handfile, ingest
from local_helper.blobstore import blob_key
from local_helper.client import UploadError

STOP = "CREATE TRIGGER permissions_append_only BEFORE {when} ON permissions FOR EACH STATEMENT {only} EXECUTE FUNCTION decisions_append_only()"
DROP = "DROP TRIGGER permissions_append_only ON permissions"
GONE, EXTRA, ALTERED = "MISSING_INVENTORY_VIEW", "UNKNOWN_INVENTORY_VIEW", "AUTHORIZATION_GUARD_MISMATCH"


def captured(*changes: str) -> backup.DatabaseSnapshot:
    """What the provider reads after these statements, which are then undone."""
    with psycopg.connect(DSN, row_factory=dict_row) as conn, conn.transaction(force_rollback=True):
        for statement in changes:
            conn.execute(statement)
        return backup.PostgresSnapshotProvider(DSN)._read_snapshot(conn, datetime.now(timezone.utc))


class Desk:
    """An empty archive, five hand-edited files and a destination. The database is the only real thing here."""

    def __init__(self, root: Path):
        self.root, self.dest = root, root / "destination"
        for folder in ("archive", "docs", "repo", "destination"):
            (root / folder).mkdir()
        self.files = {slot: root / "docs" / f"{slot}.md" for slot, _, _ in backup.HANDFILE_SLOTS}
        for slot in ("about_me", "habits", "dictionary"):
            self.write(slot, 0)
        self.common = dict(destination=self.dest, sources=backup.BackupSources(root / "archive", self.files), repo_root=root / "repo", min_overhead_bytes=4096,
                           protection=backup.ProtectionConfig(volume_probe=lambda _: backup.VolumeEncryptionStatus(True, "synthetic")))

    def write(self, slot: str, version: int) -> None:
        self.files[slot].write_text(f"# synthetic\n\n{handfile.mark(version)}\n", encoding="utf-8")
        os.utime(self.files[slot], (1, 1))

    def run(self, backup_id: str, snapshot: backup.DatabaseSnapshot) -> backup.BackupReport:
        """Everything a backup does with this snapshot, except that the dump is a stand-in."""
        class Provider:
            def capture(self, prepare, consume_dump):
                prepare(snapshot)
                consume_dump(io.BytesIO(b"synthetic dump"))
                return snapshot
        return backup.create_backup(backup_id=backup_id, snapshot_provider=Provider(), **self.common)

    def current(self) -> tuple[bool, str | None]:
        report = backup.verify_backup(self.dest, repo_root=self.root / "repo")
        return report.ok, report.backup_id

    def content(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.dest)): p.read_bytes() for p in sorted(self.dest.rglob("*")) if p.is_file() and p.name != ".lock" and "failed" not in p.parts}


@pytest.fixture()
def desk(tmp_path):
    testdb.fresh(DSN)
    return Desk(tmp_path)


def test_a_migrated_database_has_exactly_the_listed_objects(desk):
    snap = captured()
    views, guards = backup._authorization_ddl(36)
    assert [f"{s}.{v}" for s, v in snap.views] == views == [f"public_visible.{v}" for v in sorted(authorization.SCOPED)]
    assert list(snap.guards) == guards
    assert desk.run("bk-a", snap).state == "verified" and desk.current() == (True, "bk-a")


@pytest.mark.parametrize("changes", [
    ("DROP VIEW public_visible.chunks", "SELECT scope_chunks()"),       # the projector does this when the vectors change their size
    ("ALTER TABLE permissions ENABLE ALWAYS TRIGGER permissions_append_only",),
])
def test_what_still_enforces_the_decisions_is_accepted(desk, changes):
    assert desk.run("bk-a", captured(*changes)).state == "verified"


@pytest.mark.parametrize("code, changes", [
    *((GONE, (f"DROP VIEW public_visible.{v} CASCADE",)) for v in authorization.SCOPED),
    (EXTRA, ("ALTER VIEW public_visible.chunks RENAME TO chunk",)),
    (EXTRA, ("ALTER VIEW public_visible.chunks RENAME TO public_visible_chunks", "ALTER VIEW public_visible.public_visible_chunks SET SCHEMA public")),
    (EXTRA, ("CREATE VIEW public_visible.extra AS SELECT 1 AS x",)),
    (EXTRA, ("CREATE MATERIALIZED VIEW public_visible.extra AS SELECT 1 AS x",)),
    (ALTERED, ("CREATE OR REPLACE VIEW public_visible.records AS SELECT * FROM public.records",)),
    (ALTERED, (DROP,)),
    (ALTERED, ("ALTER TABLE permissions DISABLE TRIGGER permissions_append_only",)),
    (ALTERED, ("ALTER TABLE destinations DISABLE TRIGGER destinations_append_only",)),
    (ALTERED, ("ALTER TABLE permissions ENABLE REPLICA TRIGGER permissions_append_only",)),
    (ALTERED, ("ALTER TRIGGER permissions_append_only ON permissions RENAME TO other",)),
    (ALTERED, (DROP, STOP.format(when="UPDATE", only=""))),
    (ALTERED, (DROP, STOP.format(when="UPDATE OF party OR DELETE OR TRUNCATE", only=""))),
    (ALTERED, (DROP, STOP.format(when="UPDATE OR DELETE OR TRUNCATE", only="WHEN (false)"))),
    (ALTERED, ("CREATE OR REPLACE FUNCTION decisions_append_only() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'",)),
    (ALTERED, ("CREATE OR REPLACE FUNCTION summary_sources(level text, day date, t_start timestamptz, t_end timestamptz) RETURNS text[] LANGUAGE sql STABLE"
               " AS $$SELECT '{}'::text[]$$",)),
    (ALTERED, ("DROP FUNCTION scope_chunks()",)),
    (ALTERED, ("ALTER FUNCTION scope_chunks() SET SCHEMA public_visible",)),
    (ALTERED, ("CREATE FUNCTION scope_chunks(x integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",)),
])
def test_a_missing_or_disabled_guard_never_becomes_a_verified_backup(desk, code, changes):
    good = captured()
    assert desk.run("bk-a", good).state == "verified"
    before = desk.content()
    rep = desk.run("bk-b", captured(*changes))
    assert (rep.state, rep.error_code, rep.known_good_backup_id, rep.known_good_preserved) == ("failed", code, "bk-a", True)
    assert desk.content() == before and desk.current() == (True, "bk-a")
    assert captured().guards == good.guards                    # the change is undone, and the next attempt succeeds
    assert desk.run("bk-c", good).state == "verified"


def test_the_dictionary_is_compared_with_the_mark_of_its_copy(desk):
    ledger = ("INSERT INTO devices (device_id, name, platform) VALUES ('dev_x', 'x', 'server')",
              "INSERT INTO records (source_id, kind, ext_id, device_id, t_event, t_captured, payload, content_sha256, batch_sha256)"
              " SELECT 's', 'k', g::text, 'dev_x', now(), now(), '{}', g::text, 'b' FROM generate_series(1, 90) g")

    def copied(text: str) -> backup.DatabaseSnapshot:
        return captured(*ledger, f"INSERT INTO dictionary_copy (text) VALUES ('{text}')")

    top = copied("").ledger_max_seq
    whole = f"SYNTHETIC_NAME\n{handfile.mark(top)}\n"
    # Each capture takes new sequence numbers. The marks are judged against the first one's.
    for n, (text, version, code) in enumerate((
        (whole, top, None), (whole, 1, "HANDFILE_VERSION_REGRESSION"), (whole, top - 1, "HANDFILE_VERSION_REGRESSION"), (whole, top + 1, "HANDFILE_VERSION_MISMATCH"),
        (f"SYNTHETIC_NAME\n{handfile.mark(1)}\n", top, None), ("SYNTHETIC_NAME", top, "DICTIONARY_COPY_INVALID"), (whole * 2, top, "DICTIONARY_COPY_INVALID"),
        (f"{handfile.mark(top + 1)}", top, "DICTIONARY_COPY_INVALID"),
    )):
        desk.write("dictionary", version)
        snap = replace(copied(text), ledger_max_seq=top)
        assert "SYNTHETIC_NAME" not in repr(snap)
        rep = desk.run(f"bk-{n}", snap)
        assert (rep.state, rep.error_code) == ("failed" if code else "verified", code), (text, version)
        assert "SYNTHETIC_NAME" not in json.dumps(rep.to_dict())
        assert desk.current() == (True, "bk-4" if n >= 4 else "bk-0")


def put(env, raw, *, legacy=False):
    """Seed a pre-5.5 archive, including the original compressed batch. No 5.5 endpoint can admit these sources. legacy: nor this JSON."""
    device = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    batch = ingest.parse_batch(raw, 1 << 20, legacy=legacy)
    enc = erase.Encoder(env.ctx.blobs, outside=False)
    try:
        with env.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            result, files, mark = ingest._accept(conn, env.ctx.blobs, device, ingest.sha256_hex(raw), raw, batch,
                                                datetime.now(timezone.utc), 1 << 20, False, enc)
        enc.commit()
        Path(mark).unlink(missing_ok=True)
        with env.pool.connection() as conn:
            erase.finish_files(conn, env.ctx.blobs, files)
        return result
    finally:
        enc.close()


@pytest.mark.parametrize("suffix", [".jsonl", ".jsonl.zst", ".jsonl.gz"])
def test_a_rewritten_batch_is_matched_version_by_version(env, monkeypatch, suffix):
    """The queries on real rows, written by ingest and emptied by an erase. test_backup.py has more cases, on a ledger in memory.

    Frames go black by the real rules too. Only the encoder is replaced: every file is said to have two frames, and a new one is named by its content.
    """
    monkeypatch.setattr(erase.video, "count", lambda mp4: 2)
    monkeypatch.setattr(erase.video, "black_frames", lambda mp4, black: repr(sorted(black)).encode() + mp4)
    at = ms("2026-12-01T08:00:00")

    def line(ext_id: str, text: str, captured: int = 0, event: int = at) -> bytes:
        return ingest.canonical({"source": "iphone:notes", "kind": "note", "ext_id": ext_id, "t_event_ms": event, "t_captured_ms": at + captured,
                                 "payload": {"text": text}, "blobs": []}) + b"\n"

    def pack(*lines: bytes) -> bytes:
        return ingest._compress(b'{"local_helper_batch":1}\n' + b"".join(lines), suffix)

    files: dict[str, bytes] = {}

    def uploaded(data: bytes) -> str:
        """Its fingerprint. Every such file is uploaded before each batch."""
        files[ingest.sha256_hex(data)] = data
        return ingest.sha256_hex(data)

    def video(ext_id: str, *frames: tuple[str, int], file: str = "", captured: int = 0, name: str = "", beside: bool = False) -> bytes:
        """A video that lists these frames: the time of each, and at which index it is.

        Its file is named by its own fingerprint, or as given. beside: another file comes before it, and that name has the fingerprint too.
        """
        sha = uploaded(f"synthetic video {ext_id} {file}".encode())
        blobs = [{"sha256": sha, "role": "original", "mime": "video/mp4", "name": name or f"{sha}.mp4"}]
        if beside:
            blobs.insert(0, {"sha256": uploaded(f"synthetic index {ext_id}".encode()), "role": "index", "mime": "application/octet-stream", "name": f"{sha}.json"})
        times = [ms(f"2026-12-01T{t}:00") for t, _ in frames]
        return ingest.canonical({"source": "mac:screen", "kind": "screen.video", "ext_id": ext_id, "t_event_ms": times[0], "t_event_end_ms": times[-1],
                                 "t_captured_ms": times[0] + captured, "blobs": blobs,
                                 "payload": {"frames": [{"ext_id": f"monitor_3-{when}", "timestamp": f"2026-12-01T{t}:00+00:00", "offset_index": n}
                                                        for when, (t, n) in zip(times, frames)]}}) + b"\n"

    foo, f_o, y, y_other, y_bar = line("x", "foo"), line("x", "fOo", 2), line("y", "fOo"), line("y", "foO"), line("y", "bar", 3)
    again = line("x", "foo", 5)
    gone = line("z", "erased", event=at + 3_600_000)      # an hour later: the only note in the erased window
    dark, light = ("09:30", 0), ("10:30", 1)              # one frame inside the erased window, and one after it
    clip, clip_1, film = video("clips", ("12:00", 0)), video("clips", ("12:00", 1)), video("film", dark, light)
    batches = {      # what arrives, in this order: its lines, and by what else its archive could be replaced
        "earlier": ([y], [], []),
        "versions": ([foo, f_o, gone], [[f_o, foo]], [[foo, foo], [f_o, f_o], [foo], [foo, y], []]),
        "repeat": ([foo, y, y_bar, gone], [[y_bar]], [[foo, y_other, y_bar], [foo, y], [foo, y, f_o]]),
        "again": ([again, line("w", "synthetic"), gone], [], [[again], [y, line("w", "synthetic")], [f_o, line("w", "synthetic")]]),
        # This video came before the erase, which wrote a new version of it and left the one that came. The others came after it.
        "cut": ([video("cut", dark, light), gone], [], [[video("cut", dark, ("10:30", 2))], []]),
        "video": ([video("clip", ("12:00", 0)), gone], [], [[video("clip", ("12:00", 1))], []]),
        "videos": ([clip, clip_1, gone], [[clip_1, clip]], [[clip, clip], [clip], [clip, video("clips", ("12:00", 2))]]),
        "blackened": ([film, gone], [], [[video("film", dark, ("10:30", 2))], [video("film", dark, light, file="other")],
                                         [video("film", dark, light, name="other.mp4")], [video("film", dark)], []]),
        "no longer listed": ([video("film", light, captured=5), gone], [], [[film], [video("film", ("10:30", 2), captured=5)]]),
        "unlisted": ([video("hidden", ("10:05", 1)), gone], [], [[video("hidden", ("10:05", 0))], []]),
        "beside": ([video("pair", dark, light, beside=True), gone], [], [[video("pair", dark, ("10:30", 2), beside=True)], [video("pair", dark, light)], []]),
    }
    raws = {name: pack(*lines) for name, (lines, _, _) in batches.items()}
    # Each later copy of the erased line is an exact repeat, so it has no row of its own either.
    for name, raw in raws.items():
        for data in files.values():
            sha = ingest.sha256_hex(data)
            env.ctx.blobs.put_bytes(blob_key(sha), data)
            with env.pool.connection() as conn:
                ingest.register_blob(conn, sha, len(data), "video/mp4")      # the file of a blackened video is dropped on arrival, and the next batch may need it again
        assert put(env, raw)["refused"] == 0
        if name == "cut":
            wipe(env, "2026-12-01T09:00:00", "2026-12-01T10:00:00", source="mac:screen")
    wipe(env, "2026-12-01T09:00:00", "2026-12-01T10:00:00", source="iphone:notes")

    marks = {name: env.scalar("SELECT payload->'frames' FROM records WHERE batch_sha256 = %s AND kind = 'screen.video'", ingest.sha256_hex(raws[name]))
             for name in ("blackened", "no longer listed", "unlisted", "beside")}
    assert {name: [(f["offset_index"], f.get("erased", False)) for f in frames] for name, frames in marks.items()} == {
        "blackened": [(0, True), (1, False)], "no longer listed": [(1, False), (0, True)], "unlisted": [(1, False)], "beside": [(0, True), (1, False)]}
    assert env.scalar("SELECT count(*) FROM erase_files WHERE from_key IS NOT NULL") == 4      # cut, film (twice the same file), hidden and pair

    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        rows = {r["batch_sha256"]: backup.BatchRecord(r["batch_sha256"], r["object_key"], r["byte_size"], r["received"], r["required"])
                for r in conn.execute(backup._BATCHES_SQL).fetchall()}
        archived = {sha: env.ctx.blobs.get_bytes(row.object_key) for sha, row in rows.items()}      # with what the erases wrote themselves

        def problems(changed: dict[str, bytes]) -> dict[str, str | None]:
            now = {**archived, **changed}
            return {b.batch_sha256: problem for b, _, problem, _ in backup.check_batches(conn, [rows[sha] for sha in now], lambda b: now[b.batch_sha256])}

        assert set(problems({}).values()) == {None}
        for name, (lines, lawful, unlawful) in batches.items():
            sha = ingest.sha256_hex(raws[name])
            survivors = [x for x in lines if x != gone]
            assert ingest._decompress(archived[sha], None)[0] == ingest._decompress(pack(*survivors), None)[0]
            for keep, sound in [*((k, True) for k in lawful), *((k, False) for k in unlawful), *([(lines, False)] if gone in lines else [])]:
                found = problems({sha: pack(*keep)})
                assert (found.pop(sha) is None) is sound, (name, keep)
                assert set(found.values()) == {None}, (name, keep)       # the other batches are judged by their own rows


def judged(conn, sha: str, archived: bytes) -> str | None:
    """What a backup finds wrong with these bytes as the archive of this batch, by the record that its own snapshot has of it."""
    snap = backup.PostgresSnapshotProvider(DSN)._read_snapshot(conn, datetime.now(timezone.utc))
    (record,) = [b for b in snap.batches if b.batch_sha256 == sha]
    (_, _, problem, _), = snap.check_batches([record], lambda _: archived)
    return problem


def test_a_batch_sealed_with_repeated_fields_outlives_the_erase_of_a_neighbour(env):
    """Before 5.5 the last of two equal fields counted, in the header too, and an overwritten text could hold a raw lone surrogate.

    What such a batch keeps after an erase is still proven, byte for byte as it was sealed. No upload of that form is accepted any more.
    """
    at = ms("2026-12-01T08:00:00")

    def line(ext_id: str, text: str, event: int = at) -> bytes:
        return ingest.canonical({"source": "iphone:notes", "kind": "note", "ext_id": ext_id, "t_event_ms": event, "payload": {"text": text}})

    head = b'{"local_helper_batch":1,"created_ms":1,"created_ms":%d}' % at
    twice = b'{"ext_id":"other","payload":{"text":"\xed\xa0\x80"},' + line("x", "kept")[1:]
    raw = b"\n".join([head, twice, line("z", "erased", at + 3_600_000)]) + b"\n"
    sha = ingest.sha256_hex(raw)
    assert put(env, raw, legacy=True)["new"] == 2
    assert env.scalar("SELECT t_captured FROM records WHERE ext_id = 'x' AND payload->>'text' = 'kept'") == ingest.ms_to_dt(at)

    with psycopg.connect(DSN, row_factory=dict_row, autocommit=True) as conn:
        def problem(archived: bytes) -> str | None:
            with conn.transaction():
                return judged(conn, sha, archived)

        assert problem(raw) is None
        wipe(env, "2026-12-01T09:00:00", "2026-12-01T10:00:00", source="iphone:notes")
        key = env.scalar("SELECT object_key FROM batches WHERE batch_sha256 = %s", sha)
        assert env.ctx.blobs.get_bytes(key) == head + b"\n" + twice + b"\n"
        assert problem(head + b"\n" + twice + b"\n") is None
        for changed in (twice.replace(b'"x"', b'"y"'), twice.replace(b"kept", b"changed"), twice[:-1] + b',"payload":{"text":"changed"}}',
                        twice.replace(b"kept", b"\xed\xa0\x80")):
            assert problem(head + b"\n" + changed + b"\n"), changed
        assert problem(raw)       # the erased line is back

    fine, new, before = b'{"local_helper_batch":1,"created_ms":%d}' % at, json.dumps(note("a", "synthetic")).encode(), env.scalar("SELECT count(*) FROM batches")
    for sent, bad in ((raw, (1, "同一个对象里有重复字段")), (head + b"\n" + new, (1, "同一个对象里有重复字段")),
                      (fine + b'\n{"payload":{},' + new[1:], (2, "同一个对象里有重复字段")),
                      (fine + b'\n{"payload":{"text":"\xed\xa0\x80"},' + new[1:], (2, "不是 UTF-8"))):
        with pytest.raises(UploadError) as e:
            env.w.put_batch(sent, compress=False)
        assert e.value.status == 422 and (e.value.body["bad"][0]["line"], e.value.body["bad"][0]["error"]) == bad
    assert env.scalar("SELECT count(*) FROM batches") == before
    assert env.w.put_batch(fine + b"\n" + new, compress=False)["status"] == "stored"


AT = ms("2026-12-01T08:00:00")
PLAIN = b'{"local_helper_batch":1,"created_ms":%d}\n' % AT
TWICE = b'{"local_helper_batch":1,"created_ms":1,"created_ms":%d}\n' % AT      # the first time is overwritten


def old_line(ext_id: str, hour: int = 0, hidden: bytes = b"") -> bytes:
    """A note, so many hours after 08:00. hidden: the text of a first payload, which the second one overwrites."""
    line = ingest.canonical({"source": "iphone:notes", "kind": "note", "ext_id": ext_id, "t_event_ms": AT + hour * 3_600_000, "payload": {"text": f"synthetic {ext_id}"}})
    return (b'{"payload":{"text":"' + hidden + b'"},' + line[1:] if hidden else line) + b"\n"


class Sealed:
    """One batch of the archive: its bytes on disk, its receipt, and what a backup says about it."""

    def __init__(self, env, head: bytes, *lines: bytes, suffix: str = ".jsonl"):
        raw = ingest._compress(head + b"".join(lines), suffix)
        self.env, self.suffix, self.sha = env, suffix, ingest.sha256_hex(raw)
        assert put(env, raw, legacy=True)["new"] == len(lines)
        self.key = env.scalar("SELECT object_key FROM batches WHERE batch_sha256 = %s", self.sha)

    @property
    def receipt(self) -> dict:
        return self.env.scalar("SELECT receipt FROM batches WHERE batch_sha256 = %s", self.sha)

    def raw(self) -> bytes:
        return self.env.ctx.blobs.get_bytes(self.key)

    def text(self) -> bytes:
        return ingest._decompress(self.raw(), None)[0]

    def change(self, old: bytes, new: bytes) -> None:
        text = self.text()
        assert text.count(old) == 1
        self.env.ctx.blobs.put_bytes(self.key, ingest._compress(text.replace(old, new), self.suffix))

    def problem(self, text: bytes | None = None) -> str | None:
        """Of the file as it is, or if this were its content."""
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            return judged(conn, self.sha, self.raw() if text is None else ingest._compress(text, self.suffix))


def erase_hour(env, hour: int) -> None:
    wipe(env, f"2026-12-01T{8 + hour:02}:00:00", f"2026-12-01T{9 + hour:02}:00:00", source="iphone:notes")


@pytest.mark.parametrize("suffix", [".jsonl", ".jsonl.zst", ".jsonl.gz"])
def test_an_overwritten_value_is_accepted_only_as_the_last_erase_left_it(env, suffix):
    """The ledger never held an overwritten value, so only the hash of the bytes can show that nobody changed it. That goes for the header
    when no record is left, too. Each erase vouches for its own result, and the receipt says otherwise what it always said."""
    kept, later, gone = old_line("x", hidden=b"first"), old_line("y", 2), old_line("z", 1)
    batch = Sealed(env, TWICE, kept, later, gone, suffix=suffix)
    answer = batch.receipt
    assert batch.problem() is None and answer == {"records": 3, "new": 3, "same": 0, "refused": 0}
    assert batch.problem(TWICE + kept.replace(b"first", b"other") + later + gone)      # nothing is erased yet
    before = TWICE + kept + later + gone
    for hour, left in ((1, TWICE + kept + later), (2, TWICE + kept), (0, TWICE)):
        erase_hour(env, hour)
        assert batch.text() == left and batch.problem() is None
        assert batch.receipt == {**answer, ingest.SEALED: ingest.sha256_hex(batch.raw())}
        assert batch.problem(before)       # what the erase before left is no longer proof
        changed = [left.replace(b'"created_ms":1,', b'"created_ms":2,'), left.replace(b'"created_ms":1,', b'"created_ms":1,"created_ms":2,')]
        if kept in left:
            changed += [left.replace(b"first", b"other"), left.replace(b'"first"', b'"\xed\xa0\x80"'), left.replace(kept, b'{"kind":"other",' + kept[1:])]
        if later in left:
            changed.append(left.replace(later, old_line("y", 2, hidden=b"added")))
        for text in changed:
            assert text != left and batch.problem(text), text
        before = left


@pytest.mark.parametrize("lost", ["never recorded", "of other bytes", "erase died"])
def test_without_a_proof_only_a_rewrite_without_repeated_fields_is_accepted(env, monkeypatch, lost):
    """Files that an earlier version rewrote, and those of an erase that died between the new file and its commit. Nothing vouches for them later
    either, but the next erase still does its work."""
    batches = {      # its lines, and whether the ledger alone can show that they are the ones it knows
        "plain": (Sealed(env, PLAIN, old_line("a"), old_line("b", 1), old_line("c", 2)), True),
        "line": (Sealed(env, PLAIN, old_line("d", hidden=b"first"), old_line("e", 1), old_line("f", 2)), False),
        "header": (Sealed(env, TWICE, old_line("g", 1), old_line("h", 2)), False),
    }
    answers = {name: batch.receipt for name, (batch, _) in batches.items()}
    kept = {"plain": PLAIN + old_line("a"), "line": PLAIN + old_line("d", hidden=b"first"), "header": TWICE}
    if lost == "erase died":
        def dies(*_):
            raise OSError("synthetic")
        with monkeypatch.context() as m:
            m.setattr(erase, "_done", dies)
            erase_hour(env, 1)
        keys = [batch.key for batch, _ in batches.values()]
        assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL AND key = ANY(%s)", keys) == 3
        with env.pool.connection() as conn:
            assert erase.finish_files(conn, env.ctx.blobs, keys) == []
        assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    else:
        erase_hour(env, 1)
        assert all(batch.problem() is None for batch, _ in batches.values())       # with the proof, all three
        with env.pool.connection() as conn:
            if lost == "never recorded":
                conn.execute("UPDATE batches SET receipt = receipt - %s::text", (ingest.SEALED,))
            else:
                conn.execute("UPDATE batches SET receipt = receipt || jsonb_build_object(%s::text, repeat('f', 64))", (ingest.SEALED,))
    unproven = {name: batch.receipt for name, (batch, _) in batches.items()}
    assert lost == "of other bytes" or unproven == answers
    for name, (batch, sound) in batches.items():
        assert batch.text().startswith(kept[name]) and (batch.problem() is None) is sound, name
    erase_hour(env, 2)
    for name, (batch, sound) in batches.items():
        assert batch.text() == kept[name] and batch.receipt == unproven[name], name
        assert (batch.problem() is None) is sound, name


@pytest.mark.parametrize("erased_before", [False, True])
@pytest.mark.parametrize("old, new", [(b'"first"', b'"other"'), (b'"created_ms":1,', b'"created_ms":2,')])
def test_an_erase_does_not_vouch_for_what_was_changed_before_it(env, erased_before, old, new):
    batch = Sealed(env, TWICE, old_line("x", hidden=b"first"), old_line("y", 2), old_line("z", 1))
    if erased_before:
        erase_hour(env, 1)
    known, authentic = batch.receipt, batch.text().replace(old_line("y", 2), b"")
    assert (ingest.SEALED in known) is erased_before
    batch.change(old, new)
    erase_hour(env, 2)
    assert batch.text() == authentic.replace(old, new) != authentic      # erased all the same
    assert batch.receipt == known and batch.problem()
    assert batch.problem(authentic)       # no erase ever left these bytes, so they are not proven either


def test_a_current_batch_gives_the_same_answer_after_an_erase(env):
    """The proof stays inside. A batch that 5.5 accepted needs none, and is not excused from any other check by having one."""
    kept, gone = (json.dumps(note(x, f"synthetic {x}", f"2026-12-01T{t}:00:00")).encode() + b"\n" for x, t in (("a", "08"), ("b", "09")))
    raw = PLAIN + kept + gone
    sha, first = ingest.sha256_hex(raw), env.w.put_batch(raw, compress=False)
    assert first == {"status": "stored", "records": 2, "new": 2, "same": 0, "refused": 0}
    wipe(env, "2026-12-01T09:00:00", "2026-12-01T10:00:00", source="mac:manual")
    assert env.scalar("SELECT receipt FROM batches WHERE batch_sha256 = %s", sha) == {
        "records": 2, "new": 2, "same": 0, "refused": 0, ingest.SEALED: ingest.sha256_hex(PLAIN + kept)}
    assert env.w.put_batch(raw, compress=False) == {**first, "status": "duplicate"}
    twice, other = b'{"payload":{"text":"added"},' + kept[1:], kept.replace(b"synthetic a", b"synthetic c")
    for proof in (*map(ingest.sha256_hex, (PLAIN + kept, PLAIN, raw, PLAIN + other)), None):
        with env.pool.connection() as conn:
            conn.execute("UPDATE batches SET receipt = receipt - %s::text || jsonb_strip_nulls(jsonb_build_object(%s::text, %s::text)) WHERE batch_sha256 = %s",
                         (ingest.SEALED, ingest.SEALED, proof, sha))
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            assert judged(conn, sha, PLAIN + kept) is None
            for text in (PLAIN, raw, PLAIN + other, PLAIN + twice, TWICE + kept):
                assert judged(conn, sha, text), (proof, text)


@pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="PostgreSQL's client programs are not on PATH")
def test_the_dump_itself_holds_what_the_manifest_lists(desk):
    """The whole path with the real pg_dump. The dump is read back as SQL text, so no second database is needed."""
    rep = backup.create_backup(backup_id="bk-real", snapshot_provider=backup.PostgresSnapshotProvider(DSN), **desk.common)
    assert (rep.state, rep.schema_version) == ("verified", 36), rep.error_summary
    run = desk.dest / "verified/bk-real"
    script = subprocess.run(["pg_restore", "--file=-", str(run / backup.DB_RELPATH)], capture_output=True, text=True, check=True).stdout
    inventory = json.loads((run / "manifest.json").read_text())["inventory"]
    assert len(inventory["ddl_views_noted"]) == 19 and len(inventory["ddl_guards"]) == 24
    for view in inventory["ddl_views_noted"]:
        assert f"CREATE VIEW {view} AS" in script
    for name in ("decisions_append_only()", "scope_chunks()", "summary_sources("):
        assert f"CREATE FUNCTION public.{name}" in script
    for table in ("permissions", "destinations"):
        assert f"CREATE TRIGGER {table}_append_only BEFORE" in script and f"DISABLE TRIGGER {table}_append_only" not in script
    assert "COPY public.synonyms " in script and "COPY public.search_docs " not in script
