"""The recovery rehearsal against PostgreSQL itself (Refs #23): real dumps, pg_restore, SQL, uploads, primary indexes and direct queries.

Two disposable databases: the test database of testdb.py is the source, and a second one named after it, with _rehearsal at the end, is the target.
testdb.create makes the second one once, which needs the local administrator like every new test database. All content is synthetic.
Both belong to this process until it ends, and only testdb.py empties them. testdb.vacate leaves no connection to the target, because a
rehearsal refuses a database that anybody else is connected to.
test_rehearsal.py holds the rules that need no database.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import psycopg
import pytest
import testdb
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import PoolTimeout
from test_rehearsal import CLOSES, ISSUES, SEEDED, attempt, refusal, resuming
from testdb import DSN

from local_helper import authorization, backup, blobstore, cli, erase, handfile, ingest, query, rehearsal
from local_helper.api import create_app
from local_helper.blobstore import BlobStore
from local_helper.config import Settings
from local_helper.db import COLD, REHEARSAL, SQL_DIR, Quarantined, make_pool
from conftest import uid
from datetime import datetime, timezone

pytestmark = pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="PostgreSQL's client programs are not on PATH")

NAME = conninfo_to_dict(DSN)["dbname"] + "_rehearsal"
TARGET = make_conninfo(DSN, dbname=NAME)
DAY_1, DAY_2 = 1_764_547_200_000, 1_764_633_600_000      # 2025-12-01 and 2025-12-02
LIVE, REVOKED = "a" * 64, "b" * 64                       # token hashes
TRIP, RAIN = ["mac:manual", "note", "trip"], ["mac:manual", "note", "rain"]
# Which versions a backup may have is for backup.py to say. What each of them is, and what is still to run on it, comes from the scripts themselves.
SUPPORTED = sorted(backup.SUPPORTED_SCHEMA_VERSIONS)
SCRIPTS = {int(p.name[:3]): p for p in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))}
LATEST = max(SCRIPTS)
# What migration 036 decides about the source and the device that an older schema already has, and how a rehearsal closes everything.
CARRIED_OVER = [["mac:manual", "collect", "this-machine", "allow"], ["mac:manual", "retain", "this-machine", "allow"], ["mac:manual", "access", "dev_1", "allow"]]
CLOSED = [["*", "collect", "this-machine", "deny"], ["*", "retain", "this-machine", "deny"], *(["*", activity, "*", "deny"] for activity in ("analyze", "access", "disclose"))]


def line(ext_id: str, body: str, at: int, **more) -> dict:
    return {"source": "mac:manual", "kind": "note", "ext_id": ext_id, "t_event_ms": at, "t_captured_ms": at, "payload": {"body": body}, **more}


def build(version: int) -> None:
    """The source database, empty: on the newest schema as the program builds it, or on exactly this older one."""
    if version == LATEST:
        return testdb.fresh(DSN)
    testdb.reset(DSN)
    with psycopg.connect(DSN) as conn:
        conn.execute("CREATE TABLE schema_migrations (version int PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        for number, script in SCRIPTS.items():
            if number <= version:
                conn.execute(script.read_text("utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (number,))


class Source:
    """A small archive with two versions of a record, a file, hand-edited files, grants old and new, and a verified backup of it."""

    def __init__(self, root, version: int):
        self.root, self.version, self.dest, self.target = root, version, root / "destination", root / "target"
        for folder in ("archive", "docs", "repo", "destination", "target"):
            (root / folder).mkdir()
        build(version)
        self.store = BlobStore(str(root / "archive"))
        self.hand = {slot: root / "docs" / f"{slot}.md" for slot, _, _ in backup.HANDFILE_SLOTS}
        for slot in ("about_me", "habits", "dictionary"):
            self.hand[slot].write_text(f"# synthetic {slot}\n\n{handfile.mark(0)}\n", "utf-8")
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            self.decides = conn.execute("SELECT to_regclass('public.permissions') IS NOT NULL AS there").fetchone()["there"]       # asked of the schema, not of backup.py
            for device, revoked, token in (("dev_1", None, LIVE), ("dev_2", "2025-12-01", REVOKED)):
                conn.execute("INSERT INTO devices (device_id, name, platform, revoked_at) VALUES (%s, 'x', 'server', %s)", (device, revoked))
                conn.execute("INSERT INTO tokens (token_sha256, device_id, scopes, revoked_at) VALUES (%s, %s, '{read}', %s)", (token, device, revoked))
            conn.execute("INSERT INTO tool_access (owner, tools, local_only) VALUES (%s, '{search}', true)", (LIVE,))
        self.fill()
        self.protection = backup.ProtectionConfig(volume_probe=lambda _: backup.VolumeEncryptionStatus(True, "synthetic"))

    def fill(self) -> None:
        """What was recorded and decided."""
        picture = b"synthetic picture"
        self.picture = ingest.sha256_hex(picture)
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            path = self.root / "archive/tmp/picture"
            path.write_bytes(picture)
            self.store.link_file(blobstore.blob_key(self.picture), str(path))
            path.unlink()
            ingest.register_blob(conn, self.picture, len(picture), "image/png")
        self.take([{"local_helper_batch": 1, "cursors": {"mac:manual": {"page": 1}}}, line("trip", "酒店 old plan", DAY_1), line("rain", "天气预报", DAY_1), AGAIN])
        self.take([{"local_helper_batch": 1, "cursors": {"mac:manual": {"page": 2}}},
                   line("trip", "hotel new plan", DAY_2, blobs=[{"sha256": self.picture}])])
        if self.decides:
            with psycopg.connect(DSN, row_factory=dict_row) as conn:
                for activity in ("collect", "retain"):
                    authorization.decide(conn, "mac:manual", activity, "this-machine", "allow")
                authorization.decide(conn, "mac:manual", "access", "dev_1", "allow")
                conn.execute("INSERT INTO permissions (source, activity, party, effect) VALUES ('mac:manual', 'disclose', 'external:x.example', 'allow')")
                authorization.decide(conn, "mac:manual", "disclose", "external:x.example", "revoke")
                conn.execute("INSERT INTO destinations (endpoint, destination) VALUES ('127.0.0.1:18080', 'lan:model')")

    def take(self, lines: list[dict]) -> None:
        raw = b"".join(ingest.canonical(x) + b"\n" for x in lines)
        with psycopg.connect(DSN, row_factory=dict_row) as conn:       # local: a schema before 036 has no decisions to ask
            batch = ingest.parse_batch(raw, 1 << 20)
            sha, now = ingest.sha256_hex(raw), datetime.now(timezone.utc)
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            cur = conn.cursor()
            key = ingest._append(cur, "dev_1", sha, len(raw), batch, batch.records, now, False)
            ingest._receipt(cur, sha, batch, batch.records, False)
            self.store.put_bytes(key, raw)

    def backup(self, scope: str = "authoritative") -> None:
        done = backup.create_backup(destination=self.dest, sources=backup.BackupSources(self.root / "archive", self.hand), snapshot_provider=backup.PostgresSnapshotProvider(DSN),
                                    protection=self.protection, db_scope=scope, backup_id="bk-real", repo_root=self.root / "repo", min_overhead_bytes=4096)
        assert (done.state, done.schema_version) == ("verified", self.version), done

    def shared(self, decided: list[list[str]], destinations: list[list]) -> dict:
        """The files and the grants: what somebody expects whatever was recorded."""
        with psycopg.connect(DSN) as conn:       # numbers the database gave out; everything else is written down here
            revision, = conn.execute("SELECT revision FROM tool_access").fetchone()
            first = conn.execute("SELECT coalesce(min(seq), 0) FROM permissions").fetchone()[0] if self.decides else 0
        decisions = {"permissions": [[first + i, *row, None] for i, row in enumerate(decided)], "destinations": destinations}
        files = {f"archive/{p.relative_to(self.root / 'archive')}": p for p in (self.root / "archive").rglob("*") if p.is_file()}
        files |= {f"handfiles/{slot}.md": p for slot, p in self.hand.items() if p.exists()}
        return {
            "rehearsal_expectations": 1, "files": {rel: ingest.sha256_hex(p.read_bytes()) for rel, p in files.items()},
            "grants": {"devices": [["dev_1", False], ["dev_2", True], *SEEDED], "tokens": [[LIVE, "dev_1", ["read"], False], [REVOKED, "dev_2", ["read"], True]],
                       "tool_access": [[LIVE, revision, ["search"], None, True, False, None]], **(decisions if self.decides else {})},
        }

    def expected(self) -> dict:
        with psycopg.connect(DSN) as conn:
            seqs = dict(conn.execute("SELECT payload->>'body', seq FROM records").fetchall())
        rows = [*CARRIED_OVER, ["mac:manual", "disclose", "external:x.example", "allow"], ["mac:manual", "disclose", "external:x.example", "revoke"]]
        return {
            **self.shared(rows, [[1, "127.0.0.1:18080", "lan:model"]]),
            "records": [{"source": TRIP[0], "kind": TRIP[1], "ext_id": TRIP[2], "versions": [
                {"seq": seqs["hotel new plan"], "erased": False, "payload": {"body": "hotel new plan"}}, {"seq": seqs["酒店 old plan"], "erased": False, "payload": {"body": "酒店 old plan"}}]}],
            "cursors": {"mac:manual": {"page": 2}},
            "uploads": [attempt("stored", 1, 1, NEXT, AGAIN)],
            "searches": [{"q": "hotel", "hits": [TRIP]}, {"q": "天气预报", "hits": [RAIN]}, {"q": "火星", "hits": []},
                         {"q": "hotel", "to": "2025-12-02", "hits": []}, {"q": "hotel", "from": "2025-12-02", "to": "2025-12-03", "hits": [TRIP]},
                         {"from": "2025-12-01", "to": "2025-12-02", "kinds": ["note"], "hits": [RAIN]}],
        }

    def rehearse(self, scratch, **changes) -> rehearsal.RehearsalReport:
        return rehearsal.rehearse(destination=self.dest, target_dir=self.target, database=scratch, expectations=json.dumps({**self.expected(), **changes}).encode(),
                                  protection=self.protection, live=backup.BackupSources(self.root / "archive", self.hand), repo_root=self.root / "repo")


def run(*statements: str) -> None:
    """Change the target database."""
    with psycopg.connect(TARGET, autocommit=True) as conn:
        for statement in statements:
            conn.execute(statement)
    testdb.quiet(TARGET)


def content(dsn: str) -> dict[str, list]:
    """Every row of every table that a backup holds."""
    held = sorted(backup.load_inventory_contract().class_a_tables)
    with psycopg.connect(dsn) as conn:
        return {t: sorted(r[0] for r in conn.execute(sql.SQL("SELECT to_jsonb(x)::text FROM public.{} x").format(sql.Identifier(t))))
                for t in held if conn.execute("SELECT to_regclass(%s)", (f"public.{t}",)).fetchone()[0]}


@pytest.fixture()
def blank():
    testdb.create(TARGET)
    testdb.vacate(TARGET)
    run(f"REVOKE CONNECT ON DATABASE {NAME} FROM PUBLIC")
    return rehearsal.PostgresScratch(TARGET, live_dsn=DSN)


@pytest.fixture()
def source(tmp_path, request):
    return Source(tmp_path.resolve(), getattr(request, "param", LATEST))


@pytest.mark.parametrize("source", SUPPORTED, indirect=True)
@pytest.mark.parametrize("scope", ["authoritative", "full"])
def test_a_real_backup_comes_back_whole_and_closed(source, blank, scope):
    source.backup(scope)
    before = content(DSN)
    report = source.rehearse(blank)
    assert (report.state, report.mismatches, report.error_code) == ("matched", (), None), report
    assert report.migrations_applied == tuple(v for v in SCRIPTS if v > source.version) and report.decisions_closed

    # Row for row the source, apart from what the pending migrations and the closing decisions add, and the source itself is as it was.
    restored = content(TARGET)
    assert content(DSN) == before
    ours = {"permissions", "schema_migrations"} | (set() if source.decides else {"destinations"})
    assert {t: rows for t, rows in restored.items() if t not in ours} == {t: rows for t, rows in before.items() if t not in ours}
    assert all(set(before.get(t, ())) <= set(restored[t]) for t in ours)
    with psycopg.connect(TARGET) as conn:
        assert [version for version, in conn.execute("SELECT version FROM schema_migrations ORDER BY version")] == list(SCRIPTS)
        decided = [list(r) for r in conn.execute("SELECT source, activity, party, effect FROM permissions ORDER BY seq")]
    assert len(decided) == 5 + (len(before["permissions"]) if source.decides else 3)
    assert decided[:3] == CARRIED_OVER and sorted(decided[-5:]) == sorted(CLOSED)
    with psycopg.connect(TARGET, row_factory=dict_row) as conn:       # each device in a transaction of its own
        with conn.transaction():
            rules = authorization.load(conn)
        assert {rules.refusal("mac:manual", activity, party).reason for _, activity, party in rules.decisions} == {"denied"}
        for device in ("dev_1", "dev_2"):
            with conn.transaction():
                authorization.as_reader(conn, device)
                assert conn.execute("SELECT count(*) AS n FROM search_docs").fetchone()["n"] == 0
    assert not list((source.target / "archive/tmp").iterdir())

    again = source.root / "target_2"       # the filled database is refused, whatever the folder
    again.mkdir()
    source.target = again
    assert source.rehearse(blank).error_code == "TARGET_DATABASE_OCCUPIED" and not list(again.iterdir()) and content(TARGET) == restored


def fresh(key, text, stamp):
    return {"source": "mac:manual", "kind": "owner.note", "ext_id": uid(key),
            "t_event_ms": stamp, "t_captured_ms": stamp, "payload": {"text": text}}


AGAIN, LABEL, NEXT = fresh("kept", "old note", DAY_1), fresh("new-label", "read first", DAY_2 + 4000), fresh("next", "tomorrow", DAY_2 + 5000)


@pytest.mark.parametrize("scope", ["full", "authoritative"])
@pytest.mark.parametrize("uploads, state, code, places", [
    ([attempt("duplicate", 1, 1, AGAIN, LABEL)], "failed", "EXPECTATIONS_INCOMPLETE", ()),
    ([attempt("stored", 1, 1, AGAIN, LABEL)], "mismatched", None, ("expectations.uploads[0]",)),
    ([attempt("duplicate", 1, 1, AGAIN, LABEL), attempt("stored", 1, 0, NEXT), attempt("stored", 0, 1, AGAIN)], "matched", None, ()),
], ids=["old only", "old called stored", "old, new and repeated"])
def test_the_receipt_of_an_old_batch_is_no_proof_that_uploads_go_on(source, blank, scope, uploads, state, code, places):
    source.take([AGAIN, LABEL])
    source.backup(scope)
    report = source.rehearse(blank, uploads=uploads)
    assert (report.state, report.error_code, tuple(i.artifact_id for i in report.mismatches)) == (state, code, places), report
    if state == "failed":       # before anything was written
        assert not list(source.target.iterdir()) and content(TARGET) == {}
    else:
        assert report.decisions_closed and content(TARGET)["records"] == content(DSN)["records"] and content(TARGET)["batches"] == content(DSN)["batches"]


def test_a_retired_bookmark_is_readable_but_never_replaced(source, blank):
    source.backup()
    before = content(DSN)
    report = source.rehearse(blank, uploads=[
        refusal("BatchError", {"local_helper_batch": 1, "cursors": {"mac:manual": {"page": 4}}}, NEXT),
        attempt("stored", 1, 1, NEXT, AGAIN)])
    assert (report.state, report.mismatches, report.error_code, report.decisions_closed) == ("matched", (), None, True), report
    assert rehearsal.QUARANTINE in report.notices and not list((source.target / "archive/tmp").iterdir())
    assert all(content(TARGET)[t] == before[t] for t in ("records", "batches", "sources")) and content(DSN) == before


def test_late_files_of_somebody_else_stay_where_they_are(source, blank, monkeypatch):
    """The uploads are taken in and undone by PostgreSQL and sealed by ingest, all beside the copy. The control is every whole backup above."""
    source.backup()
    archive, upload, theirs = source.target / "archive", blank.upload, {}
    def arrive(store, batches):
        name = "e" * 64
        for rel in (f"tmp/batch-2025-12-{name}.jsonl", "tmp/batch-theirs", blobstore.batch_key(name, 2025, 12, ".jsonl")):
            (archive / rel).parent.mkdir(parents=True, exist_ok=True)
            (archive / rel).write_bytes(b"theirs")
            theirs[rel] = b"theirs"
        return upload(store, batches)
    monkeypatch.setattr(blank, "upload", arrive)
    report = source.rehearse(blank)
    assert {rel: (archive / rel).read_bytes() for rel in theirs} == theirs
    assert {(i.code, i.artifact_id) for i in report.mismatches} == {("RESTORED_FILE_MISMATCH", "files"), ("EXPECTED_FILE_MISMATCH", "expectations.files")}, report
    assert (report.state, report.error_code, report.decisions_closed) == ("mismatched", None, True)
    own, = source.target.glob("replay-*")
    assert [p.stat().st_size for p in own.glob("batch-*")] == [0] and len(list(own.iterdir())) == 2       # the mark, and the batch without a name of its own
    assert all(content(TARGET)[t] == content(DSN)[t] for t in ("records", "batches", "sources"))


def test_legacy_projections_are_never_rebuilt(source, blank):
    source.backup()
    result = source.rehearse(blank)
    assert result.state == "matched" and result.decisions_closed
    with psycopg.connect(TARGET) as conn:
        assert conn.execute("SELECT count(*) FROM search_docs").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM projections").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM records").fetchone()[0] > 0


@pytest.mark.parametrize("damage, code, place", [
    (("ALTER TABLE records DISABLE TRIGGER records_erase_only",), "LEDGER_NOT_APPEND_ONLY", "table:records"),
    (("ALTER TABLE records DISABLE TRIGGER records_erase_only", "UPDATE records SET payload = '{\"body\": \"other\"}' WHERE payload->>'body' LIKE '%old plan'",
      "ALTER TABLE records ENABLE TRIGGER records_erase_only"), "RECORD_FINGERPRINT_MISMATCH", "table:records"),
    (("DELETE FROM record_blobs",), "RECORD_FINGERPRINT_MISMATCH", "table:records"),
    (("ALTER TABLE records ALTER COLUMN seq RESTART WITH 1",), "SEQUENCE_BEHIND", "sequence:records.seq"),
    (("ALTER SEQUENCE tool_grant_revision RESTART",), "SEQUENCE_BEHIND", "sequence:tool_grant_revision"),
    (("INSERT INTO pair_codes VALUES ('x', '{read}', now())",), "UNEXPECTED_ROWS", "table:pair_codes"),
    (("UPDATE tokens SET revoked_at = NULL",), "GRANT_MISMATCH", "expectations.grants.tokens[1]"),
    (("UPDATE devices SET revoked_at = now() WHERE device_id = 'dev_erase'",), "GRANT_MISMATCH", "expectations.grants.devices[2]"),
    (("DELETE FROM devices WHERE device_id = 'dev_erase'",), "GRANT_MISMATCH", "expectations.grants.devices[4]"),
    (("INSERT INTO devices (device_id, name, platform) VALUES ('dev_x', 'x', 'server')",), "GRANT_MISMATCH", "expectations.grants.devices"),
    (("UPDATE sources SET cursor = '{\"page\": 1}'",), "CURSOR_MISMATCH", "expectations.cursors[0]"),
    (("UPDATE sources SET cursor = '{\"page\": 2.0}'",), "CURSOR_MISMATCH", "expectations.cursors[0]"),
    (("INSERT INTO permissions (source, activity, party, effect) VALUES ('mac:manual', 'disclose', 'external:x.example', 'allow')",), "GRANT_MISMATCH", "expectations.grants.permissions"),
    (("DELETE FROM batches WHERE new_records = 1",), "BATCH_TAKEN_AGAIN", None),
])
def test_what_is_wrong_in_the_restored_database_is_found_there(source, blank, monkeypatch, damage, code, place):
    source.backup()
    restore = blank.restore
    monkeypatch.setattr(blank, "restore", lambda dump: (restore(dump), run(*damage)))
    report = source.rehearse(blank)
    assert report.state == "mismatched" and any(i.code == code and place in (None, i.artifact_id) for i in report.mismatches), report
    assert report.decisions_closed
    assert not any(i.code in ("RESTORED_FILE_MISMATCH", "EXPECTED_FILE_MISMATCH") for i in report.mismatches), report       # only the database was damaged


@pytest.mark.parametrize("damage, code", [
    ("DROP TRIGGER permissions_append_only ON permissions", "AUTHORIZATION_GUARD_MISMATCH"),
    ("DELETE FROM synonyms WHERE alt = 'hotel'", "MISSING_SYNONYM_SEEDS"),
    (f"INSERT INTO schema_migrations (version) VALUES ({LATEST + 1})", "UNSUPPORTED_SCHEMA_VERSION"),
    (f"DELETE FROM schema_migrations WHERE version >= {SUPPORTED[0]}", "UNSUPPORTED_SCHEMA_VERSION"),
])
def test_a_restored_database_without_a_guard_or_a_synonym_or_of_an_unknown_version_is_refused(source, blank, monkeypatch, damage, code):
    source.backup()
    restore = blank.restore
    monkeypatch.setattr(blank, "restore", lambda dump: (restore(dump), run(damage)))
    report = source.rehearse(blank)
    assert (report.state, report.error_code, report.decisions_closed) == ("failed", code, True)


def refused(scratch: rehearsal.PostgresScratch, code: str) -> None:
    with pytest.raises(backup.BackupFailure) as failure:
        scratch.require_blank(needs_vector=False)
    assert failure.value.code == f"TARGET_DATABASE_{code}"


@pytest.mark.parametrize("change, code", [
    ("CREATE TABLE x (y int)", "OCCUPIED"), ("CREATE FUNCTION x() RETURNS int LANGUAGE sql AS 'SELECT 1'", "OCCUPIED"), (f"GRANT CONNECT ON DATABASE {NAME} TO PUBLIC", "NOT_ISOLATED"),
])
def test_a_database_that_is_not_blank_or_not_isolated_is_refused(blank, change, code):
    blank.require_blank(needs_vector=False)
    run(change)
    refused(blank, code)


def test_a_database_with_an_empty_schema_or_with_somebody_connected_is_refused(blank):
    with testdb.one_more_schema(TARGET):
        testdb.quiet(TARGET)
        refused(blank, "OCCUPIED")
    testdb.quiet(TARGET)
    blank.require_blank(needs_vector=False)
    testdb.quiet(TARGET)
    with psycopg.connect(TARGET):
        refused(blank, "IN_USE")


def test_a_restore_that_was_committed_before_it_failed_is_not_called_closed(source, blank, monkeypatch):
    source.backup()
    restore = blank.restore
    def cut_off(dump):
        restore(dump)
        testdb.quiet(TARGET)
        raise KeyboardInterrupt
    monkeypatch.setattr(blank, "restore", cut_off)
    report = source.rehearse(blank)
    assert (report.state, report.error_code, report.decisions_closed) == ("failed", "INTERRUPTED", False) and rehearsal.NOT_CLOSED in report.notices
    assert content(TARGET) == content(DSN)       # it holds everything, and nothing more was written to it
    assert comment() == REHEARSAL
    locked_out(source.root, *ISSUES, *CLOSES)


def test_a_dump_that_cannot_be_restored_leaves_the_database_blank(source, blank, monkeypatch):
    source.backup()
    broken = source.root / "broken.pgdump"
    broken.write_bytes((source.dest / "verified/bk-real" / backup.DB_RELPATH).read_bytes()[:-200])
    with pytest.raises(backup.BackupFailure) as failure:
        blank.restore(broken)
    assert failure.value.code == "DB_RESTORE_FAILED"
    testdb.quiet(TARGET)
    blank.require_blank(needs_vector=False)

    restore = blank.restore
    def refuse(_):
        try:
            restore(broken)
        finally:
            testdb.quiet(TARGET)
    monkeypatch.setattr(blank, "restore", refuse)
    report = source.rehearse(blank)
    assert (report.error_code, report.decisions_closed) == ("DB_RESTORE_FAILED", False) and rehearsal.NOT_CLOSED not in report.notices
    assert comment() == REHEARSAL       # once, after two attempts


# ───────────── The Mark of a Quarantined Database ─────────────

# What the owner runs by hand for a real recovery: the mark, the check on its own before pg_restore, and the lift after the reconciliation.
# No program does any of them. Their only definition is docs/authorization.md, and they run here as they stand there.
RECOVERY = (Path(__file__).resolve().parent.parent / "docs/authorization.md").read_text("utf-8").split("\n## After restoring a backup\n", 1)[1].split("\n## ", 1)[0]
OWNER_SQL = re.findall(r"^```sql\n-- (\w+)\n(.+?)^```$", RECOVERY, re.M | re.S)
assert [name for name, _ in OWNER_SQL] == ["MARK_COLD", "CHECK_COLD", "LIFT_COLD"], "docs/authorization.md has to define each statement once, in this order"
MARK_COLD, CHECK_COLD, LIFT_COLD = (statement for _, statement in OWNER_SQL)


def comment() -> str | None:
    with psycopg.connect(TARGET) as conn:
        text, = conn.execute("SELECT obj_description('public'::regnamespace, 'pg_namespace')").fetchone()
    testdb.quiet(TARGET)
    return text


def command(*args: str) -> int:
    """The command line on the target database."""
    with pytest.MonkeyPatch.context() as env:
        env.setenv("LOCAL_HELPER_DSN", TARGET)
        code = cli.main(list(args))
    testdb.quiet(TARGET)
    return code


def locked_out(root, *commands: list[str]) -> None:
    """Neither the service nor one of these commands opens the target, and nothing in it changes."""
    before, mark = content(TARGET), comment()
    with pytest.raises(Quarantined):
        create_app(Settings(dsn=TARGET, blob_dir=str(root)))
    with pytest.raises(backup.BackupFailure) as rejected:
        backup.PostgresSnapshotProvider(TARGET).capture(lambda _: pytest.fail("exported a snapshot"), lambda _: pytest.fail("ran dump"))
    assert rejected.value.code == "DB_QUARANTINED"
    assert [command(*argv) for argv in commands] == [1] * len(commands)
    assert content(TARGET) == before and comment() == mark


def test_a_rehearsed_copy_can_never_be_used(source, blank):
    source.backup()
    run("COMMENT ON SCHEMA public IS 'somebody''s own words'")
    report = source.rehearse(blank)
    assert report.state == "matched" and comment() == f"somebody's own words\n{REHEARSAL}", report
    locked_out(source.root, *ISSUES, *CLOSES)
    with pytest.raises(Quarantined):
        make_pool(TARGET, 2, cold=True)
    for statement in (MARK_COLD, CHECK_COLD, LIFT_COLD):
        with pytest.raises(psycopg.errors.RaiseException):
            run(statement)
    assert comment() == f"somebody's own words\n{REHEARSAL}"


def test_a_service_that_connected_before_the_mark_ends_the_run_and_gets_no_further_connection(source, blank, monkeypatch):
    source.backup()
    mark, pools = rehearsal.mark_rehearsal, []
    monkeypatch.setattr(rehearsal, "mark_rehearsal", lambda conn: (pools.append(make_pool(TARGET, 2)), mark(conn)))
    try:
        report = source.rehearse(blank)
        assert (report.state, report.error_code) == ("failed", "TARGET_DATABASE_IN_USE"), report
        with pools[0].connection(), pytest.raises(PoolTimeout), pools[0].connection(timeout=1):
            pass
    finally:
        for pool in pools:
            pool.close()
        testdb.quiet(TARGET)
    assert content(TARGET) == {} and comment() == REHEARSAL


def test_a_service_that_connected_before_a_manual_mark_has_to_stop_before_the_restore(blank):
    """The mark only stops connections that come after it. run() waits until nobody is connected, so the owner has a connection of their own here."""
    def refuses(why: str) -> None:
        with pytest.raises(psycopg.errors.RaiseException, match=why):
            owner.execute(CHECK_COLD)

    with psycopg.connect(TARGET, autocommit=True) as owner:
        with make_pool(TARGET, 2) as service:
            refuses("no clear mark")
            with pytest.raises(psycopg.errors.RaiseException, match="commit the mark first"), owner.transaction():
                owner.execute(MARK_COLD)
                owner.execute(CHECK_COLD)
            refuses("no clear mark")       # that mark was undone with its transaction

            owner.execute(MARK_COLD)       # committed, and the service is still in
            refuses("other connections to this database")
            with service.connection() as conn:
                assert conn.execute("SELECT 1 AS n").fetchone() == {"n": 1}
            refuses("other connections to this database")
        testdb.quiet(TARGET, owner.info.backend_pid)
        owner.execute(CHECK_COLD)
    testdb.quiet(TARGET)
    assert comment() == COLD and content(TARGET) == {}


def test_a_manual_recovery_only_takes_what_closes_until_its_owner_lifts_the_mark(blank, monkeypatch, tmp_path):
    run("COMMENT ON SCHEMA public IS 'somebody''s own words'", MARK_COLD)
    marked = f"somebody's own words\n{COLD}"
    assert comment() == marked
    refused(blank, "RESERVED")
    testdb.quiet(TARGET)
    with pytest.raises(backup.BackupFailure) as failure:
        blank.restore(tmp_path / "never read")
    assert failure.value.code == "TARGET_DATABASE_RESERVED" and content(TARGET) == {} and comment() == marked
    with pytest.raises(psycopg.errors.RaiseException):
        run(MARK_COLD)

    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", str(tmp_path))
    assert command("migrate") == 0
    run("INSERT INTO devices (device_id, name, platform) VALUES ('dev_1', 'x', 'macos')",
        "INSERT INTO permissions (source, activity, party, effect) VALUES ('*', 'access', '*', 'deny'), ('mac:manual', 'access', 'dev_1', 'allow')")
    locked_out(tmp_path, *ISSUES, ["permission", "revoke", "*", "access", "*"])       # that denial overrules the approval
    for argv in (["permission", "list"], ["permission", "revoke", "mac:manual", "access", "dev_1"], ["permission", "deny", "mac:manual", "collect"],
                 ["revoke", "dev_1"], ["erase", "recover"], ["migrate"]):
        assert command(*argv) == 0, argv
    with psycopg.connect(TARGET, row_factory=dict_row) as conn:
        assert [r["effect"] for r in conn.execute("SELECT effect FROM permissions ORDER BY seq")] == ["deny", "allow", "revoke", "deny"]
        assert conn.execute("SELECT revoked_at IS NOT NULL AS revoked FROM devices WHERE device_id = 'dev_1'").fetchone()["revoked"]
    assert comment() == marked

    run(CHECK_COLD)       # the owner may ask again, now that the database is filled
    run(LIFT_COLD)
    assert comment() == "somebody's own words"
    make_pool(TARGET, 2).close()
    assert command("permission", "revoke", "*", "access", "*") == 0
    for statement in (CHECK_COLD, LIFT_COLD):
        with pytest.raises(psycopg.errors.RaiseException):
            run(statement)


# ───────────── What the Owner Wrote Since 5.5: No Second Version, a Correction Instead ─────────────

def fix(key, note, text, stamp):
    return {**fresh(key, text, stamp), "kind": "owner.correction", "payload": {"text": text, "target": note["ext_id"]}}


SECRET = "CANARY_ERASED"
SAID = fresh("said", "I went there on Tuesday", DAY_1)
FIRST, SECOND = fix("first", SAID, "corrected: on Wednesday", DAY_2 + 1000), fix("second", SAID, "corrected: on Thursday", DAY_2 + 2000)
GONE = fresh("gone", f"{SECRET} note", DAY_2 + 10_000)
GONE_FIX = fix("gone-fix", GONE, f"{SECRET} correction", DAY_2 + 20_000)       # outside the erased window, so it goes with its note
PHONE, PHONE_NEXT = ({**fresh(key, "from the phone", DAY_1 + 1000), "source": "iphone:manual"} for key in ("phone", "phone-next"))
TAKEN = [SAID, FIRST, SECOND, GONE, GONE_FIX]
DECIDED = [*([source, activity, "this-machine", "allow"] for source in ("mac:manual", "iphone:manual") for activity in ("collect", "retain")),
           ["mac:manual", "access", "dev_1", "allow"], ["iphone:manual", "collect", "this-machine", "revoke"], ["mac:manual", "access", "dev_1", "revoke"]]


def place(x: dict) -> list[str]:
    return [x["source"], x["kind"], x["ext_id"]]


def held(*lines: dict, erased: tuple[dict, ...] = ()) -> list[dict]:
    """These records as the expectations describe them. Only their numbers come from the database."""
    with psycopg.connect(DSN) as conn:
        seqs = {(s, k, x): seq for s, k, x, seq in conn.execute("SELECT source_id, kind, ext_id, seq FROM records")}
    return [{**dict(zip(("source", "kind", "ext_id"), place(x))), "versions": [{"seq": seqs[tuple(place(x))], "erased": x in erased, "payload": {} if x in erased else x["payload"]}]}
            for x in (*lines, *erased)]


class Notes(Source):
    """An archive that began with 5.5, filled by intake, erase and authorization themselves. Before the backup one note was erased, with its
    correction, and two of the grants were withdrawn."""

    def send(self, *lines: dict) -> dict:
        raw = b"".join(ingest.canonical(x) + b"\n" for x in lines)
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            return ingest.append_batch(conn, self.store, "dev_1", ingest.sha256_hex(raw), raw, 1 << 20)

    def decide(self, rows: list[list[str]]) -> None:
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            for row in rows:
                authorization.decide(conn, *row)

    def fill(self) -> None:
        self.decide(DECIDED[:-2])
        assert self.send(*TAKEN) == {"status": "stored", "records": 5, "new": 5, "same": 0, "refused": 0} and self.send(PHONE)["new"] == 1
        at = [datetime.fromtimestamp(GONE["t_event_ms"] / 1000 + more, timezone.utc) for more in (0, 1)]
        with make_pool(DSN, 2) as pool:
            done = erase.execute(pool, self.store, erase.Scope(*at, source="mac:manual"), by="synthetic")
        assert done["records"] == {"owner.correction": 1, "owner.note": 1} and not done["errors"] and not any(done["pending"].values()), done
        self.decide(DECIDED[-2:])

    def expected(self) -> dict:
        late = attempt("stored", 1, 1, NEXT, SAID, GONE, GONE_FIX)       # what was erased comes once more, among others
        late["answer"]["refused"] = 2
        return {
            **self.shared(DECIDED, []), "records": held(SAID, FIRST, SECOND, PHONE, erased=(GONE, GONE_FIX)),
            "cursors": dict.fromkeys(("iphone:manual", "local-helper", "mac:manual")),       # 5.5 takes no bookmarks
            "uploads": [attempt("duplicate", 5, 0, *TAKEN), late, refusal("NotAuthorized", PHONE_NEXT), {**refusal("NotAuthorized", NEXT), "device_id": "dev_2"}],
            "searches": [{"q": "Tuesday", "hits": [place(SAID)]}, {"q": "corrected", "hits": [place(FIRST), place(SECOND)]}, {"q": SECRET, "hits": []},
                         {"from": "2025-12-01", "to": "2025-12-02", "source": "mac:manual", "hits": [place(SAID)]}],
        }


@pytest.fixture()
def notes(tmp_path):
    return Notes(tmp_path.resolve(), LATEST)


def test_notes_come_back_with_their_corrections_and_nothing_erased_or_withdrawn_does(notes, blank):
    notes.backup()
    before, want = content(DSN), notes.expected()
    report = notes.rehearse(blank)
    assert (report.state, report.mismatches, report.error_code, report.migrations_applied) == ("matched", (), None, ()) and report.decisions_closed, report

    # Row for row the source, with the erased rows, their tombstones and the erased window. Only the closing decisions are added.
    restored = content(TARGET)
    assert content(DSN) == before and {t: rows for t, rows in restored.items() if t != "permissions"} == {t: rows for t, rows in before.items() if t != "permissions"}
    assert len(restored["tombstones"]) == 2 and len(restored["erase_scopes"]) == 1 and SECRET not in str(restored)
    assert not [p for p in notes.target.rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes()]

    seqs = {tuple(place(r)): r["versions"][0]["seq"] for r in want["records"]}
    said, first, second, gone, gone_fix = (seqs[tuple(place(x))] for x in TAKEN)
    with psycopg.connect(TARGET, row_factory=dict_row) as conn:
        decided = [list(r.values()) for r in conn.execute("SELECT source, activity, party, effect FROM permissions ORDER BY seq")]
        assert decided[:-5] == DECIDED and sorted(decided[-5:]) == sorted(CLOSED)
        kept = query.get_record(conn, said)
        assert (kept["payload"], kept["corrections"], kept["effective_seq"], len(kept["versions"])) == (SAID["payload"], [first, second], second, 1)
        assert [query.get_record(conn, seq)["payload"] for seq in (first, second)] == [FIRST["payload"], SECOND["payload"]]
        assert query.get_record(conn, gone) is None and query.get_record(conn, gone_fix) is None
    with psycopg.connect(TARGET, row_factory=dict_row) as conn:
        for device in ("dev_1", "dev_2"):
            with conn.transaction():
                authorization.as_reader(conn, device)
                assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 0

    # The copy takes nothing more: neither what it knows, nor what was erased, nor anything new, whichever device sends it.
    sent = [b"".join(ingest.canonical(x) + b"\n" for x in lines) for lines in (TAKEN, [GONE], [GONE_FIX], [NEXT], [PHONE_NEXT])]
    closed = BlobStore(str(notes.target / "archive"), create=False)
    answers = blank.upload(closed, [(device, ingest.sha256_hex(raw), raw) for device in ("dev_1", "dev_2") for raw in sent])
    assert answers == [{"status": "NotAuthorized"}] * 10 and content(TARGET) == restored


UNLOCK, LOCK = (f"ALTER TABLE records {what} TRIGGER records_erase_only" for what in ("DISABLE", "ENABLE"))


@pytest.mark.parametrize("damage, issues", [
    ((UNLOCK, "UPDATE records SET device_id = 'dev_2' WHERE kind = 'owner.correction' AND erased_by IS NULL", LOCK),
     {("CORRECTION_DEVICE_MISMATCH", f"expectations.records[{i}]") for i in (1, 2)}),
    (("DELETE FROM tombstones", "DELETE FROM erase_scopes"), {("CONSISTENT_POINT_MISMATCH", "consistent_point.tombstones_count"), ("UPLOAD_ANSWER_MISMATCH", "expectations.uploads[1]")}),
    ((UNLOCK, f"UPDATE records SET payload = '{{\"text\": \"{SECRET}\"}}', gone = false, erased_by = NULL WHERE kind = 'owner.note' AND erased_by IS NOT NULL", LOCK),
     {("RECORD_VERSION_MISMATCH", "expectations.records[4].versions[0]"), ("SEARCH_MISMATCH", "expectations.searches[2]")}),
], ids=["correction of another device", "erasure forgotten", "erased note back"])
def test_a_copy_that_lost_the_link_or_the_erasure_does_not_match(notes, blank, monkeypatch, damage, issues):
    notes.backup()
    restore = blank.restore
    monkeypatch.setattr(blank, "restore", lambda dump: (restore(dump), run(*damage)))
    report = notes.rehearse(blank)
    assert report.state == "mismatched" and issues <= {(i.code, i.artifact_id) for i in report.mismatches} and report.decisions_closed, report


def test_an_archive_with_old_versions_is_not_shown_by_a_note_and_its_correction(source, blank):
    """The other records are all as expected. Only the one with two versions is left out."""
    again = fix("kept-fix", AGAIN, "corrected", DAY_2 + 1000)
    source.take([again])
    source.backup()
    report = source.rehearse(blank, records=held(AGAIN, again))
    assert (report.state, [(i.code, i.artifact_id) for i in report.mismatches]) == ("mismatched", [("EXPECTATIONS_INCOMPLETE", "expectations.records")]), report
    assert report.decisions_closed
