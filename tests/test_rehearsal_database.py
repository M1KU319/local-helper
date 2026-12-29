"""The recovery rehearsal against PostgreSQL itself (Refs #23): real dumps, pg_restore, SQL, uploads, projectors and searches.

Two disposable databases: the test database of testdb.py is the source, and a second one named after it, with _rehearsal at the end, is the target.
testdb.create makes the second one once, which needs the local administrator like every new test database. All content is synthetic.
Both belong to this process until it ends, and only testdb.py empties them. testdb.vacate leaves no connection to the target, because a
rehearsal refuses a database that anybody else is connected to.
test_rehearsal.py holds the rules that need no database.
"""

from __future__ import annotations

import json
import shutil

import psycopg
import pytest
import testdb
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from test_rehearsal import SEEDED, attempt, refusal, resuming
from testdb import DSN

from local_helper import authorization, backup, blobstore, handfile, ingest, rehearsal
from local_helper.blobstore import BlobStore
from local_helper.db import SQL_DIR, make_pool
from local_helper.projections import Ctx, run_all, run_projector
from local_helper.projections.registry import REGISTRY
from local_helper.projections.search import SearchProjector

pytestmark = pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="PostgreSQL's client programs are not on PATH")

NAME = conninfo_to_dict(DSN)["dbname"] + "_rehearsal"
TARGET = make_conninfo(DSN, dbname=NAME)
DAY_1, DAY_2 = 1_764_547_200_000, 1_764_633_600_000      # 2025-12-01 and 2025-12-02
LIVE, REVOKED = "a" * 64, "b" * 64                       # token hashes
TRIP, RAIN = ["synthetic", "note", "trip"], ["synthetic", "note", "rain"]
PROJECTORS = [p for p in REGISTRY if p.name in rehearsal.DETERMINISTIC]
# Which versions a backup may have is for backup.py to say. What each of them is, and what is still to run on it, comes from the scripts themselves.
SUPPORTED = sorted(backup.SUPPORTED_SCHEMA_VERSIONS)
SCRIPTS = {int(p.name[:3]): p for p in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))}
LATEST = max(SCRIPTS)
# What migration 036 decides about the source and the device that an older schema already has, and how a rehearsal closes everything.
CARRIED_OVER = [["synthetic", "collect", "this-machine", "allow"], ["synthetic", "retain", "this-machine", "allow"], ["synthetic", "access", "dev_1", "allow"]]
CLOSED = [["*", "collect", "this-machine", "deny"], ["*", "retain", "this-machine", "deny"], *(["*", activity, "*", "deny"] for activity in ("analyze", "access", "disclose"))]


def line(ext_id: str, body: str, at: int, **more) -> dict:
    return {"source": "synthetic", "kind": "note", "ext_id": ext_id, "t_event_ms": at, "t_captured_ms": at, "payload": {"body": body}, **more}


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
        picture = b"synthetic picture"
        self.picture = ingest.sha256_hex(picture)
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            self.decides = conn.execute("SELECT to_regclass('public.permissions') IS NOT NULL AS there").fetchone()["there"]       # asked of the schema, not of backup.py
            for device, revoked, token in (("dev_1", None, LIVE), ("dev_2", "2025-12-01", REVOKED)):
                conn.execute("INSERT INTO devices (device_id, name, platform, revoked_at) VALUES (%s, 'x', 'server', %s)", (device, revoked))
                conn.execute("INSERT INTO tokens (token_sha256, device_id, scopes, revoked_at) VALUES (%s, %s, '{read}', %s)", (token, device, revoked))
            conn.execute("INSERT INTO tool_access (owner, tools, local_only) VALUES (%s, '{search}', true)", (LIVE,))
            path = root / "archive/tmp/picture"
            path.write_bytes(picture)
            self.store.link_file(blobstore.blob_key(self.picture), str(path))
            path.unlink()
            ingest.register_blob(conn, self.picture, len(picture), "image/png")
        self.take([{"local_helper_batch": 1, "cursors": {"synthetic": {"page": 1}}}, line("trip", "酒店 old plan", DAY_1), line("rain", "天气预报", DAY_1)])
        self.take([{"local_helper_batch": 1, "cursors": {"synthetic": {"page": 2}}},
                   line("trip", "hotel new plan", DAY_2, blobs=[{"sha256": self.picture}])])
        if self.decides:
            with psycopg.connect(DSN, row_factory=dict_row) as conn:
                for activity in ("collect", "retain"):
                    authorization.decide(conn, "synthetic", activity, "this-machine", "allow")
                authorization.decide(conn, "synthetic", "access", "dev_1", "allow")
                authorization.decide(conn, "synthetic", "disclose", "external:x.example", "allow")
                authorization.decide(conn, "synthetic", "disclose", "external:x.example", "revoke")
                authorization.declare(conn, "http://127.0.0.1:18080", "lan:model")
        self.protection = backup.ProtectionConfig(volume_probe=lambda _: backup.VolumeEncryptionStatus(True, "synthetic"))

    def take(self, lines: list[dict]) -> None:
        raw = b"".join(ingest.canonical(x) + b"\n" for x in lines)
        with psycopg.connect(DSN, row_factory=dict_row) as conn:       # local: a schema before 036 has no decisions to ask
            assert ingest.append_batch(conn, self.store, "dev_1", ingest.sha256_hex(raw), raw, 1 << 20, local=True)["status"] == "stored"

    def index(self) -> dict[str, list]:
        """Run the projectors that need no model to the end. Returns what the table projections then has to say."""
        pool = make_pool(DSN, max_size=2)
        try:
            run_all(pool, Ctx(blobs=self.store), PROJECTORS)
        finally:
            pool.close()
        with psycopg.connect(DSN) as conn:
            top, = conn.execute("SELECT max(seq) FROM records").fetchone()
        finished = {p.name: [p.version, top, None] for p in PROJECTORS}
        assert projected(DSN) == finished
        return finished

    def backup(self, scope: str = "authoritative") -> None:
        done = backup.create_backup(destination=self.dest, sources=backup.BackupSources(self.root / "archive", self.hand), snapshot_provider=backup.PostgresSnapshotProvider(DSN),
                                    protection=self.protection, db_scope=scope, backup_id="bk-real", repo_root=self.root / "repo", min_overhead_bytes=4096)
        assert (done.state, done.schema_version) == ("verified", self.version), done

    def expected(self) -> dict:
        with psycopg.connect(DSN) as conn:       # numbers the database gave out; everything else is written down here
            seqs = dict(conn.execute("SELECT payload->>'body', seq FROM records").fetchall())
            revision, = conn.execute("SELECT revision FROM tool_access").fetchone()
            first = conn.execute("SELECT coalesce(min(seq), 0) FROM permissions").fetchone()[0] if self.decides else 0
        rows = [*CARRIED_OVER, ["synthetic", "disclose", "external:x.example", "allow"], ["synthetic", "disclose", "external:x.example", "revoke"]]
        decisions = {"permissions": [[first + i, *row, None] for i, row in enumerate(rows)], "destinations": [[1, "127.0.0.1:18080", "lan:model"]]}
        files = {f"archive/{p.relative_to(self.root / 'archive')}": p for p in (self.root / "archive").rglob("*") if p.is_file()}
        files |= {f"handfiles/{slot}.md": p for slot, p in self.hand.items() if p.exists()}
        return {
            "rehearsal_expectations": 1, "files": {rel: ingest.sha256_hex(p.read_bytes()) for rel, p in files.items()},
            "records": [{"source": TRIP[0], "kind": TRIP[1], "ext_id": TRIP[2], "versions": [
                {"seq": seqs["hotel new plan"], "erased": False, "payload": {"body": "hotel new plan"}}, {"seq": seqs["酒店 old plan"], "erased": False, "payload": {"body": "酒店 old plan"}}]}],
            "cursors": {"synthetic": {"page": 2}},
            "grants": {"devices": [["dev_1", False], ["dev_2", True], *SEEDED], "tokens": [[LIVE, "dev_1", ["read"], False], [REVOKED, "dev_2", ["read"], True]],
                       "tool_access": [[LIVE, revision, ["search"], None, True, False, None]], **(decisions if self.decides else {})},
            # One record that is new and two that the backup holds. Each is there once, so the two that count as the same can only be the restored ones.
            "uploads": [{"device_id": "dev_1", "answer": {"status": "stored", "records": 3, "new": 1, "same": 2, "refused": 0}, "batch": [
                {"local_helper_batch": 1, "cursors": {"synthetic": {"page": 3}}}, line("next", "tomorrow", DAY_2 + 1), line("rain", "天气预报", DAY_1),
                line("trip", "hotel new plan", DAY_2, blobs=[{"sha256": self.picture}])]}],
            "searches": [{"q": "酒店", "hits": [TRIP]}, {"q": "天气预报", "hits": [RAIN]}, {"q": "火星", "hits": []},
                         {"q": "酒店", "to": "2025-12-02", "hits": []}, {"q": "酒店", "from": "2025-12-02", "to": "2025-12-03", "hits": [TRIP]},
                         {"from": "2025-12-01", "to": "2025-12-02", "hits": [RAIN]}],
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
        assert {rules.refusal("synthetic", activity, party).reason for _, activity, party in rules.decisions} == {"denied"}
        for device in ("dev_1", "dev_2"):
            with conn.transaction():
                authorization.as_reader(conn, device)
                assert conn.execute("SELECT count(*) AS n FROM search_docs").fetchone()["n"] == 0
    assert not list((source.target / "archive/tmp").iterdir())

    again = source.root / "target_2"       # the filled database is refused, whatever the folder
    again.mkdir()
    source.target = again
    assert source.rehearse(blank).error_code == "TARGET_DATABASE_OCCUPIED" and not list(again.iterdir()) and content(TARGET) == restored


AGAIN, LABEL, NEXT = line("rain", "天气预报", DAY_1), line("new-label", "read first", DAY_2 + 4000), line("next", "tomorrow", DAY_2 + 5000)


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


def test_uploads_go_on_from_the_restored_bookmark_and_no_other(source, blank):
    """A collector that saw another version of the bookmark, or does not know that it has a condition, is refused as ingest refuses it.
    The same transaction then still takes in the one that goes on properly, with a record that the backup holds and one that is new."""
    kept, moved = {"page": 3, "feed": {"conditional": True, "at": 3}}, {"page": 4, "feed": {"conditional": True, "at": 4}}
    source.take([{"local_helper_batch": 1, "cursors": {"synthetic": kept}}, AGAIN])
    source.backup()
    before = content(DSN)
    def seen(cursor: dict) -> dict:
        return {"synthetic": ingest.sha256_hex(ingest.canonical(cursor))}
    report = source.rehearse(blank, cursors={"synthetic": kept}, uploads=[
        refusal("BookmarkChanged", {"local_helper_batch": 2, "cursors": {"synthetic": moved}, "if_cursors": seen({"page": 2})}, NEXT),
        refusal("BookmarkProtected", {"local_helper_batch": 1, "cursors": {"synthetic": {"page": 4}}}, NEXT),
        resuming({"local_helper_batch": 2, "cursors": {"synthetic": moved}, "if_cursors": seen(kept)}, NEXT, AGAIN)])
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


def projected(dsn: str) -> dict[str, list]:
    """By projector: version, cursor, last error."""
    with psycopg.connect(dsn) as conn:
        return {name: rest for name, *rest in conn.execute("SELECT name, version, cursor_seq, last_error FROM projections")}


def fail(*_, **__):
    raise RuntimeError("CANARY")


def one_batch(pool, ctx, projectors) -> None:
    for p in projectors:
        with pool.connection() as conn:
            run_projector(conn, ctx, p, 1)


ALL = rehearsal.DETERMINISTIC


@pytest.mark.parametrize("scope", ["full", "authoritative"])
@pytest.mark.parametrize("run, behind, reset", [
    (run_all, (), ALL),
    (fail, ALL, ()),
    (lambda *_: {}, ALL, ()),
    (lambda pool, ctx, projectors: run_all(pool, ctx, projectors[:3]), ALL[3:], ALL[:3]),
    (one_batch, ALL, ALL),
    (lambda pool, ctx, projectors: (run_all(pool, ctx, projectors), fail()), ALL, ALL),
], ids=["whole", "raises first", "does nothing", "only some", "only one batch", "raises last"])
def test_a_finished_index_in_the_backup_is_no_proof_of_a_rebuild(source, blank, monkeypatch, scope, run, behind, reset):
    finished = source.index()
    source.backup(scope)
    monkeypatch.setattr(rehearsal, "run_all", run)
    report = source.rehearse(blank)
    assert {i.artifact_id for i in report.mismatches if i.code == "INDEX_NOT_REBUILT"} == {f"projection:{name}" for name in behind}, report
    assert (report.state, report.error_code, report.decisions_closed) == ("mismatched" if behind else "matched", None, True), report
    after = projected(TARGET)
    if scope == "full":       # what gave the old index away: the rows say everything else that a finished rebuild says
        assert {name: version for name, (version, _, _) in after.items()} == {p.name: p.version if p.name in reset else -1 for p in PROJECTORS}
        if not reset:
            assert {name: rest for name, (_, *rest) in after.items()} == {name: rest for name, (_, *rest) in finished.items()}
            assert not any(i.code == "SEARCH_MISMATCH" for i in report.mismatches), report
    else:
        assert after.keys() == set(reset)
    if not behind:
        assert after == finished


def test_only_the_projector_that_stopped_is_named(source, blank, monkeypatch):
    source.index()
    source.backup("full")
    monkeypatch.setattr(SearchProjector, "reset", fail)
    report = source.rehearse(blank)
    assert {i.artifact_id for i in report.mismatches if i.code == "INDEX_NOT_REBUILT"} == {"projection:search"} and report.state == "mismatched", report
    assert report.decisions_closed and "CANARY" not in json.dumps(report.to_dict())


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
    (("INSERT INTO permissions (source, activity, party, effect) VALUES ('synthetic', 'disclose', 'external:x.example', 'allow')",), "GRANT_MISMATCH", "expectations.grants.permissions"),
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
        scratch.require_blank()
    assert failure.value.code == f"TARGET_DATABASE_{code}"


@pytest.mark.parametrize("change, code", [
    ("CREATE TABLE x (y int)", "OCCUPIED"), ("CREATE FUNCTION x() RETURNS int LANGUAGE sql AS 'SELECT 1'", "OCCUPIED"), (f"GRANT CONNECT ON DATABASE {NAME} TO PUBLIC", "NOT_ISOLATED"),
])
def test_a_database_that_is_not_blank_or_not_isolated_is_refused(blank, change, code):
    blank.require_blank()
    run(change)
    refused(blank, code)


def test_a_database_with_an_empty_schema_or_with_somebody_connected_is_refused(blank):
    with testdb.one_more_schema(TARGET):
        testdb.quiet(TARGET)
        refused(blank, "OCCUPIED")
    testdb.quiet(TARGET)
    blank.require_blank()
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


def test_a_dump_that_cannot_be_restored_leaves_the_database_blank(source, blank, monkeypatch):
    source.backup()
    broken = source.root / "broken.pgdump"
    broken.write_bytes((source.dest / "verified/bk-real" / backup.DB_RELPATH).read_bytes()[:-200])
    with pytest.raises(backup.BackupFailure) as failure:
        blank.restore(broken)
    assert failure.value.code == "DB_RESTORE_FAILED"
    testdb.quiet(TARGET)
    blank.require_blank()

    restore = blank.restore
    def refuse(_):
        try:
            restore(broken)
        finally:
            testdb.quiet(TARGET)
    monkeypatch.setattr(blank, "restore", refuse)
    report = source.rehearse(blank)
    assert (report.error_code, report.decisions_closed) == ("DB_RESTORE_FAILED", False) and rehearsal.NOT_CLOSED not in report.notices
