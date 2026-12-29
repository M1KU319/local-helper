"""Verification tests for #40 Apple Notes snapshot, sharing, deleted fragments, attachments & scan cost (Refs #40)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest

from evaluation.chronicle.harness import PINNED_COMMIT, compare_three_layers
from evaluation.chronicle.notes_fidelity import (
    DECOY_CONTACT_ID,
    DECOY_CONTACT_PHONE_E164,
    HARNESS_BASELINE_COMMIT,
    NOON,
    REPLICA_YOU_MAC,
    analyze_apple_notes_row_losses,
    build_boundary_notes_fixture,
    build_decoy_contacts_home,
    build_primary_notes_fixture,
    build_scale_notes_fixture,
    build_schema_drift_fixtures,
    build_wal_probe_fixture,
    classify_apple_notes_skip_reason,
    decode_raw_note_zdata_independently,
    encode_note_zdata,
    evaluate_single_notes_db,
    read_raw_apple_notes,
    run_apple_notes_fidelity_evaluation,
)

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_PATH = ROOT / "evaluation" / "chronicle" / "apple_notes_fidelity_6caefe2.json"
DOC_PATH = ROOT / "docs" / "notes-fidelity.md"
DOCS_README = ROOT / "docs" / "README.md"


def test_raw_decoder_requires_positive_structure_for_empty_body_and_rejects_malformed_blobs():
    """Zero-length blob, empty gzip, and missing document/note/text MUST NOT decode as verified empty_body."""
    # 1. Zero-length blob -> corrupt_decode_error (Python gzip.decompress(b"") silently returns b"")
    r_zero = decode_raw_note_zdata_independently(b"", locked=False)
    assert r_zero["body_state"] == "corrupt_decode_error"
    assert r_zero["live_text"] is None
    assert "EmptyBlobError" in r_zero["decode_error"]

    # 2. Empty gzip stream (valid gzip header/trailer, 0 decompressed bytes) -> unreadable_structure
    r_empty_gz = decode_raw_note_zdata_independently(gzip.compress(b"", mtime=0), locked=False)
    assert r_empty_gz["body_state"] == "unreadable_structure"
    assert r_empty_gz["live_text"] is None
    assert "EmptyGzipPayload" in r_empty_gz["decode_error"]

    # 3. Gzip of protobuf `08 00` (field 1=0, NO field 2 document) -> unreadable_structure
    r_no_doc = decode_raw_note_zdata_independently(gzip.compress(bytes.fromhex("08 00"), mtime=0), locked=False)
    assert r_no_doc["body_state"] == "unreadable_structure"
    assert r_no_doc["live_text"] is None
    assert "MissingDocumentMessage" in r_no_doc["decode_error"]

    # 4. Document present (`12 02 08 00`), NO field 3 note -> unreadable_structure
    r_no_note = decode_raw_note_zdata_independently(
        gzip.compress(bytes.fromhex("08 00 12 02 08 00"), mtime=0), locked=False
    )
    assert r_no_note["body_state"] == "unreadable_structure"
    assert r_no_note["live_text"] is None
    assert "MissingNoteMessage" in r_no_note["decode_error"]

    # 5. Document + note present (`1a 02 08 00`), NO explicit field 2 text -> unreadable_structure
    r_no_text = decode_raw_note_zdata_independently(
        gzip.compress(bytes.fromhex("08 00 12 04 1a 02 08 00"), mtime=0), locked=False
    )
    assert r_no_text["body_state"] == "unreadable_structure"
    assert r_no_text["live_text"] is None
    assert "MissingTextField" in r_no_text["decode_error"]

    # 6. Non-gzip corrupt bytes -> corrupt_decode_error
    r_corrupt = decode_raw_note_zdata_independently(b"corrupted-not-gzip-bytes", locked=False)
    assert r_corrupt["body_state"] == "corrupt_decode_error"
    assert r_corrupt["live_text"] is None
    assert "BadGzipFile" in r_corrupt["decode_error"]

    # 7. Missing ZDATA (NULL) and Locked note stay strictly distinct
    r_missing = decode_raw_note_zdata_independently(None, locked=False)
    assert r_missing["body_state"] == "missing_notedata"
    assert r_missing["live_text"] is None
    assert r_missing["decode_error"] is None

    r_locked = decode_raw_note_zdata_independently(b"ciphertext", locked=True)
    assert r_locked["body_state"] == "locked_encrypted"
    assert r_locked["live_text"] is None
    assert r_locked["decode_error"] is None

    # 8. Positive controls: explicit field 2 text="" inside document->note verifies empty_body
    r_explicit_min = decode_raw_note_zdata_independently(
        gzip.compress(bytes.fromhex("08 00 12 04 1a 02 12 00"), mtime=0), locked=False
    )
    assert r_explicit_min["body_state"] == "empty_body"
    assert r_explicit_min["live_text"] == ""
    assert r_explicit_min["decode_error"] is None

    r_explicit_full = decode_raw_note_zdata_independently(encode_note_zdata([REPLICA_YOU_MAC], []), locked=False)
    assert r_explicit_full["body_state"] == "empty_body"
    assert r_explicit_full["live_text"] == ""
    assert r_explicit_full["decode_error"] is None


# Hand-written wire bytes, independent of the module's own encoder. Tag = field number * 8 + wire type
# (0 varint, 1 fixed64, 2 length-delimited, 5 fixed32). All lengths used here stay below 128.
def _ld(field: int, payload: bytes) -> bytes:
    return bytes([field * 8 + 2, len(payload)]) + payload


def _fixed(field: int, payload: bytes) -> bytes:
    return bytes([field * 8 + {4: 5, 8: 1}[len(payload)]]) + payload


def _note_zdata(note: bytes) -> bytes:
    return gzip.compress(_ld(2, _ld(3, note)), mtime=0)


def _param_id(value: object) -> str:
    return value if isinstance(value, str) and value else type(value).__name__


_KEPT = _ld(2, b"Kept")
_EMPTY = _ld(2, b"")
# Length-delimited tags just outside and at the top of protobuf's field number range
_FIELD_2_POW_29 = b"\x82\x80\x80\x80\x10"
_FIELD_MAX = b"\xfa\xff\xff\xff\x0f"


@pytest.mark.parametrize(
    ("zdata", "field", "found", "expected"),
    [
        # A fixed-width payload that happens to be printable is not text
        (_note_zdata(_fixed(2, b"abcd")), "2 (text)", "fixed32", "length-delimited"),
        (_note_zdata(_fixed(2, b"abcdefgh")), "2 (text)", "fixed64", "length-delimited"),
        (_note_zdata(b"\x10\x07"), "2 (text)", "varint", "length-delimited"),
        (_note_zdata(_KEPT + _fixed(2, b"abcd")), "2 (text)", "fixed32", "length-delimited"),
        # Wrappers: the fixed-width payloads below are themselves well-formed inner messages
        (gzip.compress(b"\x10\x05", mtime=0), "2 (document)", "varint", "length-delimited"),
        (gzip.compress(_fixed(2, _ld(3, _ld(2, b"ab")) + b"\x08\x00"), mtime=0), "2 (document)", "fixed64", "length-delimited"),
        (gzip.compress(_ld(2, _fixed(3, _ld(2, b"hi"))), mtime=0), "3 (note)", "fixed32", "length-delimited"),
        (gzip.compress(_ld(2, b"\x18\x01"), mtime=0), "3 (note)", "varint", "length-delimited"),
        # Repeated fields and their integers, next to sound text and a sound first occurrence
        (_note_zdata(_KEPT + _ld(3, b"\x10\x04") + _fixed(3, b"\x10\x09\x20\x01")), "3 (substring)", "fixed32", "length-delimited"),
        (_note_zdata(_KEPT + _ld(3, _fixed(2, b"abcd") + b"\x20\x01")), "2 (substring length)", "fixed32", "varint"),
        (_note_zdata(_KEPT + _ld(3, b"\x10\x04" + _ld(4, b"\x01"))), "4 (substring tombstone)", "length-delimited", "varint"),
        (_note_zdata(_KEPT + b"\x20\x01"), "4 (clock)", "varint", "length-delimited"),
        (_note_zdata(_KEPT + _ld(4, _ld(1, b"") + b"\x08\x01")), "1 (clock replica)", "varint", "length-delimited"),
        (_note_zdata(_KEPT + _ld(5, b"\x08\x04") + _fixed(5, b"\x08\x04\x18\x00")), "5 (run)", "fixed32", "length-delimited"),
        (_note_zdata(_KEPT + _ld(5, _fixed(1, b"abcd"))), "1 (run length)", "fixed32", "varint"),
        (_note_zdata(_KEPT + _ld(5, b"\x08\x04" + _fixed(13, b"abcdefgh"))), "13 (run written-at)", "fixed64", "varint"),
    ],
    ids=_param_id,
)
def test_raw_decoder_reports_wrong_wire_type_instead_of_text_or_absence(zdata, field, found, expected):
    """A known field with the wrong wire type is neither readable text nor 'absent', and yields no partial counts."""
    dec = decode_raw_note_zdata_independently(zdata, locked=False)
    assert dec["body_state"] == "unreadable_structure"
    assert dec["decode_error"] == f"WireTypeMismatch: protobuf field {field} is {found}, expected {expected}"
    assert dec["live_text"] is None
    counts = ("live_chars", "tombstone_count", "tombstone_deleted_chars", "timed_run_count", "undated_run_count", "replica_count")
    assert [dec[k] for k in counts] == [0] * 6


@pytest.mark.parametrize(
    ("zdata", "field"),
    [
        # Text: neither the empty nor the non-empty value is proven, whichever comes last
        (_note_zdata(_EMPTY + _KEPT), "2 (text)"),
        (_note_zdata(_KEPT + _EMPTY), "2 (text)"),
        (_note_zdata(_EMPTY + _EMPTY), "2 (text)"),
        # Enclosing messages: an empty first one must not hide live text in the second
        (gzip.compress(_ld(2, _ld(3, _EMPTY)) + _ld(2, _ld(3, _KEPT)), mtime=0), "2 (document)"),
        (gzip.compress(_ld(2, _ld(3, _EMPTY) + _ld(3, _KEPT)), mtime=0), "3 (note)"),
        (gzip.compress(_ld(2, _ld(3, b"") + _ld(3, _KEPT)), mtime=0), "3 (note)"),
        # Singular fields behind the counts
        (_note_zdata(_KEPT + _ld(4, _ld(1, b"")) + _ld(4, _ld(1, b""))), "4 (clock)"),
        (_note_zdata(_KEPT + _ld(3, b"\x10\x04\x10\x09\x20\x01")), "2 (substring length)"),
        (_note_zdata(_KEPT + _ld(3, b"\x10\x04\x20\x00\x20\x01")), "4 (substring tombstone)"),
        (_note_zdata(_KEPT + _ld(5, b"\x08\x00\x08\x04")), "1 (run length)"),
        (_note_zdata(_KEPT + _ld(5, b"\x08\x04\x68\x01\x68\x02")), "13 (run written-at)"),
    ],
    ids=_param_id,
)
def test_raw_decoder_reports_repeated_singular_fields_as_ambiguous(zdata, field):
    dec = decode_raw_note_zdata_independently(zdata, locked=False)
    assert (dec["body_state"], dec["live_text"], dec["live_chars"]) == ("unreadable_structure", None, 0)
    assert dec["decode_error"] == f"RepeatedSingularField: protobuf field {field} occurs 2 times, expected at most once"


def test_raw_decoder_counts_every_occurrence_of_repeated_fields_up_to_varint_limits():
    """Substrings, runs and clock replicas may repeat; the largest 64-bit varint and a padded zero are valid."""
    note = (
        _KEPT
        + _ld(3, b"\x10\x04")
        + _ld(3, b"\x10\x05\x20\x01")
        + _ld(3, b"\x10" + b"\xff" * 9 + b"\x01" + b"\x20\x01")
        + _ld(3, b"\x10\x06\x20" + b"\x80" * 9 + b"\x00")
        + _ld(4, _ld(1, b"") * 3)
        + _ld(5, b"\x08\x02\x68\x01") * 2
        + _ld(5, b"\x08\x02")
    )
    dec = decode_raw_note_zdata_independently(_note_zdata(note), locked=False)
    assert (dec["body_state"], dec["live_text"], dec["decode_error"]) == ("readable_text", "Kept", None)
    assert (dec["tombstone_count"], dec["tombstone_deleted_chars"]) == (2, 5 + 2**64 - 1)
    assert (dec["replica_count"], dec["timed_run_count"], dec["undated_run_count"]) == (3, 2, 1)


def test_raw_decoder_keeps_unknown_fields_plain_and_empty_text():
    """Unknown fields are legitimate in all four wire types, repeated, and up to the highest field number."""
    unknown = _fixed(9, b"abcd") + _fixed(10, b"abcdefgh") + _ld(11, b"extra") + b"\x60\x07" + _FIELD_MAX + b"\x01x"
    for text, state in ((b"Kept", "readable_text"), (b"", "empty_body")):
        zdata = gzip.compress(unknown + _ld(2, unknown + _ld(3, unknown + _ld(2, text) + unknown)), mtime=0)
        dec = decode_raw_note_zdata_independently(zdata, locked=False)
        assert (dec["body_state"], dec["live_text"], dec["decode_error"]) == (state, text.decode(), None)


@pytest.mark.parametrize(
    ("zdata", "error"),
    [
        (_note_zdata(_KEPT)[:-9], "EOFError"),  # gzip stream cut short
        (gzip.compress(_ld(2, _ld(3, _KEPT))[:-1], mtime=0), "truncated length-delimited protobuf field"),
        (_note_zdata(b"\x15abc"), "truncated fixed-width protobuf field"),
        (_note_zdata(_KEPT + b"\x08\x80"), "truncated protobuf varint"),
        # 64-bit varints: an 11th byte, and a 10th byte above 1 (here a tombstone length and a tag)
        (_note_zdata(_KEPT + b"\x08" + b"\x80" * 10 + b"\x01"), "protobuf varint exceeds 64 bits"),
        (_note_zdata(_KEPT + _ld(3, b"\x10" + b"\xff" * 9 + b"\x02" + b"\x20\x01")), "protobuf varint exceeds 64 bits"),
        (_note_zdata(_KEPT + b"\x8a" + b"\x80" * 8 + b"\x02\x00"), "protobuf varint exceeds 64 bits"),
        (_note_zdata(_KEPT + b"\x00\x00"), "invalid protobuf field number 0"),
        (_note_zdata(_KEPT + _FIELD_2_POW_29 + b"\x01x"), "invalid protobuf field number 536870912"),
        (_note_zdata(_KEPT + b"\x0b"), "unsupported protobuf wire type 3"),
        (_note_zdata(_ld(2, b"\xff")), "UnicodeDecodeError"),
        (42, "NonBlobZdataError: ZDATA is int"),
        (0, "NonBlobZdataError: ZDATA is int"),
        (1.5, "NonBlobZdataError: ZDATA is float"),
        ("", "NonBlobZdataError: ZDATA is str"),
    ],
    ids=_param_id,
)
def test_raw_decoder_reports_malformed_and_non_blob_payloads_without_raising(zdata, error):
    dec = decode_raw_note_zdata_independently(zdata, locked=False)
    assert dec["body_state"] == "corrupt_decode_error"
    assert dec["live_text"] is None
    assert error in dec["decode_error"]
    # The lock flag still wins: whatever a locked row holds is not judged as corrupt
    assert decode_raw_note_zdata_independently(zdata, locked=True)["body_state"] == "locked_encrypted"


def test_unusable_zdata_rows_do_not_stop_the_scan_or_change_adjacent_notes(tmp_path):
    """INTEGER/REAL/TEXT/NULL/wrong-wire ZDATA is reported on its own row; the other rows stay identical."""
    fx = build_primary_notes_fixture(tmp_path / "primary")
    before = {n["id"]: n for n in fx["raw"]["notes"]}
    assert before["NOTE-MISSING-DATA"]["raw_zdata_storage"] == "absent"
    assert before["NOTE-ZERO-LEN-ZDATA"]["raw_zdata_storage"] == "blob"

    # note id -> (pk, SQL value, storage, byte size, body state, start of decode_error)
    wrong_wire = _note_zdata(_fixed(2, b"abcd"))
    changed = {
        "NOTE-SHARED-EDITS": (10, "42", "integer", None, "corrupt_decode_error", "NonBlobZdataError: ZDATA is int"),
        "NOTE-ALL-DELETED-SESSION": (12, "1.5", "real", None, "corrupt_decode_error", "NonBlobZdataError: ZDATA is float"),
        "NOTE-LOCKED": (14, "7", "integer", None, "locked_encrypted", None),
        "NOTE-CORRUPT-ZDATA": (15, "CAST(x'ff' AS TEXT)", "text", None, "corrupt_decode_error", "NonBlobZdataError: ZDATA is str"),
        "NOTE-TRASH-FOLDER": (18, "NULL", "null", None, "missing_notedata", None),
        "NOTE-UNMAPPED-COLLISION": (21, f"x'{wrong_wire.hex()}'", "blob", len(wrong_wire), "unreadable_structure", "WireTypeMismatch"),
    }
    conn = sqlite3.connect(fx["note_store_path"])
    try:
        for pk, value, *_ in changed.values():
            assert conn.execute(f"UPDATE ZICNOTEDATA SET ZDATA = {value} WHERE ZNOTE = ?", (pk,)).rowcount == 1
        conn.commit()
    finally:
        conn.close()

    raw = read_raw_apple_notes(Path(fx["note_store_path"]))
    assert raw["direct_note_count"] == len(raw["notes"]) == 15
    assert raw["attachments"] == fx["raw"]["attachments"]
    after = {n["id"]: n for n in raw["notes"]}
    for nid, (_pk, _value, storage, size, state, error) in changed.items():
        body = after[nid]["raw_body_analysis"]
        assert (after[nid]["raw_zdata_storage"], after[nid]["raw_zdata_bytes"], body["body_state"]) == (storage, size, state)
        assert body["live_text"] is None
        assert body["decode_error"] is None if error is None else body["decode_error"].startswith(error)
    untouched = before.keys() - changed.keys()
    assert len(untouched) == 9
    assert {nid: after[nid] for nid in untouched} == {nid: before[nid] for nid in untouched}


def test_independent_raw_notes_fixture_distinguishes_body_tombstones_empty_failure_and_attachments(tmp_path):
    """Independently verify all 15 synthetic notes, CRDT tombstones, 7-way empty/failure states, and 7 attachments."""
    fx = build_primary_notes_fixture(tmp_path / "primary")
    db_path = Path(fx["note_store_path"])

    # Independent zero-join SQLite count of ICNote rows
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        icnote_ent = conn.execute("SELECT Z_ENT FROM Z_PRIMARYKEY WHERE Z_NAME = 'ICNote'").fetchone()[0]
        direct_count = conn.execute(
            "SELECT COUNT(*) FROM ZICCLOUDSYNCINGOBJECT WHERE Z_ENT = ?", (icnote_ent,)
        ).fetchone()[0]
    finally:
        conn.close()

    assert direct_count == 15
    raw = fx["raw"]
    assert raw["direct_note_count"] == 15
    by_id = {n["id"]: n for n in raw["notes"]}
    assert len(by_id) == 15

    # 1. Deleted text CRDT tombstones carry deleted length ONLY (zero recoverable characters)
    shared_body = by_id["NOTE-SHARED-EDITS"]["raw_body_analysis"]
    assert shared_body["body_state"] == "readable_text"
    assert shared_body["tombstone_count"] == 2
    assert shared_body["tombstone_deleted_chars"] == 18
    assert shared_body["live_chars"] == 102

    all_del = by_id["NOTE-ALL-DELETED-SESSION"]["raw_body_analysis"]
    assert all_del["body_state"] == "readable_text"
    assert all_del["tombstone_count"] == 1
    assert all_del["tombstone_deleted_chars"] == 24

    # 2. Pre-2021 undated note has readable text but zero timed runs
    pre2021 = by_id["NOTE-PRE2021-UNDATED"]["raw_body_analysis"]
    assert pre2021["body_state"] == "readable_text"
    assert pre2021["timed_run_count"] == 0
    assert pre2021["undated_run_count"] == 2
    assert by_id["NOTE-PRE2021-UNDATED"]["has_server_record"] is False
    assert by_id["NOTE-PRE2021-UNDATED"]["has_replica_map"] is False

    # 3. Seven-way distinction: explicit-empty vs locked vs missing vs corrupt vs zero-len vs empty-gzip vs missing-doc
    assert by_id["NOTE-EMPTY-VALID"]["raw_body_analysis"]["body_state"] == "empty_body"
    assert by_id["NOTE-EMPTY-VALID"]["raw_body_analysis"]["live_text"] == ""
    assert by_id["NOTE-LOCKED"]["raw_body_analysis"]["body_state"] == "locked_encrypted"
    assert by_id["NOTE-LOCKED"]["locked"] is True
    assert by_id["NOTE-MISSING-DATA"]["raw_body_analysis"]["body_state"] == "missing_notedata"
    assert by_id["NOTE-MISSING-DATA"]["raw_zdata_bytes"] is None
    assert by_id["NOTE-CORRUPT-ZDATA"]["raw_body_analysis"]["body_state"] == "corrupt_decode_error"
    assert by_id["NOTE-ZERO-LEN-ZDATA"]["raw_body_analysis"]["body_state"] == "corrupt_decode_error"
    assert by_id["NOTE-ZERO-LEN-ZDATA"]["raw_zdata_bytes"] == 0
    assert by_id["NOTE-EMPTY-GZIP-ZDATA"]["raw_body_analysis"]["body_state"] == "unreadable_structure"
    assert by_id["NOTE-UNREADABLE-NO-DOC"]["raw_body_analysis"]["body_state"] == "unreadable_structure"

    # 4. Trash vs marked_for_deletion vs null created date
    assert by_id["NOTE-TRASH-FOLDER"]["folder_trash"] is True
    assert classify_apple_notes_skip_reason(by_id["NOTE-TRASH-FOLDER"]) is None
    assert classify_apple_notes_skip_reason(by_id["NOTE-MARKED-DELETED"]) == "filtered_at_extractor:marked_for_deletion"
    assert classify_apple_notes_skip_reason(by_id["NOTE-MISSING-CREATED"]) == "filtered_at_extractor:null_creation_date"

    # 5. Attachments: downloaded real bytes/SHA-256 vs undownloaded cloud placeholder vs table vs soft-deleted
    att_by_id = {a["id"]: a for a in raw["attachments"]}
    assert len(att_by_id) == 7
    expected_jpeg_sha = hashlib.sha256(b"\xff\xd8\xff\xe0CURGEN\xff\xd9").hexdigest()
    assert att_by_id["IMG-DOWNLOADED"]["file_exists_on_disk"] is True
    assert att_by_id["IMG-DOWNLOADED"]["byte_size"] == 12
    assert att_by_id["IMG-DOWNLOADED"]["sha256"] == expected_jpeg_sha
    assert att_by_id["IMG-DOWNLOADED"]["is_undownloaded_cloud_placeholder"] is False

    assert att_by_id["IMG-CLOUD-MISSING"]["file_exists_on_disk"] is False
    assert att_by_id["IMG-CLOUD-MISSING"]["byte_size"] is None
    assert att_by_id["IMG-CLOUD-MISSING"]["is_undownloaded_cloud_placeholder"] is True

    assert att_by_id["DRAW-RENDERED"]["file_exists_on_disk"] is True
    assert att_by_id["DRAW-RENDERED"]["byte_size"] == 17

    assert att_by_id["PDF-MARKUP"]["file_exists_on_disk"] is True
    assert att_by_id["PDF-MARKUP"]["byte_size"] == 30

    assert att_by_id["PDF-CLOUD-MISSING"]["file_exists_on_disk"] is False
    assert att_by_id["PDF-CLOUD-MISSING"]["is_undownloaded_cloud_placeholder"] is True

    assert att_by_id["TBL-1"]["expected_relative_path"] is None
    assert att_by_id["TBL-1"]["is_undownloaded_cloud_placeholder"] is False

    assert att_by_id["ATT-DELETED-SOFT"]["marked_for_deletion"] is True


def test_auxiliary_synthetic_fixtures_and_decoy_contacts_isolation(tmp_path):
    """Verify decoy Contacts DB, WAL fixture, schema drift DBs, boundary DB, and small scale fixture."""
    decoy_db = build_decoy_contacts_home(tmp_path / "fake_home")
    assert decoy_db.is_file()
    conn = sqlite3.connect(decoy_db)
    try:
        row = conn.execute("SELECT ZEXTERNALUUID FROM ZABCDRECORD").fetchone()
        assert row == (DECOY_CONTACT_ID,)
    finally:
        conn.close()

    wal_db = build_wal_probe_fixture(tmp_path / "wal")
    assert wal_db.is_file()

    build_schema_drift_fixtures(tmp_path)
    for folder in ("schema_legacy_suffix", "schema_missing_entity", "schema_corrupt_meta"):
        assert (tmp_path / folder / "NoteStore.sqlite").is_file()

    bnd = build_boundary_notes_fixture(tmp_path / "boundary")
    assert [n["id"] for n in bnd["raw"]["notes"]] == [
        "B1-EXACT-SINCE",
        "B2-SINCE-HALF-SEC",
        "B3-CRDT-LATER-THAN-MODIFIED",
        "B4-BEFORE-UNTIL",
        "B5-EXACT-UNTIL",
    ]

    scale = build_scale_notes_fixture(tmp_path / "scale", count=25)
    assert scale["count"] == 25
    assert Path(scale["note_store_path"]).is_file()

    # Independent decoder detects tombstone + valid text
    zdata = encode_note_zdata(
        [REPLICA_YOU_MAC],
        [{"deleted": 9, "replica": 1}, {"text": "Kept", "replica": 1, "at": NOON}],
    )
    dec = decode_raw_note_zdata_independently(zdata, locked=False)
    assert dec["body_state"] == "readable_text"
    assert dec["live_text"] == "Kept"
    assert dec["tombstone_count"] == 1
    assert dec["tombstone_deleted_chars"] == 9


def test_three_layer_notes_reconciliation_reflects_actual_emitted_value_empty_string_vs_null():
    """Verify loss labels accurately reflect whether Extractor emitted '' vs null for unreadable/corrupt/empty rows."""
    def make_raw(nid: str, body_state: str, *, locked: bool = False, marked: bool = False) -> dict:
        return {
            "id": nid,
            "title": nid,
            "marked_for_deletion": marked,
            "created_apple": 1.0,
            "locked": locked,
            "pinned": False,
            "folder_trash": False,
            "has_server_record": True,
            "has_replica_map": True,
            "raw_body_analysis": {"body_state": body_state, "tombstone_count": 0, "tombstone_deleted_chars": 0},
            "raw_attachments": [],
        }

    raw_rows = [
        make_raw("N-EMPTY-VALID", "empty_body"),
        make_raw("N-CORRUPT-NULL", "corrupt_decode_error"),
        make_raw("N-CORRUPT-EMPTY", "corrupt_decode_error"),
        make_raw("N-NODOC-EMPTY", "unreadable_structure"),
        make_raw("N-NODOC-NULL", "unreadable_structure"),
        make_raw("N-LOCKED", "locked_encrypted", locked=True),
        make_raw("N-MISSING", "missing_notedata"),
        make_raw("N-DEL", "readable_text", marked=True),
    ]
    extracted = [
        {"data": {"id": "N-EMPTY-VALID", "locked": False, "body": "", "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-CORRUPT-NULL", "locked": False, "body": None, "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-CORRUPT-EMPTY", "locked": False, "body": "", "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-NODOC-EMPTY", "locked": False, "body": "", "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-NODOC-NULL", "locked": False, "body": None, "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-LOCKED", "locked": True, "body": None, "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-MISSING", "locked": False, "body": None, "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
    ]
    def make_actions(nid: str, asserts: list[str], ts: str) -> list[dict]:
        return [
            {"@type": "UpdateAction", "@key": ["@type", "source", "object.sourceId", "timestamp"], "source": "apple-notes", "object": {"sourceId": nid, "@asserts": asserts}, "timestamp": ts},
            {"@type": "CreateAction", "@key": ["@type", "source", "result.sourceId"], "source": "apple-notes", "result": {"sourceId": nid}, "timestamp": ts},
        ]

    transformed = {
        "N-EMPTY-VALID": make_actions("N-EMPTY-VALID", ["body", "tags", "contains", "*"], "2025-04-01T12:00:00.000Z"),
        "N-CORRUPT-NULL": make_actions("N-CORRUPT-NULL", ["contains", "*"], "2025-04-01T12:00:01.000Z"),
        "N-CORRUPT-EMPTY": make_actions("N-CORRUPT-EMPTY", ["body", "tags", "contains", "*"], "2025-04-01T12:00:02.000Z"),
        "N-NODOC-EMPTY": make_actions("N-NODOC-EMPTY", ["body", "tags", "contains", "*"], "2025-04-01T12:00:03.000Z"),
        "N-NODOC-NULL": make_actions("N-NODOC-NULL", ["contains", "*"], "2025-04-01T12:00:04.000Z"),
        "N-LOCKED": make_actions("N-LOCKED", ["contains", "*"], "2025-04-01T12:00:05.000Z"),
        "N-MISSING": make_actions("N-MISSING", ["contains", "*"], "2025-04-01T12:00:06.000Z"),
        "N-PHANTOM": [
            {"@type": "UpdateAction", "@key": ["@type", "source", "object.sourceId", "timestamp"], "source": "apple-notes", "object": {"sourceId": "N-PHANTOM"}, "timestamp": "2025-04-01T12:00:07.000Z"},
        ],
    }

    cmp = compare_three_layers(
        raw_rows,
        extracted,
        transformed,
        raw_id_key="id",
        extracted_id_key="id",
        skip_classifier=classify_apple_notes_skip_reason,
        primary_action_type="UpdateAction",
        flag_agent_as_inferred=False,
        extra_loss_analyzer=analyze_apple_notes_row_losses,
    )
    assert cmp["counts"]["raw_total"] == 8
    assert cmp["counts"]["extracted"] == 7
    assert cmp["counts"]["dropped_at_extractor"] == 1
    assert cmp["counts"]["unexpected_extracted_ids"] == 1
    assert cmp["counts"]["transformed_actions_matched"] == 14
    assert cmp["counts"]["transformed_actions_unexpected"] == 1
    assert cmp["counts"]["transformed_actions_total"] == 15

    by_row = {r["id"]: r["losses"] for r in cmp["per_row"]}
    # Verified empty note: no decode error, only Transformer omitting ""
    assert by_row["N-EMPTY-VALID"] == ["empty_vs_unreadable_collapsed:empty_body_omitted_at_transformer"]
    # Corrupt blob emitting null vs emitting empty string get distinct accurate labels
    assert "decode_or_parse_error_silenced:corrupt_zdata_emitted_null" in by_row["N-CORRUPT-NULL"]
    assert "decode_or_parse_error_silenced:corrupt_zdata_emitted_empty_string" in by_row["N-CORRUPT-EMPTY"]
    assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" in by_row["N-CORRUPT-EMPTY"]
    # Unreadable structure emitting "" (Chronicle 6caefe2 behavior) vs emitting null
    assert "decode_or_parse_error_silenced:unreadable_structure_coerced_to_empty_string" in by_row["N-NODOC-EMPTY"]
    assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" in by_row["N-NODOC-EMPTY"]
    assert "decode_or_parse_error_silenced:unreadable_structure_emitted_null" in by_row["N-NODOC-NULL"]
    assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" not in by_row["N-NODOC-NULL"]
    # Locked and missing remain distinct
    assert "encrypted_or_locked_unreadable:password_protected_emitted_null" in by_row["N-LOCKED"]
    assert "field_dropped_at_transformer:locked" in by_row["N-LOCKED"]
    assert "field_dropped_at_extractor:missing_notedata_row_emitted_null" in by_row["N-MISSING"]
    assert by_row["N-DEL"] == ["filtered_at_extractor:marked_for_deletion"]


def test_committed_apple_notes_evidence_integrity_and_sanitization():
    """Verify committed sanitized JSON evidence against independent hand-written expectations."""
    raw_text = EVIDENCE_PATH.read_text(encoding="utf-8")
    assert "/Users/" not in raw_text
    assert "/tmp/" not in raw_text
    assert "/var/" not in raw_text

    data = json.loads(raw_text)
    assert data["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert data["upstream"]["harness_baseline_commit"] == HARNESS_BASELINE_COMMIT
    assert data["scope"]["evaluated_source"] == "apple-notes"
    assert data["scope"]["synthetic_fixtures_only"] is True
    assert len(data["scope"]["unverified_real_device_scope"]) >= 4

    # 1. Primary 15-note reconciliation counts
    p15 = data["primary_15_note_comparison"]
    assert p15["static_databases_declared"] is False
    assert len(p15["independent_raw_note_ids"]) == 15
    counts = p15["comparison"]["counts"]
    assert counts["raw_total"] == 15
    assert counts["extracted"] == 13
    assert counts["dropped_at_extractor"] == 2
    assert counts["duplicate_extracted_ids"] == 0
    assert counts["unexpected_extracted_ids"] == 0
    assert counts["transformed_actions_matched"] == 26
    assert counts["transformed_actions_unexpected"] == 0
    assert counts["transformed_actions_total"] == 26
    assert counts["transformed_actions_by_type"] == {"CreateAction": 13, "UpdateAction": 13}
    dropped = {d["id"]: d["reason"] for d in p15["comparison"]["dropped_at_extractor"]}
    assert dropped == {
        "NOTE-MARKED-DELETED": "filtered_at_extractor:marked_for_deletion",
        "NOTE-MISSING-CREATED": "filtered_at_extractor:null_creation_date",
    }

    # 2. Seven-way empty vs locked vs missing vs corrupt vs zero-len vs empty-gzip vs missing-document
    evf = data["empty_vs_failure_distinction"]
    assert evf["NOTE-EMPTY-VALID"]["raw_body_state"] == "empty_body"
    assert evf["NOTE-EMPTY-VALID"]["extractor_body"] == ""
    assert evf["NOTE-EMPTY-VALID"]["transformer_has_body"] is False
    assert evf["NOTE-EMPTY-VALID"]["transformer_asserts"] == ["body", "tags", "contains", "*"]
    assert not any(l.startswith("decode_or_parse_error_silenced:") for l in evf["NOTE-EMPTY-VALID"]["reconciled_losses"])

    assert evf["NOTE-LOCKED"]["raw_body_state"] == "locked_encrypted"
    assert evf["NOTE-LOCKED"]["extractor_locked"] is True
    assert evf["NOTE-LOCKED"]["extractor_body"] is None
    assert evf["NOTE-LOCKED"]["transformer_has_locked_flag"] is False
    assert "encrypted_or_locked_unreadable:password_protected_emitted_null" in evf["NOTE-LOCKED"]["reconciled_losses"]

    assert evf["NOTE-MISSING-DATA"]["raw_body_state"] == "missing_notedata"
    assert evf["NOTE-MISSING-DATA"]["extractor_locked"] is False
    assert evf["NOTE-MISSING-DATA"]["extractor_body"] is None
    assert "field_dropped_at_extractor:missing_notedata_row_emitted_null" in evf["NOTE-MISSING-DATA"]["reconciled_losses"]

    for cid in ("NOTE-CORRUPT-ZDATA", "NOTE-ZERO-LEN-ZDATA"):
        assert evf[cid]["raw_body_state"] == "corrupt_decode_error"
        assert evf[cid]["extractor_locked"] is False
        assert evf[cid]["extractor_body"] is None
        assert evf[cid]["extractor_has_error_field"] is False
        assert evf[cid]["transformer_asserts"] == ["contains", "*"]
        assert "decode_or_parse_error_silenced:corrupt_zdata_emitted_null" in evf[cid]["reconciled_losses"]

    for uid in ("NOTE-EMPTY-GZIP-ZDATA", "NOTE-UNREADABLE-NO-DOC"):
        assert evf[uid]["raw_body_state"] == "unreadable_structure"
        assert evf[uid]["extractor_locked"] is False
        assert evf[uid]["extractor_body"] == ""
        assert evf[uid]["extractor_has_error_field"] is False
        assert evf[uid]["transformer_asserts"] == ["body", "tags", "contains", "*"]
        assert "decode_or_parse_error_silenced:unreadable_structure_coerced_to_empty_string" in evf[uid]["reconciled_losses"]
        assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" in evf[uid]["reconciled_losses"]

    # 3. Current body vs surviving historical fragments vs unrecoverable CRDT tombstones
    bh = data["body_vs_history_and_deleted_fragments"]
    assert bh["NOTE-SHARED-EDITS"]["raw_tombstone_count"] == 2
    assert bh["NOTE-SHARED-EDITS"]["raw_tombstone_deleted_chars"] == 18
    assert bh["NOTE-SHARED-EDITS"]["deleted_text_recoverable_from_raw_db"] is False
    assert len(bh["NOTE-SHARED-EDITS"]["surviving_edits"]) == 3
    assert bh["NOTE-ALL-DELETED-SESSION"]["raw_tombstone_deleted_chars"] == 24
    assert bh["NOTE-ALL-DELETED-SESSION"]["deleted_session_recovered"] is False
    assert len(bh["NOTE-ALL-DELETED-SESSION"]["surviving_edits"]) == 1
    assert bh["NOTE-PRE2021-UNDATED"]["surviving_edits"] == []
    assert len(bh["NOTE-UNMAPPED-COLLISION"]["surviving_edits"]) == 1
    assert len(bh["NOTE-UNMAPPED-COLLISION"]["surviving_edits"][0]["replicas"]) == 2
    assert bh["NOTE-UNMAPPED-COLLISION"]["surviving_edits"][0]["transformer_preserves_replicas"] is False
    assert bh["NOTE-TRASH-FOLDER"]["extractor_folder"]["trash"] is True
    assert "trash" not in bh["NOTE-TRASH-FOLDER"]["transformer_folder"][0]
    assert bh["total_edits_default_20m_gap"] == 9
    assert bh["total_edits_fine_30s_gap"] == 11

    # 4. Attachments: path vs bytes vs undownloaded cloud placeholder vs table vs soft-deleted
    atts = {a["id"]: a for a in data["attachments_path_vs_bytes_and_cloud"]}
    assert atts["IMG-DOWNLOADED"]["raw_file_exists_on_disk"] is True
    assert atts["IMG-DOWNLOADED"]["raw_byte_size"] == 12
    assert atts["IMG-DOWNLOADED"]["extractor_includes_bytes_or_hash"] is False
    assert atts["IMG-DOWNLOADED"]["transformer_content_path"].endswith("GEN-2/diagram.jpeg")
    assert atts["IMG-CLOUD-MISSING"]["raw_undownloaded_cloud_placeholder"] is True
    assert atts["IMG-CLOUD-MISSING"]["extractor_file_path"] is None
    assert atts["IMG-CLOUD-MISSING"]["transformer_type"] == "ImageObject"
    assert atts["IMG-CLOUD-MISSING"]["transformer_content_path"] is None
    assert atts["PDF-CLOUD-MISSING"]["raw_undownloaded_cloud_placeholder"] is True
    assert atts["PDF-CLOUD-MISSING"]["transformer_type"] == "DocumentObject"
    assert atts["PDF-CLOUD-MISSING"]["transformer_content_path"] is None
    assert atts["TBL-1"]["extractor_present"] is True
    assert atts["TBL-1"]["transformer_present_in_contains"] is False
    assert atts["ATT-DELETED-SOFT"]["extractor_present"] is False

    # 5. Author hints vs verified identity & explicit unknowns
    auth = data["sharing_and_author_attribution"]
    assert auth["partner_note_creator_hint_cross_share_pooled"]["emails"] == [
        "sam.personal@example.test",
        "sam.work@example.test",
    ]
    assert auth["partner_note_last_edit_unmapped_replica"]["author"] is None
    assert auth["unaccepted_invitee_email_dropped"] is True
    assert auth["unsynced_local_note_inferred_self"]["raw_has_server_record"] is False
    assert auth["unsynced_local_note_inferred_self"]["extractor_creator"]["self"] is True

    # 6. Offline Contacts negative control
    cc = data["contacts_offline_negative_control"]
    assert cc["extractor_only_homedir_isolated"] is True
    assert cc["extractor_only_leaked_decoy_contact"] is False
    assert cc["transformer_default_homedir_isolated"] is True
    assert cc["transformer_default_silently_read_decoy_contacts"] is True
    assert cc["no_auth_control_homedir_isolated"] is True
    assert cc["no_auth_control_leaked_decoy_contact"] is False
    assert cc["no_auth_control_attempted_lookup_handles"] == [
        "+14155550199",
        "sam.personal@example.test",
        "sam.work@example.test",
    ]
    assert DECOY_CONTACT_ID not in json.dumps(cc["no_auth_control_partner_creator_agent"])
    assert DECOY_CONTACT_PHONE_E164 not in json.dumps(cc["no_auth_control_partner_creator_agent"])

    # 7. WAL & exclusive-lock snapshot probe
    wal = data["wal_and_snapshot_probe"]
    assert wal["static_databases_declared"] is False
    assert wal["main_file_only_missed_wal"] is True
    assert wal["locking_mode_exclusive_direct_error"] == "database is locked"
    assert sorted(wal["locking_mode_exclusive_snapshot_ids"]) == [
        "NOTE-WAL-CHECKPOINTED",
        "NOTE-WAL-UNCHECKPOINTED",
    ]
    assert wal["snapshot_copied_wal"] is True

    # 8. Schema drift & boundary/survey & scale
    sd = {c["case"]: c for c in data["schema_drift_probe"]}
    assert sd["legacy_column_suffix_drift"]["setup_succeeded_without_schema_preflight"] is True
    assert "ZCREATIONDATE3" in sd["legacy_column_suffix_drift"]["extract_error"]
    assert sd["missing_icnote_entity"]["setup_succeeded_without_schema_preflight"] is True
    assert "ICNote" in sd["missing_icnote_entity"]["extract_error"]
    assert sd["corrupt_metadata_blobs"]["extract_error"] is None
    assert sd["corrupt_metadata_blobs"]["extracted_summary"][0]["lastEdit"]["author"] is None

    bs = data["boundary_and_survey"]
    assert bs["survey_without_since"]["notes"]["count"] == 5
    assert bs["survey_with_since"] is None
    assert bs["windowed_note_ids"] == [
        "B4-BEFORE-UNTIL",
        "B3-CRDT-LATER-THAN-MODIFIED",
        "B2-SINCE-HALF-SEC",
        "B1-EXACT-SINCE",
    ]
    assert bs["windowed_last_edits"]["B2-SINCE-HALF-SEC"].endswith(".500Z")
    assert bs["limit_2_note_ids"] == ["B5-EXACT-UNTIL", "B4-BEFORE-UNTIL"]

    sc = data["scale_and_scan_cost"]
    assert sc["fixture"]["note_count"] == 2000
    assert sc["measurements"]["notes_full_2000"]["rows"] == 2000
    assert sc["measurements"]["notes_incremental_1d"]["rows"] == 6
    assert sc["measurements"]["notes_limit_10"]["rows"] == 10
    assert sc["measurements"]["raw_sqlite_metadata_only_1d"]["rows"] == 6


def test_notes_fidelity_doc_covers_acceptance_and_sanitization():
    doc = DOC_PATH.read_text(encoding="utf-8")
    for token in (
        PINNED_COMMIT,
        HARNESS_BASELINE_COMMIT,
        "Apple Notes",
        "未验证",
        "CRDT",
        "墓碑",
        "NOTE-SHARED-EDITS",
        "NOTE-ALL-DELETED-SESSION",
        "NOTE-EMPTY-VALID",
        "NOTE-LOCKED",
        "NOTE-CORRUPT-ZDATA",
        "NOTE-ZERO-LEN-ZDATA",
        "NOTE-EMPTY-GZIP-ZDATA",
        "NOTE-UNREADABLE-NO-DOC",
        "NOTE-MISSING-DATA",
        "NOTE-TRASH-FOLDER",
        "NOTE-UNMAPPED-COLLISION",
        "unreadable_structure_coerced_to_empty_string",
        "unreadable_blob_asserted_as_empty_body_at_transformer",
        "IMG-CLOUD-MISSING",
        "PDF-CLOUD-MISSING",
        "AddressBook-v22.abcddb",
        "DECOY-CONTACT-999",
        "lookupContact",
        "MobileMeAccounts.plist",
        "Accounts4.sqlite",
        "static databases",
        "database is locked",
        "ZCREATIONDATE3",
        "[since, until)",
        "2,000",
        "严禁复用 `AppleNotesTransformer`",
        "SKIPPED",
        "#40",
        "#41",
    ):
        assert token in doc, f"missing required #40 topic in docs/notes-fidelity.md: {token}"
    assert "/Users/" not in doc
    assert "notes-fidelity.md" in DOCS_README.read_text(encoding="utf-8")


def test_live_pinned_chronicle_apple_notes_matches_independent_expectations(tmp_path):
    """Explicitly skip when CHRONICLE_DIR is absent; verify live 6caefe2 & malformed-blob end-to-end counterexample."""
    chronicle_dir = os.environ.get("CHRONICLE_DIR")
    if not chronicle_dir:
        pytest.skip("CHRONICLE_DIR not set; live pinned Chronicle 6caefe2 Apple Notes check requires a built checkout")

    cdir = Path(chronicle_dir)
    live = run_apple_notes_fidelity_evaluation(cdir, include_scale_benchmark=False)

    # Independent hand-written assertions directly against live pinned 6caefe2 output
    assert live["upstream"]["pinned_commit"] == PINNED_COMMIT
    counts = live["primary_15_note_comparison"]["comparison"]["counts"]
    assert counts["raw_total"] == 15
    assert counts["extracted"] == 13
    assert counts["dropped_at_extractor"] == 2
    assert counts["transformed_actions_matched"] == 26
    assert counts["transformed_actions_unexpected"] == 0
    assert counts["transformed_actions_total"] == 26

    # 7-way empty vs locked vs missing vs corrupt vs zero-len vs empty-gzip vs missing-document
    evf = live["empty_vs_failure_distinction"]
    assert evf["NOTE-EMPTY-VALID"]["raw_body_state"] == "empty_body"
    assert evf["NOTE-EMPTY-VALID"]["extractor_body"] == ""
    assert evf["NOTE-LOCKED"]["extractor_locked"] is True and evf["NOTE-LOCKED"]["transformer_has_locked_flag"] is False
    assert evf["NOTE-MISSING-DATA"]["extractor_body"] is None
    assert evf["NOTE-CORRUPT-ZDATA"]["extractor_body"] is None
    assert evf["NOTE-ZERO-LEN-ZDATA"]["raw_body_state"] == "corrupt_decode_error"
    assert evf["NOTE-ZERO-LEN-ZDATA"]["extractor_body"] is None
    assert "decode_or_parse_error_silenced:corrupt_zdata_emitted_null" in evf["NOTE-ZERO-LEN-ZDATA"]["reconciled_losses"]
    for uid in ("NOTE-EMPTY-GZIP-ZDATA", "NOTE-UNREADABLE-NO-DOC"):
        assert evf[uid]["raw_body_state"] == "unreadable_structure"
        assert evf[uid]["extractor_body"] == ""
        assert "decode_or_parse_error_silenced:unreadable_structure_coerced_to_empty_string" in evf[uid]["reconciled_losses"]
        assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" in evf[uid]["reconciled_losses"]

    # End-to-end synthetic counterexample on a disposable copy: substitute gzip(08 00), gzip(b""),
    # b"", doc-without-note, and note-without-text directly into SQLite and run all three layers live.
    fx = build_primary_notes_fixture(tmp_path / "disposable_counterexample")
    db_path = Path(fx["note_store_path"])
    conn = sqlite3.connect(db_path)
    try:
        # Substitute NOTE-CORRUPT-ZDATA (pk=15) with gzip(08 00) (exact reviewer substitution counterexample)
        conn.execute("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 15", (gzip.compress(bytes.fromhex("08 00"), mtime=0),))
        # Substitute NOTE-ZERO-LEN-ZDATA (pk=22) with doc-without-note, NOTE-EMPTY-GZIP-ZDATA (pk=23) with note-without-text
        conn.execute("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 22", (gzip.compress(bytes.fromhex("08 00 12 02 08 00"), mtime=0),))
        conn.execute("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 23", (gzip.compress(bytes.fromhex("08 00 12 04 1a 02 08 00"), mtime=0),))
        conn.commit()
    finally:
        conn.close()

    e2e = evaluate_single_notes_db(cdir, db_path)
    e2e_rows = {r["id"]: r for r in e2e["comparison"]["per_row"]}
    for substituted_id in ("NOTE-CORRUPT-ZDATA", "NOTE-ZERO-LEN-ZDATA", "NOTE-EMPTY-GZIP-ZDATA", "NOTE-UNREADABLE-NO-DOC"):
        # Chronicle 6caefe2 emits "" for all four unreadable structures, and our comparison catches every one
        assert e2e["extracted_by_id"][substituted_id]["body"] == ""
        assert "decode_or_parse_error_silenced:unreadable_structure_coerced_to_empty_string" in e2e_rows[substituted_id]["losses"]
        assert "empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer" in e2e_rows[substituted_id]["losses"]
    # Explicit empty, locked, and missing controls remain strictly distinct in the same run
    assert not any(l.startswith("decode_or_parse_error_silenced:") for l in e2e_rows["NOTE-EMPTY-VALID"]["losses"])
    assert "encrypted_or_locked_unreadable:password_protected_emitted_null" in e2e_rows["NOTE-LOCKED"]["losses"]
    assert "field_dropped_at_extractor:missing_notedata_row_emitted_null" in e2e_rows["NOTE-MISSING-DATA"]["losses"]

    # Offline Contacts negative control with isolated decoy HOME
    cc = live["contacts_offline_negative_control"]
    assert cc["extractor_only_homedir_isolated"] is True
    assert cc["extractor_only_leaked_decoy_contact"] is False
    assert cc["transformer_default_homedir_isolated"] is True
    assert cc["transformer_default_silently_read_decoy_contacts"] is True
    assert cc["no_auth_control_homedir_isolated"] is True
    assert cc["no_auth_control_leaked_decoy_contact"] is False

    # WAL & exclusive-lock snapshot probe
    wal = live["wal_and_snapshot_probe"]
    assert wal["static_databases_declared"] is False
    assert wal["main_file_only_missed_wal"] is True
    assert wal["locking_mode_exclusive_direct_error"] == "database is locked"
    assert sorted(wal["locking_mode_exclusive_snapshot_ids"]) == [
        "NOTE-WAL-CHECKPOINTED",
        "NOTE-WAL-UNCHECKPOINTED",
    ]

    # Deterministic agreement against committed sanitized apple_notes_fidelity_6caefe2.json
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    for obj in (live, committed):
        obj["upstream"].pop("verified_node_version", None)
        obj.pop("scale_and_scan_cost", None)
    assert live == committed
