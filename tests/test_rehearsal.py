"""Offline tests of the recovery rehearsal (Refs #23). Synthetic data in a temporary folder, no database, no process, no network.

The backup is a real one, made by backup.create_backup from the fixture of test_backup.py. The scratch database is a stand-in that answers from
the synthetic source, so each test can spoil exactly one fact. The SQL and pg_restore of PostgresScratch are tested in test_rehearsal_database.py.
"""

from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import psycopg
import pytest
import test_backup as tb
from psycopg import sql

from local_helper import api, authorization, backup, cli, db, ingest, rehearsal
from local_helper.backup import _fail
from local_helper.blobstore import BlobStore, batch_key, blob_key
from local_helper.config import Settings
from local_helper.db import COLD, REHEARSAL, Quarantined
from local_helper.secretary import server

NOTE = ("synthetic", "note")
OLD, NEW, RAIN = "酒店 CANARY_OLD_PLAN", "hotel CANARY_NEW_PLAN", "天气预报"
DAY_1, DAY_2 = 1_764_547_200_000, 1_764_633_600_000      # 2025-12-01 and 2025-12-02
# Migrations 008, 009 and 011 register these devices, so every database has them. Written down here, never read from a restored copy.
SEEDED = [["dev_erase", False], ["dev_gateway", False], ["dev_secretary", False]]
LIVE = "postgresql://local_helper@127.0.0.1:5432/local_helper"
GOOD = "postgresql://owner@127.0.0.1:5432/scratch_db"
CANARIES = ("CANARY", "synthetic\"", "private.invalid", "scratch_db")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def take(ledger, raw: bytes) -> str:
    """Take in one batch and keep the numbers of its answer, as ingest does: whoever sends it again gets the same ones."""
    rows = len(ledger.rows)
    name = ledger.receive(raw)
    n, new = ledger.batches[name][2], len(ledger.rows) - rows
    ledger.answers[name] = {"records": n, "new": new, "same": n - new, "refused": 0}
    return name


def attempt(status: str, new: int, same: int, *lines: dict) -> dict:
    """An upload as the expectations describe it."""
    return {"device_id": "dev_1", "batch": list(lines), "answer": {"status": status, "records": len(lines), "new": new, "same": same, "refused": 0}}


def refusal(status: str, *lines: dict) -> dict:
    """An upload that is refused. It is expected by its status alone."""
    return {"device_id": "dev_1", "batch": list(lines), "answer": {"status": status}}


def resuming(header: dict, new: dict, known: dict) -> dict:
    """An upload with a bookmark that brings one record and repeats another."""
    upload = attempt("stored", 1, 1, new, known)
    return {**upload, "batch": [header, *upload["batch"]]}


class Scratch:
    """An empty database in memory. restore() fills it with a copy of the source, and everything after that is answered from the copy and the restored files."""

    def __init__(self, desk: "Desk"):
        self.source, self.snap, self.ledger = desk.dump, desk.snapshot, copy.deepcopy(desk.fx.ledger)
        self.versions, self.cursors, self.grants = copy.deepcopy((desk.versions, desk.cursors, desk.grants))
        self.left_out: dict[str, int] = {}
        self.altered, self.append_only, self.late = 0, True, ()
        self.behind: dict[str, tuple[int, int, bool]] = {}
        self.devices: dict[tuple, set[str]] = {}       # who wrote a record, where it was not dev_1
        self.calls: list[str] = []
        self.before: dict[str, object] = {}       # by call: something to do first
        self.docs: dict[tuple, tuple[int, str]] = {}
        self.filled = False

    def _called(self, name: str) -> None:
        self.calls.append(name)
        if name in self.before:
            self.before[name]()

    def require_blank(self, *, needs_vector: bool = True) -> None:
        self._called("require_blank")
        if self.filled:
            _fail("TARGET_DATABASE_OCCUPIED", "synthetic")

    def restore(self, dump) -> None:
        self._called("restore")
        assert dump.read_bytes() == self.source
        self.filled = True

    def snapshot(self) -> backup.DatabaseSnapshot:
        self._called("snapshot")
        return self.snap

    def migrate(self) -> list[int]:
        self._called("migrate")
        if self.snap.schema_version == 36:
            return []
        self.snap = on_036(self.snap)
        return [36]

    def observe(self, store, identities, left_out) -> rehearsal.Observed:
        self._called("observe")
        assert {"pair_codes", "search_docs", "projections"} <= set(left_out) and "records" not in left_out
        judged = backup.check_batches(self.ledger, self.snap.batches, lambda bt: store.get_bytes(bt.object_key))
        return rehearsal.Observed(
            self.left_out, self.altered, self.append_only, self.late,
            tuple(b.sha256 for b in self.snap.blobs if store.size(blob_key(b.sha256)) != b.byte_size), {bt.batch_sha256: why for bt, _, why, _ in judged if why},
            {i: self.versions.get(i, ()) for i in identities}, self.cursors, self.grants,
            {i: frozenset(self.devices.get(i, {"dev_1"} if i in self.versions else ())) for i in identities},
            any(len([1 for _, erased, _ in versions if not erased]) > 1 for versions in self.versions.values()))

    def upload(self, store, batches) -> list[dict]:
        self._called("upload")
        ledger, answers, self.sent = copy.deepcopy(self.ledger), [], list(batches)
        for _, name, raw in self.sent:
            if name in ledger.batches:
                answers.append({"status": "duplicate", **ledger.answers.get(name, {})})
                continue
            if raw is None:
                answers.append({"status": "missing"})
                continue
            try:
                take(ledger, raw)
            except ingest.BatchError:
                answers.append({"status": "BatchError"})
                continue
            answers.append({"status": "stored", **ledger.answers[name]})
        return answers

    def shut(self) -> int:
        self._called("shut")
        baseline = self.snap.auth_baseline
        self.snap = replace(self.snap, auth_baseline=replace(baseline, permissions_max_seq=baseline.permissions_max_seq + 5, permissions_count=baseline.permissions_count + 5))
        return 0

    def rebuild(self, store) -> dict[str, tuple[int, int, bool]]:
        self._called("rebuild")
        for bt in self.snap.batches:       # the index comes from the files that were restored, not from the source
            for r in ingest.parse_batch(store.get_bytes(bt.object_key), 1 << 20).records:
                self.docs[ingest.identity(r)] = max(self.docs.get(ingest.identity(r), (0, 0, "")), (r["t_captured"].timestamp(), r["t_event"].timestamp(), r["payload"]["body"]))
        return dict.fromkeys(rehearsal.INDEX_TABLES, True) | self.behind

    def search(self, wanted) -> list[tuple[str, str, str]]:
        self._called("search")
        words = [wanted.q or ""]
        return [i for i, (_, at, body) in self.docs.items() if any(w in body for w in words)
                and (wanted.t_from is None or at >= wanted.t_from.timestamp()) and (wanted.t_to is None or at < wanted.t_to.timestamp())]


def on_036(snap: backup.DatabaseSnapshot) -> backup.DatabaseSnapshot:
    """The same database after migration 036, which writes a decision for each source and device that is there."""
    views, guards = tb._catalog_036()
    return replace(snap, schema_version=36, applied_migrations=tb._applied(36), base_tables=tb._make_base_tables(backup.load_inventory_contract(), 36), views=views, guards=guards,
                   auth_baseline=replace(snap.auth_baseline, permissions_max_seq=3, permissions_count=3, destinations_max_seq=0, destinations_count=0))


class Desk:
    """A synthetic source, its verified backup, and what somebody who knows the source expects of a restored copy."""

    def __init__(self, version: int = 36):
        self.fx = tb.ProtectedBackupTests("_run_backup")      # only its fixture, not its tests
        self.fx.setUp()
        sources, snapshot, self.dump = self.fx._build_synthetic_fixture(schema_version=version)
        self.fx.ledger.answers = {}
        taken = [take(self.fx.ledger, tb.BATCH_HEADER + b"".join(tb._record_line(x, body, t_event_ms=day, t_captured_ms=at) for x, body, day, at in lines))
                 for lines in ([("trip", OLD, DAY_1, DAY_1), ("rain", RAIN, DAY_1, DAY_1)], [("trip", NEW, DAY_2, DAY_2)])]
        self.sources, self.snapshot = sources, replace(snapshot, batches=(*snapshot.batches, *self.fx._seal(*taken)))
        self.dest, self.root, self.target = self.fx.dest_dir, self.fx.root, self.fx.root / "target"
        self.target.mkdir()
        self.versions = {(*NOTE, "trip"): ((7, False, {"body": NEW}), (3, False, {"body": OLD})), (*NOTE, "erased-2"): ((2, True, {}),)}
        self.cursors = {"mail:CANARY@private.invalid": {"uid": 100}}
        self.grants = {
            "devices": [["dev_1", False], ["dev_2", True], *copy.deepcopy(SEEDED)], "tokens": [["a" * 64, "dev_1", ["read"], False], ["b" * 64, "dev_2", ["read"], True]],
            "tool_access": [["a" * 64, 4, ["search"], None, True, False, "2027-01-01T00:00:00Z"]],
            "permissions": [[16, "synthetic", "access", "*", "allow", None], [17, "synthetic", "access", "*", "revoke", None]], "destinations": [[9, "127.0.0.1:18080", "lan:model"]],
        }
        if version == 35:
            del self.grants["permissions"], self.grants["destinations"]
        self.scratch = Scratch(self)

    def settings(self) -> dict:
        return {"sources": self.sources, "inventory_doc": tb.DOC_PATH, "sql_dir": tb.SQL_DIR, "snapshot_provider": tb._SyntheticSnapshotProvider(self.snapshot, self.dump)}

    def backup(self, backup_id: str = "bk-a", **overrides) -> backup.BackupReport:
        done = self.fx._run_backup(**{**self.settings(), "backup_id": backup_id, **overrides})
        assert done.state == "verified", done
        return done

    def expected(self) -> dict:
        """Written from the source's own files and rows, without looking at the backup."""
        hand = {slot: path for slot, path in self.sources.handfiles.items()}
        new = json.loads(tb._record_line("next", "new", t_event_ms=DAY_2, t_captured_ms=DAY_2))
        known = json.loads(tb._record_line("trip", NEW, t_event_ms=DAY_2, t_captured_ms=DAY_2))
        return {
            "rehearsal_expectations": 1,
            "files": {f"archive/{rel}": sha(data) for rel, data in tb._tree(self.fx.archive_dir).items()} | {f"handfiles/{slot}.md": sha(path.read_bytes()) for slot, path in hand.items()},
            "records": [{"source": i[0], "kind": i[1], "ext_id": i[2], "versions": [{"seq": n, "erased": gone, "payload": body} for n, gone, body in rows]} for i, rows in self.versions.items()],
            "cursors": self.cursors, "grants": self.grants,
            "uploads": [{"device_id": "dev_1", "batch": [new, known], "answer": {"status": "stored", "records": 2, "new": 1, "same": 1, "refused": 0}}],
            "searches": [{"q": "hotel", "hits": [[*NOTE, "trip"]]}, {"q": "火星", "hits": []}, {"from": "2025-12-01", "to": "2025-12-02", "hits": [[*NOTE, "rain"]]},
                         {"q": "hotel", "from": "2025-12-02", "hits": [[*NOTE, "trip"]]}],
        }

    def rehearse(self, **overrides) -> rehearsal.RehearsalReport:
        want = overrides.pop("expected", None) or self.expected()
        return rehearsal.rehearse(**{"destination": self.dest, "target_dir": self.target, "database": self.scratch, "protection": self.fx.protection, "live": self.sources,
                                     "expectations": want if isinstance(want, bytes) else json.dumps(want).encode(), "repo_root": self.fx.repo_root, "clock": self.fx.clock, **overrides})


@pytest.fixture(params=[36])
def desk(request, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("a rehearsal must not start a process or open a connection")
    desk = Desk(request.param)
    monkeypatch.setattr(subprocess, "Popen", never)
    monkeypatch.setattr(socket.socket, "connect", never)
    yield desk
    desk.fx.doCleanups()


both_versions = pytest.mark.parametrize("desk", [35, 36], indirect=True)


def found(report: rehearsal.RehearsalReport) -> set[tuple[str, str]]:
    return {(i.code, i.artifact_id) for i in report.mismatches}


def quarantined(desk: Desk, report: rehearsal.RehearsalReport) -> None:
    """What holds for every result that was written: it says that it is quarantined, it is kept beside the copy, and it names nothing private."""
    kept = json.loads((desk.target / rehearsal.RESULT).read_text("utf-8"))
    assert kept == json.loads(json.dumps(report.to_dict())) and kept["quarantined"] is True and {rehearsal.QUARANTINE, rehearsal.ALONE} <= set(kept["notices"])
    assert rehearsal.UNCONFIRMED not in kept["notices"]
    for text in (json.dumps(kept, ensure_ascii=False), rehearsal.format_report(report)):
        assert not [word for word in (*CANARIES, OLD, RAIN, str(desk.root)) if word in text]


# ───────────── A Whole Backup ─────────────

@both_versions
@pytest.mark.parametrize("scope", ["authoritative", "full"])
def test_a_whole_backup_matches_and_stays_quarantined(desk, scope):
    desk.backup(db_scope=scope)
    if scope == "full":
        desk.scratch.observe = lambda store, identities, left_out, real=desk.scratch.observe: real(store, identities, {*left_out, "search_docs", "projections"})
    source, media = tb._tree(desk.fx.archive_dir, folders=True), tb._tree(desk.dest, folders=True)
    report = desk.rehearse()
    assert (report.state, report.mismatches, report.error_code) == ("matched", (), None), report
    assert report.schema_version == desk.snapshot.schema_version and report.migrations_applied == ((36,) if report.schema_version == 35 else ())
    assert report.decisions_closed and rehearsal.NOT_CLOSED not in report.notices
    assert report.compared == {"files": 12, "blob_rows": 3, "batches": 4, "records": 2, "grants": sum(map(len, desk.grants.values())), "uploads": 1, "searches": 4}
    assert list(report.elapsed_seconds) == ["preflight", "verify", "files", "database", "compare", "replay", "close", "index", "search", "recheck"]
    quarantined(desk, report)

    # The copy is byte for byte what the source held, and neither the source nor the backup changed.
    assert {k: v for k, v in tb._tree(desk.target / "archive").items()} == tb._tree(desk.fx.archive_dir)
    assert tb._tree(desk.fx.archive_dir, folders=True) == source and tb._tree(desk.dest, folders=True) == media
    calls = desk.scratch.calls
    assert calls[:2] == ["require_blank", "restore"] and calls.count("shut") == 1
    assert calls.index("observe") < calls.index("upload") < calls.index("shut") < calls.index("rebuild") < calls.index("search")


def test_time_is_reported_for_each_step(desk):
    desk.backup()
    ticks = iter(range(100))
    report = desk.rehearse(timer=lambda: next(ticks))
    assert set(report.elapsed_seconds.values()) == {1} and rehearsal.NOT_RTO in report.notices


def test_an_older_backup_can_be_named_and_the_current_one_is_the_default(desk):
    desk.backup("bk-a")
    desk.backup("bk-b")
    assert desk.rehearse(backup_id="bk-a").backup_id == "bk-a"
    other = desk.root / "target_2"
    other.mkdir()
    desk.scratch = Scratch(desk)
    assert desk.rehearse(target_dir=other).backup_id == "bk-b"


def test_an_unfinished_publication_only_leaves_the_backup_before_it(desk, monkeypatch):
    """The rule is that of verify_backup, and its notice is passed on."""
    desk.backup("bk-a")
    run = desk.fx._run_backup
    monkeypatch.setattr(desk.fx, "_run_backup", lambda **more: run(**desk.settings(), **more))
    desk.fx._run_losing_disk("bk-b")
    refused(desk, desk.rehearse(), "PUBLICATION_AMBIGUOUS")
    refused(desk, desk.rehearse(backup_id="bk-b"), "PUBLICATION_AMBIGUOUS")
    report = desk.rehearse(backup_id="bk-a")
    assert report.state == "matched" and any(n.startswith("publication_pending") for n in report.notices)


# ───────────── A Copy That Is Not Whole ─────────────

def spoil_snapshot(**changes):
    def spoil(s: Scratch) -> None:
        s.snap = replace(s.snap, **{k: v(s.snap) if callable(v) else v for k, v in changes.items()})
    return spoil


def spoil_auth(**changes):
    return spoil_snapshot(auth_baseline=lambda snap: replace(snap.auth_baseline, **changes))


def spoil(path: str, value):
    """Set scratch.<attribute>[key][key]... to value."""
    def change(s: Scratch) -> None:
        name, *keys = path.split("/")
        if not keys:
            return setattr(s, name, value)
        at = getattr(s, name)
        for key in keys[:-1]:
            at = at[int(key) if isinstance(at, list) else key]
        at[int(keys[-1]) if isinstance(at, list) else keys[-1]] = value
    return change


TRIP = (*NOTE, "trip")


@pytest.mark.parametrize("change, code, place", [
    (spoil_snapshot(ledger_record_count=94), "CONSISTENT_POINT_MISMATCH", "consistent_point.ledger_record_count"),
    (spoil_snapshot(ledger_max_seq=121, dictionary_copy_marks=None), "CONSISTENT_POINT_MISMATCH", "consistent_point.ledger_max_seq"),
    (spoil_snapshot(sources_cursors_digest="0" * 64), "CONSISTENT_POINT_MISMATCH", "consistent_point.sources_cursors_digest"),
    (spoil_snapshot(tombstones_count=1), "CONSISTENT_POINT_MISMATCH", "consistent_point.tombstones_count"),
    (spoil_snapshot(erased_blobs_count=0), "CONSISTENT_POINT_MISMATCH", "consistent_point.erased_blobs_count"),
    (spoil_snapshot(latest_erase_seq=None), "CONSISTENT_POINT_MISMATCH", "consistent_point.latest_erase_seq"),
    (spoil_snapshot(pending=backup.PendingQueues(erase_files=1)), "CONSISTENT_POINT_MISMATCH", "consistent_point.pending_queues.erase_files"),
    (spoil_auth(revoked_tokens_count=0), "CONSISTENT_POINT_MISMATCH", "consistent_point.auth_baseline.revoked_tokens_count"),
    (spoil_auth(permissions_max_seq=16), "CONSISTENT_POINT_MISMATCH", "consistent_point.auth_baseline.permissions_max_seq"),
    (spoil_auth(destinations_count=1), "CONSISTENT_POINT_MISMATCH", "consistent_point.auth_baseline.destinations_count"),
    (spoil("versions", {TRIP: ((7, False, {"body": NEW}),)}), "RECORD_VERSION_MISMATCH", "expectations.records[0].versions[1]"),
    (spoil("versions", {TRIP: ((3, False, {"body": OLD}), (7, False, {"body": NEW}))}), "RECORD_VERSION_MISMATCH", "expectations.records[0].versions[0]"),
    (spoil("versions", {TRIP: ((7, False, {"body": NEW}), (3, False, {"body": "changed"}))}), "RECORD_VERSION_MISMATCH", "expectations.records[0].versions[1]"),
    (spoil("versions", {(*NOTE, "erased-2"): ((2, False, {"body": "back"}),)}), "RECORD_VERSION_MISMATCH", "expectations.records[1].versions[0]"),
    (spoil("cursors", {"mail:CANARY@private.invalid": {"uid": 1}}), "CURSOR_MISMATCH", "expectations.cursors[0]"),
    (spoil("cursors", {}), "CURSOR_MISMATCH", "expectations.cursors[0]"),
    (spoil("cursors/other:CANARY", None), "CURSOR_MISMATCH", "expectations.cursors"),
    (spoil("grants/permissions/1/4", "allow"), "GRANT_MISMATCH", "expectations.grants.permissions[1]"),
    (spoil("grants/tokens/1/3", False), "GRANT_MISMATCH", "expectations.grants.tokens[1]"),
    (spoil("grants/devices/1/1", False), "GRANT_MISMATCH", "expectations.grants.devices[1]"),
    (spoil("grants/devices/2/1", True), "GRANT_MISMATCH", "expectations.grants.devices[2]"),
    (lambda s: s.grants["devices"].pop(), "GRANT_MISMATCH", "expectations.grants.devices[4]"),
    (lambda s: s.grants["devices"].append(["dev_CANARY", False]), "GRANT_MISMATCH", "expectations.grants.devices"),
    (spoil("grants/tool_access/0/1", 3), "GRANT_MISMATCH", "expectations.grants.tool_access[0]"),
    # Python calls these equal to what is expected.
    (spoil("grants/devices/0/1", 0), "GRANT_MISMATCH", "expectations.grants.devices[0]"),
    (spoil("grants/tokens/1/3", 1), "GRANT_MISMATCH", "expectations.grants.tokens[1]"),
    (spoil("grants/tool_access/0/4", 1), "GRANT_MISMATCH", "expectations.grants.tool_access[0]"),
    (spoil("grants/permissions/0/0", 16.0), "GRANT_MISMATCH", "expectations.grants.permissions[0]"),
    (spoil("versions", {TRIP: ((7, 0, {"body": NEW}), (3, False, {"body": OLD}))}), "RECORD_VERSION_MISMATCH", "expectations.records[0].versions[0]"),
    (spoil("grants/destinations/0/2", "this-machine"), "GRANT_MISMATCH", "expectations.grants.destinations[0]"),
    (spoil("left_out/pair_codes", 1), "UNEXPECTED_ROWS", "table:pair_codes"),
    (spoil("altered", 2), "RECORD_FINGERPRINT_MISMATCH", "table:records"),
    (spoil("append_only", False), "LEDGER_NOT_APPEND_ONLY", "table:records"),
    (spoil("late", ("records.seq",)), "SEQUENCE_BEHIND", "sequence:records.seq"),
    (spoil("behind/records", False), "INDEX_NOT_REBUILT", "index:records"),
    (spoil("behind/record_blobs", False), "INDEX_NOT_REBUILT", "index:record_blobs"),
    (spoil("behind/batches", False), "INDEX_NOT_REBUILT", "index:batches"),
])
def test_each_difference_is_reported_where_it_is(desk, change, code, place):
    desk.backup()
    change(desk.scratch)
    report = desk.rehearse()
    assert report.state == "mismatched" and (code, place) in found(report), report
    assert report.decisions_closed and desk.scratch.calls.count("shut") == 1 and "search" in desk.scratch.calls      # it goes on, so one run shows everything
    quarantined(desk, report)


@pytest.mark.parametrize("held, restored, same", [
    (True, 1, False), (1, True, False), (False, 0, False), (0, False, False), (100, 100.0, False), (100.0, 100, False), (1, 1.0, False), (None, False, False), ("1", 1, False),
    (True, True, True), (0, 0, True), (100.0, 100.0, True), (None, None, True), ({"a": 1, "b": [2]}, {"b": [2], "a": 1}, True), ("酒店", "酒店", True),
])
def test_a_value_keeps_its_type_in_a_record_and_in_a_bookmark(desk, held, restored, same):
    """As in the digest of the bookmarks. The order of an object's keys is no difference."""
    def hold(side, value):
        side.versions = {**side.versions, TRIP: ((7, False, {"body": NEW, "seen": [{"value": value}]}), (3, False, {"body": OLD}))}
        side.cursors = {**side.cursors, "mail:CANARY@private.invalid": {"uid": value}}
    desk.backup()
    hold(desk, held)
    hold(desk.scratch, restored)
    report = desk.rehearse()
    assert found(report) == (set() if same else {("RECORD_VERSION_MISMATCH", "expectations.records[0].versions[0]"), ("CURSOR_MISMATCH", "expectations.cursors[0]")})
    assert report.state == ("matched" if same else "mismatched")


@pytest.mark.parametrize("change", [{"new": True}, {"same": 1.0}, {"refused": False}])
def test_a_count_in_an_answer_is_a_whole_number(desk, change):
    desk.backup()
    upload = desk.scratch.upload
    desk.scratch.upload = lambda store, batches: [*(answers := upload(store, batches))[:-1], {**answers[-1], **change}]
    assert found(desk.rehearse()) == {("UPLOAD_ANSWER_MISMATCH", "expectations.uploads[0]")}


def test_a_refused_upload_is_expected_by_its_status_alone(desk):
    desk.backup()
    want = desk.expected()
    want["uploads"].append({"device_id": "dev_1", "batch": [{"source": "synthetic"}], "answer": {"status": "BatchError"}})
    assert desk.rehearse(expected=want).state == "matched"


AGAIN, LABEL, NEXT = (json.loads(tb._record_line(x, body, t_event_ms=at, t_captured_ms=at))
                      for x, body, at in (("rain", RAIN, DAY_1), ("new-label", "read first", DAY_2 + 4000), ("next", "tomorrow", DAY_2 + 5000)))
RECEIPT = attempt("duplicate", 1, 1, AGAIN, LABEL)
BRINGS, REPEATS = "an upload that brings something new", "an upload that repeats something known"


@pytest.mark.parametrize("uploads, missing", [
    ([RECEIPT], [BRINGS, REPEATS]),
    ([RECEIPT, attempt("stored", 1, 0, NEXT)], [REPEATS]),
    ([RECEIPT, attempt("stored", 0, 1, AGAIN)], [BRINGS]),
    ([RECEIPT, attempt("stored", 1, 0, NEXT), attempt("stored", 0, 1, AGAIN)], []),
    ([attempt("stored", 1, 0, NEXT), attempt("stored", 0, 1, AGAIN)], []),
    ([RECEIPT, attempt("stored", 1, 1, NEXT, AGAIN), {"device_id": "dev_1", "batch": [{"source": "synthetic"}], "answer": {"status": "BatchError"}}], []),
], ids=["old only", "nothing repeated now", "nothing new now", "old, new and repeated", "new and repeated apart", "old, both and a refused one"])
def test_only_an_upload_that_is_stored_now_shows_that_uploads_go_on(desk, uploads, missing):
    """The batch from before the backup gets its first answer again, with its numbers. That says nothing about how a new one would be taken."""
    old_batch_in(desk)
    report = desk.rehearse(expected={**desk.expected(), "uploads": uploads})
    if missing:
        refused(desk, report, "EXPECTATIONS_INCOMPLETE")
        assert report.error_details["missing"] == missing and not list(desk.target.iterdir())
    else:
        assert (report.state, report.mismatches, report.error_code, report.compared["uploads"]) == ("matched", (), None, len(uploads)), report


def test_an_old_batch_that_is_expected_to_be_stored_is_noticed(desk):
    """Calling it stored does not turn its receipt into evidence either: the answer says which of the two it is."""
    old_batch_in(desk)
    report = desk.rehearse(expected={**desk.expected(), "uploads": [attempt("stored", 1, 1, AGAIN, LABEL)]})
    assert report.state == "mismatched" and found(report) == {("UPLOAD_ANSWER_MISMATCH", "expectations.uploads[0]")}, report


@pytest.mark.parametrize("swapped", [False, True])
def test_an_upload_that_the_bookmark_refuses_is_an_answer_like_any_other(desk, monkeypatch, swapped):
    """PostgresScratch asks the bookmark rule of ingest itself; only the rest of taking a batch in is a stand-in."""
    desk.backup()
    kept, known = {"synthetic": {"page": 3, "feed": {"conditional": True}}}, {bt.batch_sha256: {} for bt in desk.snapshot.batches}
    resumed, seen = {"page": 4, "feed": {"conditional": True}}, ingest.bookmark_version(kept, "synthetic")
    def append_batch(conn, store, device_id, name, raw, limit):
        if name in known:
            return {"status": "duplicate", **known[name]}
        header = ingest.parse_batch(raw, limit).header
        ingest.check_bookmarks(header, kept)
        kept.update(header["cursors"])
        known[name] = {"records": 2, "new": 1, "same": 1, "refused": 0}
        return {"status": "stored", **known[name]}
    monkeypatch.setattr(ingest, "append_batch", append_batch)
    scratch = rehearsal.PostgresScratch(GOOD, live_dsn=LIVE)
    monkeypatch.setattr(scratch, "_open", lambda: nullcontext(Idle()))
    desk.scratch.upload = scratch.upload

    refusals = ["BookmarkChanged", "BookmarkProtected"]
    first, second = reversed(refusals) if swapped else refusals
    uploads = [refusal(first, {"local_helper_batch": 2, "cursors": {"synthetic": resumed}, "if_cursors": {"synthetic": "0" * 64}}, NEXT),
               refusal(second, {"local_helper_batch": 1, "cursors": {"synthetic": {"page": 4}}}, NEXT),
               resuming({"local_helper_batch": 2, "cursors": {"synthetic": resumed}, "if_cursors": {"synthetic": seen}}, NEXT, AGAIN)]
    report = desk.rehearse(expected={**desk.expected(), "uploads": uploads})
    assert report.error_code is None and report.decisions_closed, report
    assert found(report) == ({("UPLOAD_ANSWER_MISMATCH", f"expectations.uploads[{i}]") for i in (0, 1)} if swapped else set())       # each by its own name
    assert report.state == ("mismatched" if swapped else "matched")
    quarantined(desk, report)


def old_batch_in(desk: Desk) -> None:
    """One more batch, with something new and something known, and then the backup."""
    name = take(desk.fx.ledger, b"".join(ingest.canonical(x) + b"\n" for x in (AGAIN, LABEL)))
    desk.snapshot = replace(desk.snapshot, batches=(*desk.snapshot.batches, *desk.fx._seal(name)))
    desk.scratch = Scratch(desk)
    desk.backup()


def test_the_devices_that_the_migrations_register_are_the_expected_ones():
    scripts = "".join(p.read_text("utf-8") for p in tb.SQL_DIR.glob("*.sql"))
    assert SEEDED == [[name, False] for name in sorted(re.findall(r"INSERT INTO devices \([^)]*\) VALUES \('(\w+)'", scripts))]


@pytest.mark.parametrize("artifact_id, label", [
    ("blob:" + "a" * 64, "blob:" + "a" * 16), ("batch:" + "0" * 64, "batch:" + "0" * 16), ("db:snapshot", "db:snapshot"), ("handfile:habits", "handfile:habits"),
    *((f"{kind}:{digest}", f"{kind}:invalid") for kind in ("blob", "batch") for digest in ("CANARY_BLOB_BAD!", "", "a" * 63, "A" * 64, "a" * 64 + "\n", "a" * 16 + "CANARY", "a" * 64 + ":CANARY")),
])
def test_only_a_digest_is_shortened_into_a_label(artifact_id, label):
    assert backup._opaque_label(artifact_id) == label


def test_what_is_no_digest_is_reported_without_quoting_it(desk):
    desk.backup()
    good, observe = desk.snapshot.batches[0].batch_sha256, desk.scratch.observe
    desk.scratch.observe = lambda *args: replace(observe(*args), unlinked_blobs=("CANARY_BLOB_BAD!", good), damaged_batches={"CANARY_BATCH_BAD!": "not a readable batch"})
    report = desk.rehearse()
    assert found(report) == {("RECORD_FILE_MISSING", "blob:invalid"), ("RECORD_FILE_MISSING", f"blob:{good[:16]}"), ("BATCH_LEDGER_MISMATCH", "batch:invalid")}
    quarantined(desk, report)


def test_a_missing_row_and_an_unknown_row_are_told_apart(desk):
    desk.backup()
    gone, unknown = desk.scratch.snap.blobs[0], backup.BlobRecord("CANARY", 1)
    desk.scratch.snap = replace(desk.scratch.snap, blobs=(*desk.scratch.snap.blobs[1:], unknown), batches=desk.scratch.snap.batches[1:])
    report = desk.rehearse()
    assert {("BLOB_ROW_MISMATCH", f"blob:{gone.sha256[:16]}"), ("BLOB_ROW_MISMATCH", "blobs"), ("RECORD_FILE_MISSING", "blob:invalid"),
            ("BATCH_ROW_MISMATCH", f"batch:{desk.snapshot.batches[0].batch_sha256[:16]}")} <= found(report)


def test_a_batch_that_does_not_fit_the_ledger_is_named(desk):
    desk.backup()
    desk.scratch.ledger.erase(lambda r: r["ext_id"] == "rain")       # the restored ledger says erased, the restored file still has the line
    sha_ = next(s for s, raw in desk.fx.ledger.files.items() if RAIN.encode() in raw)
    assert ("BATCH_LEDGER_MISMATCH", f"batch:{sha_[:16]}") in found(desk.rehearse())


def test_a_replay_that_stores_twice_is_noticed(desk):
    desk.backup()
    known = desk.snapshot.batches[0].batch_sha256
    del desk.scratch.ledger.batches[known]                                               # a batch from before the backup is not recognised
    desk.scratch.ledger.rows = [r for r in desk.scratch.ledger.rows if r["ext_id"] != "trip"]      # and a known version is stored again
    report = desk.rehearse()
    assert {("BATCH_TAKEN_AGAIN", f"batch:{known[:16]}"), ("UPLOAD_ANSWER_MISMATCH", "expectations.uploads[0]")} <= found(report)
    assert next(raw for _, sha, raw in desk.scratch.sent if sha == known) is None


class Idle:
    """A connection without a database: a transaction that does nothing, and statements that find nothing."""

    def transaction(self, **_):
        return nullcontext()

    def execute(self, *_):
        return self

    def fetchone(self):
        return (1,)


def through_ingest(desk: Desk, monkeypatch, connects: bool = True) -> list[str]:
    """Send the uploads through PostgresScratch.upload and let ingest itself seal them. Only the database is a stand-in, which can refuse the first
    connection. Returns the keys under which the batches would have been sealed."""
    known, keys, refusals = {bt.batch_sha256 for bt in desk.snapshot.batches}, [], [] if connects else ["DB_CONNECTION_FAILED"]
    def append_batch(conn, store, device_id, name, raw, limit):
        status = "duplicate" if name in known else "stored"
        if status == "stored":
            known.add(name)
            keys.append(batch_key(name, 2026, 12, ".jsonl"))
            ingest._seal(store, keys[-1], raw)
        return {"status": status, "records": 2, "new": 1, "same": 1, "refused": 0}
    def connect():
        if refusals:
            _fail(refusals.pop(), "The first connection failed.")
        return nullcontext(Idle())
    scratch = rehearsal.PostgresScratch(GOOD, live_dsn=LIVE)
    monkeypatch.setattr(ingest, "append_batch", append_batch)
    monkeypatch.setattr(scratch, "_open", connect)
    desk.scratch.upload = lambda store, batches: (desk.scratch._called("upload"), scratch.upload(store, batches))[1]
    return keys


def their_files(archive, upload: str) -> dict[str, bytes]:
    """What somebody else has put into an archive, under names like those that ingest gives its own, also those of the batch that is being tried."""
    other = "e" * 64
    names = ["tmp/notes", "tmp/batch-theirs", *(f"tmp/batch-2026-12-{x}.jsonl" for x in (other, upload)), *(batch_key(x, 2026, 12, ".jsonl") for x in (other, upload))]
    for name in names:
        (archive / name).parent.mkdir(parents=True, exist_ok=True)
        (archive / name).write_bytes(b"theirs: " + name.encode())
    return {name: b"theirs: " + name.encode() for name in names}


def test_a_normal_replay_writes_beside_the_copy_and_never_into_it(desk, monkeypatch):
    desk.backup()
    keys = through_ingest(desk, monkeypatch)
    report = desk.rehearse()
    assert (report.state, report.mismatches, report.decisions_closed) == ("matched", (), True) and len(keys) == 1, report
    quarantined(desk, report)
    assert tb._tree(desk.target / "archive") == tb._tree(desk.fx.archive_dir) and not list((desk.target / "archive/tmp").iterdir())
    own, = desk.target.glob("replay-*")       # the mark and what was sealed. It stays, because nobody could tell later whose it is
    batch = b"".join(ingest.canonical(x) + b"\n" for x in desk.expected()["uploads"][0]["batch"])
    assert sorted(tb._tree(own).values()) == [b"", batch] and own.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("moved", [False, True], ids=["same folder", "folder replaced"])
@pytest.mark.parametrize("moment, connects", [("before", True), ("before", False), ("during", True), ("during", False), ("while sealing", True)])
def test_no_file_of_anybody_else_is_lost_to_the_uploads(desk, monkeypatch, moment, moved, connects):
    """They came after the copy was compared, and any name can be theirs. In a folder that has taken over the target's name, everything is."""
    desk.backup()
    through_ingest(desk, monkeypatch, connects)
    upload, theirs = sha(b"".join(ingest.canonical(x) + b"\n" for x in desk.expected()["uploads"][0]["batch"])), {}
    def arrive():
        if moved:
            desk.target.rename(desk.root / "moved")
            (desk.target / "archive/tmp").mkdir(parents=True)
        theirs.update(their_files(desk.target / "archive", upload))
        theirs["all"] = tb._tree(desk.target, folders=True)
    if moment == "before":
        observe = desk.scratch.observe
        desk.scratch.observe = lambda *args: (observe(*args), arrive())[0]
    elif moment == "during":
        desk.scratch.before["upload"] = arrive
    else:       # ingest has just made its mark and is about to write the batch
        monkeypatch.setattr(ingest, "sync", lambda _: theirs or arrive())
    report = desk.rehearse()

    everything = theirs.pop("all")
    after = tb._tree(desk.target, folders=True)
    assert {name: after.get(f"archive/{name}") for name in theirs} == theirs
    if moved:
        assert after == everything and report.error_code == "DESTINATION_REPLACED"       # nothing was added there either
        left_open(report)
        return
    assert report.decisions_closed and desk.scratch.calls.count("shut") == 1
    if connects:       # what they left in the copy is not part of the backup, so it does not match
        assert report.state == "mismatched" and found(report) == {("RESTORED_FILE_MISMATCH", "files"), ("EXPECTED_FILE_MISMATCH", "expectations.files")}, report
    else:
        assert (report.state, report.error_code, report.stage) == ("failed", "DB_CONNECTION_FAILED", "replay") and not list(desk.target.glob("replay-*"))
    quarantined(desk, report)


def test_the_store_of_a_replay_reads_the_archive_and_changes_nothing_in_it(tmp_path):
    archive, own, made = tmp_path / "archive", tmp_path / "own", tmp_path / "own/made"
    for folder in (archive / "tmp", own):
        folder.mkdir(parents=True)
    key = blob_key("a" * 64)
    BlobStore(str(archive)).put_bytes(key, b"restored")
    before, store = tb._tree(tmp_path / "archive", folders=True), rehearsal._ReplayStore(BlobStore(str(archive), create=False), own)
    assert (store.get_bytes(key), store.size(key), store.has(blob_key("b" * 64))) == (b"restored", 8, False)
    for change in (store.put_bytes, store.put_file, store.link_file):
        made.write_bytes(b"new")
        for name in (key, blob_key("b" * 64)):
            change(name, b"new" if change == store.put_bytes else str(made))
    with pytest.raises(PermissionError):
        store.delete(key)
    assert tb._tree(tmp_path / "archive", folders=True) == before and store.get_bytes(key) == b"restored"


def test_a_new_batch_that_is_stored_again_when_it_is_resent_is_noticed(desk):
    desk.backup()
    upload = desk.scratch.upload
    desk.scratch.upload = lambda store, batches: [*(answers := upload(store, batches))[:-1], {**answers[-1], "status": "stored"}]
    assert found(desk.rehearse()) == {("UPLOAD_ANSWER_MISMATCH", "expectations.uploads[0]")}


def test_an_index_without_its_synonyms_is_refused_and_a_lost_document_is_found_missing(desk):
    desk.backup()
    desk.scratch.before["search"] = lambda: desk.scratch.docs.pop(TRIP, None)
    assert found(desk.rehearse()) == {("SEARCH_MISMATCH", "expectations.searches[0]"), ("SEARCH_MISMATCH", "expectations.searches[3]")}

    shutil.rmtree(desk.target)
    desk.target.mkdir()
    desk.scratch = Scratch(desk)
    desk.scratch.snap = replace(desk.scratch.snap, synonym_pairs=tuple(p for p in tb.SEEDS if p != ("酒店", "hotel")))
    report = desk.rehearse()
    assert (report.state, report.error_code, report.stage) == ("failed", "MISSING_SYNONYM_SEEDS", "database") and report.decisions_closed


@pytest.mark.parametrize("changes, code", [
    ({"views": lambda s: s.views[1:]}, "MISSING_INVENTORY_VIEW"), ({"guards": lambda s: s.guards[1:]}, "AUTHORIZATION_GUARD_MISMATCH"),
    ({"base_tables": lambda s: s.base_tables[1:]}, "MISSING_INVENTORY_TABLE"), ({"memory_export_versions": {"chat.fact": 5}}, "HANDFILE_VERSION_REGRESSION"),
])
def test_a_copy_without_its_guards_stops_and_is_closed(desk, changes, code):
    desk.backup()
    spoil_snapshot(**changes)(desk.scratch)
    report = desk.rehearse()
    assert (report.state, report.error_code, report.decisions_closed) == ("failed", code, True) and "upload" not in desk.scratch.calls
    quarantined(desk, report)


@pytest.mark.parametrize("desk", [35], indirect=True)
def test_an_older_copy_needs_its_guards_after_the_migration(desk):
    desk.backup()
    migrate = desk.scratch.migrate
    desk.scratch.migrate = lambda: (migrate(), spoil_snapshot(guards=lambda s: s.guards[1:])(desk.scratch))[0]
    report = desk.rehearse()
    assert (report.state, report.error_code, report.decisions_closed) == ("failed", "AUTHORIZATION_GUARD_MISMATCH", True)
    assert report.migrations_applied == (36,) and "upload" not in desk.scratch.calls


def test_what_manifest_and_dump_both_forgot_shows_only_in_the_expectations(desk):
    forgotten = desk.snapshot.blobs[0]
    desk.snapshot = replace(desk.snapshot, blobs=desk.snapshot.blobs[1:])
    desk.scratch = Scratch(desk)
    desk.backup()
    report = desk.rehearse()
    assert found(report) == {("EXPECTED_FILE_MISMATCH", f"archive/{blob_key(forgotten.sha256)}")}


def test_files_are_read_again_at_the_end(desk):
    desk.backup()
    blob = desk.target / "archive" / blob_key(desk.snapshot.blobs[0].sha256)
    def tamper():
        tb._flip_single_byte(blob)
        (desk.target / "archive/tmp/left").write_bytes(b"x")
        (desk.target / "handfiles/habits.md").unlink()
        (desk.target / "handfiles/habits.md").symlink_to(blob)
    desk.scratch.before["rebuild"] = tamper
    rel = str(blob.relative_to(desk.target))
    assert found(desk.rehearse()) == {(code, place) for code, whole in (("RESTORED_FILE_MISMATCH", "files"), ("EXPECTED_FILE_MISMATCH", "expectations.files"))
                                      for place in (rel, "handfiles/habits.md", whole)}


def test_anything_the_rehearsal_itself_left_in_the_ledger_is_noticed(desk):
    desk.backup()
    desk.scratch.before["search"] = lambda: spoil_snapshot(ledger_record_count=96)(desk.scratch)
    assert found(desk.rehearse()) == {("CONSISTENT_POINT_MISMATCH", "consistent_point.ledger_record_count")}


# ───────────── Refusals: Nothing Is Written ─────────────

def refused(desk: Desk, report: rehearsal.RehearsalReport, code: str) -> None:
    assert (report.state, report.error_code) == ("failed", code), report
    assert not set(desk.scratch.calls) - {"require_blank"} and report.compared is None and report.quarantined


def test_only_an_empty_folder_of_its_own_is_accepted(desk):
    desk.backup()
    root, before = desk.root, tb._tree(desk.root, folders=True)
    def make(name: str, *parts: str):
        (root / name).mkdir(parents=True)
        for part in parts:
            (root / name / part).write_bytes(b"")
        return root / name
    (root / "link").symlink_to(desk.target)
    inside_backup, inside_archive, inside_repo = make("explicit_destination/new"), make("archive/new"), make("repo/new")
    for target, code in (
        (None, "IMPLICIT_DESTINATION_FORBIDDEN"), ("  ", "IMPLICIT_DESTINATION_FORBIDDEN"), ("target", "INVALID_DESTINATION_PATH"), (root / "absent", "DESTINATION_UNAVAILABLE"),
        (make("busy", ".DS_Store"), "TARGET_NOT_EMPTY"), (make("claimed", ".lock"), "TARGET_NOT_EMPTY"), (root / "link", "TARGET_LINKED"), (root / "busy/../target", "TARGET_LINKED"),
        (inside_backup, "TARGET_OVERLAP"), (inside_archive, "SOURCE_DESTINATION_OVERLAP"), (inside_repo, "REPO_DESTINATION_FORBIDDEN"),
        (desk.dest, "TARGET_OVERLAP"), (desk.fx.archive_dir, "SOURCE_DESTINATION_OVERLAP"), (make("Dropbox/x"), "CLOUD_SYNC_DESTINATION_FORBIDDEN"), (root / "busy/.DS_Store", "DESTINATION_UNAVAILABLE"),
    ):
        refused(desk, desk.rehearse(target_dir=target), code)
    after = tb._tree(root, folders=True)
    assert {k: after[k] for k in before} == before and not list(desk.target.iterdir()) and not list(inside_backup.iterdir())


def test_target_and_backup_never_hold_each_other_whatever_they_are_called(desk):
    medium = desk.root / "medium caf\u00e9"
    source, beside = medium / "backups", medium / "backups 2"
    for folder in (source, beside):
        folder.mkdir(parents=True)
    desk.backup(destination=source)
    (source / "new").mkdir()
    names = [name for name, same in desk.fx._spellings(medium) if same]
    before = tb._tree(desk.root, folders=True)
    for name in names:
        for target in (medium, source, source / "new"):
            refused(desk, desk.rehearse(destination=name / "backups", target_dir=target), "TARGET_OVERLAP")
        refused(desk, desk.rehearse(destination=source, target_dir=name / "backups/new"), "TARGET_LINKED" if name.is_symlink() else "TARGET_OVERLAP")
    assert desk.scratch.calls == [] and tb._tree(desk.root, folders=True) == before
    # Control: a folder beside the backup, whose name only begins alike. The backup itself may be named by a link.
    link, = (name for name in names if name.is_symlink())
    assert desk.rehearse(destination=link / "backups", target_dir=beside).state == "matched"


def test_every_live_path_is_kept_apart_from_the_target_by_any_name(desk):
    """Also one that is not there yet, because it would come to lie in the restored copy."""
    desk.backup()
    held, alias, target_alias = desk.root / "held", desk.root / "alias", desk.root / "target alias"
    (held / "new").mkdir(parents=True)
    alias.symlink_to(held)
    target_alias.symlink_to(desk.target)
    before = tb._tree(desk.root, folders=True)
    for field in ("blob_dir", "secretary_dir", "errand_dir"):
        for configured, target in ((alias, held), (alias, held / "new"), (target_alias / "not there", desk.target)):
            refused(desk, desk.rehearse(live=replace(desk.sources, **{field: configured}), target_dir=target), "SOURCE_DESTINATION_OVERLAP")
    hand = {**desk.sources.handfiles, "checklist": target_alias / "not there.md"}
    refused(desk, desk.rehearse(live=replace(desk.sources, handfiles=hand)), "SOURCE_DESTINATION_OVERLAP")
    assert desk.scratch.calls == [] and tb._tree(desk.root, folders=True) == before
    # Control: live folders that lie elsewhere, there or not.
    assert desk.rehearse(live=replace(desk.sources, secretary_dir=alias, errand_dir=desk.root / "not there")).state == "matched"


def test_an_occupied_database_or_an_unfit_volume_refuses_before_anything_is_written(desk, monkeypatch):
    desk.backup()
    desk.scratch.before["require_blank"] = lambda: _fail("TARGET_DATABASE_OCCUPIED", "synthetic")
    refused(desk, desk.rehearse(), "TARGET_DATABASE_OCCUPIED")
    del desk.scratch.before["require_blank"]
    open_target = lambda p: backup.VolumeEncryptionStatus(p != desk.target, "synthetic")      # noqa: E731
    refused(desk, desk.rehearse(protection=backup.ProtectionConfig(volume_probe=open_target)), "UNPROTECTED_DESTINATION")
    refused(desk, desk.rehearse(protection=backup.ProtectionConfig()), "VOLUME_PROTECTION_UNVERIFIED")
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=backup.DEFAULT_MIN_OVERHEAD_BYTES))
    refused(desk, desk.rehearse(), "INSUFFICIENT_SPACE")
    assert not list(desk.target.iterdir())


def test_two_rehearsals_cannot_share_a_folder(desk):
    desk.backup()
    other = Scratch(desk)
    desk.scratch.before["restore"] = lambda: refused_reports.append(desk.rehearse(database=other))
    refused_reports: list = []
    assert desk.rehearse().state == "matched"
    assert [r.error_code for r in refused_reports] == ["TARGET_NOT_EMPTY"] and other.calls == []


def test_a_folder_that_fills_up_during_the_checks_is_left_as_it_is(desk):
    desk.backup()
    desk.scratch.before["require_blank"] = lambda: (desk.target / "theirs").write_bytes(b"x")
    refused(desk, desk.rehearse(), "TARGET_NOT_EMPTY")
    assert {p.name for p in desk.target.iterdir()} == {"theirs", ".lock"}


@contextmanager
def before_the_write(path):
    """Somebody else makes this file after the folder was found empty, before the rehearsal turns to it."""
    write = backup._Media.write
    def raced(media, rel, chunks, **more):
        if str(path) == f"{media.path}/{rel}":
            path.write_bytes(b"theirs")
        return write(media, rel, chunks, **more)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backup._Media, "write", raced)
        yield


@pytest.mark.parametrize("moment", [before_the_write, tb.arriving])
@pytest.mark.parametrize("name", ["handfiles/habits.md", rehearsal.REPORT])
def test_a_name_that_somebody_takes_in_the_empty_folder_stays_theirs(desk, name, moment):
    """The folder was empty when it was checked. That does not make what lies there later the rehearsal's own, however late it came."""
    desk.backup()
    theirs = desk.target / name
    with moment(theirs):
        report = desk.rehearse()
    refused(desk, report, "UNSAFE_DESTINATION_ENTRY")       # the database was not touched
    assert theirs.read_bytes() == b"theirs" and not report.decisions_closed and rehearsal.NOT_CLOSED not in report.notices
    assert not list(desk.target.rglob(".tmp-*"))
    if name == rehearsal.REPORT:
        assert {p.name for p in desk.target.iterdir()} == {rehearsal.REPORT, ".lock"}
    else:
        quarantined(desk, report)


@pytest.mark.parametrize("moment", [before_the_write, tb.arriving])
def test_a_result_whose_name_somebody_took_is_no_result(desk, moment):
    desk.backup()
    theirs = desk.target / rehearsal.RESULT
    with moment(theirs):
        report = desk.rehearse()
    left_open(report)
    assert report.error_code == "UNSAFE_DESTINATION_ENTRY" and theirs.read_bytes() == b"theirs" and desk.scratch.calls.count("shut") == 1
    assert rehearsal.UNCONFIRMED in report.notices
    cut_off(desk.target)


@pytest.mark.parametrize("call", ["unlink", "sync"])
def test_a_result_that_is_there_but_was_never_confirmed_is_called_doubtful_on_both_sides(desk, monkeypatch, call):
    """The disk fails after the result got its name: whole, but nobody knows whether it stays. It is neither rewritten nor taken back."""
    desk.backup()
    result, real = desk.target / rehearsal.RESULT, getattr(backup._Media, call)
    def lost(media, rel):
        if media.path == desk.target and result.exists():
            raise OSError(errno.EIO, "synthetic")
        return real(media, rel)
    monkeypatch.setattr(backup._Media, call, lost)
    report = desk.rehearse()
    left_open(report)
    assert report.error_code == "DESTINATION_UNAVAILABLE" and report.quarantined and desk.scratch.calls.count("shut") == 1
    assert rehearsal.UNCONFIRMED in report.notices and rehearsal.UNCONFIRMED in rehearsal.format_report(report)
    kept = json.loads(result.read_text("utf-8"))
    assert (kept["state"], kept["decisions_closed"], kept["quarantined"]) == ("matched", True, True) and rehearsal.ALONE in kept["notices"]
    cut_off(desk.target)


@pytest.mark.parametrize("change", [lambda p: p.write_bytes(b"theirs"), lambda p: (p.unlink(), p.write_bytes(b"theirs"))], ids=["written over", "another file"])
def test_the_first_report_is_never_written_again(desk, change):
    """Whatever becomes of it during the run, the result does not go there."""
    desk.backup()
    first = desk.target / rehearsal.REPORT
    desk.scratch.before["search"] = lambda: change(first)
    report = desk.rehearse()
    assert report.state == "matched" and first.read_bytes() == b"theirs"
    quarantined(desk, report)


def test_a_target_without_links_is_refused_before_the_database_is_touched(desk, monkeypatch):
    desk.backup()
    def link(*_, **__):
        raise OSError(errno.ENOTSUP, "synthetic")
    monkeypatch.setattr(os, "link", link)
    refused(desk, desk.rehearse(), "UNSUPPORTED_DESTINATION")
    assert {p.name for p in desk.target.iterdir()} == {".lock"}


@pytest.mark.parametrize("damage, code", [
    (lambda run, dest: tb._flip_single_byte(run / backup.DB_RELPATH), "ARTIFACT_CORRUPTED"),
    (lambda run, dest: (run / "payload/handfiles/habits.md").unlink(), "ARTIFACT_MISSING"),
    (lambda run, dest: (run / "payload/extra").write_bytes(b"x"), "L1_STRAY_PAYLOAD_FILES"),
    (lambda run, dest: (run / "manifest.json").write_bytes(b"{"), "MANIFEST_CORRUPTED"),
    (lambda run, dest: (run / "state.json").unlink(), "STATE_MISSING"),
    (lambda run, dest: ((dest / "failed").mkdir(), run.rename(dest / "failed/bk-a")), "INVALID_BACKUP_STATE"),
    (lambda run, dest: ((dest / "writing").mkdir(exist_ok=True), run.rename(dest / "writing/bk-a")), "INVALID_BACKUP_STATE"),
    (lambda run, dest: (dest / "current.json").unlink(), "NO_VERIFIED_BACKUP"),
    (lambda run, dest: (dest / "publish.json").write_bytes(b"{}"), "PUBLICATION_AMBIGUOUS"),
    # The payload is whole in all of these. Only the report that the backup was published with is not the one state.json records.
    (lambda run, dest: (run / "verify_report.json").rename(dest.parent / "aside.json"), "VERIFY_REPORT_MISSING"),
    (lambda run, dest: tb._flip_single_byte(run / "verify_report.json"), "BACKUP_IDENTITY_MISMATCH"),
    (lambda run, dest: (run / "verify_report.json").symlink_to((run / "verify_report.json").rename(dest.parent / "aside.json")), "BACKUP_IDENTITY_MISMATCH"),
    (lambda run, dest: (run / "state.json").write_text((run / "state.json").read_text("utf-8").replace("verify_report_sha256", "other"), "utf-8"), "BACKUP_IDENTITY_MISMATCH"),
])
def test_a_backup_that_is_not_proven_is_never_restored(desk, damage, code):
    desk.backup()
    damage(desk.dest / "verified/bk-a", desk.dest)
    before = tb._tree(desk.dest, folders=True)
    refused(desk, desk.rehearse(), code)
    if code != "NO_VERIFIED_BACKUP":       # naming the backup gets around the missing head, and around nothing else
        refused(desk, desk.rehearse(backup_id="bk-a"), code)
    assert desk.scratch.calls == [] and not list(desk.target.iterdir()) and tb._tree(desk.dest, folders=True) == before


def test_a_backup_that_changes_after_its_verification_is_not_restored(desk):
    desk.backup()
    desk.scratch.before["require_blank"] = lambda: tb._flip_single_byte(desk.dest / "verified/bk-a" / backup.DB_RELPATH)
    report = desk.rehearse()
    assert (report.error_code, report.stage, desk.scratch.calls) == ("BACKUP_CHANGED", "files", ["require_blank"])
    quarantined(desk, report)


@pytest.mark.parametrize("backup_id", [None, "bk-a"], ids=["current", "named"])
def test_the_manifest_that_was_verified_is_the_one_that_is_used(desk, monkeypatch, backup_id):
    """Whatever stands in its place afterwards was not verified, so nothing of it may get into the result."""
    desk.backup()
    manifest, verify = desk.dest / "verified/bk-a/manifest.json", backup._verify_target
    doc = json.loads(manifest.read_text("utf-8"))
    proven, later = doc["consistent_point"]["snapshot_at_utc"], "2028-07-06T04:32:11Z"
    doc["consistent_point"]["snapshot_at_utc"] = later
    def then_changed(*args, **more):
        checked = verify(*args, **more)
        manifest.write_text(json.dumps(doc), "utf-8")
        return checked
    monkeypatch.setattr(backup, "_verify_target", then_changed)
    report = desk.rehearse(backup_id=backup_id)
    assert (report.state, report.mismatches, report.snapshot_at_utc) == ("matched", (), proven), report
    assert later in manifest.read_text("utf-8") and later not in json.dumps(report.to_dict())
    quarantined(desk, report)

    monkeypatch.setattr(backup, "_verify_target", verify)       # and the next run finds the change
    desk.scratch, other = Scratch(desk), desk.root / "target_2"
    other.mkdir()
    refused(desk, desk.rehearse(backup_id=backup_id, target_dir=other), "MANIFEST_CORRUPTED")


# ───────────── Expectations ─────────────

def drop(*path):
    def change(doc: dict) -> None:
        at = doc
        for key in path[:-1]:
            at = at[key]
        del at[path[-1]]
    return change


def put(value, *path):
    def change(doc: dict) -> None:
        at = doc
        for key in path[:-1]:
            at = at[key]
        at[path[-1]] = value
    return change


@pytest.mark.parametrize("change, code", [
    *((drop(section), "EXPECTATIONS_INVALID") for section in sorted(rehearsal._SECTIONS)),
    (put(1, "more"), "EXPECTATIONS_INVALID"), (put(2, "rehearsal_expectations"), "EXPECTATIONS_INVALID"), (put(True, "rehearsal_expectations"), "EXPECTATIONS_INVALID"),
    (put("0" * 64, "files", "archive/../x"), "EXPECTATIONS_INVALID"), (put("0" * 64, "files", "db/snapshot.pgdump"), "EXPECTATIONS_INVALID"), (put("x", "files", "handfiles/habits.md"), "EXPECTATIONS_INVALID"),
    (put([], "files"), "EXPECTATIONS_INVALID"), (put([], "records", 0, "versions"), "EXPECTATIONS_INVALID"), (put("7", "records", 0, "versions", 0, "seq"), "EXPECTATIONS_INVALID"),
    (put("trip", "records", 1, "ext_id"), "EXPECTATIONS_INVALID"), (put([], "grants", "sources"), "EXPECTATIONS_INVALID"), (put([1], "grants", "devices"), "EXPECTATIONS_INVALID"),
    (drop("uploads", 0, "answer", "status"), "EXPECTATIONS_INVALID"), (put("sometime", "searches", 2, "from"), "EXPECTATIONS_INVALID"), (put(" ", "searches", 0, "q"), "EXPECTATIONS_INVALID"),
    *((put(value, "grants", table, 0, at), "EXPECTATIONS_INVALID") for table, at in (("devices", 1), ("tokens", 3), ("tool_access", 4), ("tool_access", 5)) for value in (0, None)),
    (put(["dev_1"], "grants", "devices", 0), "EXPECTATIONS_INVALID"), (put({}, "searches", 0, "hits"), "EXPECTATIONS_INVALID"), (put("x", "uploads", 0, "batch"), "EXPECTATIONS_INVALID"),
    *((put(value, "uploads", 0, "answer", "new"), "EXPECTATIONS_INVALID") for value in (True, 1.0, -1, "1", None)),
    (drop("uploads", 0, "answer", "same"), "EXPECTATIONS_INVALID"), (put(1, "uploads", 0, "answer", "more"), "EXPECTATIONS_INVALID"), (put("BatchError", "uploads", 0, "answer", "status"), "EXPECTATIONS_INVALID"),
    (put("\ud800", "records", 0, "versions", 0, "payload", "body"), "EXPECTATIONS_INVALID"), (put("\0", "cursors", "mail:CANARY@private.invalid", "uid"), "EXPECTATIONS_INVALID"),
    (put([["a", "b"]], "searches", 0, "hits"), "EXPECTATIONS_INVALID"), (put([{"hits": []}], "searches"), "EXPECTATIONS_INVALID"),
    (put({}, "files"), "EXPECTATIONS_INCOMPLETE"), (drop("records", 0), "EXPECTATIONS_INCOMPLETE"), (put({}, "cursors"), "EXPECTATIONS_INCOMPLETE"), (put([], "uploads"), "EXPECTATIONS_INCOMPLETE"),
    (put(0, "uploads", 0, "answer", "new"), "EXPECTATIONS_INCOMPLETE"), (put(0, "uploads", 0, "answer", "same"), "EXPECTATIONS_INCOMPLETE"),
    (put("duplicate", "uploads", 0, "answer", "status"), "EXPECTATIONS_INCOMPLETE"),
    (drop("searches", 1), "EXPECTATIONS_INCOMPLETE"), (put([], "searches"), "EXPECTATIONS_INCOMPLETE"), (drop("grants", "permissions"), "EXPECTATIONS_INCOMPLETE"), (drop("grants", "tokens"), "EXPECTATIONS_INCOMPLETE"),
])
def test_malformed_or_empty_expectations_are_refused(desk, change, code):
    desk.backup()
    doc = json.loads(json.dumps(desk.expected()))
    change(doc)
    refused(desk, desk.rehearse(expected=doc), code)
    assert not list(desk.target.iterdir())


@pytest.mark.parametrize("raw", [b"x", b"[]", b"\xff", b'{"files": {}, "files": {}}', b'{"rehearsal_expectations": NaN}', b"[" * 100_000])
def test_expectations_that_are_not_one_clear_object_are_refused(desk, raw):
    refused(desk, desk.rehearse(expected=raw), "EXPECTATIONS_INVALID")


def test_a_number_that_is_too_large_to_store_is_refused(desk):
    desk.backup()
    raw = json.dumps(desk.expected()).replace('{"uid": 100}', '{"uid": 1e999}')
    assert "1e999" in raw
    refused(desk, desk.rehearse(expected=raw.encode()), "EXPECTATIONS_INVALID")


@pytest.mark.parametrize("desk", [35], indirect=True)
def test_a_version_without_decisions_has_none_to_expect(desk):
    desk.backup()
    refused(desk, desk.rehearse(expected={**desk.expected(), "grants": {**desk.grants, "permissions": [], "destinations": []}}), "EXPECTATIONS_INCOMPLETE")


@pytest.mark.parametrize("unknown", [min(backup.SUPPORTED_SCHEMA_VERSIONS) - 1, max(backup.SUPPORTED_SCHEMA_VERSIONS) + 1])
def test_a_backup_of_an_unknown_version_is_refused_before_anything_is_written(desk, unknown):
    desk.backup()
    doc = json.loads((desk.dest / "verified/bk-a/manifest.json").read_text("utf-8"))
    point = doc["consistent_point"]
    point.update(schema_version=unknown, applied_migrations=[*(v for v in point["applied_migrations"] if v < unknown), unknown])
    desk.fx._reseal(doc)
    refused(desk, desk.rehearse(), "UNSUPPORTED_SCHEMA_VERSION")
    assert not list(desk.target.iterdir())


# ───────────── History Without a Second Version ─────────────

SAID, FIXED, OTHER = (f"00000000-0000-4000-8000-{n:012x}" for n in (1, 2, 3))
SAID_AT, FIXED_AT = ("mac:manual", "owner.note", SAID), ("mac:manual", "owner.correction", FIXED)
OWN = {SAID_AT: ((21, False, {"text": "CANARY said", "ref": "CANARY label"}),), FIXED_AT: ((22, False, {"text": "CANARY meant", "target": SAID}),)}
HISTORY = "a record with an old and a new version, or a note with its correction"


def owned(desk: Desk, **changes) -> dict:
    """The expectations of a copy that holds a note and its correction, and no record with several versions."""
    desk.versions = {(*NOTE, "erased-2"): ((2, True, {}),), **OWN}
    desk.scratch = Scratch(desk)
    desk.backup()
    return {**desk.expected(), **changes}


@pytest.mark.parametrize("source", ["mac:manual", "iphone:manual"])
def test_a_note_and_its_correction_show_history_where_nothing_has_two_versions(desk, source):
    owned(desk)
    desk.scratch.versions = desk.versions = {(source, *i[1:]) if i in OWN else i: rows for i, rows in desk.versions.items()}
    report = desk.rehearse()
    assert (report.state, report.mismatches, report.error_code, report.compared["records"]) == ("matched", (), None, 3), report
    quarantined(desk, report)


@pytest.mark.parametrize("change", [
    {FIXED_AT: None}, {SAID_AT: None},
    {FIXED_AT: ((22, True, {}),)}, {SAID_AT: ((21, True, {}),)}, {SAID_AT: ((21, True, {"text": "x"}),)},                 # erased, also if the text is still claimed
    {FIXED_AT: ((22, False, {"text": "x", "target": OTHER}),)}, {FIXED_AT: ((22, False, {"text": "x", "target": FIXED}),)},     # names another record, or itself
    {FIXED_AT: ((22, False, {"text": "x"}),)}, {FIXED_AT: ((22, False, {"text": " ", "target": SAID}),)},
    {FIXED_AT: ((22, False, {"text": "x", "target": SAID, "by": "model"}),)}, {SAID_AT: ((21, False, {"text": "x", "url": "x"}),)}, {SAID_AT: ((21, False, {"body": "x"}),)},
    {FIXED_AT: None, ("iphone:manual", *FIXED_AT[1:]): OWN[FIXED_AT]}, {SAID_AT: None, ("iphone:manual", *SAID_AT[1:]): OWN[SAID_AT]},      # each in another source
    {FIXED_AT: None, ("mac:manual", "chat.correction", FIXED): OWN[FIXED_AT]}, {SAID_AT: None, ("mac:manual", "note", SAID): OWN[SAID_AT]},
    {SAID_AT: None, ("mac:manual", "owner.correction", SAID): ((21, False, {"text": "x", "target": OTHER}),)},            # a correction of a correction
    {FIXED_AT: None, ("mac:manual", "owner.correction", "fix"): OWN[FIXED_AT]},
    {i: None for i in OWN} | {("synthetic", *i[1:]): rows for i, rows in OWN.items()},                                 # a pair, of a source that is not taken in
    {SAID_AT: ((23, True, {}), (21, False, {"text": "x"}))},
], ids=str)
def test_only_a_kept_note_and_its_own_correction_show_history(desk, change):
    want = owned(desk)
    rows = {i: versions for i, versions in {**desk.versions, **change}.items() if versions}
    want["records"] = [{"source": i[0], "kind": i[1], "ext_id": i[2], "versions": [{"seq": n, "erased": erased, "payload": body} for n, erased, body in versions]}
                       for i, versions in rows.items()]
    report = desk.rehearse(expected=want)
    refused(desk, report, "EXPECTATIONS_INCOMPLETE")
    assert report.error_details["missing"] == [HISTORY] and not list(desk.target.iterdir())


@pytest.mark.parametrize("devices", [{FIXED_AT: {"dev_2"}}, {SAID_AT: {"dev_2"}}, {SAID_AT: {"dev_1", "dev_2"}, FIXED_AT: {"dev_1", "dev_2"}}])
def test_the_restored_rows_say_whether_one_device_wrote_both(desk, devices):
    """Nothing in the expectations claims it, so nothing there can make it so."""
    want = owned(desk)
    desk.scratch.devices = devices
    report = desk.rehearse(expected=want)
    assert found(report) == {("CORRECTION_DEVICE_MISMATCH", "expectations.records[2]")} and report.state == "mismatched" and report.decisions_closed, report
    quarantined(desk, report)


@pytest.mark.parametrize("at, body", [(SAID_AT, {"text": "CANARY meant"}), (FIXED_AT, {"text": "CANARY meant", "target": OTHER})])
def test_a_note_or_a_correction_that_came_back_changed_is_a_difference(desk, at, body):
    want = owned(desk)
    desk.scratch.versions[at] = ((desk.versions[at][0][0], False, body),)
    assert found(desk.rehearse(expected=want)) == {("RECORD_VERSION_MISMATCH", f"expectations.records[{list(desk.versions).index(at)}].versions[0]")}


def test_a_copy_with_old_versions_still_needs_one_of_them(desk):
    """The pair stands in only where there is nothing else to show. Whether there is, the restored copy says."""
    want = owned(desk)
    desk.scratch.versions[TRIP] = ((7, False, {"body": NEW}), (3, False, {"body": OLD}))
    report = desk.rehearse(expected=want)
    assert found(report) == {("EXPECTATIONS_INCOMPLETE", "expectations.records")} and report.state == "mismatched" and report.decisions_closed, report
    quarantined(desk, report)


# ───────────── Interrupted Runs ─────────────

@pytest.mark.parametrize("at", ["restore", "snapshot", "migrate", "observe", "upload", "rebuild", "search"])
@pytest.mark.parametrize("error", [RuntimeError("CANARY"), KeyboardInterrupt()])
def test_a_run_that_breaks_off_closes_what_it_restored(desk, at, error):
    desk.backup()
    def stop():
        raise error
    desk.scratch.before[at] = stop
    report = desk.rehearse()
    assert (report.state, report.error_code) == ("failed", "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "BACKUP_INTERNAL_ERROR")
    assert desk.scratch.calls.count("shut") == (0 if at == "restore" else 1) and report.decisions_closed is (at != "restore")
    assert rehearsal.NOT_CLOSED not in report.notices
    quarantined(desk, report)
    refused_again = desk.rehearse(database=Scratch(desk))
    assert refused_again.error_code == "TARGET_NOT_EMPTY"


def left_open(report: rehearsal.RehearsalReport) -> None:
    assert (report.state, report.decisions_closed) == ("failed", False) and rehearsal.NOT_CLOSED in report.notices, report


@pytest.mark.parametrize("error", [RuntimeError(GOOD), KeyboardInterrupt(), backup.BackupFailure("DB_RESTORE_FAILED", "pg_restore stopped.")])
@pytest.mark.parametrize("committed", [True, False])
def test_a_restore_that_fails_is_only_harmless_if_the_database_is_shown_to_be_blank(desk, error, committed):
    """It can fail after its commit. Then, or if nobody can tell, nothing more is written there and nothing is claimed."""
    desk.backup()
    def restore(dump):
        desk.scratch.filled = committed
        if not committed:       # and the connection is gone, too
            desk.scratch.before["require_blank"] = lambda: (_ for _ in ()).throw(RuntimeError(GOOD))
        raise error
    desk.scratch.restore = restore
    report = desk.rehearse()
    left_open(report)
    assert report.stage == "database" and desk.scratch.calls == ["require_blank", "require_blank"]
    quarantined(desk, report)


def test_a_second_interruption_while_closing_claims_nothing(desk):
    desk.backup()
    def stop():
        raise KeyboardInterrupt
    desk.scratch.before.update(observe=stop, shut=stop)
    report = desk.rehearse()
    left_open(report)
    cut_off(desk.target)


def cut_off(folder) -> None:
    """What stays on disk of a run that could not write its result: it expects the worst."""
    kept = json.loads((folder / rehearsal.REPORT).read_text("utf-8"))
    assert (kept["state"], kept["decisions_closed"], kept["quarantined"]) == ("restoring", False, True)
    assert {rehearsal.QUARANTINE, rehearsal.BEGUN, rehearsal.NOT_CLOSED} <= set(kept["notices"])


def test_a_database_that_could_not_be_closed_is_said_to_be_open(desk):
    desk.backup()
    def stop():
        raise RuntimeError
    desk.scratch.before["shut"] = stop
    report = desk.rehearse()
    assert (report.state, report.stage, report.decisions_closed) == ("failed", "close", False) and rehearsal.NOT_CLOSED in report.notices and "rebuild" not in desk.scratch.calls

    shutil.rmtree(desk.target)
    desk.target.mkdir()
    desk.scratch = Scratch(desk)
    desk.scratch.shut = lambda: 1
    report = desk.rehearse()
    assert ("DECISIONS_STILL_OPEN", "table:permissions") in found(report) and not report.decisions_closed and rehearsal.NOT_CLOSED in report.notices


def test_a_result_that_cannot_be_kept_is_no_result(desk):
    desk.backup()
    desk.scratch.before["search"] = lambda: (desk.target.rename(desk.root / "moved"), desk.target.mkdir())
    report = desk.rehearse()
    assert desk.scratch.calls.count("shut") == 1 and not list(desk.target.iterdir())
    left_open(report)
    assert rehearsal.UNCONFIRMED in report.notices
    cut_off(desk.root / "moved")


# ───────────── The PostgreSQL Side, as Far as It Goes Without One ─────────────

@pytest.mark.parametrize("dsn, code", [
    (GOOD, None), ("host=/tmp port=5432 user=owner dbname=scratch_db passfile=/x/pass", None), ("postgresql://owner:pw@localhost:5432/scratch_db", None),
    ("", "AMBIGUOUS"), ("dbname=scratch_db", "AMBIGUOUS"), ("postgresql://owner@127.0.0.1/scratch_db", "AMBIGUOUS"), ("postgresql://127.0.0.1:5432/scratch_db", "AMBIGUOUS"),
    ("postgresql://owner@127.0.0.1:5432/", "AMBIGUOUS"), ("service=live", "AMBIGUOUS"), (GOOD + "?hostaddr=203.0.113.1", "AMBIGUOUS"), (GOOD + "?options=-crole%3Dx", "AMBIGUOUS"),
    ("postgresql://owner@127.0.0.1:5432,127.0.0.1:5433/scratch_db", "AMBIGUOUS"), ("host=/tmp,db.example port=5432 user=owner dbname=scratch_db", "AMBIGUOUS"),
    ("host=127.0.0.1 port=5432 user=owner dbname='host=db.example'", "AMBIGUOUS"), ("not a dsn CANARY", "AMBIGUOUS"),
    ("postgresql://owner@db.example:5432/scratch_db", "NOT_LOCAL"), ("postgresql://owner@192.168.1.5:5432/scratch_db", "NOT_LOCAL"),
    (LIVE, "LIVE"), ("postgresql://owner@localhost:5433/local_helper", "LIVE"),
])
def test_the_target_database_has_to_be_named_completely_local_and_not_live(monkeypatch, dsn, code):
    for name in rehearsal._REDIRECTS:
        monkeypatch.delenv(name, raising=False)
    if code is None:
        assert "scratch" not in repr(rehearsal.PostgresScratch(dsn, live_dsn=LIVE))
        monkeypatch.setenv("PGHOSTADDR", "203.0.113.1")
        code = "AMBIGUOUS"
    with pytest.raises(backup.BackupFailure) as failure:
        rehearsal.PostgresScratch(dsn, live_dsn=LIVE)
    assert failure.value.code == f"TARGET_DATABASE_{code}" and "CANARY" not in json.dumps([failure.value.summary, failure.value.details])


def test_a_live_dsn_without_a_database_means_the_one_of_its_user():
    with pytest.raises(backup.BackupFailure, match="live database"):
        rehearsal.PostgresScratch("postgresql://x@127.0.0.1:5432/owner", live_dsn="postgresql://owner@127.0.0.1:5432")


BLANK = {"objects": 0, "others": 0, "too_strong": False, "owned": True, "open_to_all": False, "vector": True, "markable": True, "text": None, "nspname": "extensions"}


class Answers:
    """A connection that gives one row to every statement. Only a comment on the schema public changes it, once that is committed."""

    def __init__(self, row):
        self.row, self.new, self.ran, self.closed = row, {}, [], False

    def execute(self, statement, *_):
        self.ran.append(statement)
        if isinstance(statement, sql.Composed):
            assert statement.as_string(None).startswith("COMMENT ON SCHEMA public IS ")
            self.new = {"text": next(x._obj for x in statement if isinstance(x, sql.Literal))}
        return self

    def commit(self):
        self.row.update(self.new)
        self.new = {}

    def rollback(self):
        self.new = {}

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def fetchone(self):
        return self.row

    def __iter__(self):
        return iter([self.row])


def scratch_with(monkeypatch, row) -> rehearsal.PostgresScratch:
    """All its connections give the same row: a blank database, apart from what row says. It is changed in place."""
    scratch = rehearsal.PostgresScratch(GOOD, live_dsn=LIVE)
    for name, value in BLANK.items():
        row.setdefault(name, value)
    monkeypatch.setattr(rehearsal.time, "sleep", lambda _: None)
    @contextmanager
    def connection():
        yield Answers(row)
    monkeypatch.setattr(scratch, "_open", connection)
    return scratch


@pytest.mark.parametrize("found_there, code", [
    ({}, None), ({"objects": 1}, "OCCUPIED"), ({"others": 1}, "IN_USE"), ({"too_strong": True}, "NOT_ISOLATED"), ({"owned": False}, "NOT_ISOLATED"),
    ({"open_to_all": True}, "NOT_ISOLATED"), ({"vector": False}, "NOT_PREPARED"),
])
def test_only_a_blank_isolated_database_is_accepted(monkeypatch, found_there, code):
    scratch = scratch_with(monkeypatch, {"objects": 0, "others": 0, "too_strong": False, "owned": True, "open_to_all": False, "vector": True, **found_there})
    if code is None:
        return scratch.require_blank()
    if code == "NOT_PREPARED":
        scratch.require_blank(needs_vector=False)  # 新库转储在没有扩展的空目标也能恢复
    with pytest.raises(backup.BackupFailure) as failure:
        scratch.require_blank()
    assert failure.value.code == f"TARGET_DATABASE_{code}"


def test_the_dump_is_restored_in_one_transaction_and_only_there(monkeypatch, tmp_path):
    ran = []
    toc = b"; Archive\n7; 2615 16390 SCHEMA - extensions owner\n8; 2615 16391 SCHEMA - public_visible owner\n9; 1259 16400 TABLE public records owner\n"
    def run(command, *, env, input=None, **_):
        ran.append((command, env, input))
        return SimpleNamespace(returncode=codes.pop(0), stdout=toc if "--list" in command else None)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name: f"/synthetic/{name}")
    monkeypatch.setenv("PGDATABASE", "local_helper")
    scratch, dump = scratch_with(monkeypatch, {"nspname": "extensions"}), tmp_path / "x.pgdump"
    codes = [0, 0]
    scratch.restore(dump)
    command, env, wanted = ran[1]
    assert {"--single-transaction", "--exit-on-error", "--no-owner", "--no-acl", "--dbname=scratch_db"} <= set(command) and command[-1] == str(dump)
    assert "--no-comments" in command       # a comment of the dump would replace the mark
    assert {k: v for k, v in env.items() if k.startswith("PG")} == {"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "owner"}
    assert b"extensions" not in wanted and b"public_visible" in wanted and b"records" in wanted
    for codes, calls in (([0, 1], 2), ([1], 1)):
        ran.clear()
        with pytest.raises(backup.BackupFailure) as failure:
            scratch.restore(dump)
        assert failure.value.code == "DB_RESTORE_FAILED" and len(ran) == calls
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(backup.BackupFailure) as failure:
        scratch.restore(dump)
    assert failure.value.code == "DB_RESTORE_TOOL_UNAVAILABLE"


# ───────────── The Mark of a Quarantined Database ─────────────

@pytest.mark.parametrize("text, mark", [
    (None, None), ("", None), ("standard public schema", None), (COLD, COLD), (f"kept\n{COLD}", COLD), (f"{COLD}\nadded later", COLD),
    (REHEARSAL, REHEARSAL), (f"kept\n{REHEARSAL}", REHEARSAL), (f"{REHEARSAL}\nadded later", REHEARSAL), (f"{REHEARSAL}\n{COLD}", REHEARSAL), (f"{COLD}\n{REHEARSAL}", REHEARSAL),
    (f"{COLD} ", REHEARSAL), (COLD.upper(), REHEARSAL), ("local-helper quarantine: lifted", REHEARSAL), (f"see {COLD}", REHEARSAL),
])
def test_only_the_exact_mark_allows_reconciling_and_a_doubtful_one_allows_nothing(text, mark):
    assert db.quarantine(Answers({"text": text})) == mark


def restoring(monkeypatch, row, returncode=1) -> tuple[rehearsal.PostgresScratch, list]:
    """A target, and the comment on it at each start of pg_restore."""
    ran = []
    monkeypatch.setattr(shutil, "which", lambda name: f"/synthetic/{name}")
    scratch = scratch_with(monkeypatch, row)
    monkeypatch.setattr(subprocess, "run", lambda command, **_: ran.append(row["text"]) or SimpleNamespace(returncode=0 if "--list" in command else returncode, stdout=b""))
    return scratch, ran


@pytest.mark.parametrize("before, marked", [(None, REHEARSAL), ("", REHEARSAL), ("it's \\ 'theirs'", f"it's \\ 'theirs'\n{REHEARSAL}"), (f"kept\n{REHEARSAL}", f"kept\n{REHEARSAL}")])
def test_the_target_is_marked_before_the_restore_and_stays_so_whatever_comes_of_it(monkeypatch, tmp_path, before, marked):
    row = {"text": before}
    scratch, ran = restoring(monkeypatch, row)
    for _ in range(2):       # it can be tried again, and is not marked twice
        with pytest.raises(backup.BackupFailure, match="pg_restore"):
            scratch.restore(tmp_path / "x")
    assert ran == [marked] * 4 and row["text"] == marked


@pytest.mark.parametrize("row, code", [
    ({"text": COLD}, "RESERVED"), ({"text": f"kept\n{COLD}"}, "RESERVED"), ({"text": COLD, "objects": 1}, "RESERVED"), ({"objects": 1}, "OCCUPIED"), ({"others": 1}, "IN_USE"),
    ({"markable": False}, "NOT_PREPARED"), ({"markable": None}, "NOT_PREPARED"),
])
def test_a_target_that_is_not_for_a_rehearsal_is_neither_marked_nor_filled(monkeypatch, tmp_path, row, code):
    scratch, ran = restoring(monkeypatch, row)
    before = dict(row)
    for refuse in (lambda: scratch.require_blank(needs_vector=False), lambda: scratch.restore(tmp_path / "x")):
        with pytest.raises(backup.BackupFailure) as failure:
            refuse()
        assert failure.value.code == f"TARGET_DATABASE_{code}" and row == before and not ran


def test_nothing_is_restored_beside_somebody_who_connected_before_the_mark(monkeypatch, tmp_path):
    row = {}
    scratch, ran = restoring(monkeypatch, row, returncode=0)
    mark = rehearsal.mark_rehearsal
    monkeypatch.setattr(rehearsal, "mark_rehearsal", lambda conn: (mark(conn), row.update(others=1)))
    with pytest.raises(backup.BackupFailure) as failure:
        scratch.restore(tmp_path / "x")
    assert failure.value.code == "TARGET_DATABASE_IN_USE" and row["text"] == REHEARSAL and not ran
    monkeypatch.setattr(rehearsal.time, "sleep", lambda _: row.update(others=0))       # one that is only slow to go is waited for
    scratch.restore(tmp_path / "x")
    assert len(ran) == 2


class Opened(Exception):
    """The guard let somebody in."""


@pytest.fixture()
def marked(monkeypatch):
    """The configured database with this comment. What gets past the guard ends in Opened. Gives the list of its connections."""
    def start(text: str | None) -> list[Answers]:
        conns = []
        def opened(*_, **__):
            raise Opened
        monkeypatch.setenv("LOCAL_HELPER_DSN", LIVE)
        monkeypatch.setattr(psycopg, "connect", lambda *_, **__: conns.append(Answers({"text": text, "version": 0, 0: True})) or conns[-1])
        monkeypatch.setattr(db, "ConnectionPool", opened)
        monkeypatch.setattr(db, "_scripts", opened)
        return conns
    return start


ISSUES = [["token", "--name", "x", "--platform", "macos"], ["permission", "allow", "mac:manual", "collect"], ["permission", "allow", "mac:manual", "access", "dev_1"],
          ["retention", "--device", "dev_1"], ["secretary", "pair"], ["secretary", "devices"], ["secretary", "revoke", "dev_1"], ["secretary", "reset-keys"]]
CLOSES = [["migrate"], ["revoke", "dev_1"], ["permission", "list"], ["permission", "deny", "mac:manual", "collect"], ["permission", "revoke", "mac:manual", "collect"],
          ["erase", "rules"], ["erase", "recover", "--execute"], ["erase", "range", "--from", "2025-12-01", "--to", "2025-12-02", "--execute"]]


@pytest.mark.parametrize("text, allowed", [(None, ISSUES + CLOSES), (COLD, CLOSES), (REHEARSAL, []), (f"{COLD}\n{REHEARSAL}", [])], ids=["unmarked", "cold", "rehearsal", "both"])
def test_a_quarantined_database_opens_for_no_command_that_could_expose_it(marked, capsys, text, allowed):
    for argv in ISSUES + CLOSES:
        conns = marked(text)
        if argv in allowed:
            with pytest.raises(Opened):
                cli.main(argv)
            continue
        assert cli.main(argv) == 1, argv
        out, err = capsys.readouterr()
        assert not out and len(err.splitlines()) == 1 and "什么都没动" in err
        assert [c.ran for c in conns] == [[db._COMMENT]] and conns[0].closed, argv       # it was asked for the mark, and nothing else


@pytest.mark.parametrize("text", [COLD, REHEARSAL])
def test_neither_service_starts_on_a_quarantined_database(marked, tmp_path, text):
    connections = marked(text)
    with pytest.raises(Quarantined):
        api.create_app(Settings(dsn=LIVE, blob_dir=str(tmp_path)))
    sent = []
    async def receive():
        return {"type": "lifespan.startup"}
    async def send(message):
        sent.append(message["type"])
    entrance = server.Entrance(Settings(dsn=LIVE, secretary_dir=str(tmp_path / "secretary"), pair_socket=str(tmp_path / "pair.sock")))
    asyncio.run(entrance({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.failed"] and not (tmp_path / "secretary").exists() and not (tmp_path / "pair.sock").exists()
    assert all(conn.closed for conn in connections)


@pytest.mark.parametrize("cold", [False, True])
def test_every_later_connection_of_a_pool_is_asked_too(monkeypatch, cold):
    """The database was not up yet, or another one took its name while the service was running."""
    pools = []
    def down(*_, **__):
        raise psycopg.OperationalError
    monkeypatch.setattr(psycopg, "connect", down)
    monkeypatch.setattr(db, "ConnectionPool", lambda *_, configure, **__: pools.append(configure) or SimpleNamespace(open=lambda **_: None))
    db.make_pool(LIVE, cold=cold)
    configure, = pools
    for text, let_in in ((None, True), (COLD, cold), (REHEARSAL, False)):
        conn = Answers({"text": text})
        if let_in:
            configure(conn)
        else:
            with pytest.raises(Quarantined):
                configure(conn)
        assert conn.closed is not let_in


@pytest.mark.parametrize("mark, do, was, recorded", [
    (COLD, "revoke", "deny", False), (COLD, "revoke", "allow", True), (COLD, "revoke", "revoke", True), (COLD, "revoke", None, True), (COLD, "deny", "allow", True), (None, "revoke", "deny", True),
])
def test_no_denial_is_withdrawn_before_the_recovery_is_reconciled(monkeypatch, capsys, mark, do, was, recorded):
    """It may overrule an approval that would be in force again."""
    key, done = ("*", "access", "*"), []
    monkeypatch.setattr(authorization, "load", lambda _: authorization.Rules(None, {key: (was, None)} if was else {}))
    monkeypatch.setattr(authorization, "decide", lambda _, *decision: done.append(decision))
    conn = Answers({"text": mark})
    conn.transaction = nullcontext
    args = SimpleNamespace(do=do, source=key[0], activity=key[1], party=key[2])
    if recorded:
        assert cli.permission(args, conn) == 0 and done == [(*key, do, None)]
    else:
        with pytest.raises(ValueError, match="不能撤回一条拒绝"):
            cli.permission(args, conn)
        assert not done and not capsys.readouterr().out


def test_the_rehearsal_itself_upgrades_only_its_own_kind(marked):
    scratch = rehearsal.PostgresScratch(GOOD, live_dsn=LIVE)
    marked(REHEARSAL)
    with pytest.raises(Opened):
        scratch.migrate()
    conns = marked(COLD)
    with pytest.raises(Quarantined):
        scratch.migrate()
    assert [c.ran for c in conns] == [[db._COMMENT]]


# ───────────── The Command ─────────────

def test_the_command_needs_every_target_and_prints_nothing_private(monkeypatch, capsys, tmp_path):
    for missing in ("--destination", "--target-dir", "--target-dsn", "--expectations"):
        given = {"--destination": "/a", "--target-dir": "/b", "--target-dsn": GOOD, "--expectations": "/c"}
        del given[missing]
        with pytest.raises(SystemExit):
            rehearsal.cli_main([x for pair in given.items() for x in pair])
    capsys.readouterr()
    monkeypatch.setenv("LOCAL_HELPER_DSN", LIVE)
    monkeypatch.setattr(backup, "host_volume_probe", lambda: None)
    given = ["rehearse", "--destination", str(tmp_path / "CANARY"), "--target-dir", str(tmp_path / "CANARY_2")]
    assert cli.main([*given, "--target-dsn", GOOD, "--expectations", str(tmp_path / "CANARY_3")]) == 1
    assert cli.main([*given, "--target-dsn", LIVE, "--expectations", os.devnull]) == 1
    assert cli.main([*given, "--target-dsn", GOOD, "--expectations", os.devnull, "--json"]) == 1
    out, err = capsys.readouterr()
    assert [json.loads(line)["error_code"] for line in err.splitlines()] == ["EXPECTATIONS_INVALID", "TARGET_DATABASE_LIVE"]
    assert json.loads(out)["error_code"] == "EXPECTATIONS_INVALID" and "CANARY" not in out + err


def test_the_command_reports_a_match_with_exit_code_0(desk, monkeypatch, capsys, tmp_path):
    desk.backup()
    (tmp_path / "want.json").write_text(json.dumps(desk.expected()), "utf-8")
    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", str(desk.fx.archive_dir))
    monkeypatch.setattr(rehearsal, "PostgresScratch", lambda dsn, live_dsn: desk.scratch)
    run = partial(rehearsal.cli_main, repo_root=desk.fx.repo_root, volume_probe=tb._verified_volume_probe)
    given = ["--destination", str(desk.dest), "--target-dir", str(desk.target), "--target-dsn", GOOD, "--expectations", str(tmp_path / "want.json")]
    assert run(given) == 0 and "MATCHED (quarantined)" in capsys.readouterr().out
    assert run(given) == 1 and "TARGET_NOT_EMPTY" in capsys.readouterr().out
