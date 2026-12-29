"""Verification tests for #40 Apple Notes snapshot, sharing, deleted fragments, attachments & scan cost (Refs #40)."""

from __future__ import annotations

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
    run_apple_notes_fidelity_evaluation,
)

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_PATH = ROOT / "evaluation" / "chronicle" / "apple_notes_fidelity_6caefe2.json"
DOC_PATH = ROOT / "docs" / "notes-fidelity.md"
DOCS_README = ROOT / "docs" / "README.md"


def test_independent_raw_notes_fixture_distinguishes_body_tombstones_empty_failure_and_attachments(tmp_path):
    """Independently verify all 12 synthetic notes, CRDT tombstones, empty vs failure, and 7 attachments."""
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

    assert direct_count == 12
    raw = fx["raw"]
    assert raw["direct_note_count"] == 12
    by_id = {n["id"]: n for n in raw["notes"]}
    assert len(by_id) == 12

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

    # 3. Four-way distinction: empty vs locked vs corrupt vs missing
    assert by_id["NOTE-EMPTY-VALID"]["raw_body_analysis"]["body_state"] == "empty_body"
    assert by_id["NOTE-EMPTY-VALID"]["raw_body_analysis"]["live_text"] == ""
    assert by_id["NOTE-LOCKED"]["raw_body_analysis"]["body_state"] == "locked_encrypted"
    assert by_id["NOTE-LOCKED"]["locked"] is True
    assert by_id["NOTE-CORRUPT-ZDATA"]["raw_body_analysis"]["body_state"] == "corrupt_decode_error"
    assert by_id["NOTE-CORRUPT-ZDATA"]["raw_body_analysis"]["decode_error"] is not None
    assert by_id["NOTE-MISSING-DATA"]["raw_body_analysis"]["body_state"] == "missing_notedata"
    assert by_id["NOTE-MISSING-DATA"]["raw_zdata_bytes"] is None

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

    # Independent decoder detects tombstone + valid text vs corrupt gzip
    zdata = encode_note_zdata(
        [REPLICA_YOU_MAC],
        [{"deleted": 9, "replica": 1}, {"text": "Kept", "replica": 1, "at": NOON}],
    )
    dec = decode_raw_note_zdata_independently(zdata, locked=False)
    assert dec["body_state"] == "readable_text"
    assert dec["live_text"] == "Kept"
    assert dec["tombstone_count"] == 1
    assert dec["tombstone_deleted_chars"] == 9


def test_three_layer_notes_reconciliation_reuses_38_harness_and_accounts_for_anomalies():
    """Verify compare_three_layers with Notes analyzer distinguishes empty vs corrupt vs locked & tracks unexpected IDs."""
    raw_rows = [
        {
            "id": "N-EMPTY",
            "title": None,
            "marked_for_deletion": False,
            "created_apple": 1.0,
            "locked": False,
            "pinned": False,
            "folder_trash": False,
            "has_server_record": True,
            "has_replica_map": True,
            "raw_body_analysis": {"body_state": "empty_body", "tombstone_count": 0, "tombstone_deleted_chars": 0},
            "raw_attachments": [],
        },
        {
            "id": "N-CORRUPT",
            "title": "Broken",
            "marked_for_deletion": False,
            "created_apple": 2.0,
            "locked": False,
            "pinned": False,
            "folder_trash": False,
            "has_server_record": True,
            "has_replica_map": True,
            "raw_body_analysis": {"body_state": "corrupt_decode_error", "tombstone_count": 0, "tombstone_deleted_chars": 0},
            "raw_attachments": [],
        },
        {
            "id": "N-DEL",
            "title": "Soft Deleted",
            "marked_for_deletion": True,
            "created_apple": 3.0,
            "locked": False,
            "pinned": False,
            "folder_trash": False,
            "has_server_record": True,
            "has_replica_map": True,
            "raw_body_analysis": {"body_state": "readable_text", "tombstone_count": 0, "tombstone_deleted_chars": 0},
            "raw_attachments": [],
        },
    ]
    extracted = [
        {"data": {"id": "N-EMPTY", "locked": False, "body": "", "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
        {"data": {"id": "N-CORRUPT", "locked": False, "body": None, "creator": {"self": True}, "lastEdit": {"author": {"self": True}}, "attachments": []}},
    ]
    transformed = {
        "N-EMPTY": [
            {"@type": "UpdateAction", "@key": ["@type", "source", "object.sourceId", "timestamp"], "source": "apple-notes", "object": {"sourceId": "N-EMPTY", "@asserts": ["body", "tags", "contains", "*"]}, "timestamp": "2025-04-01T12:00:00.000Z"},
            {"@type": "CreateAction", "@key": ["@type", "source", "result.sourceId"], "source": "apple-notes", "result": {"sourceId": "N-EMPTY"}, "timestamp": "2025-04-01T12:00:00.000Z"},
        ],
        "N-CORRUPT": [
            {"@type": "UpdateAction", "@key": ["@type", "source", "object.sourceId", "timestamp"], "source": "apple-notes", "object": {"sourceId": "N-CORRUPT", "@asserts": ["contains", "*"]}, "timestamp": "2025-04-01T12:00:01.000Z"},
            {"@type": "CreateAction", "@key": ["@type", "source", "result.sourceId"], "source": "apple-notes", "result": {"sourceId": "N-CORRUPT"}, "timestamp": "2025-04-01T12:00:01.000Z"},
        ],
        "N-PHANTOM": [
            {"@type": "UpdateAction", "@key": ["@type", "source", "object.sourceId", "timestamp"], "source": "apple-notes", "object": {"sourceId": "N-PHANTOM"}, "timestamp": "2025-04-01T12:00:02.000Z"},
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
    assert cmp["counts"]["raw_total"] == 3
    assert cmp["counts"]["extracted"] == 2
    assert cmp["counts"]["dropped_at_extractor"] == 1
    assert cmp["counts"]["unexpected_extracted_ids"] == 1
    assert cmp["counts"]["transformed_actions_matched"] == 4
    assert cmp["counts"]["transformed_actions_unexpected"] == 1
    assert cmp["counts"]["transformed_actions_total"] == 5

    by_row = {r["id"]: r for r in cmp["per_row"]}
    assert "empty_vs_unreadable_collapsed:empty_body_omitted_at_transformer" in by_row["N-EMPTY"]["losses"]
    assert "decode_or_parse_error_silenced:corrupt_zdata_coerced_to_null" in by_row["N-CORRUPT"]["losses"]
    # object.sourceId preserved, so note id must NOT be falsely flagged as dropped
    assert "field_dropped_at_transformer:id" not in by_row["N-EMPTY"]["losses"]
    assert by_row["N-DEL"]["losses"] == ["filtered_at_extractor:marked_for_deletion"]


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

    # 1. Primary 12-note reconciliation counts
    p12 = data["primary_12_note_comparison"]
    assert p12["static_databases_declared"] is False
    assert len(p12["independent_raw_note_ids"]) == 12
    counts = p12["comparison"]["counts"]
    assert counts["raw_total"] == 12
    assert counts["extracted"] == 10
    assert counts["dropped_at_extractor"] == 2
    assert counts["duplicate_extracted_ids"] == 0
    assert counts["unexpected_extracted_ids"] == 0
    assert counts["transformed_actions_matched"] == 20
    assert counts["transformed_actions_unexpected"] == 0
    assert counts["transformed_actions_total"] == 20
    assert counts["transformed_actions_by_type"] == {"CreateAction": 10, "UpdateAction": 10}
    dropped = {d["id"]: d["reason"] for d in p12["comparison"]["dropped_at_extractor"]}
    assert dropped == {
        "NOTE-MARKED-DELETED": "filtered_at_extractor:marked_for_deletion",
        "NOTE-MISSING-CREATED": "filtered_at_extractor:null_creation_date",
    }

    # 2. Empty vs locked vs corrupt vs missing
    evf = data["empty_vs_failure_distinction"]
    assert evf["NOTE-EMPTY-VALID"]["raw_body_state"] == "empty_body"
    assert evf["NOTE-EMPTY-VALID"]["extractor_body"] == ""
    assert evf["NOTE-EMPTY-VALID"]["transformer_has_body"] is False
    assert evf["NOTE-EMPTY-VALID"]["transformer_asserts"] == ["body", "tags", "contains", "*"]

    assert evf["NOTE-LOCKED"]["raw_body_state"] == "locked_encrypted"
    assert evf["NOTE-LOCKED"]["extractor_locked"] is True
    assert evf["NOTE-LOCKED"]["extractor_body"] is None
    assert evf["NOTE-LOCKED"]["transformer_has_locked_flag"] is False
    assert evf["NOTE-LOCKED"]["transformer_asserts"] == ["contains", "*"]

    assert evf["NOTE-CORRUPT-ZDATA"]["raw_body_state"] == "corrupt_decode_error"
    assert evf["NOTE-CORRUPT-ZDATA"]["extractor_locked"] is False
    assert evf["NOTE-CORRUPT-ZDATA"]["extractor_body"] is None
    assert evf["NOTE-CORRUPT-ZDATA"]["extractor_has_error_field"] is False
    assert evf["NOTE-CORRUPT-ZDATA"]["transformer_asserts"] == ["contains", "*"]

    assert evf["NOTE-MISSING-DATA"]["raw_body_state"] == "missing_notedata"
    assert evf["NOTE-MISSING-DATA"]["extractor_locked"] is False
    assert evf["NOTE-MISSING-DATA"]["extractor_body"] is None
    assert evf["NOTE-MISSING-DATA"]["transformer_asserts"] == ["contains", "*"]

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
        "NOTE-MISSING-DATA",
        "NOTE-TRASH-FOLDER",
        "NOTE-UNMAPPED-COLLISION",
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


def test_live_pinned_chronicle_apple_notes_matches_independent_expectations():
    """Explicitly skip when CHRONICLE_DIR is absent; verify live 6caefe2 against independent expectations."""
    chronicle_dir = os.environ.get("CHRONICLE_DIR")
    if not chronicle_dir:
        pytest.skip("CHRONICLE_DIR not set; live pinned Chronicle 6caefe2 Apple Notes check requires a built checkout")

    live = run_apple_notes_fidelity_evaluation(Path(chronicle_dir), include_scale_benchmark=False)

    # Independent hand-written assertions directly against live pinned 6caefe2 output
    assert live["upstream"]["pinned_commit"] == PINNED_COMMIT
    counts = live["primary_12_note_comparison"]["comparison"]["counts"]
    assert counts["raw_total"] == 12
    assert counts["extracted"] == 10
    assert counts["dropped_at_extractor"] == 2
    assert counts["transformed_actions_matched"] == 20
    assert counts["transformed_actions_unexpected"] == 0
    assert counts["transformed_actions_total"] == 20

    # Empty vs locked vs corrupt vs missing
    evf = live["empty_vs_failure_distinction"]
    assert evf["NOTE-EMPTY-VALID"]["extractor_body"] == ""
    assert evf["NOTE-LOCKED"]["extractor_locked"] is True and evf["NOTE-LOCKED"]["transformer_has_locked_flag"] is False
    assert evf["NOTE-CORRUPT-ZDATA"]["extractor_body"] is None and evf["NOTE-CORRUPT-ZDATA"]["extractor_has_error_field"] is False
    assert evf["NOTE-MISSING-DATA"]["extractor_body"] is None

    # Offline Contacts negative control with isolated decoy HOME
    cc = live["contacts_offline_negative_control"]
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
