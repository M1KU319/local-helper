"""Verification tests for #39 primary browser (Chrome) fidelity evaluation (Refs #39)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_chronicle_baseline import _run_real_runner, _view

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


def _make_profile_visits(
    profile: str,
    visits: list[tuple[int, str, str, bool]],
    *,
    include_profile_in_key: bool = False,
) -> dict:
    """Build synthetic extracted/transformed profile payloads with controlled URLs & timestamps.

    Each tuple in `visits` is (visit_id, url, timestamp_iso, include_navigate_action).
    """
    key_view = ["@type", "source", *(["profile"] if include_profile_in_key else []), "object.url", "timestamp"]
    key_nav = ["@type", "source", *(["profile"] if include_profile_in_key else []), "target.url", "timestamp"]
    extra = {"profile": profile} if include_profile_in_key else {}
    extracted = []
    transformed_by_id: dict[str, list[dict]] = {}
    for vid, url, ts, add_nav in visits:
        extracted.append(
            {"data": {"visit_id": vid, "url": url, **extra}, "context": {"account": None}, "extraction": {}}
        )
        actions = [
            {
                "@type": "ViewAction",
                "@key": key_view,
                "source": "chrome",
                **extra,
                "object": {"url": url},
                "timestamp": ts,
            }
        ]
        if add_nav:
            actions.append(
                {
                    "@type": "NavigateAction",
                    "@key": key_nav,
                    "source": "chrome",
                    **extra,
                    "target": {"url": url},
                    "timestamp": ts,
                }
            )
        transformed_by_id[str(vid)] = actions
    return {"extracted": extracted, "transformed_by_id": transformed_by_id}


def test_cross_profile_resolver_distinguishes_same_profile_cross_profile_mixed_and_distinct_keys():
    """Verify structured profile identity distinguishes same-profile duplicates from cross-profile & mixed groups."""
    ts = "2025-03-01T13:00:20.000Z"
    ts_newest = "2025-03-01T13:00:30.000Z"

    # 1. Same-profile duplicates ONLY: Profile A has (x, x), Profile B has (y, z) at identical timestamp
    #    -> 0 cross-profile groups, 1 same-profile group (both members in Profile A)
    same_profile_only = analyze_cross_profile_actions(
        {
            "Profile A": _make_profile_visits(
                "Profile A",
                [
                    (1, "https://example.test/x", ts, False),
                    (2, "https://example.test/x", ts, False),
                ],
            ),
            "Profile B": _make_profile_visits(
                "Profile B",
                [
                    (1, "https://example.test/y", ts, False),
                    (2, "https://example.test/z", ts, False),
                ],
            ),
        }
    )
    assert same_profile_only["total_actions_checked"] == 4
    assert same_profile_only["cross_profile_transformer_collisions"] == []
    assert len(same_profile_only["same_profile_transformer_collisions"]) == 1
    sp_group = same_profile_only["same_profile_transformer_collisions"][0]
    assert sp_group["profile"] == "Profile A"
    assert sp_group["distinct_profiles"] == ["Profile A"]
    assert sp_group["counts_by_profile"] == {"Profile A": 2}
    assert sp_group["has_within_profile_duplicates"] is True
    assert [(m["profile"], m["visit_id"], m["action_index"]) for m in sp_group["members"]] == [
        ("Profile A", 1, 0),
        ("Profile A", 2, 0),
    ]
    assert len(same_profile_only["within_profile_duplicate_groups"]) == 1
    assert same_profile_only["within_profile_duplicate_groups"][0]["also_cross_profile"] is False

    # 2. True cross-profile collision AFTER first extracted row (A: newest_a, shared; B: newest_b, shared)
    #    with both ViewAction & NavigateAction -> 2 cross-profile groups, 0 same-profile groups
    colliding = analyze_cross_profile_actions(
        {
            "Default": _make_profile_visits(
                "Default",
                [
                    (3, "https://example.test/default-newest", ts_newest, False),
                    (2, "https://example.test/shared-after-first", ts, True),
                ],
            ),
            "Profile 1": _make_profile_visits(
                "Profile 1",
                [
                    (3, "https://example.test/profile1-newest", ts_newest, False),
                    (2, "https://example.test/shared-after-first", ts, True),
                ],
            ),
        }
    )
    assert colliding["total_actions_checked"] == 6
    assert colliding["same_profile_transformer_collisions"] == []
    assert colliding["within_profile_duplicate_groups"] == []
    assert len(colliding["cross_profile_transformer_collisions"]) == 2
    by_type = {c["action_type"]: c for c in colliding["cross_profile_transformer_collisions"]}
    for act_type, a_idx in (("ViewAction", 0), ("NavigateAction", 1)):
        grp = by_type[act_type]
        assert grp["distinct_profiles"] == ["Default", "Profile 1"]
        assert grp["counts_by_profile"] == {"Default": 1, "Profile 1": 1}
        assert grp["has_within_profile_duplicates"] is False
        assert [(m["profile"], m["visit_id"], m["action_index"]) for m in grp["members"]] == [
            ("Default", 2, a_idx),
            ("Profile 1", 2, a_idx),
        ]

    # 3. Profile included in both declared @keys -> 0 cross-profile and 0 same-profile collisions
    distinct = analyze_cross_profile_actions(
        {
            "Default": _make_profile_visits(
                "Default",
                [
                    (3, "https://example.test/default-newest", ts_newest, False),
                    (2, "https://example.test/shared-after-first", ts, True),
                ],
                include_profile_in_key=True,
            ),
            "Profile 1": _make_profile_visits(
                "Profile 1",
                [
                    (3, "https://example.test/profile1-newest", ts_newest, False),
                    (2, "https://example.test/shared-after-first", ts, True),
                ],
                include_profile_in_key=True,
            ),
        }
    )
    assert distinct["total_actions_checked"] == 6
    assert distinct["cross_profile_transformer_collisions"] == []
    assert distinct["same_profile_transformer_collisions"] == []
    assert distinct["within_profile_duplicate_groups"] == []
    assert distinct["profiles"]["Default"]["profile_in_declared_transformer_key"] is True
    assert distinct["profiles"]["Profile 1"]["profile_in_declared_transformer_key"] is True

    # 4. Mixed group regression: 2 members in Profile A + 1 member in Profile B sharing the same key,
    #    plus an independent pure same-profile duplicate in Profile B on a separate URL.
    mixed = analyze_cross_profile_actions(
        {
            "Profile A": _make_profile_visits(
                "Profile A",
                [
                    (10, "https://example.test/shared", ts, False),
                    (11, "https://example.test/shared", ts, False),
                    (12, "https://example.test/only-a", ts, False),
                ],
            ),
            "Profile B": _make_profile_visits(
                "Profile B",
                [
                    (20, "https://example.test/shared", ts, False),
                    (21, "https://example.test/b-dup", ts, False),
                    (22, "https://example.test/b-dup", ts, False),
                ],
            ),
        }
    )
    assert mixed["total_actions_checked"] == 6
    assert len(mixed["cross_profile_transformer_collisions"]) == 1
    mgrp = mixed["cross_profile_transformer_collisions"][0]
    assert mgrp["distinct_profiles"] == ["Profile A", "Profile B"]
    assert mgrp["counts_by_profile"] == {"Profile A": 2, "Profile B": 1}
    assert mgrp["has_within_profile_duplicates"] is True
    assert [(m["profile"], m["visit_id"], m["action_index"]) for m in mgrp["members"]] == [
        ("Profile A", 10, 0),
        ("Profile A", 11, 0),
        ("Profile B", 20, 0),
    ]
    # Pure same-profile duplicate in Profile B is separately observable
    assert len(mixed["same_profile_transformer_collisions"]) == 1
    assert mixed["same_profile_transformer_collisions"][0]["profile"] == "Profile B"
    assert mixed["same_profile_transformer_collisions"][0]["counts_by_profile"] == {"Profile B": 2}
    # Both within-profile duplicate subsets (A inside the mixed group, B standalone) are observable
    by_wp = {g["profile"]: g for g in mixed["within_profile_duplicate_groups"]}
    assert set(by_wp.keys()) == {"Profile A", "Profile B"}
    assert by_wp["Profile A"]["count"] == 2 and by_wp["Profile A"]["also_cross_profile"] is True
    assert by_wp["Profile B"]["count"] == 2 and by_wp["Profile B"]["also_cross_profile"] is False


def _analyze_run(result: dict) -> tuple[dict, list[dict]]:
    """Analyze one runner result as a profile and check that every emitted action is reported once."""
    analysis = analyze_cross_profile_actions({"x": result})
    actions = analysis["profiles"]["x"]["actions"]
    assert analysis["total_actions_checked"] == len(actions) == sum(map(len, result["transformed_by_id"].values()))
    return analysis, actions


def test_cross_profile_actions_keep_the_extracted_id_and_never_borrow_a_visit():
    # Each extraction shares its text group with another one or has an ID that int() would rewrite.
    visit_ids = [7, [7], "7", "07", True, None, 7.5]
    result = _run_real_runner(*(({"visit_id": vid}, [_view(sourceId=str(i))]) for i, vid in enumerate(visit_ids)), ({}, [_view()]))
    analysis, actions = _analyze_run(result)
    assert analysis["profiles"]["x"]["extracted_order_visit_ids"] == [*visit_ids, None]

    # repr() tells 7 from "7"; an invalid ID is reported as unknown together with its extraction.
    assert [repr(a["visit_id"]) for a in actions] == ["7", "None", "'7'", "'07'", "None", "None", "None", "None"]
    unknown = {i: a for i, a in enumerate(actions) if a["visit_id"] is None}
    assert [a["extraction_index"] for a in unknown.values()] == list(unknown) == [1, 4, 5, 6, 7]
    assert {a["identity_gap"] for a in unknown.values()} == {"extracted_id_invalid"}
    assert all("identity_gap" not in a for i, a in enumerate(actions) if i not in unknown)

    # All eight share one @key, so the collision group still lists every action exactly once.
    (group,) = analysis["same_profile_transformer_collisions"]
    assert group["counts_by_profile"] == {"x": 8}
    assert group["colliding_labels"][:4] == [
        "x:visit#7#0:ViewAction", "x:extraction#1#0:ViewAction", "x:visit#7#0:ViewAction", "x:visit#07#0:ViewAction",
    ]
    assert [m["visit_id"] for m in group["members"]] == [a["visit_id"] for a in actions]
    assert group["members"][1]["identity_gap"] == "extracted_id_invalid"


@pytest.mark.parametrize("invalid_first", [False, True])
@pytest.mark.parametrize(("invalid", "valid_id"), [([7], 7), (1e-7, "1e-7"), ([1e-7], "1e-7")])
def test_cross_profile_actions_without_usable_occurrences_are_unverified(invalid, valid_id, invalid_first):
    records = [({"visit_id": valid_id}, []), ({"visit_id": invalid}, [_view(sourceId=str(valid_id))])]
    result = _run_real_runner(*(reversed(records) if invalid_first else records))
    index = 0 if invalid_first else 1
    _, (action,) = _analyze_run(result)
    assert (action["visit_id"], action["extraction_index"]) == (None, index)

    grouped_only = {k: v for k, v in result.items() if k != "transformed_occurrences"}
    altered = json.loads(json.dumps(result))
    altered["transformed_occurrences"][index]["actions"][0]["sourceId"] = True
    for run, gap in (
        (grouped_only, "actions_may_belong_to_1_invalid_id_extractions"),
        (altered, "transformed_occurrences_inconsistent"),
    ):
        _, (action,) = _analyze_run(run)
        assert (action["visit_id"], action["transformed_group"], action["identity_gap"]) == (None, str(valid_id), gap)


def test_cross_profile_grouped_actions_keep_valid_ids_and_do_not_invent_visits():
    result = _run_real_runner(*(({"visit_id": vid}, [_view()]) for vid in (7, 7, "07")))
    del result["transformed_occurrences"]
    result["transformed_by_id"]["8"] = [_view()]
    _, actions = _analyze_run(result)
    assert [a["visit_id"] for a in actions] == [7, 7, "07", None]
    assert [a.get("identity_gap") for a in actions] == [None, None, None, "transformed_without_extracted"]
    assert actions[3]["transformed_group"] == "8"


@pytest.mark.parametrize("occurrences", [True, False])
def test_committed_multi_profile_report_is_reproduced_from_its_recorded_actions(occurrences):
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))["multi_profile_separation"]
    profiles: dict[str, dict] = {}
    for name, stored in committed["profiles"].items():
        groups: dict[str, list[dict]] = {}
        for item in stored["actions"]:
            action: dict = {"@key": item["key_fields"], "agent": {"handle": item["agent_handle"]}}
            for path, value in zip(item["key_fields"], item["resolved_key"], strict=True):
                parent, _, leaf = path.rpartition(".")
                (action.setdefault(parent, {}) if parent else action)[leaf] = value
            groups.setdefault(str(item["visit_id"]), []).append(action)
        ids = stored["extracted_order_visit_ids"]
        profiles[name] = {
            "extracted": [{"data": {"visit_id": vid}, "context": {"account": stored["account_context"]}} for vid in ids],
            "transformed_by_id": groups,
        }
        if occurrences:
            profiles[name]["transformed_occurrences"] = [
                {"index": i, "id": str(vid), "actions": groups[str(vid)]} for i, vid in enumerate(ids)
            ]
    analysis = analyze_cross_profile_actions(profiles)
    assert analysis["total_actions_checked"] == 9
    assert analysis == {key: committed[key] for key in analysis}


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
    assert counts["transformed_actions_matched"] == 16
    assert counts["transformed_actions_unexpected"] == 0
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
    assert mp["same_profile_transformer_collisions"] == []
    assert mp["within_profile_duplicate_groups"] == []
    assert len(mp["cross_profile_transformer_collisions"]) == 2
    by_type = {c["action_type"]: c for c in mp["cross_profile_transformer_collisions"]}
    assert by_type["ViewAction"]["distinct_profiles"] == ["Default", "Profile 1"]
    assert by_type["ViewAction"]["counts_by_profile"] == {"Default": 1, "Profile 1": 1}
    assert by_type["ViewAction"]["has_within_profile_duplicates"] is False
    assert by_type["ViewAction"]["colliding_labels"] == [
        "Default:visit#2#0:ViewAction",
        "Profile 1:visit#2#0:ViewAction",
    ]
    assert by_type["NavigateAction"]["distinct_profiles"] == ["Default", "Profile 1"]
    assert by_type["NavigateAction"]["counts_by_profile"] == {"Default": 1, "Profile 1": 1}
    assert by_type["NavigateAction"]["has_within_profile_duplicates"] is False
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
        "group_action_key_collisions",
        "cross_profile_transformer_collisions",
        "same_profile_transformer_collisions",
        "within_profile_duplicate_groups",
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
    assert live["multi_profile_separation"]["same_profile_transformer_collisions"] == []
    assert live["multi_profile_separation"]["within_profile_duplicate_groups"] == []
    assert len(live["multi_profile_separation"]["cross_profile_transformer_collisions"]) == 2
    for grp in live["multi_profile_separation"]["cross_profile_transformer_collisions"]:
        assert grp["distinct_profiles"] == ["Default", "Profile 1"]
        assert grp["counts_by_profile"] == {"Default": 1, "Profile 1": 1}

    # Also verify deterministic agreement against committed chrome_fidelity_6caefe2.json
    committed = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    for obj in (live, committed):
        obj["upstream"].pop("verified_node_version", None)
        obj.pop("scale_and_incremental_cost", None)
    assert live == committed
