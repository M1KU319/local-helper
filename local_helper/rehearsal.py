"""Offline, isolated recovery rehearsal (Story #23, Epic #2): restore one protected backup into scratch targets and compare it.

It answers one question: does this backup come back whole? It never touches the backup, the live archive or the live database, and its
output is not a recovered system. Whatever the result, the output stays quarantined until the owner has reconciled it with the deletions and
revocations made after the backup.

What is reused, so that no rule exists twice:
- Reading and proving the backup, the destination checks, the held directory, the inventory of each schema version and the snapshot of a
  database are those of ``backup.py`` (#22) and docs/backup-inventory.md (#21). There is no second manifest or parser here.
- Batches are judged by ``backup.check_batches``, files by ``blobstore.present``, uploads by ``ingest.append_batch``, indexes are rebuilt by PostgreSQL,
  searches run through ``query``, and the restored decisions are closed with ``authorization.close_all``.

What it is compared with:
- The manifest: every file, every blob and batch row, and all coordinates of the consistent point.
- An expectations file that somebody wrote without this program. A manifest and a dump that both forgot the same thing agree with each other.
  One JSON object with exactly these keys (synthetic values):

    {"rehearsal_expectations": 1,
     "files":    {"archive/blobs/<aa>/<bb>/<sha256>": "<sha256>", "archive/inbox/<YYYY>/<MM>/<name>": "<sha256>", "handfiles/about_me.md": "<sha256>"},
     "records":  [{"source": "s", "kind": "note", "ext_id": "1", "versions": [{"seq": 7, "erased": false, "payload": {}}, {"seq": 3, ...}]}],
     "cursors":  {"s": {"uid": 100}},
     "grants":   {"devices": [[device_id, revoked]], "tokens": [[token_sha256, device_id, scopes, revoked]],
                  "tool_access": [[owner, revision, tools, targets, local_only, restricted, expires]],
                  "permissions": [[seq, source, activity, party, effect, expires]], "destinations": [[seq, endpoint, destination]]},
     "uploads":  [{"device_id": "d", "batch": [{"source": "s", ...}], "answer": {"status": "stored", "records": 1, "new": 1, "same": 0, "refused": 0}}],
     "searches": [{"q": "酒店", "hits": [["s", "note", "1"]]}, {"from": "2026-12-01", "to": "2026-12-02", "hits": [...]}]}

  files is complete. versions are all versions of the record, the newest first. grants has the rows of every table in their key's order, the last
  two tables only from schema 36 on, and devices includes the ones that the migrations register themselves (dev_erase, dev_gateway, dev_secretary).
  records has to show history: a record with an old and a new version. What the owner writes since 5.5 never gets a second version, so where the
  copy holds no such record, a kept owner.note and a kept owner.correction of the same source that names it as its target show it instead. That
  one device wrote both is read from the restored rows. If the copy does hold a record with several versions, one of those is still needed.
  uploads are sent in this order; the answer to a refused one is only its status, such as BatchError or BookmarkChanged. Then all of them are
  sent once more, and one that was refused has to be refused again. Something new and something repeated have to be in uploads that are answered
  stored, in one or in two. A batch from before the backup may be there too, but it only gets its old answer again, as a duplicate.
  A search without q lists the records of that time.
  Values are compared as JSON with their types: true is not 1, and 100 is not 100.0. A number is written the way the database gives it back,
  so 100 and not 1e2.

Order of a run, and why:
- Everything is proven before anything is written: the expectations, the backup, the empty target folder and the empty target database.
  The manifest that was proven is the one that is used, whatever stands in its place by then.
- In the target folder nothing is ever written over. A name that somebody else has taken ends the run, however late they took it. The two
  reports therefore have names of their own: rehearsal.json says that a run began and expects the worst, rehearsal-result.json how it ended.
  Without the second the run was cut off, or its result could not be kept.
- The second alone proves nothing either. It has to be written before anybody can know that it was kept, and an error after it got its name
  leaves a whole result, perhaps a matched one, of a run that failed. So it counts only if the command reported the same. Both say so: the
  file itself, and the report of a run that could not confirm it. A published result is neither rewritten nor taken back.
- Before the restore the target database is marked as a rehearsal, in the comment on its schema public (db.py). From then on no service, token,
  pairing or grant of this program opens it, whatever becomes of the run, and nothing here takes the mark back. Whoever was connected before the
  mark ends the run. A database that its owner marked for a real recovery is refused. To use a marked one for anything else, drop it.
- Uploads are tried in a transaction that is always rolled back, under the restored decisions. Then those decisions are closed, also when the
  run fails after the restore. The remaining steps only read or reindex the primary data tables.
- ingest marks and seals each batch before its transaction ends. Here that goes into a folder that only this run knows, beside the restored
  archive, which is only read. Nothing sweeps up afterwards: a sweep goes by names, and by then a name can be anybody's. What the uploads
  left lies in replay-*, on the same encrypted volume and quarantined like the rest.
- A restore that fails can still have been committed. Only a database that is blank again shows that it left nothing. Otherwise nothing more is
  written to it, and the report says that it may hold open permissions. The same is said when the report itself could not be kept.
- A full backup also holds finished indexes, so finding the right things proves no rebuild. This run explicitly reindexes the primary data tables.
- At the end the database and all files of the copy are read once more, which shows that the rehearsal itself left nothing in them. What
  somebody else has put there by then stays, and it is a mismatch.

Limits:
- An upload also counts as the same what it says twice itself or what an upload before it said. One new record sent twice therefore gives new 1
  and same 1, without anything from the backup in it. That a record of the backup is repeated, once, is for the author of the expectations to see to.
- It cannot see what was deleted or withdrawn after the backup. Its times do not include that step, so they are not the RTO of the inventory's §6.2.
- The target database has to be empty, local, closed to PUBLIC and owned by an ordinary role, with the vector extension installed when the backup requires it. That an
  address on this machine is not a tunnel to another one is for the operator to know.
- No other program may write to the target folder. None can lose a file to the rehearsal, but one that changes a restored file is only noticed
  if it does so before the last reading.
- Restored files are readable text. The target volume must therefore be encrypted like the backup's. Where PostgreSQL keeps its data is not checked.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from . import authorization, backup, capture, ingest, query
from .backup import BackupFailure, BackupSources, DatabaseSnapshot, ProtectionConfig, VerifyIssue, _fail
from .blobstore import BlobStore, present
from .config import ROOT, Settings
from .db import COLD, REHEARSAL, mark_rehearsal, migrate, quarantine
from .errors import where
REPORT, RESULT = "rehearsal.json", "rehearsal-result.json"       # that a run began, and how it ended
INDEX_TABLES = ("records", "record_blobs", "batches")
QUARANTINE = ("quarantined: do not start any service on this copy. It does not know what was deleted or withdrawn after the backup; "
              "the owner must reconcile it before enabling any access or intake.")
NOT_RTO = "elapsed_seconds covers this rehearsal only. Later deletions and revocations still need reconciliation, so it is not the RTO of docs/backup-inventory.md §6.2."
BEGUN = f"begun: how this run ended is in {RESULT}, if the command reported the same. Without that file it was cut off, or its result could not be kept."
ALONE = f"result_file: {RESULT} alone proves nothing. It is written before the run can know that it was kept, so it counts only if the command reported the same."
UNCONFIRMED = (f"result_unconfirmed: it is not known what {RESULT} holds now. There may be no such file, somebody else's, or a whole result of this run "
               "that says matched or decisions_closed. Do not go by it: this report is the one that counts.")
NOT_CLOSED = "decisions_not_closed: the scratch database may hold restored data with open permissions. Do not use it; drop that database."

Identity = tuple[str, str, str]
RehearsalState = Literal["restoring", "matched", "mismatched", "failed"]


# ─────────────────────── What the Restored Copy Must Hold ───────────────────────


@dataclass(frozen=True)
class Upload:
    device_id: str
    raw: bytes
    answer: Mapping[str, Any]


@dataclass(frozen=True)
class Search:
    q: str | None
    source: str | None
    kinds: tuple[str, ...]
    t_from: datetime | None
    t_to: datetime | None
    hits: frozenset[Identity]


@dataclass(frozen=True)
class Expectations:
    files: Mapping[str, str]
    records: Mapping[Identity, tuple[tuple[int, bool, dict], ...]]      # all versions as (seq, erased, payload), the newest first
    cursors: Mapping[str, Any]
    grants: Mapping[str, list[list[Any]]]
    uploads: tuple[Upload, ...]
    searches: tuple[Search, ...]


_GRANTS: Mapping[str, str] = {
    "devices": "SELECT device_id, revoked_at IS NOT NULL AS revoked FROM devices ORDER BY device_id",
    "tokens": "SELECT token_sha256, device_id, scopes, revoked_at IS NOT NULL AS revoked FROM tokens ORDER BY token_sha256",
    "tool_access": "SELECT owner, revision, tools, targets, local_only, restricted, expires FROM tool_access ORDER BY owner",
    "permissions": "SELECT seq, source, activity, party, effect, expires FROM permissions ORDER BY seq",
    "destinations": "SELECT seq, endpoint, destination FROM destinations ORDER BY seq",
}
_FLAGS: Mapping[str, tuple[int, ...]] = {"devices": (1,), "tokens": (3,), "tool_access": (4, 5)}       # which of these columns are true or false
_ANSWER_COUNTS = frozenset({"records", "new", "same", "refused"})
_HANDFILES = frozenset(f"handfiles/{slot}.md" for slot in backup.HANDFILE_SLOT_NAMES)
_SECTIONS = frozenset({"rehearsal_expectations", "files", "records", "cursors", "grants", "uploads", "searches"})


def _need(condition: Any) -> None:
    if not condition:
        raise ValueError("malformed")


def _is_restored_file(rel: str) -> bool:
    kept = rel.removeprefix("archive/")
    return rel in _HANDFILES or kept != rel and bool(backup._BLOB_KEY_RE.fullmatch(kept) or backup._BATCH_KEY_RE.fullmatch(kept))


def _identity(row: Any) -> Identity:
    _need(isinstance(row, list) and len(row) == 3 and all(isinstance(x, str) for x in row))
    return row[0], row[1], row[2]


def _parse_expectations(doc: dict[str, Any]) -> Expectations:
    _need(doc.keys() == _SECTIONS and backup._is_count(doc["rehearsal_expectations"]) and doc["rehearsal_expectations"] == 1)
    ingest._storable(doc, "expectations")       # what no database could hold, no restored value can equal
    files, cursors, grants = doc["files"], doc["cursors"], doc["grants"]
    _need(all(_is_restored_file(rel) and backup._is_sha(sha) for rel, sha in files.items()))
    _need(isinstance(cursors, dict) and grants.keys() <= _GRANTS.keys())
    _need(all(isinstance(rows, list) and all(isinstance(row, list) for row in rows) for rows in grants.values()))
    _need(all(isinstance(row[i], bool) for table, flags in _FLAGS.items() for row in grants.get(table, ()) for i in flags))

    records: dict[Identity, tuple[tuple[int, bool, dict], ...]] = {}
    for r in doc["records"]:
        _need(r.keys() == {"source", "kind", "ext_id", "versions"} and r["versions"])
        for v in r["versions"]:
            _need(v.keys() == {"seq", "erased", "payload"} and backup._is_count(v["seq"]) and isinstance(v["erased"], bool) and isinstance(v["payload"], dict))
        records[_identity([r["source"], r["kind"], r["ext_id"]])] = tuple((v["seq"], v["erased"], v["payload"]) for v in r["versions"])
    _need(len(records) == len(doc["records"]))

    uploads = []
    for u in doc["uploads"]:
        _need(u.keys() == {"device_id", "batch", "answer"} and isinstance(u["device_id"], str) and isinstance(u["batch"], list) and u["batch"])
        status, counts = u["answer"]["status"], {k: n for k, n in u["answer"].items() if k != "status"}
        _need(isinstance(status, str) and counts.keys() == (_ANSWER_COUNTS if status in ("stored", "duplicate") else set()) and all(map(backup._is_count, counts.values())))
        uploads.append(Upload(u["device_id"], b"".join(ingest.canonical(line) + b"\n" for line in u["batch"]), u["answer"]))

    searches = []
    for s in doc["searches"]:
        _need(isinstance(s["hits"], list) and s.keys() <= {"q", "source", "kinds", "from", "to", "hits"} and s.keys() & {"q", "from", "to"})
        q, source, kinds = s.get("q"), s.get("source"), s.get("kinds", [])
        _need(("q" not in s or isinstance(q, str) and q.strip()) and (source is None or isinstance(source, str)) and isinstance(kinds, list) and all(isinstance(k, str) for k in kinds))
        searches.append(Search(q, source, tuple(kinds), query.parse_time(s.get("from")), query.parse_time(s.get("to")), frozenset(map(_identity, s["hits"]))))
    return Expectations(files, records, cursors, grants, tuple(uploads), tuple(searches))


def _has_old_and_new(records: Mapping[Identity, tuple[tuple[int, bool, dict], ...]]) -> bool:
    return any(sum(not erased for _, erased, _ in versions) > 1 for versions in records.values())


def _corrections(records: Mapping[Identity, tuple[tuple[int, bool, dict], ...]]) -> dict[Identity, Identity]:
    """Each kept correction whose note is kept here too, and that note. Both have to be what intake accepts today, by the rule of capture.py."""
    def kept(identity: Identity) -> bool:
        versions = records.get(identity, ())
        if len(versions) != 1 or versions[0][1]:
            return False
        try:       # expectations give no time, and none is judged here
            capture.validate({**dict(zip(("source", "kind", "ext_id"), identity)), "t_event_ms": 0, "payload": versions[0][2]})
        except ValueError:
            return False
        return True

    named = {i: (i[0], capture.NOTE, records[i][0][2]["target"]) for i in records if i[1] == capture.CORRECTION and kept(i)}
    return {correction: note for correction, note in named.items() if kept(note)}


def load_expectations(raw: bytes) -> Expectations:
    """Read the expectations and refuse them if a kind of evidence is missing: a comparison with nothing would always succeed."""
    try:
        want = _parse_expectations(backup._loads_strict(raw))
    except (AttributeError, LookupError, OverflowError, TypeError, ValueError) as exc:
        _fail("EXPECTATIONS_INVALID", "The expectations file is not what local_helper/rehearsal.py describes.", cause=exc, where=where(exc))
    stored = [u.answer for u in want.uploads if u.answer["status"] == "stored"]       # a duplicate only repeats the numbers of an earlier answer
    evidence = {
        "files": want.files,
        "a record with an old and a new version, or a note with its correction": _has_old_and_new(want.records) or _corrections(want.records),
        "cursors": want.cursors,
        "an upload that brings something new": any(answer["new"] for answer in stored),
        "an upload that repeats something known": any(answer["same"] for answer in stored),
        "a word that is found": any(s.q and s.hits for s in want.searches),
        "a word that is not found": any(s.q and not s.hits for s in want.searches),
        "something found within a time": any((s.t_from or s.t_to) and s.hits for s in want.searches),
    }
    if missing := [what for what, there in evidence.items() if not there]:
        _fail("EXPECTATIONS_INCOMPLETE", "The expectations leave something out that a rehearsal has to show.", missing=missing)
    return want


# ─────────────────────── The Scratch Database ───────────────────────


@dataclass(frozen=True)
class Observed:
    """What the restored database says once it is on the current schema, read in one transaction."""

    left_out: Mapping[str, int]                      # rows in the tables whose data the backup leaves out
    altered_records: int                             # live versions that no longer match their own fingerprint
    append_only: bool                                # whether the ledger still refuses changes
    late_numbers: tuple[str, ...]                    # sequences that would hand out a number again
    unlinked_blobs: tuple[str, ...]                  # files a record needs that the restored archive does not have
    damaged_batches: Mapping[str, str]               # batch → why its archive does not fit the ledger
    versions: Mapping[Identity, tuple[tuple[int, bool, dict], ...]]
    cursors: Mapping[str, Any]
    grants: Mapping[str, list[list[Any]]]
    devices: Mapping[Identity, frozenset[str]]       # which devices wrote the versions
    several_versions: bool                           # whether any record at all has more than one version that is not erased


class ScratchDatabase(Protocol):
    """An explicitly chosen, empty database that this rehearsal may fill."""

    def require_blank(self, *, needs_vector: bool = True) -> None: ...
    def restore(self, dump: Path) -> None: ...
    def snapshot(self) -> DatabaseSnapshot: ...
    def migrate(self) -> list[int]: ...
    def observe(self, store: BlobStore, identities: Iterable[Identity], left_out: Iterable[str]) -> Observed: ...
    def upload(self, store: BlobStore, batches: Iterable[tuple[str, str, bytes | None]]) -> list[dict[str, Any]]:
        """Send (device, sha256, batch) one after the other and undo all of it in the database. Returns the answers. Files are for ``store`` to keep apart."""
    def shut(self) -> int:
        """Close every restored decision. Returns how many sources are open to anybody all the same."""
    def rebuild(self, store: BlobStore) -> dict[str, bool]:
        """Reindex primary data in the scratch database. Never execute legacy projections."""
    def search(self, wanted: Search) -> list[Identity]: ...


_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_DSN_REQUIRED = frozenset({"host", "port", "user", "dbname"})
_DSN_ALLOWED = _DSN_REQUIRED | {"password", "passfile"}
_REDIRECTS = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")      # libpq would follow these although the DSN says something else
_DBNAME_RE = re.compile(r"[A-Za-z0-9_]{1,63}")
_TOC_SCHEMA_RE = re.compile(r"\A\d+; \d+ \d+ SCHEMA - (\S+)(?: .*)?")

# Everything somebody could have put there, except what belongs to an extension. 16384 is the first number that PostgreSQL gives to users' objects.
_BLANK_SQL = (
    "SELECT EXISTS (SELECT FROM pg_roles WHERE rolsuper AND pg_has_role(session_user, oid, 'MEMBER')) AS too_strong,"
    " (SELECT pg_get_userbyid(datdba)::text = session_user::text FROM pg_database WHERE datname = current_database()) AS owned,"
    " has_database_privilege('public', current_database(), 'CONNECT') AS open_to_all,"
    " (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() AND usesysid IS NOT NULL) AS others,"
    " EXISTS (SELECT FROM pg_extension WHERE extname = 'vector') AS vector,"
    " (SELECT pg_has_role(nspowner, 'USAGE') FROM pg_namespace WHERE nspname = 'public') AS markable,"
    " (SELECT count(*) FROM ("
    "  SELECT 'pg_class'::regclass::oid AS catalog, oid FROM pg_class WHERE relkind IN ('r', 'p', 'v', 'm', 'f', 'S')"
    "  UNION ALL SELECT 'pg_proc'::regclass::oid, oid FROM pg_proc"
    "  UNION ALL SELECT 'pg_namespace'::regclass::oid, oid FROM pg_namespace WHERE nspname <> 'public' AND nspname !~ '^pg_'"
    "   AND oid NOT IN (SELECT extnamespace FROM pg_extension)"
    "  UNION ALL SELECT 'pg_foreign_server'::regclass::oid, oid FROM pg_foreign_server"
    "  UNION ALL SELECT 'pg_event_trigger'::regclass::oid, oid FROM pg_event_trigger"
    "  UNION ALL SELECT 'pg_publication'::regclass::oid, oid FROM pg_publication) o"
    " WHERE o.oid >= 16384 AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = o.catalog AND d.objid = o.oid AND d.deptype = 'e')) AS objects"
)
# The fingerprint as migration 024 computed it for the versions that were already there. Where only the image was erased, the text and the old fingerprint stay.
_ALTERED_SQL = (
    "SELECT count(*) AS n FROM records r LEFT JOIN (SELECT record_seq,"
    " jsonb_agg(jsonb_build_object('sha256', sha256, 'role', role, 'name', name, 'mime', mime)) AS blobs FROM record_blobs GROUP BY record_seq) b ON b.record_seq = r.seq"
    " WHERE r.erased_by IS NULL AND r.image_erased_by IS NULL"
    " AND r.content_sha256 <> record_content(r.payload, r.gone, r.t_event, r.t_event_end, r.tz_offset_min, coalesce(b.blobs, '[]'))"
)
_APPEND_ONLY_SQL = (
    "SELECT count(*) = 2 AS ok FROM pg_trigger WHERE tgrelid = 'public.records'::regclass AND tgenabled IN ('O', 'A')"
    " AND tgname IN ('records_append_only', 'records_erase_only')"
)
# By name: the sequence, and the highest number that the restored rows already use.
_NUMBERS: Mapping[str, tuple[str, str]] = {
    "records.seq": ("pg_get_serial_sequence('records', 'seq')", "SELECT greatest((SELECT max(seq) FROM records), (SELECT max(n) FROM record_seen))"),
    "permissions.seq": ("pg_get_serial_sequence('permissions', 'seq')", "SELECT max(seq) FROM permissions"),
    "destinations.seq": ("pg_get_serial_sequence('destinations', 'seq')", "SELECT max(seq) FROM destinations"),
    "tool_grant_revision": ("'tool_grant_revision'", "SELECT greatest((SELECT max(revision) FROM tool_access), (SELECT max(revision) FROM tool_operations),"
                                                     " (SELECT max(revision) FROM tool_observations))"),
}
_VERSIONS_SQL = ("SELECT seq, erased_by IS NOT NULL AS erased, payload, device_id FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                 " ORDER BY t_captured DESC, seq DESC")
_SEVERAL_SQL = "SELECT EXISTS (SELECT 1 FROM records WHERE erased_by IS NULL GROUP BY source_id, kind, ext_id HAVING count(*) > 1) AS several"


def _scratch_params(dsn: str, live_dsn: str) -> dict[str, Any]:
    """The target's connection, if the DSN alone says where it goes, that is on this machine, and it is not the live database's name."""
    try:
        params, live = conninfo_to_dict(dsn), conninfo_to_dict(live_dsn)
    except psycopg.Error as exc:       # its text would repeat the DSN
        _fail("TARGET_DATABASE_AMBIGUOUS", "The target or the live DSN is not readable.", cause=exc, where=where(exc))
    host, name = str(params.get("host") or ""), str(params.get("dbname") or "")
    if (
        not _DSN_REQUIRED <= params.keys() <= _DSN_ALLOWED or not params["user"] or not str(params["port"]).isdigit()
        or not _DBNAME_RE.fullmatch(name) or "," in host or any(name in os.environ for name in _REDIRECTS)
    ):
        _fail("TARGET_DATABASE_AMBIGUOUS", "The target DSN has to name one host, port, user and dbname, and nothing in the environment may redirect it.",
              redirects=[name for name in _REDIRECTS if name in os.environ])
    if host not in _LOCAL_HOSTS and not host.startswith("/"):
        _fail("TARGET_DATABASE_NOT_LOCAL", "The target database has to be on this machine.")
    if name == (live.get("dbname") or live.get("user")):
        _fail("TARGET_DATABASE_LIVE", "The target database has the name of the configured live database.")
    return params


class _ReplayStore(BlobStore):
    """The restored archive as ingest sees it while uploads are tried: read there, written to a folder of this run's own.

    No batch is ever committed here, so nothing has to get its name in an archive, and nothing in one has to go. ``own`` has a name that only
    this run knows: once the name of the target leads elsewhere, no such folder is there, and writing fails instead of reaching other files.
    """

    def __init__(self, archive: BlobStore, own: Path):
        super().__init__(str(archive.root), create=False)
        self._own = own

    def tmp_dir(self) -> str:
        return str(self._own)

    def _place(self, key: str, path: str) -> None:
        """Every way to store a file ends here. It stays in the folder under the name that it was written with."""

    def delete(self, key: str) -> None:
        raise PermissionError(errno.EPERM, "the restored archive is only read")


class PostgresScratch:
    """The real scratch database. Its SQL and pg_restore run only in tests/test_rehearsal_database.py, against a disposable PostgreSQL."""

    def __init__(self, dsn: str, *, live_dsn: str, pg_restore_bin: str = "pg_restore"):
        self._params, self._pg_restore_bin = _scratch_params(dsn, live_dsn), pg_restore_bin
        self._dsn = make_conninfo(**self._params)

    def __repr__(self) -> str:
        return "PostgresScratch(<dsn redacted>)"

    @contextmanager
    def _open(self) -> Iterator[Any]:
        try:
            conn = psycopg.connect(self._dsn, row_factory=dict_row)
        except psycopg.Error as exc:
            _fail("DB_CONNECTION_FAILED", "Failed to connect to the target database.", "database", retryable=True, cause=exc, where=where(exc))
        with conn:
            yield conn

    @contextmanager
    def _reading(self) -> Iterator[tuple[Any, DatabaseSnapshot]]:
        with self._open() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            at = conn.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
            yield conn, backup.PostgresSnapshotProvider(self._dsn)._read_snapshot(conn, at)

    def require_blank(self, *, needs_vector: bool = True) -> None:
        with self._open() as conn:
            self._require_blank(conn, needs_vector)

    def _require_blank(self, conn: Any, needs_vector: bool) -> None:
        for _ in range(20):       # a connection that was just closed, such as our own last one, is still listed for a moment
            found, mark = conn.execute(_BLANK_SQL).fetchone(), quarantine(conn)
            conn.rollback()       # within one transaction the list stays the same
            if not found["others"]:
                break
            time.sleep(0.05)
        if mark == COLD:
            _fail("TARGET_DATABASE_RESERVED", "The target database is marked for a recovery by its owner; nothing was changed in it.")
        if found["objects"]:
            _fail("TARGET_DATABASE_OCCUPIED", "The target database is not empty; nothing was changed in it.", objects=found["objects"])
        if found["others"]:
            _fail("TARGET_DATABASE_IN_USE", "Somebody else is connected to the target database.", connections=found["others"], retryable=True)
        if found["too_strong"] or not found["owned"] or found["open_to_all"]:
            _fail("TARGET_DATABASE_NOT_ISOLATED", "The target database has to belong to an ordinary role that connects to it, and PUBLIC may not connect.",
                  superuser=found["too_strong"], owned=found["owned"], public_may_connect=found["open_to_all"])
        if not found["markable"]:
            _fail("TARGET_DATABASE_NOT_PREPARED", "The role has to own the schema public of the target database, to mark it as a rehearsal.")
        if needs_vector and not found["vector"]:
            _fail("TARGET_DATABASE_NOT_PREPARED", "The extension vector is not installed in the target database.")

    def restore(self, dump: Path) -> None:
        """All of the dump or nothing, in one transaction. Schemas that already hold an extension there are left out of it."""
        tool = shutil.which(self._pg_restore_bin)
        if tool is None:
            _fail("DB_RESTORE_TOOL_UNAVAILABLE", "pg_restore is not available on PATH.", "database")
        with self._open() as conn:
            self._require_blank(conn, False)       # again, because copying the files can take long
            mark_rehearsal(conn)
            conn.commit()
            self._require_blank(conn, False)       # whoever connected before the mark is listed now, and whoever comes later finds it
            there = {r["nspname"] for r in conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace")}
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")} | {f"PG{k.upper()}": str(v) for k, v in self._params.items() if k != "dbname"}
        listed = subprocess.run([tool, "--list", str(dump)], stdin=subprocess.DEVNULL, capture_output=True, env=env)
        wanted = [line for line in listed.stdout.decode("utf-8", "surrogateescape").splitlines() if not ((m := _TOC_SCHEMA_RE.fullmatch(line)) and m[1] in there)]
        done = listed if listed.returncode else subprocess.run(
            [tool, "--single-transaction", "--exit-on-error", "--no-owner", "--no-acl", "--no-comments", "--use-list=/dev/stdin",
             f"--dbname={self._params['dbname']}", str(dump)],
            input="\n".join([*wanted, ""]).encode("utf-8", "surrogateescape"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        if done.returncode:       # what it printed can quote rows
            _fail("DB_RESTORE_FAILED", "pg_restore did not report that the dump was restored.", "database", returncode=done.returncode)

    def snapshot(self) -> DatabaseSnapshot:
        with self._reading() as (_, snap):
            return snap

    def migrate(self) -> list[int]:
        return migrate(self._dsn, REHEARSAL)

    def observe(self, store: BlobStore, identities: Iterable[Identity], left_out: Iterable[str]) -> Observed:
        def read(batch: backup.BatchRecord) -> bytes:
            try:
                return store.get_bytes(batch.object_key)
            except FileNotFoundError:
                return b""       # judged like an archive that lost every line

        def plain(value: Any) -> Any:
            return backup._format_utc(value) if isinstance(value, datetime) else value

        with self._reading() as (conn, snap):
            def one(sql: str, *args: Any) -> Any:
                return next(iter(conn.execute(sql, args or None).fetchone().values()))

            used = [r["sha256"] for r in conn.execute("SELECT DISTINCT sha256 FROM record_blobs ORDER BY sha256")]
            there = present(conn, store, used)
            rows = {i: conn.execute(_VERSIONS_SQL, i).fetchall() for i in identities}
            return Observed(
                left_out={t: one(f"SELECT count(*) AS n FROM public.{t}") for t in left_out},       # names come from docs/backup-inventory.md
                altered_records=one(_ALTERED_SQL),
                append_only=one(_APPEND_ONLY_SQL),
                late_numbers=tuple(name for name, (sequence, top) in _NUMBERS.items()
                                   if one(f"SELECT coalesce(pg_sequence_last_value({sequence}::regclass), 0) < coalesce(({top}), 0) AS late")),
                unlinked_blobs=tuple(sha for sha in used if sha not in there),
                damaged_batches={bt.batch_sha256: problem for bt, _, problem, _ in snap.check_batches(snap.batches, read) if problem},
                versions={i: tuple((r["seq"], r["erased"], r["payload"]) for r in found) for i, found in rows.items()},
                cursors={r["source_id"]: r["cursor"] for r in conn.execute("SELECT source_id, cursor FROM sources")},
                grants={table: [[plain(v) for v in r.values()] for r in conn.execute(sql)] for table, sql in _GRANTS.items()},
                devices={i: frozenset(r["device_id"] for r in found) for i, found in rows.items()},
                several_versions=one(_SEVERAL_SQL),
            )

    def upload(self, store: BlobStore, batches: Iterable[tuple[str, str, bytes | None]]) -> list[dict[str, Any]]:
        answers: list[dict[str, Any]] = []
        with self._open() as conn, conn.transaction(force_rollback=True):
            for device_id, sha, raw in batches:
                if raw is None:
                    # Inventory check, including retired sources. No bypass of current intake for old records.
                    seen = conn.execute("SELECT 1 FROM batches WHERE batch_sha256 = %s AND receipt IS NOT NULL", (sha,)).fetchone()
                    answers.append({"status": "duplicate" if seen else "missing"})
                    continue
                try:
                    answers.append(ingest.append_batch(conn, store, device_id, sha, raw, Settings().max_batch_bytes))
                except (authorization.NotAuthorized, ingest.MissingBlobs, ingest.BatchError, ingest.BookmarkChanged, psycopg.IntegrityError) as exc:
                    # BookmarkProtected is a BookmarkChanged. An IntegrityError: a number was used before.
                    answers.append({"status": type(exc).__name__})
        return answers

    def shut(self) -> int:
        with self._open() as conn:
            authorization.close_all(conn)
            rules = authorization.load(conn)
            sources = [r["source_id"] for r in conn.execute("SELECT source_id FROM sources")]
            still_open = {s for s in sources for _, activity, party in rules.decisions if rules.refusal(s, activity, party) is None}
            for device in [r["device_id"] for r in conn.execute("SELECT device_id FROM devices")]:       # and what the views really let through
                with conn.transaction(force_rollback=True):
                    authorization.as_reader(conn, device)
                    still_open |= {r["source_id"] for r in conn.execute("SELECT DISTINCT source_id FROM records")}
            return len(still_open)

    def rebuild(self, store: BlobStore) -> dict[str, bool]:
        result = {}
        with self._open() as conn:
            for name in INDEX_TABLES:
                conn.execute(f"REINDEX TABLE public.{name}")
                result[name] = conn.execute(
                    "SELECT bool_or(indisunique AND (indisprimary OR indexrelid = to_regclass('public.record_blobs_same'))) AND bool_and(indisvalid AND indisready) AS valid"
                    " FROM pg_index WHERE indrelid = %s::regclass", (f"public.{name}",)).fetchone()["valid"] is True
        return result

    def search(self, wanted: Search) -> list[Identity]:
        limits: dict[str, Any] = {"kinds": wanted.kinds or None, "source": wanted.source, "t_from": wanted.t_from, "t_to": wanted.t_to, "limit": len(wanted.hits) + 1}
        with self._open() as conn:
            rows = query.list_records(conn, q=wanted.q, **limits)
            return [(r["source"], r["kind"], r["ext_id"]) for r in rows]


# ─────────────────────── Comparing ───────────────────────


def _compare(code: str, what: str, want: Mapping[Any, Any], got: Mapping[Any, Any], name: Callable[[Any], str] = str) -> Iterator[VerifyIssue]:
    """One issue for each entry that the restored copy lacks or holds differently, by a name of ours.

    Values are compared as the JSON text that identifies bookmarks and batches, because in Python True == 1 == 1.0.
    What only the restored copy has is counted, because its name can say anything.
    """
    for key, value in want.items():
        if key not in got:
            yield VerifyIssue(code, name(key), "Missing from the restored copy.")
        elif ingest.canonical(got[key]) != ingest.canonical(value):
            yield VerifyIssue(code, name(key), "Different in the restored copy.")
    if unknown := len(got.keys() - want.keys()):
        yield VerifyIssue(code, what, f"The restored copy has {unknown} more than it should.")


def _flat(point: Mapping[str, Any]) -> dict[str, Any]:
    return {f"{name}.{k}" if isinstance(value, dict) else name: v
            for name, value in point.items() for k, v in (value.items() if isinstance(value, dict) else [("", value)])}


def _compare_point(point: Mapping[str, Any], snap: DatabaseSnapshot, *, closed: bool = False) -> Iterator[VerifyIssue]:
    """The manifest's consistent point against the same facts read from the restored database, by the reader that made the manifest.

    closed: at the end of a rehearsal. The schema may then be newer, and the closing decisions are there too.
    """
    auth, pending = asdict(snap.auth_baseline), asdict(snap.pending)
    got = {
        **{name: getattr(snap, name, None) for name in backup._POINT_FIELDS}, "applied_migrations": sorted(snap.applied_migrations),
        "blobs_count": len(snap.blobs), "batches_count": len(snap.batches), "synonyms_count": len(snap.synonym_pairs),
        "auth_baseline": {k: auth[k] for k in point["auth_baseline"]}, "pending_queues": pending,
    }
    skip = {"snapshot_at_utc", "destination_revalidation_required"} | ({"schema_version", "applied_migrations"} if closed else set())      # when, and a duty for later
    ours = {"pending_queues.tmp_batch_marks"} | ({"auth_baseline.permissions_max_seq", "auth_baseline.permissions_count"} if closed else set())
    want, have = (_flat({k: v for k, v in side.items() if k in backup._POINT_FIELDS - skip}) for side in (point, got))
    yield from _compare("CONSISTENT_POINT_MISMATCH", "consistent_point", {k: v for k, v in want.items() if k not in ours},
                        {k: v for k, v in have.items() if k not in ours}, "consistent_point.{}".format)


def _compare_rows(inventory: Mapping[str, Any], snap: DatabaseSnapshot) -> Iterator[VerifyIssue]:
    yield from _compare("BLOB_ROW_MISMATCH", "blobs", {f"blob:{b['sha256']}": b["byte_size"] for b in inventory["blobs"]},
                        {f"blob:{b.sha256}": b.byte_size for b in snap.blobs}, backup._opaque_label)
    yield from _compare(
        "BATCH_ROW_MISMATCH", "batches",
        {f"batch:{b['batch_sha256']}": (b["object_key"], b["recorded_byte_size"], b["received_lines"], b["required_lines"]) for b in inventory["batches"]},
        {f"batch:{b.batch_sha256}": (b.object_key, b.byte_size, b.received_lines, b.required_lines) for b in snap.batches}, backup._opaque_label)


def _compare_observed(want: Expectations, got: Observed) -> Iterator[VerifyIssue]:
    for table, rows in got.left_out.items():
        if rows:
            yield VerifyIssue("UNEXPECTED_ROWS", f"table:{table}", f"{rows} row(s) in a table whose data the backup leaves out.")
    if got.altered_records:
        yield VerifyIssue("RECORD_FINGERPRINT_MISMATCH", "table:records", f"{got.altered_records} version(s) no longer match their own fingerprint.")
    if not got.append_only:
        yield VerifyIssue("LEDGER_NOT_APPEND_ONLY", "table:records", "The triggers that keep the ledger from being changed are missing or disabled.")
    for name in got.late_numbers:
        yield VerifyIssue("SEQUENCE_BEHIND", f"sequence:{name}", "The next number was already used, so the next upload or grant would collide.")
    for sha in got.unlinked_blobs:
        yield VerifyIssue("RECORD_FILE_MISSING", backup._opaque_label(f"blob:{sha}"), "A record needs this file, and the restored archive does not have it as registered.")
    for sha, problem in got.damaged_batches.items():
        yield VerifyIssue("BATCH_LEDGER_MISMATCH", backup._opaque_label(f"batch:{sha}"), f"The restored batch does not fit the restored ledger: {problem}.")

    for i, (identity, versions) in enumerate(want.records.items()):
        yield from _compare("RECORD_VERSION_MISMATCH", f"expectations.records[{i}]", dict(enumerate(versions)), dict(enumerate(got.versions[identity])),
                            f"expectations.records[{i}].versions[{{}}]".format)
    corrections = _corrections(want.records)
    for i, identity in enumerate(want.records):
        if (note := corrections.get(identity)) and not (len(got.devices[identity]) == 1 and got.devices[identity] == got.devices[note]):
            yield VerifyIssue("CORRECTION_DEVICE_MISMATCH", f"expectations.records[{i}]", "The restored rows do not show that one device wrote this correction and its note.")
    if got.several_versions and not _has_old_and_new(want.records):
        yield VerifyIssue("EXPECTATIONS_INCOMPLETE", "expectations.records", "The restored copy has records with several versions, and the expectations hold none of them.")
    place = {source: i for i, source in enumerate(want.cursors)}
    yield from _compare("CURSOR_MISMATCH", "expectations.cursors", want.cursors, got.cursors, lambda source: f"expectations.cursors[{place[source]}]")
    for table, rows in want.grants.items():
        yield from _compare("GRANT_MISMATCH", f"expectations.grants.{table}", dict(enumerate(rows)), dict(enumerate(got.grants[table])),
                            f"expectations.grants.{table}[{{}}]".format)


# ─────────────────────── The Rehearsal ───────────────────────


@dataclass(frozen=True)
class RehearsalReport:
    """Sanitized: positions, counts and shortened hashes, never content, names or paths. Every state is a quarantined one."""

    state: RehearsalState
    started_at_utc: str
    finished_at_utc: str
    stage: str
    backup_id: str | None = None
    snapshot_at_utc: str | None = None
    schema_version: int | None = None
    migrations_applied: tuple[int, ...] = ()
    decisions_closed: bool = False       # only True if it was shown, and if this report was kept
    compared: Mapping[str, int] | None = None
    mismatches: tuple[VerifyIssue, ...] = ()
    elapsed_seconds: Mapping[str, float] | None = None
    error_code: str | None = None
    error_summary: str | None = None
    error_details: Mapping[str, Any] | None = None
    notices: tuple[str, ...] = ()
    quarantined: Literal[True] = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def format_report(report: RehearsalReport) -> str:
    parts = [f"Recovery rehearsal: {report.state.upper()} (quarantined)",
             f"backup_id={report.backup_id or 'unknown'} schema_version={report.schema_version} migrations_applied={list(report.migrations_applied)} "
             f"decisions_closed={report.decisions_closed} stage={report.stage}"]
    if report.error_code:
        parts.append(f"error_code={report.error_code}: {report.error_summary}")
    if report.compared:
        parts.append("compared: " + " ".join(f"{k}={v}" for k, v in report.compared.items()))
    parts.append("elapsed_seconds: " + " ".join(f"{k}={v}" for k, v in (report.elapsed_seconds or {}).items()))
    parts += [f"  - [{i.code}] {i.artifact_id}: {i.summary}" for i in report.mismatches]
    return "\n".join((*parts, *(f"notice: {n}" for n in report.notices)))


def _choose_target(target_dir: str | Path | None, source: Path, live: BackupSources | None, repo_root: Path) -> Path:
    """The folder that was named, if it is that folder and no other, and neither lies in the backup, a live path or the project nor holds one. Writes nothing."""
    resolved, _ = backup.validate_destination(target_dir, sources=live, repo_root=repo_root)
    if Path(str(target_dir)) != resolved:
        _fail("TARGET_LINKED", "Name the target folder by its own full path, without links or '..' in it.")
    if backup._paths_overlap(resolved, source):
        _fail("TARGET_OVERLAP", "The target folder must not overlap the backup's folder.")
    return resolved


def _restored_path(relative_path: str) -> str:
    """Where a file of the backup's payload goes: blobs/ and inbox/ make up a new archive."""
    inside = relative_path.removeprefix("payload/")
    return inside if inside.startswith(("db/", "handfiles/")) else f"archive/{inside}"


def _copy(source: backup._Media, run: str, artifact: Mapping[str, Any], target: backup._Media) -> None:
    """Copy one file and compare what was written with the manifest, so a change since the verification is noticed."""
    rel, folder = _restored_path(artifact["relative_path"]), ""
    for part in rel.split("/")[:-1]:
        folder = f"{folder}/{part}".lstrip("/")
        target.mkdir(folder)
    with os.fdopen(source.open(f"{run}/{artifact['relative_path']}"), "rb") as fp:
        got = target.write(rel, backup._chunks(fp), new=True)
    if (got.sha256, got.byte_size) != (artifact["stored_sha256"], artifact["stored_bytes"]):
        _fail("BACKUP_CHANGED", "A file of the backup changed after it had been verified.", "files", artifact_id=backup._opaque_label(artifact["artifact_id"]))


def _keep(target: backup._Media, name: str, report: RehearsalReport) -> None:
    target.write(name, [backup._encode_json(report.to_dict())], new=True)


def _restored_files(target: backup._Media) -> dict[str, str | None]:
    """Every file in the restored archive and beside it, with its hash. None: something that is not a plain file."""
    return {rel: target.hash(rel).sha256 if stat.S_ISREG(mode) else None
            for folder in ("archive", "handfiles") for rel, mode in target.walk(folder) if not stat.S_ISDIR(mode)}


def rehearse(
    *, destination: str | Path | None, target_dir: str | Path | None, database: ScratchDatabase, expectations: bytes, protection: ProtectionConfig,
    backup_id: str | None = None, live: BackupSources | None = None, repo_root: Path = ROOT,
    clock: Callable[[], datetime] | None = None, timer: Callable[[], float] = time.monotonic,
) -> RehearsalReport:
    """Restore a verified backup into an empty folder and an empty database, both named explicitly, and compare. Never raises."""
    now = lambda: backup._format_utc(backup._now_utc(clock))      # noqa: E731
    issues: list[VerifyIssue] = []
    elapsed: dict[str, float] = {}
    facts: dict[str, Any] = {"started_at_utc": now(), "stage": "preflight", "notices": (QUARANTINE, NOT_RTO), "decisions_closed": False}
    held: Literal["nothing", "unknown", "backup"] = "nothing"       # what the scratch database holds

    @contextmanager
    def step(name: str) -> Iterator[None]:
        facts["stage"], begun = name, timer()
        try:
            yield
        finally:
            elapsed[name] = round(timer() - begun, 3)

    def report(state: RehearsalState, **more: Any) -> RehearsalReport:
        begun = state == "restoring"       # all that stays on disk of a run that was cut off, so it has to expect the worst
        may_be_open = begun or held != "nothing" and not facts["decisions_closed"]
        notices = (*facts["notices"], *([BEGUN] if begun else []), *([NOT_CLOSED] if may_be_open else []))
        return RehearsalReport(state, finished_at_utc=now(), mismatches=tuple(issues), elapsed_seconds=dict(elapsed), **{**facts, "notices": notices}, **more)

    def failed(exc: BaseException) -> RehearsalReport:
        cause = backup._as_failure(exc, facts["stage"])
        return report("failed", error_code=cause.code, error_summary=cause.summary, error_details=cause.details)

    def fill(target: backup._Media, source: backup._Media, want: Expectations, contract: backup.InventoryContract, manifest: Mapping[str, Any]) -> None:
        nonlocal held
        point, inventory, artifacts = manifest["consistent_point"], manifest["inventory"], manifest["artifacts"]
        with step("files"):
            for folder in ("archive", "archive/tmp", "handfiles"):
                target.mkdir(folder)
            for artifact in artifacts:
                _copy(source, f"verified/{manifest['backup_id']}", artifact, target)
            store = BlobStore(str(target.path / "archive"), create=False)       # it goes by name, so it makes nothing

        with step("database"):
            held = "unknown"
            database.restore(target.path / _restored_path(backup.DB_RELPATH))
            held = "backup"
            restored = database.snapshot()
            required = _resolve(contract, restored, manifest["db_scope"])
            facts["migrations_applied"] = tuple(database.migrate())
            if facts["migrations_applied"]:
                _resolve(contract, database.snapshot(), manifest["db_scope"])

        with step("compare"):
            issues.extend(_compare_point(point, restored))
            issues.extend(_compare_rows(inventory, restored))
            hand = backup._prepare_handfiles(BackupSources(store.root, {slot: target.path / f"handfiles/{slot}.md" for slot in backup.HANDFILE_SLOT_NAMES}), restored)
            issues.extend(_compare("HANDFILE_VERSION_MISMATCH", "handfiles", {h["slot"]: (h["present"], h["version"], h["required_version"]) for h in inventory["handfiles"]},
                                   {h.slot: (h.present, h.version, h.required_version) for h in hand}, "handfile:{}".format))
            issues.extend(_compare_observed(want, database.observe(store, tuple(want.records), required.tables_data_excluded)))

        with step("replay"):
            # Verify the inventory by hash without replaying retired records through a new collection interface.
            known = [(want.uploads[0].device_id, b["batch_sha256"], None) for b in inventory["batches"]]
            sent = [(u.device_id, hashlib.sha256(u.raw).hexdigest(), u.raw) for u in want.uploads]
            own = f"replay-{secrets.token_hex(8)}"
            with target.new_folder(own):
                answers = database.upload(_ReplayStore(store, target.path / own), [*known, *sent, *sent])
            again, first, second = answers[:len(known)], answers[len(known):len(known) + len(sent)], answers[len(known) + len(sent):]
            issues.extend(VerifyIssue("BATCH_TAKEN_AGAIN", backup._opaque_label(f"batch:{sha}"), "A batch that was taken in before is not recognised.")
                          for (_, sha, _), answer in zip(known, again, strict=True) if answer["status"] != "duplicate")
            expected = [dict(u.answer) for u in want.uploads]
            repeated = [{**a, "status": "duplicate"} if a["status"] == "stored" else a for a in expected]
            for wanted, got in ((expected, first), (repeated, second)):
                issues.extend(_compare("UPLOAD_ANSWER_MISMATCH", "expectations.uploads", dict(enumerate(wanted)), dict(enumerate(got)), "expectations.uploads[{}]".format))

        with step("close"):
            if still_open := database.shut():
                issues.append(VerifyIssue("DECISIONS_STILL_OPEN", "table:permissions", f"{still_open} source(s) can still be read or used after everything was closed."))
            facts["decisions_closed"] = not still_open

        with step("index"):
            issues.extend(_compare("INDEX_NOT_REBUILT", "database indexes", dict.fromkeys(INDEX_TABLES, True),
                                   database.rebuild(store), "index:{}".format))

        with step("search"):
            for i, wanted_search in enumerate(want.searches):
                found = set(database.search(wanted_search))
                if found != wanted_search.hits:
                    issues.append(VerifyIssue("SEARCH_MISMATCH", f"expectations.searches[{i}]",
                                              f"{len(wanted_search.hits - found)} expected result(s) missing, {len(found - wanted_search.hits)} unexpected."))

        with step("recheck"):
            last, files = database.snapshot(), _restored_files(target)
            issues.extend([i for i in _compare_point(point, last, closed=True) if i not in issues])
            listed = {_restored_path(a["relative_path"]): a["stored_sha256"] for a in artifacts if a["category"] != "db"}
            issues.extend(_compare("RESTORED_FILE_MISMATCH", "files", listed, files))
            issues.extend(_compare("EXPECTED_FILE_MISMATCH", "expectations.files", want.files, files))
        facts["compared"] = {"files": len(files), "blob_rows": len(inventory["blobs"]), "batches": len(known), "records": len(want.records),
                             "grants": sum(map(len, want.grants.values())), "uploads": len(sent), "searches": len(want.searches)}

    try:
        with step("preflight"):
            want = load_expectations(expectations)
            contract = backup.load_inventory_contract()
            source_path, _ = backup.validate_destination(destination, repo_root=repo_root)
            target_path = _choose_target(target_dir, source_path, live, repo_root)
        with backup._Media(source_path) as source, backup._Media(target_path) as target:
            with step("verify"):
                manifest: dict[str, Any] = {}
                checked = backup._verify_target(source, contract, backup_id, protection, clock, now(), proven=manifest)
                backup._require_verified(checked, "The backup did not verify, so nothing was restored.")
                point = manifest["consistent_point"]
                facts.update(backup_id=checked.backup_id, snapshot_at_utc=point["snapshot_at_utc"], schema_version=point["schema_version"],
                             notices=(*facts["notices"], *checked.notices))
                tables = _GRANTS.keys() - backup.AUTH_TABLES_036 | backup._SCHEMA_ADDITIONS[point["schema_version"]].decisions
                if want.grants.keys() != tables:
                    _fail("EXPECTATIONS_INCOMPLETE", "The expected grants have to list exactly the tables that this schema version has.", "verify", tables=sorted(tables))
                backup._verify_volume_protection(protection, target, "verify")
                if target.children("."):
                    _fail("TARGET_NOT_EMPTY", "The target folder is not empty; nothing was changed in it.", "verify")
                backup._check_space(target, sum(a["stored_bytes"] for a in manifest["artifacts"]), backup.DEFAULT_SAFETY_MARGIN, backup.DEFAULT_MIN_OVERHEAD_BYTES, None, "verify")
                # A complete legacy pg_dump may reference vector even when its tables are empty.
                requirements = manifest["inventory"]["db_dump"].get("target_requirements", {})
                needs_vector = "extension:vector" in requirements.get("blank_target_prerequisites", ["extension:vector"])
                database.require_blank(needs_vector=needs_vector)
            with backup._destination_lock(target):
                if target.children(".").keys() != {".lock"}:       # somebody else was quicker
                    _fail("TARGET_NOT_EMPTY", "The target folder is not empty any more; nothing was changed in it.", "verify")
                _keep(target, REPORT, report("restoring"))
                facts["notices"] = (*facts["notices"], ALONE)
                try:
                    fill(target, source, want, contract, manifest)
                    done = report("mismatched" if issues else "matched")
                except (Exception, KeyboardInterrupt) as exc:
                    with suppress(Exception):
                        if held == "unknown":
                            database.require_blank(needs_vector=needs_vector)
                            held = "nothing"
                        elif held == "backup" and not facts["decisions_closed"]:
                            facts["decisions_closed"] = database.shut() == 0
                    done = failed(exc)
                facts["notices"] = (*facts["notices"], UNCONFIRMED)       # for the only report that can still follow: that something failed from here on
                _keep(target, RESULT, done)
                return done
    except (Exception, KeyboardInterrupt) as exc:
        facts["decisions_closed"] = False       # a result that could not be kept is no result
        return failed(exc)


def _resolve(contract: backup.InventoryContract, snap: DatabaseSnapshot, db_scope: backup.DbScope) -> backup.ResolvedDbInventory:
    """Require of the restored database what a backup required of the original: the tables, views, guards and synonyms of its version."""
    backup._check_synonym_seed(contract, snap)
    return backup.resolve_db_inventory(contract, schema_version=snap.schema_version, applied_migrations=snap.applied_migrations,
                                       base_tables=snap.base_tables, views=snap.views, guards=snap.guards, db_scope=db_scope)


# ─────────────────────── CLI Entry Point ───────────────────────


def cli_main(argv: list[str] | None = None, *, repo_root: Path = ROOT,
             volume_probe: Callable[[Path], backup.VolumeEncryptionStatus] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="local-helper rehearse", description="Restore a verified backup into an empty folder and an empty database, and compare it with an expectations file "
        "(format: local_helper/rehearsal.py). Starts no service, calls no model and changes neither the backup nor live data. The result stays quarantined "
        "and must never become the live archive.")
    parser.add_argument("--destination", required=True, help="where the backups are")
    parser.add_argument("--backup-id", help="which one; without it the current one")
    parser.add_argument("--target-dir", required=True, help="an existing, empty folder on an encrypted volume")
    parser.add_argument("--target-dsn", required=True, help="an empty local database closed to PUBLIC (install vector only when required by this backup). Other programs can see this line: keep the password in a passfile")
    parser.add_argument("--expectations", required=True, help="what the restored copy must hold, written independently of the backup")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
        try:
            expectations = Path(args.expectations).read_bytes()
        except OSError as exc:
            _fail("EXPECTATIONS_INVALID", "The expectations file could not be read.", cause=exc, where=where(exc))
        report = rehearse(destination=args.destination, target_dir=args.target_dir, database=PostgresScratch(args.target_dsn, live_dsn=settings.dsn),
                          expectations=expectations, protection=ProtectionConfig(volume_probe=volume_probe), backup_id=args.backup_id,
                          live=BackupSources.from_settings(settings), repo_root=repo_root)
    except (Exception, KeyboardInterrupt) as exc:       # a traceback would print private paths
        failure: BackupFailure = backup._as_failure(exc, "preflight")
        print(json.dumps({"error_code": failure.code, "reason": failure.summary}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) if args.as_json else format_report(report))
    return 0 if report.state == "matched" else 1


if __name__ == "__main__":
    sys.exit(cli_main(volume_probe=backup.host_volume_probe()))
