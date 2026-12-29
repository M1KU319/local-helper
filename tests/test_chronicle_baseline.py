"""Verification tests for #38 Chronicle 6caefe2 baseline & 3-layer comparison method (Refs #38)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from evaluation.chronicle.baseline import run_baseline_comparison
from evaluation.chronicle.harness import (
    LOSS_REASONS,
    PINNED_COMMIT,
    PINNED_LICENSE,
    RUNNER_SCRIPT,
    UPSTREAM_REPO,
    build_baseline_smoke_fixture,
    check_timestamp_precision,
    classify_chrome_skip_reason,
    compare_three_layers,
    find_action_key_collisions,
    resolve_action_key,
    strip_volatile_extraction_fields,
    unix_ms_to_chrome_us,
)

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_PATH = ROOT / "evaluation" / "chronicle" / "baseline_6caefe2.json"
DOC_PATH = ROOT / "docs" / "chronicle-baseline.md"


def test_smoke_fixture_raw_sqlite_reference_is_independent_of_urls_join(tmp_path):
    fixture = build_baseline_smoke_fixture(tmp_path / "profile")
    db_path = Path(fixture["history_path"])

    # Independently query SQLite visits table with zero joins
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        direct_count = conn.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
        direct_ids = [r[0] for r in conn.execute("SELECT id FROM visits ORDER BY id ASC").fetchall()]
    finally:
        conn.close()

    assert direct_count == 8
    assert direct_ids == [1, 2, 3, 4, 5, 6, 7, 99]

    raw_rows = fixture["raw_rows"]
    assert len(raw_rows) == 8
    assert [r["visit_id"] for r in raw_rows] == [1, 2, 3, 4, 5, 6, 7, 99]

    by_id = {r["visit_id"]: r for r in raw_rows}
    assert by_id[1]["sub_ms_us"] == 789
    assert by_id[3]["sub_ms_us"] == 450
    assert by_id[3]["visit_source"] == 0
    # Visit 99 points to url_id 999 which has no row in urls
    assert by_id[99]["url_id"] == 999
    assert by_id[99]["url"] is None
    assert by_id[99]["url_row_missing"] is True

    skipped = {r["visit_id"]: classify_chrome_skip_reason(r) for r in raw_rows}
    assert skipped == {
        1: None,
        2: "filtered_at_extractor:redirect_hop_without_chain_end",
        3: None,
        4: "filtered_at_extractor:skipped_core_type_3",
        5: "filtered_at_extractor:non_http_scheme_chrome",
        6: "filtered_at_extractor:non_browsed_visit_source_3",
        7: None,
        99: "filtered_at_extractor:unmatched_url_reference",
    }


def test_reconciliation_detects_duplicates_and_unexpected_ids_while_preserving_multi_action_visits():
    base_ms = 1_738_404_001_000
    raw_rows = [
        {
            "visit_id": 1,
            "url_id": 1,
            "url": "https://example.test/a",
            "title": "A",
            "visit_time_chrome_us": unix_ms_to_chrome_us(base_ms, 0),
            "unix_ms_floor": base_ms,
            "sub_ms_us": 0,
            "visit_source": None,
            "visit_duration_us": 10,
            "url_row_missing": False,
        },
        {
            "visit_id": 2,
            "url_id": 2,
            "url": "https://example.test/b",
            "title": "B",
            "visit_time_chrome_us": unix_ms_to_chrome_us(base_ms + 1000, 0),
            "unix_ms_floor": base_ms + 1000,
            "sub_ms_us": 0,
            "visit_source": None,
            "visit_duration_us": 20,
            "url_row_missing": False,
        },
    ]

    # 1. Legitimate multi-action output for visit 1 (ViewAction + NavigateAction) -> 0 duplicates / 0 unexpected
    clean_ext = [
        {"data": {"visit_id": 1, "url": "https://example.test/a", "title": "A", "unix_ms": base_ms, "transition": 0}},
        {"data": {"visit_id": 2, "url": "https://example.test/b", "title": "B", "unix_ms": base_ms + 1000, "transition": 0}},
    ]
    clean_trans = {
        "1": [
            {"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/a"}, "timestamp": "2025-02-01T10:00:01.000Z"},
            {"@type": "NavigateAction", "@key": ["@type", "source", "target.url", "timestamp"], "source": "chrome", "target": {"url": "https://example.test/a"}, "timestamp": "2025-02-01T10:00:01.000Z"},
        ],
        "2": [
            {"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/b"}, "timestamp": "2025-02-01T10:00:02.000Z"},
        ],
    }
    clean = compare_three_layers(raw_rows, clean_ext, clean_trans)
    assert clean["counts"]["duplicate_extracted_ids"] == 0
    assert clean["counts"]["unexpected_extracted_ids"] == 0
    assert clean["counts"]["transformed_actions_total"] == 3
    assert clean["counts"]["transformed_actions_by_type"] == {"NavigateAction": 1, "ViewAction": 2}

    # 2. Duplicate visit 1 + unexpected extracted visit 777 + unexpected transformed-only visit 888
    bad_ext = [
        {"data": {"visit_id": 1, "url": "https://example.test/a", "title": "A", "unix_ms": base_ms, "transition": 0}},
        {"data": {"visit_id": 1, "url": "https://example.test/a", "title": "A", "unix_ms": base_ms, "transition": 0}},
        {"data": {"visit_id": 777, "url": "https://example.test/ghost", "title": "Ghost", "unix_ms": base_ms + 2000, "transition": 0}},
    ]
    bad_trans = {
        "1": clean_trans["1"],
        "777": [{"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/ghost"}, "timestamp": "2025-02-01T10:00:03.000Z"}],
        "888": [{"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/phantom"}, "timestamp": "2025-02-01T10:00:04.000Z"}],
    }
    bad = compare_three_layers(raw_rows, bad_ext, bad_trans)
    assert bad["counts"]["raw_total"] == 2
    assert bad["counts"]["extracted"] == 3
    assert bad["counts"]["unique_extracted_matched"] == 1
    assert bad["counts"]["dropped_at_extractor"] == 1
    assert bad["counts"]["duplicate_extracted_ids"] == 1
    assert bad["duplicate_extracted_ids"] == [{"id": "1", "count": 2}]
    assert bad["counts"]["unexpected_extracted_ids"] == 2
    assert bad["unexpected_extracted_ids"] == [
        {"id": "777", "extracted_count": 1, "transformed_actions": 1},
        {"id": "888", "extracted_count": 0, "transformed_actions": 1},
    ]
    row1 = next(r for r in bad["per_row"] if r["id"] == "1")
    assert "duplicate_or_unexpected_extracted_id:duplicate_count_2" in row1["losses"]


def test_precision_check_distinguishes_actual_retention_from_truncation():
    base_ms = 1_738_404_001_000
    chrome_us = unix_ms_to_chrome_us(base_ms, 15)
    raw = {
        "visit_id": 10,
        "url": "https://example.test/prec",
        "title": "Prec",
        "visit_time_chrome_us": chrome_us,
        "unix_ms_floor": base_ms,
        "sub_ms_us": 15,
        "visit_source": None,
        "visit_duration_us": 5,
    }
    action = {
        "@type": "ViewAction",
        "@key": ["@type", "source", "object.url", "timestamp"],
        "source": "chrome",
        "object": {"url": "https://example.test/prec"},
        "timestamp": "2025-02-01T10:00:01.000Z",
    }

    # Retention via raw microsecond column -> NO precision loss reported
    retained_raw_us = {"visit_id": 10, "unix_ms": base_ms, "visit_time_chrome_us": chrome_us, "transition": 0}
    assert check_timestamp_precision(raw, retained_raw_us) is None
    diff_retained = compare_three_layers([raw], [{"data": retained_raw_us}], {"10": [action]})
    assert not any(loss.startswith("precision_truncated:") for loss in diff_retained["per_row"][0]["losses"])

    # Retention via explicit sub_ms_us remainder -> NO precision loss reported
    retained_sub_ms = {"visit_id": 10, "unix_ms": base_ms, "sub_ms_us": 15, "transition": 0}
    assert check_timestamp_precision(raw, retained_sub_ms) is None

    # Retention via fractional unix_ms -> NO precision loss reported
    retained_float = {"visit_id": 10, "unix_ms": base_ms + 0.015, "transition": 0}
    assert check_timestamp_precision(raw, retained_float) is None

    # Truncated to integer ms only -> precision loss IS reported
    truncated = {"visit_id": 10, "unix_ms": base_ms, "transition": 0}
    assert check_timestamp_precision(raw, truncated) == "precision_truncated:sub_ms_us_15_dropped_to_ms"
    diff_truncated = compare_three_layers([raw], [{"data": truncated}], {"10": [action]})
    assert "precision_truncated:sub_ms_us_15_dropped_to_ms" in diff_truncated["per_row"][0]["losses"]


def test_shared_key_resolution_and_volatile_normalization():
    # Volatile field normalizer removes wall-clock extraction.assertedAt but keeps other fields
    records = [
        {"data": {"visit_id": 1}, "extraction": {"source": "chrome", "assertedAt": "2026-12-29T00:00:00.000Z", "temporality": "event"}}
    ]
    cleaned = strip_volatile_extraction_fields(records)
    assert "assertedAt" not in cleaned[0]["extraction"]
    assert cleaned[0]["extraction"]["source"] == "chrome"
    # Original input is not mutated
    assert "assertedAt" in records[0]["extraction"]

    # Declared @key resolution respects additional fields such as 'profile'
    act_default = {
        "@type": "ViewAction",
        "@key": ["@type", "source", "profile", "object.url", "timestamp"],
        "source": "chrome",
        "profile": "Default",
        "object": {"url": "https://example.test/shared"},
        "timestamp": "2025-02-01T10:00:01.000Z",
    }
    act_profile1 = {**act_default, "profile": "Profile 1"}
    fields, values = resolve_action_key(act_default)
    assert fields == ["@type", "source", "profile", "object.url", "timestamp"]
    assert values == ["ViewAction", "chrome", "Default", "https://example.test/shared", "2025-02-01T10:00:01.000Z"]
    assert find_action_key_collisions([("Default:1", act_default), ("Profile 1:1", act_profile1)]) == []

    # Without 'profile' in declared @key, identical URL+timestamp collides
    act_coarse_a = {
        "@type": "ViewAction",
        "@key": ["@type", "source", "object.url", "timestamp"],
        "source": "chrome",
        "object": {"url": "https://example.test/shared"},
        "timestamp": "2025-02-01T10:00:01.000Z",
    }
    act_coarse_b = {**act_coarse_a}
    collisions = find_action_key_collisions([("Default:1", act_coarse_a), ("Profile 1:1", act_coarse_b)])
    assert len(collisions) == 1
    assert collisions[0]["colliding_labels"] == ["Default:1", "Profile 1:1"]


def test_committed_baseline_evidence_integrity_and_sanitization():
    raw_text = EVIDENCE_PATH.read_text(encoding="utf-8")
    assert "/Users/" not in raw_text
    assert "/tmp/" not in raw_text

    data = json.loads(raw_text)
    assert data["upstream"]["repo"] == UPSTREAM_REPO
    assert data["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert data["upstream"]["license"] == PINNED_LICENSE

    # Independent hand-written expectations for the 8-row smoke fixture (including visit 99)
    assert data["smoke_three_layer"]["independent_raw_visit_ids"] == [1, 2, 3, 4, 5, 6, 7, 99]
    counts = data["smoke_three_layer"]["comparison"]["counts"]
    assert counts["raw_total"] == 8
    assert counts["raw_ids_unique"] == 8
    assert counts["extracted"] == 3
    assert counts["unique_extracted_matched"] == 3
    assert counts["dropped_at_extractor"] == 5
    assert counts["duplicate_extracted_ids"] == 0
    assert counts["unexpected_extracted_ids"] == 0
    assert counts["transformed_source_rows"] == 3
    assert counts["transformed_actions_total"] == 4
    assert counts["transformed_actions_by_type"] == {"NavigateAction": 1, "ViewAction": 3}
    assert counts["dropped_at_transformer"] == 0

    dropped = {d["id"]: d["reason"] for d in data["smoke_three_layer"]["comparison"]["dropped_at_extractor"]}
    assert dropped == {
        "2": "filtered_at_extractor:redirect_hop_without_chain_end",
        "4": "filtered_at_extractor:skipped_core_type_3",
        "5": "filtered_at_extractor:non_http_scheme_chrome",
        "6": "filtered_at_extractor:non_browsed_visit_source_3",
        "99": "filtered_at_extractor:unmatched_url_reference",
    }

    wal = data["wal_and_snapshot_probe"]
    assert wal["sqlite_extractor_snapshot_ids"] == [1, 2, 3]
    assert wal["sqlite_extractor_copied_wal"] is True
    assert wal["main_file_only_copy_ids"] == [1]
    assert wal["source_dir_unchanged"] is True
    assert wal["chrome_extractor_wal_observed_ids"] == [1]
    assert wal["chrome_extractor_missed_uncheckpointed_wal"] is True

    schema_cases = {c["case"]: c for c in data["schema_drift_probe"]}
    assert schema_cases["full_schema"]["accepted"] is True
    assert schema_cases["optional_column_omitted"]["accepted"] is True
    assert schema_cases["required_column_missing"]["accepted"] is False
    assert schema_cases["required_column_missing"]["missing"] == ["events.at"]
    assert schema_cases["unsupported_schema_version"]["accepted"] is False
    assert schema_cases["unknown_database"]["accepted"] is False

    tr = data["time_range_probe"]
    assert tr["default_strict_ids"] == [2]
    assert tr["inclusive_ids"] == [1, 2, 3]


def test_baseline_doc_covers_required_sections_and_sanitization():
    doc = DOC_PATH.read_text(encoding="utf-8")
    for token in (
        PINNED_COMMIT,
        "MIT",
        "22.16.0",
        "core/persistence",
        "SqliteExtractor",
        "ChromeExtractor",
        "wal",
        "assertDatabaseSchema",
        "timeRangeConditions",
        "MobileMeAccounts.plist",
        "Accounts4.sqlite",
        "Preferences",
        "Local State",
        "unmatched_url_reference",
        "resolve_action_key",
        "strip_volatile_extraction_fields",
        "SKIPPED",
        "停止条件",
        "#39",
        "#40",
        "#41",
    ):
        assert token in doc, f"missing required #38 topic in docs/chronicle-baseline.md: {token}"
    assert "/Users/" not in doc
    for reason in LOSS_REASONS:
        assert reason in doc, f"missing loss reason {reason} in docs/chronicle-baseline.md"


def test_live_pinned_chronicle_matches_independent_expectations_and_enforces_pin(tmp_path):
    """Explicitly skip when CHRONICLE_DIR is absent; run live pinned 6caefe2 checks when available."""
    chronicle_dir = os.environ.get("CHRONICLE_DIR")
    if not chronicle_dir:
        pytest.skip("CHRONICLE_DIR not set; live pinned Chronicle 6caefe2 verification requires a built checkout")

    cdir = Path(chronicle_dir)
    live = run_baseline_comparison(cdir)

    # Independent hand-written assertions directly against live output
    assert live["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert live["smoke_three_layer"]["independent_raw_visit_ids"] == [1, 2, 3, 4, 5, 6, 7, 99]
    live_counts = live["smoke_three_layer"]["comparison"]["counts"]
    assert live_counts["raw_total"] == 8
    assert live_counts["extracted"] == 3
    assert live_counts["dropped_at_extractor"] == 5
    assert live_counts["duplicate_extracted_ids"] == 0
    assert live_counts["unexpected_extracted_ids"] == 0
    assert live_counts["transformed_actions_total"] == 4
    live_dropped = {d["id"]: d["reason"] for d in live["smoke_three_layer"]["comparison"]["dropped_at_extractor"]}
    assert live_dropped["99"] == "filtered_at_extractor:unmatched_url_reference"
    assert live["wal_and_snapshot_probe"]["chrome_extractor_missed_uncheckpointed_wal"] is True

    # Also confirm deterministic match against committed sanitized baseline_6caefe2.json
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    live_cmp = json.loads(json.dumps(live))
    committed_cmp = json.loads(json.dumps(committed))
    live_cmp["upstream"].pop("verified_node_version", None)
    committed_cmp["upstream"].pop("verified_node_version", None)
    assert live_cmp == committed_cmp

    # Pin enforcement stop-condition check: mismatched expected commit must exit with code 3
    fixture = build_baseline_smoke_fixture(tmp_path / "pin_check")
    proc = subprocess.run(
        [
            "node",
            str(RUNNER_SCRIPT),
            "--chronicle-dir",
            str(cdir),
            "--suite",
            "baseline",
            "--work-dir",
            str(tmp_path / "out"),
            "--history-path",
            fixture["history_path"],
            "--expected-commit",
            "0000000000000000000000000000000000000000",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 3
    assert "Pinned commit mismatch" in proc.stderr
