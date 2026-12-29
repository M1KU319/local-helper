"""Verification tests for #39 primary browser (Chrome) fidelity evaluation (Refs #39)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from evaluation.chronicle.browser_fidelity import (
    HARNESS_BASELINE_COMMIT,
    analyze_cross_profile_actions,
    build_boundary_fixture,
    build_legacy_pre2022_fixture,
    build_multi_profile_fixture,
    build_primary_chrome_fixture,
    build_redirect_limit_fixture,
    build_title_history_fixture,
    run_chrome_fidelity_evaluation,
)
from evaluation.chronicle.harness import PINNED_COMMIT, classify_chrome_skip_reason

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_PATH = ROOT / "evaluation" / "chronicle" / "chrome_fidelity_6caefe2.json"
DOC_PATH = ROOT / "docs" / "browser-fidelity.md"


def test_synthetic_chrome_fixtures_ground_truth(tmp_path):
    primary = build_primary_chrome_fixture(tmp_path / "primary")
    assert len(primary["raw_rows"]) == 19
    skipped = {r["visit_id"]: classify_chrome_skip_reason(r) for r in primary["raw_rows"]}
    dropped_ids = sorted(vid for vid, reason in skipped.items() if reason is not None)
    assert dropped_ids == [6, 7, 13, 14, 15, 17, 18, 19]

    # v4 and v5 share the exact same URL and millisecond, differing only in sub-ms microseconds
    by_id = {r["visit_id"]: r for r in primary["raw_rows"]}
    assert by_id[4]["url"] == by_id[5]["url"] == "https://example.test/page-b"
    assert by_id[4]["unix_ms_floor"] == by_id[5]["unix_ms_floor"]
    assert by_id[4]["sub_ms_us"] == 100 and by_id[5]["sub_ms_us"] == 750

    # Title history initial phase starts with Original Title v1 and Stable Control Title
    th = build_title_history_fixture(tmp_path / "title_history")
    th_by_id = {r["visit_id"]: r for r in th["before_raw_rows"]}
    assert th_by_id[1]["title"] == "Original Title v1"
    assert th_by_id[2]["title"] == "Stable Control Title"

    # Redirect depth fixture has 23 rows (1 origin + 22-hop chain)
    redir = build_redirect_limit_fixture(tmp_path / "redir")
    assert len(redir["raw_rows"]) == 23

    # Pre-2022 legacy schema lacks opener_visit column on disk
    legacy = build_legacy_pre2022_fixture(tmp_path / "legacy")
    assert len(legacy["raw_rows"]) == 1

    # Multi-profile fixture creates Local State + 4 profile folders (3 visits each in Default & Profile 1)
    mp = build_multi_profile_fixture(tmp_path / "user_data")
    udir = Path(mp["user_data_dir"])
    assert (udir / "Local State").is_file()
    for folder in ("Default", "Profile 1", "Profile 2", "System Profile"):
        assert (udir / folder / "History").is_file()

    # Boundary fixture has 5 rows around since/until
    bnd = build_boundary_fixture(tmp_path / "boundary")
    assert [r["visit_id"] for r in bnd["raw_rows"]] == [1, 2, 3, 4, 5]


def test_cross_profile_resolver_handles_true_collisions_distinct_profile_keys_and_after_first_row():
    """Verify #39 cross-profile key analysis resolves declared @key across ALL actions using #38's helper."""
    def make_profile_payload(profile: str, include_profile_in_key: bool) -> dict:
        key_view = ["@type", "source", *(["profile"] if include_profile_in_key else []), "object.url", "timestamp"]
        key_nav = ["@type", "source", *(["profile"] if include_profile_in_key else []), "target.url", "timestamp"]
        extra = {"profile": profile} if include_profile_in_key else {}
        newest_url = f"https://example.test/{profile.lower().replace(' ', '')}-newest"
        return {
            "extracted": [
                # Row 1 (newest): DISTINCT across profiles
                {"data": {"visit_id": 3, "url": newest_url, **extra}, "context": {"account": None}, "extraction": {}},
                # Row 2 (AFTER first row): SAME url & timestamp across Default and Profile 1
                {"data": {"visit_id": 2, "url": "https://example.test/shared-after-first", **extra}, "context": {"account": None}, "extraction": {}},
            ],
            "transformed_by_id": {
                "3": [
                    {
                        "@type": "ViewAction",
                        "@key": key_view,
                        "source": "chrome",
                        **extra,
                        "object": {"url": newest_url},
                        "timestamp": "2025-03-01T13:00:30.000Z",
                    }
                ],
                "2": [
                    {
                        "@type": "ViewAction",
                        "@key": key_view,
                        "source": "chrome",
                        **extra,
                        "object": {"url": "https://example.test/shared-after-first"},
                        "timestamp": "2025-03-01T13:00:20.000Z",
                    },
                    {
                        "@type": "NavigateAction",
                        "@key": key_nav,
                        "source": "chrome",
                        **extra,
                        "target": {"url": "https://example.test/shared-after-first"},
                        "timestamp": "2025-03-01T13:00:20.000Z",
                    },
                ],
            },
        }

    # 1. Without profile in declared @key -> detects BOTH collisions AFTER the first row (ViewAction + NavigateAction)
    colliding = analyze_cross_profile_actions(
        {
            "Default": make_profile_payload("Default", include_profile_in_key=False),
            "Profile 1": make_profile_payload("Profile 1", include_profile_in_key=False),
        }
    )
    assert colliding["total_actions_checked"] == 6
    assert len(colliding["cross_profile_transformer_collisions"]) == 2
    by_type = {c["action_type"]: c for c in colliding["cross_profile_transformer_collisions"]}
    assert by_type["ViewAction"]["colliding_labels"] == [
        "Default:visit#2#0:ViewAction",
        "Profile 1:visit#2#0:ViewAction",
    ]
    assert by_type["NavigateAction"]["colliding_labels"] == [
        "Default:visit#2#1:NavigateAction",
        "Profile 1:visit#2#1:NavigateAction",
    ]

    # 2. Synthetic upgrade probe: adding profile to every declared @key yields DISTINCT keys (0 collisions)
    distinct = analyze_cross_profile_actions(
        {
            "Default": make_profile_payload("Default", include_profile_in_key=True),
            "Profile 1": make_profile_payload("Profile 1", include_profile_in_key=True),
        }
    )
    assert distinct["total_actions_checked"] == 6
    assert distinct["cross_profile_transformer_collisions"] == []
    assert distinct["profiles"]["Default"]["profile_in_declared_transformer_key"] is True
    assert distinct["profiles"]["Profile 1"]["profile_in_declared_transformer_key"] is True


def test_committed_chrome_fidelity_evidence_and_sanitization():
    raw_text = EVIDENCE_PATH.read_text(encoding="utf-8")
    assert "/Users/" not in raw_text
    assert "/tmp/" not in raw_text

    data = json.loads(raw_text)
    assert data["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert data["upstream"]["harness_baseline_commit"] == HARNESS_BASELINE_COMMIT
    assert data["selection"]["evaluated_primary_browser"] == "chrome"
    assert data["selection"]["unverified_browser"] == "safari"

    # Independent expectations: 19-row primary reconciliation
    counts = data["primary_19_row_comparison"]["comparison"]["counts"]
    assert counts["raw_total"] == 19
    assert counts["extracted"] == 11
    assert counts["dropped_at_extractor"] == 8
    assert counts["duplicate_extracted_ids"] == 0
    assert counts["unexpected_extracted_ids"] == 0
    assert counts["transformed_source_rows"] == 11
    assert counts["transformed_actions_total"] == 16
    assert counts["transformed_actions_by_type"] == {"NavigateAction": 5, "ViewAction": 11}
    assert counts["dropped_at_transformer"] == 0
    assert counts["transformer_key_collisions"] == 1
    assert data["primary_19_row_comparison"]["comparison"]["transformer_key_collisions"][0]["colliding_raw_ids"] == [
        "4",
        "5",
    ]

    # Independent expectations: actual before/after title mutation + unchanged control
    th = data["title_history_before_after"]
    assert th["mutable_visit_1_before_title"] == "Original Title v1"
    assert th["mutable_visit_1_after_title"] == "Renamed Title v2"
    assert th["mutable_visit_3_after_title"] == "Renamed Title v2"
    assert th["mutable_visit_1_retroactively_overwritten"] is True
    assert th["control_visit_2_before_title"] == "Stable Control Title"
    assert th["control_visit_2_after_title"] == "Stable Control Title"
    assert th["control_visit_4_after_title"] == "Stable Control Title"
    assert th["unchanged_control_preserved"] is True

    # Redirect >20 hops loses navigation; pre-2022 legacy schema works
    rd = data["redirect_depth_and_legacy_schema"]
    assert rd["chain_raw_rows"] == 23
    assert rd["chain_extracted_ids"] == [23, 1]
    assert rd["landing_visit_navigation_after_21_hops"] is None
    assert rd["legacy_pre2022_supported_without_opener_visit"] is True

    # Multi-profile separation & full-action declared @key collisions AFTER first extracted row
    mp = data["multi_profile_separation"]
    assert [p["profile"] for p in mp["locator_discovered_profiles"]] == ["Default", "Profile 1", "Profile 2"]
    assert mp["system_profile_excluded_by_locator"] is True
    assert mp["total_actions_checked"] == 9
    assert mp["profiles"]["Default"]["extracted_order_visit_ids"] == [3, 2, 1]
    assert mp["profiles"]["Profile 1"]["extracted_order_visit_ids"] == [3, 2, 1]
    assert mp["profiles"]["Default"]["transformer_agent_handle"] == "work.synth@example.test"
    assert mp["profiles"]["Profile 1"]["transformer_agent_handle"] == "old.synced@example.test"
    assert mp["profiles"]["Profile 2"]["transformer_agent_handle"] is None
    assert mp["profiles"]["Default"]["profile_in_declared_transformer_key"] is False
    assert len(mp["cross_profile_transformer_collisions"]) == 2
    by_type = {c["action_type"]: c for c in mp["cross_profile_transformer_collisions"]}
    assert by_type["ViewAction"]["colliding_labels"] == [
        "Default:visit#2#0:ViewAction",
        "Profile 1:visit#2#0:ViewAction",
    ]
    assert by_type["NavigateAction"]["colliding_labels"] == [
        "Default:visit#2#1:NavigateAction",
        "Profile 1:visit#2#1:NavigateAction",
    ]

    # Boundary timestamps & limits
    bl = data["boundary_and_limits"]
    assert bl["windowed_visit_ids"] == [4, 3, 2]
    assert bl["exact_since_excluded"] is True
    assert bl["sub_ms_after_since_included_and_truncated"] is True
    assert bl["exact_until_excluded"] is True
    assert bl["limit_2_visit_ids"] == [5, 4]
    assert bl["limit_0_visit_ids"] == [5, 4, 3, 2, 1]

    # Scale benchmark recorded 10k full and 112 incremental rows
    scale = data["scale_and_incremental_cost"]
    assert scale["fixture"]["visit_count"] == 10_000
    assert scale["measurements"]["indexed_full_10k"]["rows"] == 10_000
    assert scale["measurements"]["indexed_incremental_1d"]["rows"] == 112
    assert scale["measurements"]["unindexed_full_10k"]["rows"] == 10_000
    assert scale["measurements"]["unindexed_incremental_1d"]["rows"] == 112


def test_browser_fidelity_doc_covers_acceptance_and_marks_safari_unverified():
    doc = DOC_PATH.read_text(encoding="utf-8")
    for token in (
        PINNED_COMMIT,
        HARNESS_BASELINE_COMMIT,
        "Google Chrome",
        "Safari",
        "未实测",
        "未验证",
        "Original Title v1",
        "Renamed Title v2",
        "Stable Control Title",
        "resolve_action_key",
        "find_action_key_collisions",
        "key_collision_at_transformer",
        "urls.title",
        "MAX_REDIRECTS",
        "opener_visit",
        "Local State",
        "System Profile",
        "last_gaia_id",
        "visit_source=0",
        "db_generation",
        "visit_time_chrome_us",
        "title_scope",
        "不复用 `ChromeTransformer`",
        "SKIPPED",
        "#41",
        "#49",
        "#50",
        "#51",
    ):
        assert token in doc, f"missing required #39 topic in docs/browser-fidelity.md: {token}"
    assert "/Users/" not in doc


def test_live_pinned_chronicle_chrome_fidelity_matches_independent_expectations():
    """Explicitly skip when CHRONICLE_DIR is absent; verify live 6caefe2 against independent expectations."""
    chronicle_dir = os.environ.get("CHRONICLE_DIR")
    if not chronicle_dir:
        pytest.skip("CHRONICLE_DIR not set; live pinned Chronicle 6caefe2 fidelity check requires a built checkout")

    live = run_chrome_fidelity_evaluation(Path(chronicle_dir), include_scale_benchmark=False)

    # Independent hand-written assertions directly against live output
    assert live["upstream"]["pinned_commit"] == PINNED_COMMIT
    assert live["primary_19_row_comparison"]["comparison"]["counts"]["raw_total"] == 19
    assert live["primary_19_row_comparison"]["comparison"]["counts"]["extracted"] == 11
    assert live["primary_19_row_comparison"]["comparison"]["counts"]["dropped_at_extractor"] == 8
    assert live["primary_19_row_comparison"]["comparison"]["counts"]["duplicate_extracted_ids"] == 0
    assert live["primary_19_row_comparison"]["comparison"]["counts"]["unexpected_extracted_ids"] == 0
    assert live["title_history_before_after"]["mutable_visit_1_before_title"] == "Original Title v1"
    assert live["title_history_before_after"]["mutable_visit_1_after_title"] == "Renamed Title v2"
    assert live["title_history_before_after"]["control_visit_2_before_title"] == "Stable Control Title"
    assert live["title_history_before_after"]["control_visit_2_after_title"] == "Stable Control Title"
    assert live["multi_profile_separation"]["total_actions_checked"] == 9
    assert len(live["multi_profile_separation"]["cross_profile_transformer_collisions"]) == 2

    # Also verify deterministic agreement against committed chrome_fidelity_6caefe2.json
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    for obj in (live, committed):
        obj["upstream"].pop("verified_node_version", None)
        obj.pop("scale_and_incremental_cost", None)
    assert live == committed
