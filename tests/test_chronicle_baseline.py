"""Verification tests for #38 Chronicle 6caefe2 baseline & 3-layer comparison method (Refs #38)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from evaluation.chronicle.baseline import run_baseline_comparison
from evaluation.chronicle.harness import (
    LOSS_REASONS,
    PINNED_COMMIT,
    PINNED_LICENSE,
    RUNNER_SCRIPT,
    UPSTREAM_REPO,
    build_baseline_smoke_fixture,
    classify_chrome_skip_reason,
    compare_three_layers,
)

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_PATH = ROOT / "evaluation" / "chronicle" / "baseline_6caefe2.json"
DOC_PATH = ROOT / "docs" / "chronicle-baseline.md"


def test_smoke_fixture_raw_sqlite_ground_truth(tmp_path):
    fixture = build_baseline_smoke_fixture(tmp_path / "profile")
    raw_rows = fixture["raw_rows"]
    assert len(raw_rows) == 7
    assert [r["visit_id"] for r in raw_rows] == [1, 2, 3, 4, 5, 6, 7]

    # Check sub-millisecond precision exists in raw DB for visits 1 and 3
    by_id = {r["visit_id"]: r for r in raw_rows}
    assert by_id[1]["sub_ms_us"] == 789
    assert by_id[3]["sub_ms_us"] == 450
    assert by_id[3]["visit_source"] == 0  # synced visit

    # Deterministic skip classifier accounts for all 4 dropped rows
    skipped = {r["visit_id"]: classify_chrome_skip_reason(r) for r in raw_rows}
    assert skipped[1] is None
    assert skipped[2] == "filtered_at_extractor:redirect_hop_without_chain_end"
    assert skipped[3] is None
    assert skipped[4] == "filtered_at_extractor:skipped_core_type_3"
    assert skipped[5] == "filtered_at_extractor:non_http_scheme_chrome"
    assert skipped[6] == "filtered_at_extractor:non_browsed_visit_source_3"
    assert skipped[7] is None


def test_three_layer_comparison_detects_transformer_key_collisions():
    raw_rows = [
        {"visit_id": 10, "url": "https://example.test/a", "title": "A", "sub_ms_us": 100, "visit_source": None, "visit_duration_us": 10},
        {"visit_id": 11, "url": "https://example.test/b", "title": "B", "sub_ms_us": 200, "visit_source": None, "visit_duration_us": 20},
    ]
    extracted = [
        {"data": {"visit_id": 10, "url": "https://example.test/a", "title": "A", "unix_ms": 1738404001000, "transition": 0}},
        {"data": {"visit_id": 11, "url": "https://example.test/b", "title": "B", "unix_ms": 1738404001000, "transition": 0}},
    ]
    # Simulate a coarse @key like Safari's ['@type', 'source', 'timestamp'] colliding across two URLs
    transformed_by_id = {
        "10": [{"@type": "ViewAction", "@key": ["@type", "source", "timestamp"], "source": "synth", "timestamp": "2025-02-01T10:00:01.000Z"}],
        "11": [{"@type": "ViewAction", "@key": ["@type", "source", "timestamp"], "source": "synth", "timestamp": "2025-02-01T10:00:01.000Z"}],
    }
    diff = compare_three_layers(raw_rows, extracted, transformed_by_id)
    assert diff["counts"]["raw_total"] == 2
    assert diff["counts"]["extracted"] == 2
    assert diff["counts"]["transformer_key_collisions"] == 1
    assert diff["transformer_key_collisions"][0]["colliding_raw_ids"] == ["10", "11"]


def test_committed_baseline_evidence_integrity_and_sanitization():
    raw_text = EVIDENCE_PATH.read_text(encoding="utf-8")
    assert "/Users/" not in raw_text
    assert "/tmp/" not in raw_text

    data = json.loads(raw_text)
    assert data["upstream"]["repo"] == UPSTREAM_REPO
    assert data["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert data["upstream"]["license"] == PINNED_LICENSE

    counts = data["smoke_three_layer"]["comparison"]["counts"]
    assert counts["raw_total"] == 7
    assert counts["extracted"] == 3
    assert counts["dropped_at_extractor"] == 4
    assert counts["transformed_source_rows"] == 3
    assert counts["transformed_actions_total"] == 4
    assert counts["transformed_actions_by_type"] == {"NavigateAction": 1, "ViewAction": 3}
    assert counts["dropped_at_transformer"] == 0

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
        "停止条件",
        "#39",
        "#40",
        "#41",
    ):
        assert token in doc, f"missing required #38 topic in docs/chronicle-baseline.md: {token}"
    assert "/Users/" not in doc
    for reason in LOSS_REASONS:
        assert reason in doc, f"missing loss reason {reason} in docs/chronicle-baseline.md"


def test_live_pinned_chronicle_matches_committed_evidence_and_enforces_pin(tmp_path):
    """When CHRONICLE_DIR is set, run real pinned 6caefe2 and assert deterministic agreement."""
    chronicle_dir = os.environ.get("CHRONICLE_DIR")
    if not chronicle_dir:
        return

    cdir = Path(chronicle_dir)
    live = run_baseline_comparison(cdir)
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))

    # Normalize verified_node_version so different Node >=22.16 patch releases pass cleanly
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
