"""#41: the offline adapter demonstration for Chrome and Apple Notes (evaluation/chronicle/adapter.py). All data is invented.

  offline   reading, identity, unknowns and faults. `Wire` answers Client's requests. It keeps no versions and knows no permissions
  service   versions, repeats, permissions, files and erasure, against the real service and test database (`env` in conftest.py)
  pinned    the same rows through Chronicle 6caefe2, which needs a built checkout in CHRONICLE_DIR

With --noconftest the service tests are skipped, without CHRONICLE_DIR the pinned one is.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from test_apple_notes import (ATTACHMENT_WITHOUT_ID, KINDS, LINKS, NO_ID, NO_KEY, NOT_LISTED, NOTE_WITHOUT_ID, OTHER_KIND, compare_ids_by, rebuild, redeclare,
                              take_id)
from test_sqlite_snapshot import ALIASES, REFUSED, alone, half_written

from collectors import apple_notes
from evaluation.chronicle import adapter
from evaluation.chronicle.adapter import CHROME_STREAM, NOTES_STREAM, IdentityAmbiguityError, sync_apple_notes, sync_chrome
from evaluation.chronicle.browser_fidelity import (
    BASE_MS,
    build_legacy_pre2022_fixture,
    build_primary_chrome_fixture,
    run_chrome_fidelity_evaluation,
)
from evaluation.chronicle.harness import PINNED_COMMIT, build_baseline_smoke_fixture, read_raw_chrome_visits, unix_ms_to_chrome_us
from evaluation.chronicle.notes_fidelity import (
    NOON,
    REPLICA_UNKNOWN_A,
    REPLICA_UNKNOWN_B,
    REPLICA_YOU_MAC,
    _pb_bytes,
    _pb_int,
    _pb_msg,
    _pb_str,
    build_primary_notes_fixture,
    build_schema_drift_fixtures,
    build_wal_probe_fixture,
    encode_note_zdata,
    encode_replica_users,
    read_raw_apple_notes,
    run_apple_notes_fidelity_evaluation,
)
from local_helper import ingest
from local_helper.client import Client, UploadError

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "evaluation" / "chronicle"
DAY, NEXT_DAY, SCAN_MS = "2026-12-09", "2026-12-10", 1_796_810_400_000
CHROME, NOTES, ACCOUNT = "mac:chrome:default", "mac:apple-notes:account-synth-1", "ACCOUNT-SYNTH-1"
OBJ = "ZICCLOUDSYNCINGOBJECT"
SHARED = "NOTE-SHARED-EDITS"            # row 10, with the attachments IMG-DOWNLOADED (30), IMG-CLOUD-MISSING (32) and DRAW-RENDERED (34)
UNREADABLE = {"NOTE-CORRUPT-ZDATA", "NOTE-ZERO-LEN-ZDATA", "NOTE-MISSING-DATA", "NOTE-EMPTY-GZIP-ZDATA", "NOTE-UNREADABLE-NO-DOC"}
JPEG = b"\xff\xd8\xff\xe0CURGEN\xff\xd9"
JPEG_PATH = f"Accounts/{ACCOUNT}/Media/MEDIA-DOWNLOADED/GEN-2/diagram.jpeg"
SECOND_BODY = encode_note_zdata([REPLICA_YOU_MAC], [{"text": "Which one is it?", "replica": 1, "at": NOON}]).hex()


class Wire:
    """Remembers what was accepted, after a check of the format by the service's own parser. A function in `next_batches` answers a batch
    in its place; it is given the normal answer to call or not."""

    def __init__(self) -> None:
        self.cursors, self.records, self.files, self.file_sources = {}, [], {}, {}
        self.next_batches, self.batches, self.denied, self.max_file, self.says_all_held = [], 0, [], 1 << 26, False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, body = request.url.path, request.content
        if path == "/v1/exchange":
            asked = json.loads(body)["sources"]
            return httpx.Response(200, json={"denied": self.denied, "sources": {
                s: {"cursor": self.cursors[s]} if s in self.cursors and not self.denied else None for s in asked}})
        if path == "/v1/blobs/held":
            missing = [] if self.says_all_held else [s for s in json.loads(body)["sha256"] if s not in self.files]
            self.says_all_held = False
            return httpx.Response(200, json={"held": [], "missing": missing})
        if path.startswith("/v1/blobs/"):
            if len(body) > self.max_file:
                return httpx.Response(413, json={"detail": "文件太大"})
            sha = path.rpartition(":")[2]
            self.files[sha], self.file_sources[sha] = body, request.headers["Local-Helper-Source"]
            return httpx.Response(201, json={"status": "stored"})
        self.batches += 1
        answer = self.next_batches.pop(0) if self.next_batches else None
        return answer(lambda: self.accept(body)) if answer else self.accept(body)

    def accept(self, body: bytes) -> httpx.Response:
        try:
            batch = ingest.parse_batch(body, 1 << 26)
        except ingest.BatchError as e:
            return httpx.Response(422, json={"error": "bad_batch", "detail": str(e), "bad": e.bad})
        if missing := sorted({b["sha256"] for r in batch.records for b in r["blobs"]} - self.files.keys()):
            return httpx.Response(409, json={"error": "missing_blobs", "missing": missing})
        self.records += [json.loads(r["raw"]) for r in batch.records]
        self.cursors |= batch.header["cursors"]
        return httpx.Response(200, json={"new": len(batch.records), "same": 0, "refused": 0})


def says(status: int, body: dict):
    return lambda accept: httpx.Response(status, json=body)


def cut(accepted: bool):
    """The connection breaks before or after the service took the batch."""
    def answer(accept):
        if accepted:
            assert accept().status_code == 200
        raise httpx.ConnectError("no answer")
    return answer


class Source:
    """One synthetic store, the client that delivers it and what arrived."""

    def __init__(self, path: Path, client: Client | None = None, source: str = CHROME, **over) -> None:
        self.wire, self.path, self.source, self.over, self.runs = Wire(), path, source, over, 0
        self.client = client or Client(token="tok", http=httpx.Client(base_url="http://offline", transport=httpx.MockTransport(self.wire)))

    def run(self, **over) -> dict:
        self.runs += 1
        if self.path.name == "History":
            return sync_chrome(self.client, self.path, **{"source": self.source, "profile_id": "Default", "db_generation": "g1", "today": DAY} | self.over | over)
        return sync_apple_notes(self.client, self.path, **{"source": self.source, "account_id": ACCOUNT, "today": DAY, "now_ms": SCAN_MS + self.runs} | self.over | over)

    def sql(self, statement: str, *values) -> None:
        db = sqlite3.connect(self.path)
        with db:
            db.execute(statement, values)
        db.close()

    @property
    def mark(self) -> dict:
        return self.wire.cursors[self.source][CHROME_STREAM if self.path.name == "History" else NOTES_STREAM]

    @property
    def current(self) -> dict[str, dict]:
        """The last record that arrived for each id. A deletion stays visible as one."""
        return {r["ext_id"]: r for r in self.wire.records}

    def visit(self, i: int) -> None:
        self.sql("INSERT INTO visits (id, url, visit_time, transition) VALUES (?, 1, ?, 805306368)", i, unix_ms_to_chrome_us(BASE_MS + i * 60_000))


@pytest.fixture
def chrome(tmp_path) -> Source:
    return Source(Path(build_primary_chrome_fixture(tmp_path / "chrome")["history_path"]))


@pytest.fixture
def notes(tmp_path) -> Source:
    return Source(Path(build_primary_notes_fixture(tmp_path / "notes")["note_store_path"]), source=NOTES)


def counts(new: int = 0, same: int = 0, refused: int = 0, stuck: int = 0, lost: int = 0) -> dict:
    return {"new": new, "same": same, "refused": refused, "stuck": stuck, "lost": lost}


def paused(s: Source, match: str, **over) -> None:
    """The run ends with an error, nothing is sent, and only `down` changes in the bookmark."""
    before, sent = {k: v for k, v in s.mark.items() if k != "down"} if s.source in s.wire.cursors else {}, len(s.wire.records)
    with pytest.raises(SystemExit, match=match):
        s.run(**over)
    after = dict(s.mark)
    why = after.pop("down")["why"]
    assert after == before and len(s.wire.records) == sent
    assert not any(word in why for word in ("new source", "another source", "new generation"))


def files_of(record: dict) -> dict[str, dict]:
    return {a["id"]: a for a in record["payload"]["attachments"]}


# ───────────── what is delivered, against the raw readers of #38 to #40 ─────────────

RAW_VISIT = ("visit_id", "url_id", "url", "url_row_missing", "title", "visit_time_chrome_us", "sub_ms_us", "visit_duration_us", "from_visit", "opener_visit",
             "transition", "visit_source")
RAW_NOTE = ("title", "created_apple", "modified_apple", "locked", "pinned", "marked_for_deletion", "has_server_record", "has_server_share", "has_replica_map",
            "folder_id", "folder_title", "folder_owner", "folder_trash", "raw_zdata_bytes")
RAW_FILE = ("id", "uti", "title", "marked_for_deletion", "expected_relative_path", "sha256", "byte_size")


def same_visits(s: Source, prefix: str = "g1") -> None:
    raw = {f"{prefix}:{r['visit_id']}": r for r in read_raw_chrome_visits(s.path)}
    assert s.current.keys() == raw.keys()
    for i, r in raw.items():
        got = s.current[i]
        assert {k: got["payload"][k] for k in RAW_VISIT} == {k: r[k] for k in RAW_VISIT}, i
        assert got["t_event_ms"] == got["t_captured_ms"] == r["unix_ms_floor"]


def same_notes(s: Source) -> None:
    raw = {r["id"]: r for r in read_raw_apple_notes(s.path)["notes"]}
    assert s.current.keys() == raw.keys()
    for i, r in raw.items():
        got, body = s.current[i]["payload"], dict(r["raw_body_analysis"])
        assert {k: got[k] for k in RAW_NOTE} == {k: r[k] for k in RAW_NOTE}, i
        assert got["body"] == body.pop("live_text") and {k: got[k] for k in body} == body, i
        by_id = sorted(r["raw_attachments"], key=lambda a: a["id"])         # the raw reader has them by row, which says nothing
        assert [{k: a[k] for k in RAW_FILE} for a in got["attachments"]] == [{k: a[k] for k in RAW_FILE} for a in by_id], i


def test_visits_keep_every_raw_field_and_are_repeated_exactly(chrome, tmp_path):
    (chrome.path.parent / "Preferences").chmod(0)                          # not needed, so not opened
    assert chrome.run(page_size=5) == counts(new=19)
    same_visits(chrome)
    labels = {i: r["payload"]["visit_source_label"] for i, r in chrome.current.items()}
    assert (labels["g1:1"], labels["g1:4"], labels["g1:12"], labels["g1:18"], labels["g1:19"]) == ("local", "local", "synced", "extension", "imported_safari")
    first = list(chrome.wire.records)
    assert chrome.run() == counts() and chrome.wire.records == first       # nothing new is a bookmark without records
    del chrome.wire.cursors[CHROME]
    assert chrome.run() == counts(new=19) and chrome.wire.records[19:] == first      # equal records: the service counts them as `same`

    smoke = Source(Path(build_baseline_smoke_fixture(tmp_path / "smoke")["history_path"]))      # visit 99 points to an address that is gone
    assert smoke.run() == counts(new=8)
    same_visits(smoke)
    assert smoke.current["g1:99"]["payload"]["url_row_missing"] is True


def test_notes_keep_every_raw_field_and_are_sent_once(notes):
    assert notes.run(page_size=4) == counts(new=15, stuck=5)
    same_notes(notes)
    shared, unmapped = notes.current[SHARED]["payload"], notes.current["NOTE-UNMAPPED-COLLISION"]["payload"]
    assert shared["body"].startswith("Shared Architecture Note\nKeep originals in ledger.\n") and shared["last_written_at"] == NOON + 3620
    assert unmapped["replica_uuids"] == [REPLICA_UNKNOWN_A, REPLICA_UNKNOWN_B]
    assert {i: a["state"] for r in notes.current.values() for i, a in files_of(r).items()} == {
        "IMG-DOWNLOADED": "local_bytes_archived", "IMG-CLOUD-MISSING": "local_file_missing", "DRAW-RENDERED": "rendered_fallback_archived",
        "TBL-1": "non_file_inline_object", "PDF-MARKUP": "rendered_fallback_archived", "PDF-CLOUD-MISSING": "local_file_missing",
        "ATT-DELETED-SOFT": "marked_for_deletion"}
    assert files_of(notes.current[SHARED])["IMG-DOWNLOADED"]["sha256"] == hashlib.sha256(JPEG).hexdigest() and JPEG in notes.wire.files.values()
    # what cannot be read is said in the record and stays named; an empty and a locked note are known
    assert notes.mark["stuck"].keys() == UNREADABLE
    assert {i for i, r in notes.current.items() if r["payload"]["body"] == ""} == {"NOTE-EMPTY-VALID"}
    assert notes.current["NOTE-LOCKED"]["payload"]["body_state"] == "locked_encrypted"
    kept = json.dumps(notes.mark)
    assert not any(text in kept for text in ("Shared Architecture", "Rewritten", "diagram.jpeg"))

    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15
    assert notes.run(now_ms=SCAN_MS - 10**9) == counts(stuck=5)            # the clock was set back
    assert notes.mark["scan_ms"] == SCAN_MS + 3


def test_who_may_have_written_is_not_part_of_this_demonstration(notes):
    """Only that the store has a hint is said here. What is in it, in which order, or that it cannot be read adds no version and holds back nothing."""
    notes.run()
    before = notes.mark["notes"]
    assert not {"creator", "possible_authors", "replica_map_state"} & notes.current[SHARED]["payload"].keys() and {len(entry) for entry in before.values()} == {3}
    for damaged in (b"\x08\x80", encode_replica_users([]), encode_replica_users([(REPLICA_UNKNOWN_B, "_synth_b"), (REPLICA_UNKNOWN_A, "_synth_a")])):
        notes.sql(f"UPDATE {OBJ} SET ZREPLICAIDTOUSERIDDICTDATA = ? WHERE Z_PK = 10", damaged)
        assert notes.run() == counts(stuck=5) and notes.mark["notes"] == before
    same_notes(notes)


def test_a_written_time_of_zero_counts_as_in_40(notes):
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 17", encode_note_zdata([REPLICA_YOU_MAC], [{"text": "a", "replica": 1, "at": 0}, {"text": "b", "replica": 1}]))
    notes.run()
    same_notes(notes)
    got = notes.current["NOTE-PRE2021-UNDATED"]["payload"]
    assert (got["timed_run_count"], got["undated_run_count"], got["last_written_at"]) == (1, 1, 0)


def against_chronicle(chrome: Source, notes: Source, browser: dict, apple: dict) -> None:
    """What Chronicle dropped or changed, row by row, is in the records."""
    assert browser["upstream"]["pinned_commit"] == apple["upstream"]["pinned_commit"] == PINNED_COMMIT
    chrome.run(), notes.run()
    rows = browser["primary_19_row_comparison"]["comparison"]
    assert (rows["counts"]["raw_total"], rows["counts"]["extracted"]) == (len(chrome.current), 11)
    for row in rows["per_row"]:
        got = chrome.current[f"g1:{row['id']}"]["payload"]
        for loss in row["losses"]:
            if loss.startswith("precision_truncated:sub_ms_us_"):
                assert got["sub_ms_us"] == int(loss.split("_")[4])
            if loss.startswith("field_dropped_at_extractor:visit_source="):
                assert str(got["visit_source"]) == loss.partition("=")[2]
    assert apple["primary_15_note_comparison"]["comparison"]["counts"]["extracted"] == 13 and len(notes.current) == 15
    for i, said in apple["empty_vs_failure_distinction"].items():
        got = notes.current[i]["payload"]
        assert (got["body_state"], got["raw_zdata_bytes"], got["decode_error"]) == (said["raw_body_state"], said["raw_zdata_bytes"], said["raw_decode_error"])
    archived = {i: a for r in notes.current.values() for i, a in files_of(r).items()}
    for said in apple["attachments_path_vs_bytes_and_cloud"]:
        got = archived[said["id"]]
        assert (got["expected_relative_path"], got["byte_size"], got["sha256"]) == (said["raw_expected_relative_path"], said["raw_byte_size"], said["raw_sha256"])


def test_against_the_committed_chronicle_evidence(chrome, notes):
    against_chronicle(chrome, notes, *(json.loads((EVIDENCE / f"{n}_fidelity_6caefe2.json").read_text(encoding="utf-8")) for n in ("chrome", "apple_notes")))


def test_against_a_pinned_chronicle_checkout(chrome, notes):
    if not os.environ.get("CHRONICLE_DIR"):
        pytest.skip("CHRONICLE_DIR is not set: this comparison runs Chronicle 6caefe2 itself")
    checkout = Path(os.environ["CHRONICLE_DIR"])
    against_chronicle(chrome, notes, run_chrome_fidelity_evaluation(checkout, include_scale_benchmark=False),
                      run_apple_notes_fidelity_evaluation(checkout, include_scale_benchmark=False))


def test_a_locked_database_with_a_wal_is_read_from_a_copy(chrome, tmp_path):
    notes = Source(build_wal_probe_fixture(tmp_path / "wal"), source=NOTES, account_id="ACCOUNT-WAL")
    for s, statement in ((chrome, "INSERT INTO visits (id, url, visit_time, transition) VALUES (20, 1, 13385304000000000, 0)"),
                         (notes, f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZCREATIONDATE3, ZACCOUNT7) VALUES (102, 12, 'NOTE-IN-WAL', 1, 1)")):
        db = sqlite3.connect(s.path, isolation_level=None)
        for pragma in ("journal_mode=WAL", "wal_autocheckpoint=0", "locking_mode=EXCLUSIVE"):
            db.execute(f"PRAGMA {pragma}")
        db.execute(statement)
        before = sorted(p.name for p in s.path.parent.iterdir())
        s.run()
        assert sorted(p.name for p in s.path.parent.iterdir()) == before
        db.close()
    assert "g1:20" in chrome.current and "NOTE-IN-WAL" in notes.current


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known"])
@pytest.mark.parametrize("mode", ["wal", "journal"])
@pytest.mark.parametrize("link", ALIASES)
@pytest.mark.parametrize("which", ["chrome", "notes"])
def test_a_database_under_another_name_pauses(chrome, notes, tmp_path, which, link, mode, known):
    """The file alone misses what was committed last, or has a change that is undone later: here a new visit, or a new title and a removed note."""
    s, total = (chrome, 19) if which == "chrome" else (notes, 15)
    changes, query, before, after = (
        ["INSERT INTO visits (id, url, visit_time, transition) VALUES (20, 1, 13385304000000000, 0)", "SELECT count(*) FROM urls"],
        "SELECT max(id) FROM visits", [19], [20]) if s is chrome else (
        [f"UPDATE {OBJ} SET ZTITLE1 = 'Changed' WHERE Z_PK = 10", "DELETE FROM ZICNOTEDATA WHERE ZNOTE = 11", f"DELETE FROM {OBJ} WHERE Z_PK = 11",
         "SELECT count(*) FROM Z_PRIMARYKEY"],
        f"SELECT ZTITLE1 = 'Changed' FROM {OBJ} WHERE Z_PK IN (10, 11)", [0, 0], [1])
    if known:
        s.run()
    was, path = dict(s.current), s.path
    with half_written(path, mode, *changes):
        assert alone(path, query) == (before if mode == "wal" else after)
        s.path = tmp_path / "elsewhere" / path.name
        s.path.parent.mkdir()
        ALIASES[link](path, s.path)
        for _ in range(2):
            paused(s, REFUSED)
        s.path.unlink()
        s.path = path
        got = s.run()
    now, sent = s.current, len(s.wire.records)
    assert s.run()["new"] == 0 and len(s.wire.records) == sent and not {"down", "lost"} & s.mark.keys()
    if mode == "journal":
        assert got["new"] == (0 if known else total) and len(now) == total and not any(r.get("gone") for r in now.values())
        assert "g1:20" not in now if s is chrome else now[SHARED]["payload"]["title"] != "Changed"
        assert now == was or not known
    elif s is chrome:
        assert got["new"] == (1 if known else 20) and "g1:20" in now
    else:
        assert got["new"] == (2 if known else 14) and now[SHARED]["payload"]["title"] == "Changed"
        assert [i for i, r in now.items() if r.get("gone")] == ["NOTE-PARTNER-SHARED"] * known         # row 11: this removal was committed


# ───────────── Chrome: bad rows, format changes, gaps, identity ─────────────

@pytest.mark.parametrize("change, value, repair, bad", [
    ("UPDATE urls SET title = ? WHERE id = 1", b"bad", "Home", {"1"}),
    ("UPDATE urls SET title = ? WHERE id = 2", b"bad", "Page A (Current Title)", {"2", "16"}),
    ("UPDATE urls SET title = CAST(? AS TEXT) WHERE id = 1", b"caf\xe9", "Home", {"1"}),           # text, but not UTF-8
    ("UPDATE urls SET title = ? WHERE id = 1", "\0", "Home", {"1"}),                               # without the NUL it would be an empty title
    ("UPDATE urls SET title = ? WHERE id = 1", "Ho\0me", "Home", {"1"}),
    ("UPDATE urls SET url = ? WHERE id = 1", "https://example.test/\0home", "https://example.test/home", {"1"}),
    ("UPDATE urls SET title = ? WHERE id = 1", "x" * 600_000, "Home", {"1"}),
    ("UPDATE visits SET visit_time = ? WHERE id = 19", "yesterday", unix_ms_to_chrome_us(BASE_MS + 7_300), {"19"}),
    ("UPDATE visits SET visit_time = ? WHERE id = 3", 2**62, unix_ms_to_chrome_us(BASE_MS + 2_100, 400), {"3"}),     # refused by the service's parser
    ("UPDATE visits SET visit_time = ? WHERE id = 19", 2**62, unix_ms_to_chrome_us(BASE_MS + 7_300), {"19"}),
    ("UPDATE visit_source SET source = ? WHERE id = 12", "phone", 0, {"12"}),
])
def test_a_bad_visit_waits_and_the_others_go_on(chrome, change, value, repair, bad):
    chrome.sql(change, value)
    assert chrome.run(page_size=4) == counts(new=19 - len(bad), stuck=len(bad))
    assert chrome.mark["id"] == 19 and chrome.mark["stuck"].keys() == bad and not chrome.current.keys() & {f"g1:{i}" for i in bad}
    assert chrome.run(today=NEXT_DAY) == counts(stuck=len(bad)) and all(DAY in why for why in chrome.mark["stuck"].values())
    chrome.sql(change, repair)
    assert chrome.run() == counts(new=len(bad)) and chrome.mark["stuck"] == {}
    same_visits(chrome)


@pytest.mark.parametrize("change", ["DROP TABLE visit_source", "ALTER TABLE visit_source RENAME COLUMN source TO origin"])
def test_an_origin_that_cannot_be_read_is_unknown_not_local(chrome, change):
    chrome.sql(change)
    assert chrome.run() == counts(new=19)
    assert {(r["payload"]["visit_source_label"], *r["payload"]["schema_gaps"]) for r in chrome.current.values()} == {("unknown", "visit_source")}


def test_other_changes_of_the_format(chrome, tmp_path):
    chrome.sql("UPDATE visit_source SET source = 99 WHERE id = 12")
    chrome.run()
    assert (chrome.current["g1:12"]["payload"]["visit_source"], chrome.current["g1:12"]["payload"]["visit_source_label"]) == (99, "unknown")
    old = Source(Path(build_legacy_pre2022_fixture(tmp_path / "old")["history_path"]))
    assert old.run() == counts(new=1) and old.current["g1:1"]["payload"]["schema_gaps"] == ["opener_visit"]
    chrome.sql("ALTER TABLE urls RENAME COLUMN title TO caption")
    paused(chrome, "urls has no title")
    chrome.sql("ALTER TABLE urls RENAME COLUMN caption TO title")
    assert chrome.run() == counts() and "down" not in chrome.mark

    build_schema_drift_fixtures(tmp_path / "drift")
    for name, why in (("schema_legacy_suffix", f"{OBJ} has no "), ("schema_missing_entity", "ZICNOTEDATA has no ")):
        paused(Source(tmp_path / "drift" / name / "NoteStore.sqlite", source=NOTES), why)


def test_ids_without_a_row_are_counted_and_not_called_a_proven_loss(chrome):
    chrome.sql("DELETE FROM visits WHERE id IN (3, 7, 8)")
    assert chrome.run() == counts(new=16) and "lost" not in chrome.mark    # gone before the first run: never within reach
    chrome.visit(21)
    assert chrome.run() == counts(new=1, lost=1)
    assert {k: chrome.mark["lost"][k] for k in ("n", "last", "unproven")} == {"n": 1, "last": 20, "unproven": 1} and "never used" in chrome.mark["lost"]["why"]
    assert chrome.run() == counts(lost=1)

    # 22 to 24 and 26 are missing. The batch is halved and its second half fails: each gap is counted once, with the part that covers it
    for i in (25, 27):
        chrome.visit(i)
    chrome.wire.next_batches = [says(413, {"detail": "这批太大，请拆小"}), None, cut(accepted=False)]
    with pytest.raises(httpx.ConnectError):
        chrome.run()
    assert (chrome.mark["id"], chrome.mark["lost"]["n"]) == (25, 4)
    assert chrome.run() == counts(new=1, lost=5) and chrome.mark["id"] == 27

    # a visit that was seen, never accepted and then purged is a proven one
    chrome.visit(28)
    chrome.sql("UPDATE visits SET visit_time = 'x' WHERE id = 28")
    assert chrome.run() == counts(stuck=1, lost=5)
    chrome.sql("DELETE FROM visits WHERE id = 28")
    assert chrome.run() == counts(lost=6) and chrome.mark["lost"]["unproven"] == 5
    assert not any(r.get("gone") for r in chrome.wire.records)


def test_what_reading_by_rising_ids_does_not_see(chrome):
    """Limits, not features (docs/chronicle-adapter.md, section 6). Nothing here is found again by itself."""
    chrome.run()
    first, was = list(chrome.wire.records), chrome.current["g1:5"]
    chrome.sql("UPDATE visits SET visit_duration = 987654321 WHERE id = 5")     # written when the page is left, after the visit was accepted
    chrome.sql("UPDATE visit_source SET source = 0 WHERE id = 5")
    chrome.visit(20)
    chrome.sql("DELETE FROM visits WHERE id = 20")                          # came and went between two runs, and no row follows it
    for _ in range(2):
        assert chrome.run() == counts() and chrome.wire.records == first and chrome.mark["id"] == 19 and "lost" not in chrome.mark
    chrome.visit(21)
    assert chrome.run() == counts(new=1, lost=1) and chrome.mark["lost"]["unproven"] == 1      # a gap now, and no proof that a visit was there
    assert chrome.current["g1:5"] == was and (was["payload"]["visit_duration_us"], was["payload"]["visit_source"]) != (987654321, 0)


def last_time(chrome: Source, value: int | None = None) -> None:
    """Row 19 is the highest. Without a value its real time comes back."""
    chrome.sql("UPDATE visits SET visit_time = ? WHERE id = 19", unix_ms_to_chrome_us(BASE_MS + 7_300) if value is None else value)


@pytest.mark.parametrize("page, answers", [
    (4, []), (1, []), (4, [cut(accepted=False)]), (4, [cut(accepted=True)]), (1, [None, cut(accepted=False)]), (1, [None, cut(accepted=True)]),
    (4, [says(413, {"detail": "x"}), None, cut(accepted=False)]), (4, [says(413, {"detail": "x"}), cut(accepted=True)]),
], ids=["whole", "one by one", "lost", "no answer", "second page lost", "second page no answer", "second half lost", "first half no answer"])
def test_a_refused_last_time_can_be_corrected(chrome, page, answers):
    """The time of a refused row is no proof of the library: only what the ledger took is."""
    last_time(chrome, 2**62)
    assert chrome.run(page_size=page) == counts(new=18, stuck=1)
    assert (chrome.mark["id"], chrome.mark["accepted_id"], chrome.mark["visit_time_chrome_us"]) == (19, 18, chrome.current["g1:18"]["payload"]["visit_time_chrome_us"])
    last_time(chrome)
    chrome.visit(20)
    chrome.visit(21)
    chrome.wire.next_batches = list(answers)
    if answers:
        with pytest.raises(httpx.ConnectError):
            chrome.run(page_size=page)
        # the bookmark covers exactly what arrived
        assert {r["payload"]["visit_id"] for r in chrome.wire.records} == set(range(1, chrome.mark["id"] + 1)) - {int(i) for i in chrome.mark["stuck"]}
    chrome.run(page_size=page)
    assert chrome.run() == counts() and (chrome.mark["id"], chrome.mark["accepted_id"], chrome.mark["stuck"]) == (21, 21, {})
    assert sorted(r["payload"]["visit_id"] for r in chrome.wire.records) == list(range(1, 22))      # each of them once
    same_visits(chrome)
    chrome.sql("UPDATE visits SET visit_time = visit_time + 1 WHERE id = 21")
    paused(chrome, "ids started again")


def test_a_refused_last_time_does_not_hide_another_library(chrome):
    last_time(chrome, 2**62)
    chrome.run()
    chrome.sql("UPDATE visits SET visit_time = visit_time + 1 WHERE id = 18")       # the last one the ledger has
    paused(chrome, "ids started again")
    last_time(chrome)
    chrome.visit(20)
    paused(chrome, "ids started again")
    chrome.sql("UPDATE visits SET visit_time = visit_time - 1 WHERE id = 18")
    assert chrome.run() == counts(new=2) and "down" not in chrome.mark
    same_visits(chrome)


def test_a_later_visit_is_the_proof_while_an_earlier_one_still_waits(chrome):
    last_time(chrome, 2**62)
    chrome.run()
    chrome.visit(20)
    assert chrome.run() == counts(new=1, stuck=1) and chrome.mark["accepted_id"] == 20
    last_time(chrome)
    assert chrome.run() == counts(new=1) and chrome.mark["accepted_id"] == 20       # an older visit does not take its place
    chrome.sql("UPDATE visits SET visit_time = visit_time + 1 WHERE id = 20")
    paused(chrome, "ids started again")


def older(chrome: Source, time_of_19: int) -> None:
    """The bookmark as it was before `accepted_id`: the time of the last row, accepted or not."""
    del chrome.mark["accepted_id"]
    chrome.mark["visit_time_chrome_us"] = time_of_19


def test_an_older_bookmark_with_an_accepted_time(chrome):
    chrome.run()
    older(chrome, chrome.mark["visit_time_chrome_us"])
    chrome.sql("UPDATE visits SET visit_time = visit_time + 1 WHERE id = 19")
    paused(chrome, "ids started again")
    last_time(chrome)
    assert chrome.run() == counts() and chrome.mark["accepted_id"] == 19


def test_an_older_bookmark_with_a_refused_time(chrome):
    """While the row still has that time, it is the same library. Once it has another, nothing says if the row was corrected or the library replaced."""
    last_time(chrome, 2**62)
    chrome.run()
    older(chrome, 2**62)
    last_time(chrome)
    paused(chrome, "ids started again")
    last_time(chrome, 2**62)
    chrome.visit(20)
    assert chrome.run() == counts(new=1, stuck=1) and chrome.mark["accepted_id"] == 20 and "down" not in chrome.mark
    last_time(chrome)
    assert chrome.run() == counts(new=1)
    same_visits(chrome)


def test_an_empty_title_is_a_title(chrome):
    chrome.sql("UPDATE urls SET title = '' WHERE id = 1")
    assert chrome.run() == counts(new=19) and chrome.current["g1:1"]["payload"]["title"] == ""
    same_visits(chrome)


def test_an_ambiguous_library_pauses(chrome, tmp_path):
    chrome.run()
    paused(chrome, "generation mismatch", db_generation="g2")
    paused(chrome, "profile_id mismatch", profile_id="Profile 1")
    good = tmp_path / "good"
    shutil.copy(chrome.path, good)
    chrome.sql("UPDATE visits SET visit_time = visit_time + 1 WHERE id = 19")
    paused(chrome, "ids started again")
    chrome.sql("DELETE FROM visits WHERE id > 2")
    chrome.sql("DELETE FROM sqlite_sequence")
    paused(chrome, "ids started again")
    chrome.path.unlink()
    paused(chrome, "FileNotFoundError")
    shutil.copy(good, chrome.path)
    assert chrome.run() == counts() and "down" not in chrome.mark
    for over in ({"source": "secretary"}, {"profile_id": ""}, {"db_generation": "a:b"}, {"profile_id": "../Default"}):
        with pytest.raises(IdentityAmbiguityError):
            chrome.run(**over)


# ───────────── Apple Notes: account, paths, deletions, unknown parts ─────────────

@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("owner", [90, None, 999], ids=["another account", "no account", "no such account"])
def test_an_attachment_of_another_account_is_never_opened(notes, monkeypatch, owner, known):
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    other = notes.path.parent / JPEG_PATH.replace(ACCOUNT, "OTHER")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"UNRELATED-19-BYTES!")
    if known:
        notes.run()
    notes.sql(f"UPDATE {OBJ} SET ZACCOUNT1 = ? WHERE Z_PK = 30", owner)
    opened, real = [], os.open
    monkeypatch.setattr(os, "open", lambda path, *a, **k: (opened.append(os.fspath(path)), real(path, *a, **k))[1])
    assert notes.run() == counts(new=0 if known else 14, stuck=6)
    assert "GEN-1" in opened and not {"OTHER", "diagram.jpeg"} & set(opened) and b"UNRELATED-19-BYTES!" not in notes.wire.files.values()
    assert "does not belong" in notes.mark["stuck"][SHARED] and (SHARED in notes.current) is known
    notes.sql(f"UPDATE {OBJ} SET ZACCOUNT1 = 1 WHERE Z_PK = 30")
    assert notes.run() == counts(new=0 if known else 1, stuck=5)
    same_notes(notes)


@pytest.mark.parametrize("how", ["dots", "slash", "file link", "folder link", "account link", "folder", "not permitted"])
def test_a_path_that_leaves_the_account_is_never_read(notes, tmp_path, how):
    file, outside = notes.path.parent / JPEG_PATH, tmp_path / "outside"
    account = notes.path.parent / "Accounts" / ACCOUNT
    shutil.copytree(account, outside)
    (outside / "Media/MEDIA-DOWNLOADED/GEN-2/diagram.jpeg").write_bytes(b"OUTSIDE")
    (outside / "FallbackImages/DRAW-RENDERED/GEN-1/FallbackImage.png").write_bytes(b"OUTSIDE")
    name = {"dots": "..", "slash": "../../../../../outside/Media/MEDIA-DOWNLOADED/GEN-2/diagram.jpeg"}.get(how, "diagram.jpeg")
    notes.sql(f"UPDATE {OBJ} SET ZFILENAME = ? WHERE Z_PK = 31", name)
    target, real = {"file link": (file, outside / "Media/MEDIA-DOWNLOADED/GEN-2/diagram.jpeg"), "folder link": (file.parent, outside / "Media/MEDIA-DOWNLOADED/GEN-2"),
                    "account link": (account, outside)}.get(how, (None, None))
    if target:
        target.rename(tmp_path / "aside")
        target.symlink_to(real)
    if how == "folder":
        file.unlink()
        file.mkdir()
    if how == "not permitted":
        file.chmod(0)
    notes.run()
    assert SHARED in notes.mark["stuck"] and SHARED not in notes.current and b"OUTSIDE" not in notes.wire.files.values()
    assert "outside" not in json.dumps(notes.mark)

    notes.sql(f"UPDATE {OBJ} SET ZFILENAME = 'diagram.jpeg' WHERE Z_PK = 31")
    if target:
        target.unlink()
        (tmp_path / "aside").rename(target)
    if how == "folder":
        file.rmdir()
        file.write_bytes(JPEG)
    file.chmod(0o644)
    assert notes.run()["stuck"] == 5
    same_notes(notes)


@pytest.mark.parametrize("change", ["ZACCOUNT7 = NULL", "ZACCOUNT7 = 999", "ZACCOUNT7 = 2", "ZACCOUNT7 = 90", "Z_ENT = NULL", "Z_ENT = 99", "Z_ENT = 15"])
def test_a_note_that_cannot_be_placed_is_not_deleted(notes, change):
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.run()
    sent, entry = len(notes.wire.records), notes.mark["notes"][SHARED]
    notes.sql(f"UPDATE {OBJ} SET {change} WHERE Z_PK = 10")
    assert notes.run() == counts(stuck=6) and len(notes.wire.records) == sent
    assert SHARED in notes.mark["stuck"] and notes.mark["notes"][SHARED] == entry
    notes.sql(f"UPDATE {OBJ} SET ZACCOUNT7 = 1, Z_ENT = 12 WHERE Z_PK = 10")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == sent
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the control: a complete listing without the note
    assert notes.run() == counts(new=1, stuck=5) and notes.current[SHARED]["gone"] is True and SHARED not in notes.mark["notes"]


def test_a_note_that_was_never_the_accounts_is_named_nowhere(notes, caplog):
    """A row without an account is no evidence for any account, so no bookmark names it. The machine that runs the scan is told how many."""
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    other = Source(notes.path, source="mac:apple-notes:other", account_id="OTHER")
    notes.run(), other.run()
    for pk, name, account in ((981, "OTHER-AMBIGUOUS", None), (982, "OTHER-AMBIGUOUS", 999)):
        notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZCREATIONDATE3, ZACCOUNT7) VALUES (?, 12, ?, 'Private title', 1, ?)", pk, name, account)
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the unowned rows have other ids, so this one is known to be gone
    assert notes.run() == counts(new=2, stuck=5) and other.run() == counts()
    assert notes.current[SHARED]["gone"] is True and notes.mark["stuck"].keys() == UNREADABLE and "lost" not in notes.mark
    for s in (notes, other):
        assert not any(word in json.dumps([s.wire.cursors, s.wire.records]) for word in ("AMBIGUOUS", "Private title", "without a known account"))
    assert [r.getMessage() for r in caplog.records] == ["2 notes without a known account were left out"] * 2

    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 982")
    notes.sql(f"UPDATE {OBJ} SET ZACCOUNT7 = 90 WHERE Z_PK = 981")           # now it has an owner, and only that account names it
    assert notes.run() == counts(stuck=5) and other.run() == counts(new=1, stuck=1) and "AMBIGUOUS" not in json.dumps(notes.mark)


@pytest.mark.parametrize("value", ["NULL", "''", "x'4e4f'", "'NOTE' || char(0)"])
def test_an_unowned_note_without_an_id_holds_back_only_deletions(notes, value):
    """It can be any note that is missing from the listing, so a missing one is unknown and not gone."""
    notes.run()
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = {value}, ZACCOUNT7 = NULL WHERE Z_PK = 10")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    entry = notes.mark["notes"][SHARED]
    assert notes.run() == counts(new=1, stuck=6) and "may not be complete" in notes.mark["stuck"][SHARED]
    assert notes.mark["notes"][SHARED] == entry and not any(r.get("gone") for r in notes.wire.records)
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = '{SHARED}', ZACCOUNT7 = 1 WHERE Z_PK = 10")
    assert notes.run() == counts(stuck=5)


@pytest.mark.parametrize("delivered", [True, False], ids=["delivered", "never delivered"])
@NOTE_WITHOUT_ID
@NO_ID
def test_a_row_without_an_id_that_can_be_a_note_deletes_and_loses_none(notes, kind, value, delivered):
    """Here a note that is missing from a complete listing is sent as gone. This listing has a row that it cannot account for."""
    if not delivered:
        notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = x'30' WHERE Z_PK = 10")
    assert notes.run() == counts(new=14 + delivered, stuck=6 - delivered)
    was, entry = notes.current.get(SHARED), notes.mark["notes"].get(SHARED)
    notes.sql(f"UPDATE {OBJ} SET Z_ENT = {kind}, ZIDENTIFIER = {value} WHERE Z_PK = 10")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=6), counts(stuck=6)] and notes.mark["stuck"][SHARED] == NOT_LISTED
    assert notes.current.get(SHARED) == was and notes.mark["notes"].get(SHARED) == entry and "lost" not in notes.mark

    notes.sql(f"UPDATE {OBJ} SET Z_ENT = 12, ZIDENTIFIER = '{SHARED}', ZTITLE1 = 'Shared Architecture Note' WHERE Z_PK = 10")
    assert [notes.run() for _ in range(2)] == [counts(new=not delivered, stuck=5), counts(stuck=5)] and "lost" not in notes.mark
    assert [r.get("gone") for r in notes.wire.records if r["ext_id"] == SHARED] == [None]                     # sent once, never as gone
    same_notes(notes)
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the control: no row is left that could be it
    assert notes.run() == counts(new=1, stuck=5) and notes.current[SHARED]["gone"] is True


@pytest.mark.parametrize("kind, owner", [(12, None), (None, None), (99, None), (15, 1)], ids=["note", "no kind", "no such kind", "folder with the link of a note"])
def test_an_unowned_copy_of_an_id_sets_only_that_note_aside(notes, kind, owner):
    """Every row that could be the note, on the first scan as on every other."""
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZACCOUNT7) VALUES (981, ?, '{SHARED}', ?)", kind, owner)
    assert [notes.run(), notes.run()] == [counts(new=14, stuck=6), counts(stuck=6)] and "not unique" in notes.mark["stuck"][SHARED]
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 981")
    assert notes.run() == counts(new=1, stuck=5)
    same_notes(notes)


@pytest.mark.parametrize("change, why", [
    ("ZACCOUNT7 = NULL", "it cannot be placed in an account"),
    ("ZACCOUNT7 = 90", "it is listed under another account"),
    ("Z_ENT = NULL", "it cannot be placed in an account"),
])
def test_a_note_that_was_set_aside_and_then_loses_its_account_stays_named(notes, change, why):
    """The entry says what is wrong now, since the day that began. The title is still bad, but it is not read without the account."""
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = x'ff' WHERE Z_PK = 10")
    assert notes.run() == counts(new=14, stuck=6)                           # the account's own row, never delivered
    assert notes.mark["stuck"][SHARED] == f"title: unexpected bytes (since {DAY})"
    notes.sql(f"UPDATE {OBJ} SET {change} WHERE Z_PK = 10")
    for today in (NEXT_DAY, "2026-12-11"):                                  # the second scan finds the same and keeps the day
        assert notes.run(today=today) == counts(stuck=6) and notes.mark["stuck"][SHARED] == f"{why} (since {NEXT_DAY})"
        assert SHARED not in notes.mark["notes"] and SHARED not in notes.current and "lost" not in notes.mark
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Shared Architecture Note', ZACCOUNT7 = 1, Z_ENT = 12 WHERE Z_PK = 10")
    assert notes.run() == counts(new=1, stuck=5) and notes.run() == counts(stuck=5)
    same_notes(notes)


@OTHER_KIND
def test_a_row_of_another_kind_with_the_id_of_a_note_says_nothing_about_it(notes, of):
    note = take_id(notes, 10, of)
    assert [notes.run(), notes.run()] == [counts(new=15, stuck=5), counts(stuck=5)]
    notes.mark["stuck"][note] = f"its ZIDENTIFIER is not unique (since {DAY})"           # what a run before this rule left
    for title in "BC":
        notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = ? WHERE Z_PK = 10", title)
        assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)] and notes.mark["stuck"].keys() == UNREADABLE
        same_notes(notes)
    assert [r["payload"]["title"] for r in notes.wire.records if r["ext_id"] == note] == ["Shared Architecture Note", "B", "C"]
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the other row is no trace of it either
    assert notes.run() == counts(new=1, stuck=5) and notes.current[note]["gone"] is True and note not in notes.mark["notes"]


def test_notes_and_folders_whose_numbers_changed_places_delete_nothing(notes):
    """Every note says it is a folder, but it still has the link that only a note has."""
    notes.run()
    for number, name in ((-1, "ICNote"), (12, "ICFolder"), (15, "ICNote")):
        notes.sql("UPDATE Z_PRIMARYKEY SET Z_ENT = ? WHERE Z_NAME = ?", number, name)
    assert [notes.run() for _ in range(2)] == [counts(stuck=15)] * 2 and len(notes.wire.records) == 15
    for number, name in ((-1, "ICNote"), (15, "ICFolder"), (12, "ICNote")):
        notes.sql("UPDATE Z_PRIMARYKEY SET Z_ENT = ? WHERE Z_NAME = ?", number, name)
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15
    same_notes(notes)


def test_notes_of_other_accounts_stay_out(notes):
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    for pk, name in ((91, "NOTE-OTHER"), (92, b"\xff")):                   # an unusable id there does not concern this account
        notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZCREATIONDATE3, ZACCOUNT7) VALUES (?, 12, ?, 'Private', 1, 90)", pk, name)
    assert notes.run() == counts(new=15, stuck=5)
    assert "NOTE-OTHER" not in notes.current and "NOTE-OTHER" not in json.dumps(notes.mark)


@pytest.mark.parametrize("value, why", [("CAST(x'4e4f5445ff' AS TEXT)", "usable"), ("x'4e4f5445'", "usable"), ("NULL", "usable"), ("''", "usable"),
                                        ("'NOTE' || char(0) || 'X'", "usable"), ("'NOTE-LOCKED'", "two notes")])
def test_an_id_that_cannot_be_trusted_stops_the_run(notes, value, why):
    notes.run()
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = {value} WHERE Z_PK = 10")
    paused(notes, why)
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = '{SHARED}' WHERE Z_PK = 10")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15


def test_an_ambiguous_account_pauses(notes):
    notes.run()
    paused(notes, "account_id mismatch", account_id="OTHER")
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, '{ACCOUNT}')")
    paused(notes, "2 accounts")
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_ENT = 14")
    paused(notes, "0 accounts")
    with pytest.raises(IdentityAmbiguityError):
        notes.run(account_id="../OTHER")


@pytest.mark.parametrize("collation", ["BINARY", "NOCASE"])
def test_an_account_in_another_case_is_another_account(notes, collation):
    compare_ids_by(notes, collation)
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZCREATIONDATE3, ZACCOUNT7) VALUES (91, 12, '{SHARED}', 'Private', 1, 90)")
    assert notes.run() == counts(new=15, stuck=5)
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'INACTIVE' WHERE Z_PK = 1")
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = '{ACCOUNT.lower()}' WHERE Z_PK = 90")
    paused(notes, "0 accounts")
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = '{ACCOUNT}' WHERE Z_PK = 1")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15 and "Private" not in json.dumps(notes.wire.records)


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@pytest.mark.parametrize("role", KINDS)
def test_a_kind_of_row_with_two_numbers_pauses(notes, role, known):
    """Read with the wrong one, notes, folders or files would be missing, and here a missing note is a deletion."""
    if known:
        notes.run()
    notes.sql("INSERT INTO Z_PRIMARYKEY VALUES (52, ?)", role)
    paused(notes, f"one number of its own to {role}$")
    notes.sql("UPDATE Z_PRIMARYKEY SET Z_NAME = 'ICOther' WHERE Z_ENT = 52")
    assert notes.run() == counts(new=0 if known else 15, stuck=5) and len(notes.wire.records) == 15 and "down" not in notes.mark
    same_notes(notes)


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@NO_KEY
def test_a_row_without_a_key_of_its_own_pauses(notes, tmp_path, order, change, known):
    """Here a note that is not found is a deletion, and row 11 is made a note of another account."""
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'NOTE-OTHER', ZTITLE1 = 'Private', ZACCOUNT7 = 90 WHERE Z_PK = 11")
    notes.sql(f"UPDATE {OBJ} SET ZACCOUNT1 = 90 WHERE ZNOTE = 11")
    if known:
        assert notes.run() == counts(new=14, stuck=5)
    good = shutil.copy(notes.path, tmp_path / "good")
    redeclare(notes, order=order, Z_PK="")
    notes.sql(f"UPDATE {OBJ} SET {change}")
    for _ in range(2):
        paused(notes, "Z_PK of its own")
    shutil.copy(good, notes.path)
    assert [notes.run() for _ in range(2)] == [counts(new=0 if known else 14, stuck=5), counts(stuck=5)] and "down" not in notes.mark
    assert notes.mark["stuck"].keys() == UNREADABLE and not any(word in json.dumps([notes.wire.cursors, notes.wire.records]) for word in ("NOTE-OTHER", "Private"))


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@pytest.mark.parametrize("table, link", LINKS)
def test_a_link_that_is_not_declared_as_an_integer_pauses(notes, tmp_path, table, link, known):
    if known:
        notes.run()
    good = shutil.copy(notes.path, tmp_path / "good")
    redeclare(notes, table, **{"Z_PK": "INTEGER PRIMARY KEY", link: "TEXT"})
    for _ in range(2):
        paused(notes, f"{table} does not declare {link} as an integer$")
    shutil.copy(good, notes.path)
    assert notes.run() == counts(new=0 if known else 15, stuck=5) and len(notes.wire.records) == 15 and "down" not in notes.mark
    same_notes(notes)


@pytest.mark.parametrize("change, repair, stuck, why", [
    ("Z_PRIMARYKEY SET Z_ENT = 52 WHERE Z_NAME = 'ICFolder'", "Z_PRIMARYKEY SET Z_ENT = 15 WHERE Z_NAME = 'ICFolder'", 15, "its link to the folder does not resolve"),
    (f"{OBJ} SET ZFOLDER = 9999 WHERE Z_PK = 18", f"{OBJ} SET ZFOLDER = 4 WHERE Z_PK = 18", 6, "its link to the folder does not resolve"),
    (f"{OBJ} SET ZIDENTIFIER = ' ' WHERE Z_PK = 4", f"{OBJ} SET ZIDENTIFIER = 'FOLDER-TRASH' WHERE Z_PK = 4", 6, "its folder has no usable ZIDENTIFIER"),
    (f"{OBJ} SET ZIDENTIFIER = 'FOLDER-SHARED-SAM' WHERE Z_PK = 4", f"{OBJ} SET ZIDENTIFIER = 'FOLDER-TRASH' WHERE Z_PK = 4", 8, "the ZIDENTIFIER of its folder is not unique"),
], ids=["wrong number", "no such folder", "blank id", "id used twice"])
def test_a_folder_that_cannot_be_told_is_not_no_folder(notes, change, repair, stuck, why):
    trash = "NOTE-TRASH-FOLDER"                                            # row 18 in folder 4
    notes.run()
    sent, entry = len(notes.wire.records), notes.mark["notes"][trash]
    notes.sql(f"UPDATE {change}")
    assert [notes.run() for _ in range(2)] == [counts(stuck=stuck)] * 2 and len(notes.wire.records) == sent
    assert notes.mark["stuck"][trash] == f"{why} (since {DAY})" and notes.mark["notes"][trash] == entry
    notes.sql(f"UPDATE {repair}")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == sent
    same_notes(notes)
    notes.sql(f"UPDATE {OBJ} SET ZFOLDER = NULL WHERE Z_PK = 18")           # the control: this one is in no folder
    assert notes.run() == counts(new=1, stuck=5)
    assert [r["payload"]["folder_trash"] for r in notes.wire.records if r["ext_id"] == trash] == [True, None]


def test_a_mixed_folder_does_not_tell_two_with_one_id_apart(notes):
    """Row 93 is a folder like row 4, and another account has a note in each. The note in row 18 goes from 4 to 93 and back."""
    trash = "NOTE-TRASH-FOLDER"
    notes.run()
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE2, ZFOLDERTYPE) SELECT 93, Z_ENT, ZIDENTIFIER, ZTITLE2, ZFOLDERTYPE FROM {OBJ} WHERE Z_PK = 4")
    for pk, folder in ((91, 4), (92, 93)):
        notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZACCOUNT7, ZFOLDER) VALUES (?, 12, ?, 'Private', 90, ?)", pk, f"NOTE-{pk}", folder)
    for folder in (4, 93, 4):
        notes.sql(f"UPDATE {OBJ} SET ZFOLDER = {folder} WHERE Z_PK = 18")
        assert notes.run() == counts(stuck=6) and len(notes.wire.records) == 15
        assert notes.mark["stuck"][trash] == f"the ZIDENTIFIER of its folder is not unique (since {DAY})"
    notes.sql(f"UPDATE {OBJ} SET ZFOLDER = 2 WHERE Z_PK = 91")              # each of the two has notes of one account again
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15
    notes.sql(f"UPDATE {OBJ} SET ZFOLDER = 2 WHERE Z_PK = 18")              # 2 is mixed now, but no other folder has its id
    assert notes.run() == counts(new=1, stuck=5) and "Private" not in json.dumps([notes.wire.records, notes.mark])
    assert [r["payload"]["folder_id"] for r in notes.wire.records if r["ext_id"] == trash] == ["FOLDER-TRASH", "FOLDER-NOTES"]


@pytest.mark.parametrize("change", ["UPDATE ZICNOTEDATA SET ZDATA = x'00ff' WHERE ZNOTE = 10", "UPDATE ZICNOTEDATA SET ZDATA = x'' WHERE ZNOTE = 10",
                                    "UPDATE ZICNOTEDATA SET ZDATA = 'text' WHERE ZNOTE = 10", "UPDATE ZICNOTEDATA SET ZDATA = NULL WHERE ZNOTE = 10",
                                    "DELETE FROM ZICNOTEDATA WHERE ZNOTE = 10", f"INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (10, x'{SECOND_BODY}')"])
def test_a_body_that_becomes_unreadable_does_not_replace_the_known_one(notes, change):
    notes.run()
    body, sent = notes.current[SHARED]["payload"]["body"], len(notes.wire.records)
    notes.sql(change)
    assert notes.run() == counts(stuck=6) and notes.run(today=NEXT_DAY) == counts(stuck=6)
    assert len(notes.wire.records) == sent and notes.current[SHARED]["payload"]["body"] == body and DAY in notes.mark["stuck"][SHARED]
    notes.sql("DELETE FROM ZICNOTEDATA WHERE ZNOTE = 10")
    notes.sql("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (10, ?)", encode_note_zdata([REPLICA_YOU_MAC], [{"text": "Repaired", "replica": 1, "at": NOON}]))
    assert notes.run() == counts(new=1, stuck=5) and notes.current[SHARED]["payload"]["body"] == "Repaired"
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", encode_note_zdata([REPLICA_YOU_MAC], []))       # emptied on purpose: known
    assert notes.run() == counts(new=1, stuck=5) and notes.current[SHARED]["payload"]["body"] == ""
    same_notes(notes)


def zdata(*fields: bytes) -> bytes:
    return gzip.compress(_pb_msg(2, _pb_msg(3, *fields)))


def deleted(length: int) -> bytes:
    return _pb_msg(3, _pb_int(2, length), _pb_int(4, 1))


TEXT = _pb_str(2, "text")


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("fields, state, error", [
    ([TEXT, deleted(1 << 20_000)], "corrupt_decode_error", "ValueError: protobuf varint exceeds 64 bits"),
    ([b"\x15abcd"], "unreadable_structure", "WireTypeMismatch: protobuf field 2 (text) is fixed32, expected length-delimited"),      # printable, but not text
    ([TEXT, _pb_int(4, 1)], "unreadable_structure", "WireTypeMismatch: protobuf field 4 (clock) is varint, expected length-delimited"),
    ([TEXT, _pb_msg(4, _pb_int(1, 1))], "unreadable_structure", "WireTypeMismatch: protobuf field 1 (clock replica) is varint, expected length-delimited"),
], ids=["over 64 bits", "text", "clock", "clock replica"])
def test_a_body_that_the_decoder_refuses_sets_only_its_note_aside(notes, tmp_path, fields, state, error, known):
    good, entry = shutil.copy(notes.path, tmp_path / "good"), None
    if known:
        notes.run()
        entry = notes.mark["notes"][SHARED]
    was = notes.current.get(SHARED)
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", zdata(*fields))
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    kept, sent = json.dumps(notes.wire.cursors), len(notes.wire.records)
    notes.wire.next_batches = [cut(accepted=False)]
    with pytest.raises(httpx.ConnectError):
        notes.run()
    assert json.dumps(notes.wire.cursors) == kept and len(notes.wire.records) == sent

    assert notes.run() == counts(new=1 if known else 15, stuck=6)           # the others go on
    assert notes.mark["stuck"][SHARED] == f"body: {state} (since {DAY})" and notes.mark["stuck"].keys() == UNREADABLE | {SHARED}
    assert notes.current["NOTE-PARTNER-SHARED"]["payload"]["title"] == "Good news"
    if known:
        assert notes.current[SHARED] == was and notes.mark["notes"][SHARED] == entry
    else:                                                                   # nothing better is known: the record says what is wrong, and the bookmark has no body
        got = notes.current[SHARED]["payload"]
        assert (got["body"], got["body_state"], got["decode_error"], got["replica_uuids"], got["last_written_at"]) == (None, state, error, [], None)
        assert "body" not in notes.mark["notes"][SHARED][2]
    assert {i for i, r in notes.current.items() if r["payload"]["body"] == ""} == {"NOTE-EMPTY-VALID"}
    sent = len(notes.wire.records)
    assert notes.run(today=NEXT_DAY) == counts(stuck=6) and len(notes.wire.records) == sent and DAY in notes.mark["stuck"][SHARED]

    shutil.copy(good, notes.path)
    assert notes.run() == counts(new=1 if known else 2, stuck=5) and not any(r.get("gone") for r in notes.wire.records)
    same_notes(notes)


NEW_TEXT, NO_TEXT = (encode_note_zdata([REPLICA_YOU_MAC], runs).hex() for runs in ([{"text": "New text", "replica": 1, "at": NOON}], []))


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("broken, why, repaired, body", [
    (f"x'{zdata(_pb_str(2, chr(0))).hex()}'", "body: text that cannot be stored unchanged", NEW_TEXT, "New text"),      # without the NUL it would be empty
    (f"x'{zdata(_pb_str(2, 'New' + chr(0) + 'text')).hex()}'", "body: text that cannot be stored unchanged", NEW_TEXT, "New text"),
    (f"CAST(x'{NEW_TEXT}' AS TEXT)", "zdata: unexpected str", NEW_TEXT, "New text"),            # the same bytes, first as TEXT and then as BLOB
    (f"CAST(x'{NO_TEXT}' AS TEXT)", "zdata: unexpected str", NO_TEXT, ""),
], ids=["only NUL", "NUL inside", "TEXT", "TEXT of an empty note"])
def test_a_new_body_waits_until_it_can_be_kept_as_it_is(notes, broken, why, repaired, body, known):
    if known:
        notes.run()
    was, entry, sent = notes.current.get(SHARED), notes.mark["notes"][SHARED] if known else None, len(notes.wire.records)
    notes.sql(f"UPDATE ZICNOTEDATA SET ZDATA = {broken} WHERE ZNOTE = 10")
    assert notes.run() == counts(new=0 if known else 14, stuck=6) and notes.run(today=NEXT_DAY) == counts(stuck=6)
    assert notes.mark["stuck"][SHARED] == f"{why} (since {DAY})" and notes.mark["notes"].get(SHARED) == entry
    assert notes.current.get(SHARED) == was and len(notes.wire.records) == (sent or 14)

    notes.sql(f"UPDATE ZICNOTEDATA SET ZDATA = x'{repaired}' WHERE ZNOTE = 10")
    notes.wire.next_batches = [cut(accepted=False)]
    with pytest.raises(httpx.ConnectError):
        notes.run()
    assert notes.run() == counts(new=1, stuck=5) and notes.run() == counts(stuck=5)
    got = notes.current[SHARED]["payload"]
    assert (got["body"], got["body_state"]) == (body, "readable_text" if body else "empty_body")
    same_notes(notes)


def test_a_replica_without_a_readable_id_is_unknown_and_keeps_its_place(notes):
    """The id is inside the clock entry. The text can be read without it, so only the id is missing."""
    entries = [_pb_msg(1, _pb_int(1, 7)), _pb_msg(1), _pb_msg(1, _pb_bytes(1, uuid.UUID(REPLICA_YOU_MAC).bytes))]
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", zdata(TEXT, _pb_msg(4, *entries)))
    assert notes.run() == counts(new=15, stuck=5)
    got = notes.current[SHARED]["payload"]
    assert (got["body"], got["replica_count"], got["replica_uuids"]) == ("text", 3, [None, None, REPLICA_YOU_MAC])


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("change, why", [
    ("UPDATE ZICNOTEDATA SET ZDATA = 123 WHERE ZNOTE = 10", "zdata: unexpected int"),
    ("UPDATE ZICNOTEDATA SET ZDATA = 1.5 WHERE ZNOTE = 10", "zdata: unexpected float"),
    ("UPDATE ZICNOTEDATA SET ZDATA = 'text' WHERE ZNOTE = 10", "zdata: unexpected str"),
    (f"UPDATE ZICNOTEDATA SET ZDATA = x'{zdata(TEXT, deleted(1 << 63)).hex()}' WHERE ZNOTE = 10", "body: a number is out of range"),
    *((f"UPDATE {OBJ} SET {column} = {value} WHERE Z_PK = 10", f"{name}: {how}")
      for column, name in (("ZMODIFICATIONDATE1", "modified_apple"), ("ZCREATIONDATE3", "created_apple"))
      for value, how in (("1e307", "out of range"), ("-1e307", "out of range"), ("1e12", "out of range"), ("9e999", "unexpected float"), ("x'00'", "unexpected bytes"))),
    *((f"UPDATE {OBJ} SET {column} = {value} WHERE Z_PK = {pk}", f"{name}: text that cannot be stored unchanged")
      for pk, column, name in ((10, "ZTITLE1", "title"), (30, "ZTITLE", "attachments")) for value in ("'a' || char(0) || 'b'", "CAST(x'61ff' AS TEXT)")),
    *((f"UPDATE {OBJ} SET ZMEDIA = {value} WHERE Z_PK = 30", f"media_pk: unexpected {kind}")
      for value, kind in (("'31a'", "str"), ("31.5", "float"), ("x'31'", "bytes"))),
    (f"UPDATE {OBJ} SET ZIDENTIFIER = 'IMG' || char(0), ZMEDIA = NULL WHERE Z_PK = 30", "attachment: no usable id"),
    *((f"UPDATE {OBJ} SET ZIDENTIFIER = {value} WHERE Z_PK = 30", "attachment: no usable id") for value in ("''", "' '", "NULL", "x'494d47'")),
    *((f"UPDATE {OBJ} SET ZIDENTIFIER = 'IMG-CLOUD-MISSING', ZMARKEDFORDELETION = {flag} WHERE Z_PK = 30", "attachment: two have the same id") for flag in (0, 1)),
    *((f"UPDATE {OBJ} SET ZMARKEDFORDELETION = {flag} WHERE Z_PK = {pk}", "marked_for_deletion: not 0, 1 or unset") for pk in (30, 10) for flag in ("2", "-1", "'yes'")),
    *((f"UPDATE {OBJ} SET {column} = {flag} WHERE Z_PK = 10", f"{name}: not 0, 1 or unset")
      for column, name in (("ZISPASSWORDPROTECTED", "locked"), ("ZISPINNED", "pinned")) for flag in ("2", "-1", "0.5", "'yes'", "x'01'")),
])
def test_a_malformed_value_sets_only_its_note_aside(notes, tmp_path, change, why, known):
    good, entry = shutil.copy(notes.path, tmp_path / "good"), None
    if known:
        notes.run()
        entry = notes.mark["notes"][SHARED]
    was = notes.current.get(SHARED)
    notes.sql(change)
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert notes.run() == counts(new=1 if known else 14, stuck=6)           # the others go on
    assert notes.mark["stuck"][SHARED] == f"{why} (since {DAY})" and notes.mark["stuck"].keys() == UNREADABLE | {SHARED}
    assert notes.run(today=NEXT_DAY) == counts(stuck=6) and notes.mark["stuck"][SHARED] == f"{why} (since {DAY})"
    assert notes.current.get(SHARED) == was and notes.mark["notes"].get(SHARED) == entry
    shutil.copy(good, notes.path)
    assert notes.run() == counts(new=1 if known else 2, stuck=5)            # row 11 has its old title again, and row 10 is sent if it never was
    same_notes(notes)


def test_the_same_attachment_id_in_two_notes_is_no_conflict_inside_either(notes):
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'PDF-MARKUP' WHERE Z_PK = 30")       # row 11 has an attachment with this id
    assert notes.run() == counts(new=15, stuck=5)
    same_notes(notes)
    assert notes.run() == counts(stuck=5)


@pytest.mark.parametrize("change", ["ZNOTE = NULL", "ZNOTE = 999", "ZNOTE = 92", "ZNOTE = 92, ZACCOUNT1 = NULL", "ZACCOUNT1 = 90", "Z_ENT = NULL",
                                    "Z_ENT = 99, ZNOTE = NULL", "Z_ENT = 11"])
def test_an_unresolved_attachment_holds_only_the_note_that_misses_it(notes, change):
    """Rows 30 and 36 have the same id in two notes. Row 36 stays where it is, so what happens to row 30 says nothing about its note."""
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'PDF-MARKUP' WHERE Z_PK = 30")
    notes.run()
    note_92(notes, 90)
    was, entry, sent = notes.current[SHARED], notes.mark["notes"][SHARED], len(notes.wire.records)
    notes.sql(f"UPDATE {OBJ} SET {change} WHERE Z_PK = 30")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    notes.wire.next_batches = [cut(accepted=False)]
    with pytest.raises(httpx.ConnectError):
        notes.run()
    assert notes.run() == counts(new=1, stuck=6) and notes.run(today=NEXT_DAY) == counts(stuck=6)
    assert notes.mark["stuck"].keys() == UNREADABLE | {SHARED} and "attachment" in notes.mark["stuck"][SHARED] and DAY in notes.mark["stuck"][SHARED]
    assert notes.current[SHARED] == was and notes.mark["notes"][SHARED] == entry
    got = notes.current["NOTE-PARTNER-SHARED"]
    assert got["payload"]["title"] == "Good news" and files_of(got)["PDF-MARKUP"]["state"] == "rendered_fallback_archived"

    notes.sql(f"UPDATE {OBJ} SET Z_ENT = 5, ZNOTE = 10, ZACCOUNT1 = 1 WHERE Z_PK = 30")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Repaired' WHERE Z_PK = 10")
    notes.wire.next_batches = [cut(accepted=True)]
    with pytest.raises(httpx.ConnectError):
        notes.run()
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == sent + 2      # each note once
    assert files_of(notes.current[SHARED])["PDF-MARKUP"]["state"] == "local_bytes_archived"
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 92")
    same_notes(notes)


@ATTACHMENT_WITHOUT_ID
@NO_ID
def test_an_attachment_that_lost_its_id_too_is_not_a_removal(notes, change, value):
    notes.run()
    was, entry = notes.current[SHARED], notes.mark["notes"][SHARED]
    notes.sql(f"UPDATE {OBJ} SET {change}, ZIDENTIFIER = {value} WHERE Z_PK = 30")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=6), counts(stuck=6)]                       # note 11 misses none of its own
    assert notes.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: {NOT_LISTED}" and "NOTE-PARTNER-SHARED" not in notes.mark["stuck"]
    assert notes.current[SHARED] == was and notes.mark["notes"][SHARED] == entry
    notes.sql(f"UPDATE {OBJ} SET Z_ENT = 5, ZNOTE = 10, ZIDENTIFIER = 'IMG-DOWNLOADED' WHERE Z_PK = 30")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 16
    same_notes(notes)
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 30")                          # the control
    assert notes.run() == counts(new=1, stuck=5) and "IMG-DOWNLOADED" not in files_of(notes.current[SHARED])


@pytest.mark.parametrize("change, state", [
    ("SET ZMARKEDFORDELETION = 1", "marked_for_deletion"),                  # its own row says so: a removal, whatever another row does
    ("SET ZMARKEDFORDELETION = 2", None), ("SET ZFALLBACKPDFGENERATION = NULL", None), ("SET ZFALLBACKPDFGENERATION = 'GEN-9'", None),
    ("SET ZNOTE = NULL", None), ("SET ZACCOUNT1 = 90", None),
    (None, None),                                                           # no row of its own is left, so the unlinked one can be either
], ids=["deleted", "unsupported flag", "no reference", "no file", "no note", "another account", "no row"])
def test_the_other_note_waits_too_when_it_misses_its_own_attachment(notes, change, state):
    notes.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'PDF-MARKUP' WHERE Z_PK = 30")
    notes.run()
    partner, held = "NOTE-PARTNER-SHARED", {SHARED} if state else {SHARED, "NOTE-PARTNER-SHARED"}
    before, entries = dict(notes.current), dict(notes.mark["notes"])
    notes.sql(f"UPDATE {OBJ} SET ZNOTE = NULL WHERE Z_PK = 30")
    notes.sql(f"UPDATE {OBJ} {change} WHERE Z_PK = 36" if change else f"DELETE FROM {OBJ} WHERE Z_PK = 36")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert notes.run() == counts(new=1 if state else 0, stuck=5 + len(held)) and notes.run() == counts(stuck=5 + len(held))
    assert notes.mark["stuck"].keys() == UNREADABLE | held
    assert all(notes.current[i] == before[i] and notes.mark["notes"][i] == entries[i] for i in held)
    if state:
        assert files_of(notes.current[partner])["PDF-MARKUP"]["state"] == state

    notes.sql(f"UPDATE {OBJ} SET ZNOTE = 10 WHERE Z_PK = 30")
    if change:
        notes.sql(f"UPDATE {OBJ} SET ZNOTE = 11, ZACCOUNT1 = 1, ZMARKEDFORDELETION = 0, ZFALLBACKPDFGENERATION = 'GEN-1' WHERE Z_PK = 36")
    assert notes.run() == counts(new=1, stuck=5) and notes.run() == counts(stuck=5)
    assert notes.current[SHARED] == before[SHARED] and notes.current[partner]["payload"]["title"] == "Good news"
    assert ("PDF-MARKUP" in files_of(notes.current[partner])) is bool(change)
    same_notes(notes)


def test_an_unset_deletion_flag_is_not_a_deletion(notes):
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = NULL WHERE ZMARKEDFORDELETION = 0")
    assert notes.run() == counts(new=15, stuck=5)
    same_notes(notes)
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = 0 WHERE ZMARKEDFORDELETION IS NULL")
    assert notes.run() == counts(stuck=5)                                   # it says the same, so it is no new version


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("flag", [None, 0, 1, 2, -1])
def test_only_a_lock_of_1_takes_a_readable_text_away(notes, flag, known):
    if known:
        notes.run()
    was, entry = notes.current.get(SHARED), notes.mark["notes"][SHARED] if known else None
    notes.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = ? WHERE Z_PK = 10", flag)
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = x'" + NEW_TEXT + "' WHERE ZNOTE = 10")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    sure = flag in (None, 0, 1)
    assert notes.run() == counts(new=(2 if known else 15) - (not sure), stuck=5 if sure else 6) and notes.run()["new"] == 0
    assert notes.current["NOTE-PARTNER-SHARED"]["payload"]["title"] == "Good news"
    if sure:
        got = notes.current[SHARED]["payload"]
        assert (got["locked"], got["body_state"], got["body"]) == ((True, "locked_encrypted", None) if flag else (False, "readable_text", "New text"))
        same_notes(notes)
    else:
        assert notes.mark["stuck"][SHARED] == f"locked: not 0, 1 or unset (since {DAY})"
        assert notes.current.get(SHARED) == was and notes.mark["notes"].get(SHARED) == entry

    sent = len(notes.wire.records)
    notes.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = 0 WHERE Z_PK = 10")
    if flag not in (None, 0):
        for accepted in (False, True):                                      # the text arrives once, although the answer is lost twice
            notes.wire.next_batches = [cut(accepted)]
            with pytest.raises(httpx.ConnectError):
                notes.run()
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == sent + (flag not in (None, 0))
    assert notes.current[SHARED]["payload"]["body"] == "New text"
    same_notes(notes)


def test_a_locked_note_with_an_unreliable_lock_waits_too(notes):
    notes.run()
    was = notes.current["NOTE-LOCKED"]
    for flag in (2, -1):
        notes.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = ? WHERE Z_PK = 14", flag)
        assert notes.run() == counts(stuck=6) and notes.current["NOTE-LOCKED"] == was
    notes.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = 1 WHERE Z_PK = 14")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15


def test_a_locked_note_with_a_malformed_body_waits_too(notes):
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = 123 WHERE ZNOTE = 14")
    assert notes.run() == counts(new=14, stuck=6) and "zdata" in notes.mark["stuck"]["NOTE-LOCKED"]


def test_a_failure_that_is_not_about_a_note_ends_the_run(notes, monkeypatch):
    notes.run()
    kept = json.dumps(notes.mark)
    for error in (MemoryError, OSError, RuntimeError):
        def fails(*_, **__):
            raise error("not about this note")
        with monkeypatch.context() as m:
            m.setattr(apple_notes, "decode_raw_note_zdata_independently", fails)
            with pytest.raises(error):
                notes.run()
        assert json.dumps(notes.mark) == kept
    assert notes.run() == counts(stuck=5)


def test_a_missing_reference_or_file_stays_unknown(notes):
    notes.sql(f"UPDATE {OBJ} SET ZMEDIA = NULL WHERE Z_PK = 30")
    assert notes.run() == counts(new=15, stuck=6)                           # nothing better is known, so the note is sent with what is
    got = files_of(notes.current[SHARED])["IMG-DOWNLOADED"]
    assert (got["state"], got["media_id"], got["uti"]) == ("reference_missing", None, "public.jpeg")
    assert notes.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: reference_missing (since {DAY})"
    assert '_pk"' not in json.dumps(notes.wire.records)                     # where the store put a row is not said
    for nowhere in (None, 999):                                             # a number that leads to no media says as little as none
        notes.sql(f"UPDATE {OBJ} SET ZMEDIA = ? WHERE Z_PK = 30", nowhere)
        assert notes.run() == counts(stuck=6)
    notes.sql(f"UPDATE {OBJ} SET ZMEDIA = 31 WHERE Z_PK = 30")
    assert notes.run() == counts(new=1, stuck=5)
    same_notes(notes)

    # the ledger has the bytes now: neither a lost reference nor a lost file replaces that version
    sent, file = len(notes.wire.records), notes.path.parent / JPEG_PATH
    notes.sql(f"UPDATE {OBJ} SET ZMEDIA = NULL WHERE Z_PK = 30")
    assert notes.run() == counts(stuck=6)
    notes.sql(f"UPDATE {OBJ} SET ZMEDIA = 31 WHERE Z_PK = 30")
    file.unlink()
    assert notes.run() == counts(stuck=6) and len(notes.wire.records) == sent
    file.write_bytes(JPEG)
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == sent

    late = notes.path.parent / f"Accounts/{ACCOUNT}/Media/MEDIA-CLOUD-MISSING/GEN-1/cloud-only.jpeg"      # a file that arrives later
    late.parent.mkdir(parents=True)
    late.write_bytes(b"LATE")
    assert notes.run() == counts(new=1, stuck=5) and b"LATE" in notes.wire.files.values()
    same_notes(notes)
    assert "placeholder" not in json.dumps(notes.wire.records)


@pytest.mark.parametrize("damaged", [None, "ZSERVERRECORDDATA", "ZREPLICAIDTOUSERIDDICTDATA"])
def test_an_attachment_row_with_another_number_is_no_change(notes, damaged):
    """Rows 30 and 34 have files, so the list of files has two that could change places. Rows 31 and 33 are the media of 30 and 32."""
    notes.run()
    was, entry = notes.current[SHARED], notes.mark["notes"][SHARED]
    assert [b["name"] for b in was["blobs"]] == ["FallbackImage.png", "diagram.jpeg"]      # DRAW-RENDERED, IMG-DOWNLOADED
    if damaged:
        notes.sql(f"UPDATE {OBJ} SET {damaged} = x'00' WHERE Z_PK = 10")
    for pk in (31, 33, 30, 32, 34):
        row = rebuild(notes, pk)
        assert [notes.run() for _ in range(2)] == [counts(stuck=5)] * 2 and notes.mark["notes"][SHARED] == entry and len(notes.wire.records) == 15
    del notes.wire.cursors[NOTES]                                           # sent again from the start: the same record, but for the time of the scan
    assert notes.run() == counts(new=15, stuck=5) and notes.current[SHARED] == {**was, "t_captured_ms": notes.mark["scan_ms"]}
    same_notes(notes)

    notes.sql(f"UPDATE {OBJ} SET ZTITLE = 'Renamed' WHERE Z_PK = ?", row)     # the controls: what is said about one, its media, and its bytes
    assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)] and files_of(notes.current[SHARED])["DRAW-RENDERED"]["title"] == "Renamed"
    notes.sql(f"UPDATE {OBJ} SET ZGENERATION1 = 'GEN-2' WHERE ZIDENTIFIER = 'MEDIA-CLOUD-MISSING'")
    assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)]
    assert files_of(notes.current[SHARED])["IMG-CLOUD-MISSING"]["generation"] == "GEN-2"
    (notes.path.parent / JPEG_PATH).write_bytes(b"OTHER")
    assert [notes.run() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)] and b"OTHER" in notes.wire.files.values()
    same_notes(notes)


def test_only_what_the_ledger_has_holds_a_note_back(notes):
    """A new attachment whose file is not here yet does not keep the new text back. An archived one that lost its note does."""
    notes.run()
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZNOTE, ZTYPEUTI, ZMEDIA, ZACCOUNT1) VALUES (60, 5, 'IMG-NEW', 10, 'public.jpeg', 61, 1)")
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZFILENAME, ZGENERATION1) VALUES (61, 11, 'MEDIA-NEW', 'new.jpeg', 'GEN-1')")
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", encode_note_zdata([REPLICA_YOU_MAC], [{"text": "New text", "replica": 1, "at": NOON}]))
    assert notes.run() == counts(new=1, stuck=5)
    assert notes.current[SHARED]["payload"]["body"] == "New text" and files_of(notes.current[SHARED])["IMG-NEW"]["state"] == "local_file_missing"

    notes.sql(f"UPDATE {OBJ} SET ZNOTE = NULL WHERE Z_PK = 30")
    assert notes.run() == counts(stuck=6) and "IMG-DOWNLOADED" in files_of(notes.current[SHARED])
    notes.sql(f"UPDATE {OBJ} SET ZNOTE = 10 WHERE Z_PK = 30")
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 16
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 30")                         # the control: removed from the note
    assert notes.run() == counts(new=1, stuck=5) and "IMG-DOWNLOADED" not in files_of(notes.current[SHARED])


def move(notes: Source, note: int, owner: int | None) -> None:
    """The archived IMG-DOWNLOADED now names this note and this account."""
    notes.sql(f"UPDATE {OBJ} SET ZNOTE = ?, ZACCOUNT1 = ? WHERE Z_PK = 30", note, owner)


def note_92(notes: Source, account: int | None) -> None:
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, 'OTHER')")
    notes.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZCREATIONDATE3, ZACCOUNT7) VALUES (92, 12, 'NOTE-92', 'Private title', 1, ?)", account)


@pytest.mark.parametrize("owner, account", [(1, 90), (1, None), (1, 999), (None, 90), (90, None), (None, None), (999, 999)])
def test_an_attachment_and_its_note_in_different_accounts_is_a_conflict_not_a_removal(notes, monkeypatch, owner, account):
    """The note it names exists, but not surely in the account of the attachment. So it is not known that it left the note it was delivered with."""
    notes.run()
    was, entry = notes.current[SHARED], notes.mark["notes"][SHARED]
    note_92(notes, account)
    move(notes, 92, owner)
    file = notes.path.parent / JPEG_PATH.replace(ACCOUNT, "OTHER")
    file.parent.mkdir(parents=True)
    file.write_bytes(b"UNRELATED-19-BYTES!")
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", encode_note_zdata([REPLICA_YOU_MAC], [{"text": "New text", "replica": 1, "at": NOON}]))
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    opened, real = [], os.open
    monkeypatch.setattr(os, "open", lambda path, *a, **k: (opened.append(os.fspath(path)), real(path, *a, **k))[1])

    assert notes.run() == counts(new=1, stuck=6)                            # the healthy note goes on
    assert notes.wire.records[-1]["payload"]["title"] == "Good news"
    assert notes.run(today=NEXT_DAY) == counts(stuck=6)
    assert notes.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: it and its note do not share a known account (since {DAY})"
    assert notes.current[SHARED] == was and notes.mark["notes"][SHARED] == entry
    assert not any(word in json.dumps([notes.wire.cursors, notes.wire.records]) for word in ("OTHER", "NOTE-92", "Private title"))
    assert "OTHER" not in opened and b"UNRELATED-19-BYTES!" not in notes.wire.files.values()
    other = Source(notes.path, source="mac:apple-notes:other", account_id="OTHER")         # the other account does not get it either
    assert other.run()["new"] == 0 and other.wire.files == {}
    assert not any(word in json.dumps(other.wire.cursors) for word in (SHARED, "IMG-DOWNLOADED", ACCOUNT))

    move(notes, 10, 1)
    assert notes.run() == counts(new=1, stuck=5)                            # repaired: the text that waited arrives, with the attachment
    got = notes.current[SHARED]
    assert got["payload"]["body"] == "New text" and files_of(got)["IMG-DOWNLOADED"]["state"] == "local_bytes_archived"
    assert notes.run() == counts(stuck=5)


@pytest.mark.parametrize("conflict", [False, True], ids=["at once", "after a conflict"])
@pytest.mark.parametrize("how", ["other note", "other account", "row deleted", "marked for deletion"])
def test_an_attachment_that_surely_left_its_note_is_a_removal(notes, how, conflict):
    notes.run()
    note_92(notes, 90)
    if conflict:
        move(notes, 92, 1)
        assert notes.run() == counts(stuck=6)
    if how == "other note":
        move(notes, 11, 1)
    elif how == "other account":                                            # the attachment and its new note agree
        move(notes, 92, 90)
    else:
        notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 30" if how == "row deleted" else f"UPDATE {OBJ} SET ZNOTE = 92, ZMARKEDFORDELETION = 1 WHERE Z_PK = 30")
    assert notes.run() == counts(new=2 if how == "other note" else 1, stuck=5) and SHARED not in notes.mark["stuck"]
    assert "IMG-DOWNLOADED" not in files_of(notes.current[SHARED]) and "attachment IMG-DOWNLOADED" not in notes.mark["notes"][SHARED][2]
    assert "gone" not in notes.current[SHARED] and "DRAW-RENDERED" in files_of(notes.current[SHARED])
    assert [i for i, r in notes.current.items() if "IMG-DOWNLOADED" in files_of(r)] == (["NOTE-PARTNER-SHARED"] if how == "other note" else [])
    assert not any(word in json.dumps([notes.wire.cursors, notes.wire.records]) for word in ("OTHER", "NOTE-92", "Private title"))
    assert notes.run() == counts(stuck=5)


@pytest.mark.parametrize("how", ["row deleted", "other note"])
@pytest.mark.parametrize("of", [2, 10, 31, 40], ids=["folder", "its own note", "media", "hashtag"])
def test_a_row_of_another_kind_with_the_id_of_an_attachment_is_not_where_it_went(notes, of, how):
    """If it was, the note would wait for an attachment that is gone, and every later edit with it."""
    name = take_id(notes, 30, of)
    note = name if of == 10 else SHARED
    assert [notes.run(), notes.run()] == [counts(new=15, stuck=5), counts(stuck=5)]
    assert files_of(notes.current[note])[name]["state"] == "local_bytes_archived"
    if how == "other note":
        move(notes, 11, 1)
    else:
        notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 30")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'B' WHERE Z_PK = 10")
    assert [notes.run() for _ in range(2)] == [counts(new=2 if how == "other note" else 1, stuck=5), counts(stuck=5)]
    assert notes.current[note]["payload"]["title"] == "B" and name not in files_of(notes.current[note])
    same_notes(notes)


@pytest.mark.parametrize("note", [10, None, 92], ids=["in place", "no note", "note of another account"])
@pytest.mark.parametrize("flag", [None, 0, 1, 2, -1, "yes"])
def test_only_a_flag_of_1_takes_an_archived_attachment_away(notes, flag, note):
    notes.run()
    was, entry = notes.current[SHARED], notes.mark["notes"][SHARED]
    note_92(notes, 90)
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = ?, ZNOTE = ? WHERE Z_PK = 30", flag, note)
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 10", encode_note_zdata([REPLICA_YOU_MAC], [{"text": "New text", "replica": 1, "at": NOON}]))
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    sure = flag == 1 or note == 10 and flag in (None, 0)
    assert notes.run() == counts(new=2 if sure else 1, stuck=5 if sure else 6) and notes.run()["new"] == 0
    assert notes.current["NOTE-PARTNER-SHARED"]["payload"]["title"] == "Good news"
    if sure:
        got = notes.current[SHARED]
        assert got["payload"]["body"] == "New text" and ("attachment IMG-DOWNLOADED" in notes.mark["notes"][SHARED][2]) is (flag != 1)
        assert files_of(got).get("IMG-DOWNLOADED", {}).get("state") == (None if note != 10 else "marked_for_deletion" if flag == 1 else "local_bytes_archived")
    else:
        assert SHARED in notes.mark["stuck"] and notes.current[SHARED] == was and notes.mark["notes"][SHARED] == entry
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = 0, ZNOTE = 10 WHERE Z_PK = 30")
    assert notes.run() == counts(new=0 if sure and flag != 1 else 1, stuck=5)
    assert notes.current[SHARED]["payload"]["body"] == "New text" and files_of(notes.current[SHARED])["IMG-DOWNLOADED"]["state"] == "local_bytes_archived"


def test_a_moved_attachment_with_an_unsupported_flag_holds_only_its_new_note(notes):
    """Its link says that it left the first note, whatever the flag means."""
    notes.run()
    move(notes, 11, 1)
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = 2 WHERE Z_PK = 30")
    assert notes.run() == counts(new=1, stuck=6) and "IMG-DOWNLOADED" not in files_of(notes.current[SHARED])
    assert "marked_for_deletion" in notes.mark["stuck"]["NOTE-PARTNER-SHARED"]
    notes.sql(f"UPDATE {OBJ} SET ZMARKEDFORDELETION = 0 WHERE Z_PK = 30")
    assert notes.run() == counts(new=1, stuck=5) and files_of(notes.current["NOTE-PARTNER-SHARED"])["IMG-DOWNLOADED"]["state"] == "local_bytes_archived"


def test_an_attachment_of_another_account_under_our_other_note_holds_both(notes):
    notes.run()
    note_92(notes, 90)
    move(notes, 11, 90)
    assert notes.run() == counts(stuck=7) and len(notes.wire.records) == 15
    assert "share a known account" in notes.mark["stuck"][SHARED] and notes.mark["stuck"].keys() == UNREADABLE | {SHARED, "NOTE-PARTNER-SHARED"}
    move(notes, 10, 1)
    assert notes.run() == counts(stuck=5) and len(notes.wire.records) == 15


def test_a_note_without_a_usable_time_or_title_waits(notes):
    notes.sql(f"UPDATE {OBJ} SET ZCREATIONDATE3 = NULL, ZMODIFICATIONDATE1 = NULL WHERE Z_PK = 10")
    notes.sql(f"UPDATE {OBJ} SET ZMODIFICATIONDATE1 = 'soon' WHERE Z_PK = 11")
    notes.sql(f"UPDATE {OBJ} SET ZTITLE1 = x'ff' WHERE Z_PK = 12")
    assert notes.run() == counts(new=12, stuck=8)
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 12")
    assert notes.run() == counts(stuck=7, lost=1) and not any(r.get("gone") for r in notes.wire.records)      # it never arrived: lost, not deleted


def test_new_display_names_change_no_identity(notes):
    notes.run()
    before = set(notes.current)
    notes.sql(f"UPDATE {OBJ} SET ZTITLE2 = 'Renamed folder' WHERE Z_PK = 3")
    notes.sql(f"UPDATE {OBJ} SET ZUSERRECORDNAME = '_renamed' WHERE Z_PK = 1")
    assert notes.run() == counts(new=2, stuck=5) and set(notes.current) == before
    assert {i for i, r in notes.current.items() if r["payload"]["folder_title"] == "Renamed folder"} == {"NOTE-PARTNER-SHARED", "NOTE-UNMAPPED-COLLISION"}


# ───────────── failed batches ─────────────

@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize("which", ["chrome", "notes"])
def test_a_run_that_breaks_off_continues_where_the_service_stands(chrome, notes, which, accepted):
    s, total, stuck = (chrome, 19, 0) if which == "chrome" else (notes, 15, 5)
    for n in range(1, 5):
        s.wire.cursors.clear(), s.wire.records.clear()
        s.wire.next_batches = [None] * (n - 1) + [cut(accepted)]
        with pytest.raises(httpx.ConnectError):
            s.run(page_size=5 if which == "chrome" else 4)
        if s.source in s.wire.cursors:          # the bookmark covers what arrived, and nothing else
            assert len(s.wire.records) == (s.mark["id"] if which == "chrome" else len(s.mark["notes"]))
        else:
            assert s.wire.records == []
        s.run()
        assert len(s.wire.records) == len(s.current) == total and len(s.mark["stuck"]) == stuck


@pytest.mark.parametrize("status, body", [(500, {"detail": "x"}), (401, {"detail": "x"}), (403, {"error": "not_authorized", "denied": []}), (422, {"error": "bad_batch", "bad": []}),
                                          (422, {"error": "bad_batch", "bad": [{"line": 1, "error": "x"}]})])
def test_an_answer_about_the_whole_batch_ends_the_run(chrome, notes, status, body):
    for s in (chrome, notes):
        s.wire.next_batches = [says(status, body)]
        with pytest.raises(UploadError) as e:
            s.run()
        assert e.value.status == status and s.wire.batches == 1 and s.wire.records == [] and s.wire.cursors == {}
        assert s.run()["new"] == (19 if s is chrome else 15)


def test_a_withheld_bookmark_is_not_a_first_run_and_opens_nothing(chrome, notes, monkeypatch):
    for s in (chrome, notes):
        s.run()
        kept, batches = json.dumps(s.wire.cursors), s.wire.batches
        s.wire.denied = [{"source": s.source, "activity": "access", "party": "dev", "reason": "revoked"}]
        with pytest.raises(UploadError) as e, monkeypatch.context() as m:
            m.setattr(adapter, "snapshot", None)                            # calling it would be another error
            s.run()
        assert e.value.status == 403 and s.wire.batches == batches and json.dumps(s.wire.cursors) == kept


def test_files_go_through_the_client_with_their_source(notes):
    notes.wire.says_all_held = True                                         # they were removed after that answer: 409, then everything again
    assert notes.run() == counts(new=15, stuck=5) and notes.wire.batches == 2
    assert len(notes.wire.files) == 3 and set(notes.wire.file_sources.values()) == {NOTES}


def test_a_file_that_is_too_large_sets_only_its_note_aside(notes):
    notes.wire.max_file = 20                                                # the annotated PDF has 30 bytes
    assert notes.run() == counts(new=14, stuck=6)
    assert "size limit" in notes.mark["stuck"]["NOTE-PARTNER-SHARED"]
    notes.wire.max_file = 100
    assert notes.run() == counts(new=1, stuck=5)
    same_notes(notes)


# ───────────── the real service ─────────────

@pytest.fixture
def service(request, tmp_path):
    """`env` of conftest.py and both sources on it, through the plain Client: every file must name its source."""
    try:
        env = request.getfixturevalue("env")
    except pytest.FixtureLookupError:
        pytest.skip("the real service needs conftest.py and LOCAL_HELPER_TEST_DSN")
    client = Client(token=env.w.headers["Authorization"].removeprefix("Bearer "), http=env.http)
    return (env, Source(Path(build_primary_chrome_fixture(tmp_path / "svc-chrome")["history_path"]), client),
            Source(Path(build_primary_notes_fixture(tmp_path / "svc-notes")["note_store_path"]), client, NOTES))


def decide(env, source: str, effect: str) -> None:
    from local_helper import authorization
    with env.pool.connection() as conn:
        authorization.decide(conn, source, authorization.RETAIN, authorization.HERE, effect)


def stored(env, source: str) -> dict[str, dict]:
    return {r["ext_id"]: r["payload"] for r in env.r.get("/v1/records", source=source, limit=1000)["records"]}


def test_service_stores_both_once_and_keeps_their_versions(service):
    env, chrome, notes = service
    assert chrome.run(page_size=5) == counts(new=19) and notes.run(page_size=4) == counts(new=15, stuck=5)
    assert chrome.run() == counts() and notes.run() == counts(stuck=5)
    env.w.upload([], cursors={CHROME: None, NOTES: None})                   # without a bookmark everything is sent again, and nothing is stored
    assert chrome.run() == counts(same=19) and notes.run() == counts(same=15, stuck=5)
    assert (len(stored(env, CHROME)), len(stored(env, NOTES))) == (19, 15)
    file = env.http.get(f"/v1/blobs/sha256:{hashlib.sha256(JPEG).hexdigest()}", headers=env.r.headers)
    assert file.status_code == 200 and file.content == JPEG
    said = {s["source_id"]: s for s in env.w.status()["sources"]}
    assert said[CHROME]["stuck"] == [] and len(said[NOTES]["stuck"]) == 5

    body = stored(env, NOTES)[SHARED]["body"]
    notes.sql("UPDATE ZICNOTEDATA SET ZDATA = x'00ff' WHERE ZNOTE = 10")
    assert notes.run() == counts(stuck=6) and stored(env, NOTES)[SHARED]["body"] == body
    notes.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")
    assert notes.run() == counts(new=1, stuck=5) and SHARED not in stored(env, NOTES)
    assert env.scalar("SELECT count(*) FROM records WHERE source_id = %s AND ext_id = %s", NOTES, SHARED) == 2
    chrome.visit(21)
    assert chrome.run() == counts(new=1, lost=1)
    assert "an upper bound" in next(s for s in env.w.status()["sources"] if s["source_id"] == CHROME)["lost"][0]


def test_service_files_of_two_sources_409_413_and_refusal(service, monkeypatch, tmp_path):
    env, _, notes = service
    second = Source(Path(build_primary_notes_fixture(tmp_path / "second")["note_store_path"]), notes.client, "mac:apple-notes:second")
    (second.path.parent / JPEG_PATH).write_bytes(b"SECOND")
    settings, limit, post, put = env.http.app.state.settings, env.http.app.state.settings.max_blob_bytes, env.http.post, env.http.put
    lied, sent = [], []

    def held_once(path, **more):
        if path == "/v1/blobs/held" and not lied:                           # the files go away between this answer and the batch
            lied.append(path)
            return httpx.Response(200, json={"held": more["json"]["sha256"], "missing": []})
        return post(path, **more)

    def watched(path, **more):
        answer = put(path, **more)
        sent.append((more["headers"].get("Local-Helper-Source"), "/blobs/" in path, answer.status_code))
        return answer
    monkeypatch.setattr(env.http, "post", held_once)
    monkeypatch.setattr(env.http, "put", watched)
    try:
        object.__setattr__(settings, "max_blob_bytes", 20)
        assert notes.run() == counts(new=14, stuck=6)
        assert (None, False, 409) in sent and (NOTES, True, 413) in sent and (NOTES, True, 201) in sent
        object.__setattr__(settings, "max_blob_bytes", limit)

        decide(env, second.source, "deny")
        sent.clear()
        with pytest.raises(UploadError) as e:                               # withheld already in the answer about the bookmark
            second.run()
        assert e.value.status == 403 and sent == []
        assert notes.run() == counts(new=1, stuck=5) and stored(env, NOTES).keys() == {n["id"] for n in read_raw_apple_notes(notes.path)["notes"]}
        decide(env, second.source, "allow")

        exchange = second.client.exchange

        def then_refused(sources):
            answer = exchange(sources)
            decide(env, second.source, "revoke")
            return answer
        monkeypatch.setattr(second.client, "exchange", then_refused)
        with pytest.raises(UploadError) as e:                               # refused between that answer and the first file
            second.run()
        assert e.value.status == 403 and sent[-1] == (second.source, True, 403)
        assert env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", hashlib.sha256(b"SECOND").hexdigest()) == 0
        monkeypatch.setattr(second.client, "exchange", exchange)
        decide(env, second.source, "allow")
        assert second.run() == counts(new=15, stuck=5) and (second.source, True, 201) in sent
        assert {s for s, is_file, _ in sent if is_file} == {NOTES, second.source}
    finally:
        object.__setattr__(settings, "max_blob_bytes", limit)


def test_service_does_not_bring_erased_visits_back(service):
    from local_helper import erase
    env, chrome, _ = service
    chrome.run()
    start, end = (datetime.fromtimestamp((BASE_MS + ms) / 1000, timezone.utc) for ms in (500, 1500))
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(start, end, source=CHROME), by="test", screenpipe=None)
    env.w.upload([], cursors={CHROME: None})
    assert chrome.run() == counts(same=18, refused=1) and "g1:1" not in stored(env, CHROME)


# ───────────── the report ─────────────

def test_the_report_names_the_baseline_and_every_state():
    page = (ROOT / "docs" / "chronicle-adapter.md").read_text(encoding="utf-8")
    for word in (PINNED_COMMIT, "MIT", "CHRONICLE_DIR", "LOCAL_HELPER_TEST_DSN", "#26", "#27", "#32", "local_bytes_archived", "rendered_fallback_archived",
                 "local_file_missing", "reference_missing", "non_file_inline_object", "marked_for_deletion", "unproven", "schema_gaps", "visit_duration"):
        assert word in page, word
    assert "/Users/" not in page
