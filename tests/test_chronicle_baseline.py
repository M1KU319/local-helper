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
    group_action_key_collisions,
    resolve_action_key,
    run_live_chronicle,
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
    assert clean["counts"]["transformed_actions_matched"] == 3
    assert clean["counts"]["transformed_actions_unexpected"] == 0
    assert clean["counts"]["transformed_actions_total"] == 3
    assert clean["counts"]["transformed_actions_matched_by_type"] == {"NavigateAction": 1, "ViewAction": 2}
    assert clean["counts"]["transformed_actions_unexpected_by_type"] == {}
    assert clean["counts"]["transformed_actions_by_type"] == {"NavigateAction": 1, "ViewAction": 2}
    assert sum(r["transformed_actions"] for r in clean["per_row"]) == clean["counts"]["transformed_actions_matched"]
    assert sum(u["transformed_actions"] for u in clean["unexpected_extracted_ids"]) == clean["counts"]["transformed_actions_unexpected"]

    # 2. Duplicate visit 1 (preserving BOTH occurrences -> 4 actions for visit 1) +
    #    unexpected extracted+transformed visit 777 (1 action) +
    #    unexpected transformed-only unknown visit 888 (1 action)
    bad_ext = [
        {"data": {"visit_id": 1, "url": "https://example.test/a", "title": "A", "unix_ms": base_ms, "transition": 0}},
        {"data": {"visit_id": 1, "url": "https://example.test/a", "title": "A", "unix_ms": base_ms, "transition": 0}},
        {"data": {"visit_id": 777, "url": "https://example.test/ghost", "title": "Ghost", "unix_ms": base_ms + 2000, "transition": 0}},
    ]
    bad_trans = {
        "1": clean_trans["1"] + clean_trans["1"],
        "777": [{"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/ghost"}, "timestamp": "2025-02-01T10:00:03.000Z"}],
        "888": [{"@type": "NavigateAction", "@key": ["@type", "source", "target.url", "timestamp"], "source": "chrome", "target": {"url": "https://example.test/phantom"}, "timestamp": "2025-02-01T10:00:04.000Z"}],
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
        {"id": "777", "extracted_count": 1, "transformed_actions": 1, "transformed_types": ["ViewAction"]},
        {"id": "888", "extracted_count": 0, "transformed_actions": 1, "transformed_types": ["NavigateAction"]},
    ]
    # Matched actions (4 for duplicated visit 1) + unexpected actions (1 for 777 + 1 for 888) == 6 total emitted
    assert bad["counts"]["transformed_actions_matched"] == 4
    assert bad["counts"]["transformed_actions_unexpected"] == 2
    assert bad["counts"]["transformed_actions_total"] == 6
    assert bad["counts"]["transformed_actions_matched_by_type"] == {"NavigateAction": 2, "ViewAction": 2}
    assert bad["counts"]["transformed_actions_unexpected_by_type"] == {"NavigateAction": 1, "ViewAction": 1}
    assert bad["counts"]["transformed_actions_by_type"] == {"NavigateAction": 3, "ViewAction": 3}
    assert sum(r["transformed_actions"] for r in bad["per_row"]) == bad["counts"]["transformed_actions_matched"]
    assert sum(u["transformed_actions"] for u in bad["unexpected_extracted_ids"]) == bad["counts"]["transformed_actions_unexpected"]
    assert (
        bad["counts"]["transformed_actions_matched"] + bad["counts"]["transformed_actions_unexpected"]
        == bad["counts"]["transformed_actions_total"]
        == sum(len(v) for v in bad_trans.values())
    )
    row1 = next(r for r in bad["per_row"] if r["id"] == "1")
    assert row1["extracted_count"] == 2
    assert row1["transformed_actions"] == 4
    assert "duplicate_or_unexpected_extracted_id:duplicate_count_2" in row1["losses"]

    # 3. Transformed-only unknown ID with zero matched anomalies still reconciles into total
    phantom_only_trans = {
        **clean_trans,
        "888": [{"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/phantom"}, "timestamp": "2025-02-01T10:00:04.000Z"}],
    }
    phantom = compare_three_layers(raw_rows, clean_ext, phantom_only_trans)
    assert phantom["counts"]["transformed_actions_matched"] == 3
    assert phantom["counts"]["transformed_actions_unexpected"] == 1
    assert phantom["counts"]["transformed_actions_total"] == 4
    assert phantom["unexpected_extracted_ids"] == [
        {"id": "888", "extracted_count": 0, "transformed_actions": 1, "transformed_types": ["ViewAction"]}
    ]
    assert sum(r["transformed_actions"] for r in phantom["per_row"]) == 3
    assert sum(u["transformed_actions"] for u in phantom["unexpected_extracted_ids"]) == 1


def test_runner_preserves_repeated_extractions_and_multi_action_visits_offline():
    """Directly exercise run_chronicle.mjs transformExtractedRecords without requiring CHRONICLE_DIR."""
    script = """
import { pathToFileURL } from 'node:url';
const mod = await import(pathToFileURL(process.env.RUNNER_PATH).href);
const records = [
  { data: { visit_id: 7, url: 'https://example.test/untitled', title: null, unix_ms: 1738404006000, transition: 1 }, context: {}, extraction: {} },
  { data: { visit_id: 3, url: 'https://example.test/dest', title: 'Dest', unix_ms: 1738404002250, transition: 0 }, context: {}, extraction: {} },
  { data: { visit_id: 1, url: 'https://example.test/start', title: 'Start', unix_ms: 1738404001000, transition: 0 }, context: {}, extraction: {} },
];
const extractor = { keyOf: rec => `chrome:${rec.data.visit_id}` };
const transformer = {
  async performTransform(rec) {
    if (rec.data.visit_id === 3) {
      return [
        { data: { '@type': 'ViewAction', '@key': ['@type', 'source', 'object.url', 'timestamp'], source: 'chrome', object: { url: rec.data.url }, timestamp: '2025-02-01T10:00:02.250Z' } },
        { data: { '@type': 'NavigateAction', '@key': ['@type', 'source', 'target.url', 'timestamp'], source: 'chrome', target: { url: rec.data.url }, timestamp: '2025-02-01T10:00:02.250Z' } },
      ];
    }
    return [
      { data: { '@type': 'ViewAction', '@key': ['@type', 'source', 'object.url', 'timestamp'], source: 'chrome', object: { url: rec.data.url }, timestamp: new Date(rec.data.unix_ms).toISOString() } },
    ];
  },
};
const res = await mod.transformExtractedRecords(records, extractor, transformer, { repeatVisitId: '7' });
console.log(JSON.stringify(res));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "RUNNER_PATH": str(RUNNER_SCRIPT)},
    )
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    assert [r["data"]["visit_id"] for r in res["extracted"]] == [7, 7, 3, 1]
    assert len(res["transformed_occurrences"]) == 4
    assert sum(len(o["actions"]) for o in res["transformed_occurrences"]) == 5
    assert len(res["transformed_by_id"]["7"]) == 2
    assert [a["@type"] for a in res["transformed_by_id"]["3"]] == ["ViewAction", "NavigateAction"]
    assert len(res["transformed_by_id"]["1"]) == 1

    # Reconcile runner output + an additional unexpected transformed-only ID 888
    raw_rows = [
        {"visit_id": 1, "url": "https://example.test/start", "title": "Start", "unix_ms_floor": 1738404001000, "sub_ms_us": 0, "visit_time_chrome_us": unix_ms_to_chrome_us(1738404001000)},
        {"visit_id": 3, "url": "https://example.test/dest", "title": "Dest", "unix_ms_floor": 1738404002250, "sub_ms_us": 0, "visit_time_chrome_us": unix_ms_to_chrome_us(1738404002250)},
        {"visit_id": 7, "url": "https://example.test/untitled", "title": "", "unix_ms_floor": 1738404006000, "sub_ms_us": 0, "visit_time_chrome_us": unix_ms_to_chrome_us(1738404006000)},
    ]
    trans_with_unknown = {
        **res["transformed_by_id"],
        "888": [{"@type": "ViewAction", "@key": ["@type", "source", "object.url", "timestamp"], "source": "chrome", "object": {"url": "https://example.test/unknown"}, "timestamp": "2025-02-01T10:00:09.000Z"}],
    }
    cmp = compare_three_layers(raw_rows, res["extracted"], trans_with_unknown)
    assert cmp["counts"]["duplicate_extracted_ids"] == 1
    assert cmp["duplicate_extracted_ids"] == [{"id": "7", "count": 2}]
    assert cmp["counts"]["unexpected_extracted_ids"] == 1
    assert cmp["unexpected_extracted_ids"] == [
        {"id": "888", "extracted_count": 0, "transformed_actions": 1, "transformed_types": ["ViewAction"]}
    ]
    assert cmp["counts"]["transformed_actions_matched"] == 5
    assert cmp["counts"]["transformed_actions_unexpected"] == 1
    assert cmp["counts"]["transformed_actions_total"] == 6
    assert sum(r["transformed_actions"] for r in cmp["per_row"]) == 5
    assert sum(u["transformed_actions"] for u in cmp["unexpected_extracted_ids"]) == 1
    row3 = next(r for r in cmp["per_row"] if r["id"] == "3")
    assert row3["extracted_count"] == 1
    assert row3["transformed_actions"] == 2
    assert not any(l.startswith("duplicate_or_unexpected_extracted_id:") for l in row3["losses"])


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

    # Structured scope grouping distinguishes same-profile duplicates from cross-profile & mixed collisions
    act_y = {**act_coarse_a, "object": {"url": "https://example.test/y"}}
    act_z = {**act_coarse_a, "object": {"url": "https://example.test/z"}}
    same_only = group_action_key_collisions(
        [
            {"label": "A:1", "profile": "Profile A", "visit_id": 1, "action_index": 0, "action": act_coarse_a},
            {"label": "A:2", "profile": "Profile A", "visit_id": 2, "action_index": 0, "action": act_coarse_b},
            {"label": "B:1", "profile": "Profile B", "visit_id": 1, "action_index": 0, "action": act_y},
            {"label": "B:2", "profile": "Profile B", "visit_id": 2, "action_index": 0, "action": act_z},
        ]
    )
    assert same_only["cross_profile_collisions"] == []
    assert len(same_only["same_profile_collisions"]) == 1
    assert same_only["same_profile_collisions"][0]["profile"] == "Profile A"
    assert same_only["same_profile_collisions"][0]["counts_by_profile"] == {"Profile A": 2}
    assert len(same_only["within_profile_duplicate_groups"]) == 1

    mixed = group_action_key_collisions(
        [
            {"label": "A:1", "profile": "Profile A", "visit_id": 1, "action_index": 0, "action": act_coarse_a},
            {"label": "A:2", "profile": "Profile A", "visit_id": 2, "action_index": 0, "action": act_coarse_b},
            {"label": "B:1", "profile": "Profile B", "visit_id": 1, "action_index": 0, "action": act_coarse_a},
        ]
    )
    assert len(mixed["cross_profile_collisions"]) == 1
    assert mixed["cross_profile_collisions"][0]["distinct_profiles"] == ["Profile A", "Profile B"]
    assert mixed["cross_profile_collisions"][0]["counts_by_profile"] == {"Profile A": 2, "Profile B": 1}
    assert mixed["cross_profile_collisions"][0]["has_within_profile_duplicates"] is True
    assert mixed["same_profile_collisions"] == []
    assert len(mixed["within_profile_duplicate_groups"]) == 1
    assert mixed["within_profile_duplicate_groups"][0]["profile"] == "Profile A"
    assert mixed["within_profile_duplicate_groups"][0]["also_cross_profile"] is True


ID_LOSS = "field_dropped_at_transformer:visit_id"
CHROME_KEY = ["@type", "source", "object.url", "timestamp"]


def _view(*, key: list[str] = CHROME_KEY, obj: dict | None = None, **fields) -> dict:
    return {
        "@type": "ViewAction",
        "@key": key,
        "source": "chrome",
        "object": {"url": "https://example.test/p", **(obj or {})},
        "timestamp": "2025-02-01T10:00:06.000Z",
        **fields,
    }


def _navigate(**fields) -> dict:
    return {
        "@type": "NavigateAction",
        "@key": ["@type", "source", "target.url", "timestamp"],
        "source": "chrome",
        "target": {"url": "https://example.test/p"},
        "timestamp": "2025-02-01T10:00:06.000Z",
        **fields,
    }


def _compare_visit(actions: list[dict], *, visit_id=7, extractions: int = 1, **kwargs) -> dict:
    raw = [{"visit_id": visit_id, "url": "https://example.test/p", "title": "P"}]
    extracted = [{"data": {"visit_id": visit_id, "unix_ms": 1738404006000}} for _ in range(extractions)]
    return compare_three_layers(raw, extracted, {str(visit_id): actions}, **kwargs)


@pytest.mark.parametrize(
    "action",
    [
        pytest.param(_view(sourceId="7"), id="direct-string"),
        pytest.param(_view(sourceId=7), id="direct-integer"),
        pytest.param(_view(visit_id=7), id="same-named-field"),
        pytest.param(_view(obj={"sourceId": "7"}), id="object-nested"),
        pytest.param(_view(result={"sourceId": 7}), id="result-nested"),
        pytest.param(_view(sourceId="7", obj={"sourceId": 7}), id="direct-and-nested-agree"),
        pytest.param(_view(sourceId=None, obj={"sourceId": "7"}), id="null-direct-is-no-conflict"),
        pytest.param(_view(sourceId="", obj={"sourceId": "7"}), id="empty-direct-is-no-conflict"),
        # The declared @key says object.sourceId is the identity, so the other ID is not a conflict.
        pytest.param(
            _view(key=["@type", "source", "object.sourceId", "timestamp"], sourceId="edit-1", obj={"sourceId": "7"}),
            id="declared-key-settles-conflict",
        ),
        pytest.param(_view(key=["sourceId", "object.sourceId"], sourceId="7", obj={"sourceId": 7}), id="declared-key-complete"),
    ],
)
def test_transformed_identity_is_retained_only_when_the_value_equals_the_raw_id(action):
    row = _compare_visit([action])["per_row"][0]
    assert ID_LOSS not in row["losses"]
    assert "transformer_identity_mismatches" not in row


@pytest.mark.parametrize(
    ("action", "observed"),
    [
        pytest.param(_view(), None, id="missing"),
        pytest.param(_view(sourceId=None), None, id="direct-null"),
        pytest.param(_view(visit_id=None), None, id="same-named-null"),
        pytest.param(_view(obj={"sourceId": None}, result={"sourceId": None}), None, id="nested-null"),
        pytest.param(_view(object="7", result=["7"]), None, id="object-and-result-not-mappings"),
        pytest.param(_view(sourceId=""), {"sourceId": ""}, id="direct-empty"),
        pytest.param(_view(sourceId="9"), {"sourceId": "9"}, id="direct-mismatch"),
        pytest.param(_view(visit_id=9), {"visit_id": 9}, id="same-named-mismatch"),
        pytest.param(_view(sourceId="07"), {"sourceId": "07"}, id="different-string-not-equivalent"),
        pytest.param(_view(sourceId=True), {"sourceId": True}, id="truthy-not-equal"),
        pytest.param(_view(obj={"sourceId": "9"}), {"object.sourceId": "9"}, id="object-mismatch"),
        pytest.param(_view(result={"sourceId": "9"}), {"result.sourceId": "9"}, id="result-mismatch"),
        pytest.param(
            _view(sourceId="9", obj={"sourceId": "7"}),
            {"sourceId": "9", "object.sourceId": "7"},
            id="direct-wrong-nested-right",
        ),
        pytest.param(
            _view(sourceId="7", obj={"sourceId": "9"}),
            {"sourceId": "7", "object.sourceId": "9"},
            id="direct-right-nested-wrong",
        ),
        pytest.param(
            _view(obj={"sourceId": "7"}, result={"sourceId": "9"}),
            {"object.sourceId": "7", "result.sourceId": "9"},
            id="object-and-result-conflict",
        ),
        pytest.param(
            _view(key=["@type", "source", "object.sourceId"], sourceId="7", obj={"sourceId": "9"}),
            {"sourceId": "7", "object.sourceId": "9"},
            id="declared-key-mismatch-not-rescued",
        ),
        pytest.param(
            _view(key=["@type", "source", "object.sourceId"], sourceId="7", obj={"sourceId": None}),
            {"sourceId": "7", "object.sourceId": None},
            id="declared-key-null-not-rescued",
        ),
        pytest.param(
            _view(key=["sourceId", "object.sourceId"], sourceId="7", obj={"sourceId": None}),
            {"sourceId": "7", "object.sourceId": None},
            id="declared-key-partly-null",
        ),
        pytest.param(
            _view(key=["sourceId", "object.sourceId"], sourceId="", obj={"sourceId": "7"}),
            {"sourceId": "", "object.sourceId": "7"},
            id="declared-key-partly-empty",
        ),
    ],
)
def test_unverified_transformed_identity_is_one_loss_and_keeps_the_observed_values(action, observed):
    row = _compare_visit([action])["per_row"][0]
    assert row["losses"].count(ID_LOSS) == 1
    if observed is None:
        assert "transformer_identity_mismatches" not in row
    else:
        assert row["transformer_identity_mismatches"] == [{"action_index": 0, "observed": observed}]


def test_only_the_primary_action_can_vouch_for_the_row_identity():
    # An unrelated action carrying the right ID cannot cover for the primary one, in any position.
    for actions, primary_index in (
        ([_view(sourceId="9"), _navigate(sourceId="7")], 0),
        ([_navigate(sourceId="7"), _view(sourceId="9")], 1),
    ):
        row = _compare_visit(actions)["per_row"][0]
        assert row["losses"].count(ID_LOSS) == 1
        assert row["transformer_identity_mismatches"] == [
            {"action_index": primary_index, "observed": {"sourceId": "9"}}
        ]
    # Nor can it stand in for a primary action that was never emitted.
    orphan = _compare_visit([_navigate(sourceId="7")])["per_row"][0]
    assert orphan["losses"].count(ID_LOSS) == 1
    assert orphan["transformed_types"] == ["NavigateAction"]
    assert orphan["transformer_identity_gaps"] == ["primary_actions_0_for_extractions_1"]

    # Conversely, a wrong ID on an unrelated action does not taint a correct primary action.
    for actions in ([_view(sourceId="7"), _navigate(sourceId="9")], [_navigate(sourceId="9"), _view(sourceId="7")]):
        assert ID_LOSS not in _compare_visit(actions)["per_row"][0]["losses"]

    # The caller's primary_action_type decides which action that is.
    row = _compare_visit([_view(sourceId="9"), _navigate(sourceId="7")], primary_action_type="NavigateAction")["per_row"][0]
    assert ID_LOSS not in row["losses"]


def test_another_stable_key_counts_as_identity_only_when_mapped_explicitly():
    # Chrome's real key is URL + timestamp: it is still reported, but it is not the visit ID.
    chrome = _compare_visit([_view()])["per_row"][0]
    assert ID_LOSS in chrome["losses"]
    assert chrome["transformer_primary_key"] == [
        "ViewAction", "chrome", "https://example.test/p", "2025-02-01T10:00:06.000Z",
    ]

    # A declared key field that merely happens to equal the visit ID proves nothing by itself.
    coincidence = _view(key=["@type", "agent.sourceId", "object.position"], agent={"sourceId": "7"}, obj={"position": 7})
    assert ID_LOSS in _compare_visit([coincidence])["per_row"][0]["losses"]

    # With an explicit mapping the value is still compared, and only at the mapped path.
    key = ["@type", "source", "object.externalId"]
    mapping = {"transformed_id_paths": ["object.externalId"]}
    mapped = _view(key=key, obj={"externalId": "7"})
    assert ID_LOSS in _compare_visit([mapped])["per_row"][0]["losses"]
    assert ID_LOSS not in _compare_visit([mapped], **mapping)["per_row"][0]["losses"]
    wrong = _compare_visit([_view(key=key, sourceId="7", obj={"externalId": "9"})], **mapping)["per_row"][0]
    assert wrong["losses"].count(ID_LOSS) == 1
    assert wrong["transformer_identity_mismatches"] == [{"action_index": 0, "observed": {"object.externalId": "9"}}]
    # Every mapped path is required, so a half-filled mapping is not an identity.
    partial = _compare_visit([_view(sourceId="7")], transformed_id_paths=["sourceId", "object.externalId"])["per_row"][0]
    assert partial["losses"].count(ID_LOSS) == 1


def test_raw_and_extracted_ids_are_compared_by_value_and_never_double_counted():
    def raw_row(vid):
        return {"visit_id": vid, "url": "https://example.test/p", "title": "P"}

    # Integer raw ID vs string extracted ID is the same visit; 0 is a valid ID, not an absent one.
    same = compare_three_layers([raw_row(7)], [{"data": {"visit_id": "7"}}], {"7": [_view(sourceId=7)]})
    assert same["counts"]["unique_extracted_matched"] == 1
    assert ID_LOSS not in same["per_row"][0]["losses"]
    assert ID_LOSS not in _compare_visit([_view(sourceId=0)], visit_id=0)["per_row"][0]["losses"]

    # Extractor emits 9 for raw 7: raw 7 is dropped, 9 is unexpected, and equality between the
    # extracted and transformed IDs does not turn 9 into raw 7.
    moved = compare_three_layers([raw_row(7)], [{"data": {"visit_id": 9}}], {"9": [_view(sourceId="9")]})
    assert moved["per_row"][0]["status"] == "dropped_at_extractor"
    assert [u["id"] for u in moved["unexpected_extracted_ids"]] == ["9"]
    assert moved["counts"]["transformed_actions_matched"] == 0
    assert moved["counts"]["transformed_actions_unexpected"] == 1

    # Missing or null extracted IDs are counted as missing, never matched to a raw row.
    absent = compare_three_layers([raw_row(7)], [{"data": {}}, {"data": {"visit_id": None}}], {})
    assert absent["counts"]["missing_extracted_ids"] == 2
    assert absent["counts"]["unique_extracted_matched"] == 0
    # Two empty IDs are not evidence of the same identity, nor is a null raw ID the text "None".
    assert ID_LOSS in _compare_visit([_view(sourceId="")], visit_id="")["per_row"][0]["losses"]
    null_raw = compare_three_layers([raw_row(None)], [{"data": {"visit_id": "None"}}], {"None": [_view(sourceId="None")]})
    assert ID_LOSS in null_raw["per_row"][0]["losses"]


@pytest.mark.parametrize(
    ("primary_ids", "extractions", "bad_indexes", "gaps"),
    [
        (["7", "7"], 1, [], None),
        (["7", "9"], 1, [1], None),
        (["9", "7"], 1, [0], None),
        (["7", "7"], 2, [], None),
        (["7", "9"], 2, [1], None),
        (["9", "7"], 2, [0], None),
        (["9", "9"], 2, [0, 1], None),
        (["7"], 2, [], ["primary_actions_1_for_extractions_2"]),
        (["7", "7", "7"], 2, [], ["primary_actions_3_for_extractions_2"]),
    ],
)
def test_every_primary_action_must_verify_and_repeats_need_one_each(primary_ids, extractions, bad_indexes, gaps):
    # The trailing auxiliary action has the right ID but never makes up for a missing or wrong primary.
    actions = [*(_view(sourceId=i) for i in primary_ids), _navigate(sourceId="7")]
    cmp = _compare_visit(actions, extractions=extractions)
    row = cmp["per_row"][0]
    assert row["losses"].count(ID_LOSS) == (1 if bad_indexes or gaps else 0)
    assert [m["action_index"] for m in row.get("transformer_identity_mismatches", [])] == bad_indexes
    assert row.get("transformer_identity_gaps") == gaps
    assert cmp["counts"]["transformed_actions_matched_by_type"] == {"NavigateAction": 1, "ViewAction": len(primary_ids)}
    assert cmp["counts"]["transformed_actions_matched"] == cmp["counts"]["transformed_actions_total"] == len(actions)
    assert cmp["duplicate_extracted_ids"] == ([{"id": "7", "count": 2}] if extractions == 2 else [])


@pytest.mark.parametrize(
    ("text", "lookalike"), [("True", True), ("[7]", [7]), ("7.0", 7.0), ("{'id': 7}", {"id": 7})], ids=lambda v: type(v).__name__
)
def test_values_that_only_look_equal_as_text_are_not_the_same_id(text, lookalike):
    def compare(raw_id, extracted_id, source_id):
        raw = [{"visit_id": raw_id, "url": "https://example.test/p", "title": "P"}]
        return compare_three_layers(raw, [{"data": {"visit_id": extracted_id}}], {text: [_view(sourceId=source_id)]})

    assert ID_LOSS not in compare(text, text, text)["per_row"][0]["losses"]

    transformed = compare(text, text, lookalike)["per_row"][0]
    assert transformed["losses"].count(ID_LOSS) == 1
    assert transformed["transformer_identity_mismatches"] == [{"action_index": 0, "observed": {"sourceId": lookalike}}]
    assert compare(lookalike, text, text)["per_row"][0]["losses"].count(ID_LOSS) == 1

    # An extracted value of the wrong type is a missing ID, so it cannot be matched to the raw row.
    extracted = compare(text, lookalike, text)
    assert extracted["counts"]["missing_extracted_ids"] == 1
    assert extracted["counts"]["unique_extracted_matched"] == 0
    assert extracted["per_row"][0]["status"] == "dropped_at_extractor"


@pytest.mark.parametrize("extractions", [1, 2])
@pytest.mark.parametrize("raw_ids", [(7, 7), (7, "7"), ("7", 7)])
def test_raw_rows_sharing_an_id_are_never_verified_and_their_actions_count_once(raw_ids, extractions):
    raw = [{"visit_id": vid, "url": "https://example.test/p", "title": "P"} for vid in (*raw_ids, 8)]
    extracted = [{"data": {"visit_id": vid}} for vid in (*[7] * extractions, 8)]
    transformed = {"7": [_view(sourceId="7")] * extractions, "8": [_view(sourceId="8", obj={"url": "https://example.test/q"})]}
    cmp = compare_three_layers(raw, extracted, transformed)

    first, second, unrelated = cmp["per_row"]
    for row in (first, second):
        assert row["losses"].count(ID_LOSS) == 1
        assert row["transformer_identity_gaps"] == ["raw_id_shared_by_2_rows"]
    assert ID_LOSS not in unrelated["losses"]
    assert "transformer_identity_gaps" not in unrelated

    # Listed on the first row only, so per-row sums and totals equal what was actually emitted.
    emitted = extractions + 1
    assert [r["transformed_actions"] for r in cmp["per_row"]] == [extractions, 0, 1]
    assert [len(r["transformer_action_keys"]) for r in cmp["per_row"]] == [extractions, 0, 1]
    assert cmp["counts"]["transformed_actions_matched"] == cmp["counts"]["transformed_actions_total"] == emitted
    assert cmp["counts"]["transformed_actions_by_type"] == {"ViewAction": emitted}
    # The second row is unattributable, not filtered, and one action does not collide with itself.
    assert cmp["counts"]["dropped_at_transformer"] == 0
    assert cmp["counts"]["transformer_key_collisions"] == extractions - 1


def _raw_rows(*visit_ids) -> list[dict]:
    return [{"visit_id": vid, "url": "https://example.test/p", "title": "P"} for vid in visit_ids]


def _run_real_runner(*records: tuple[dict, list[dict]]) -> dict:
    """Pass (Record.data, actions its Transformer emits) pairs through the real transformExtractedRecords."""
    script = """
import { pathToFileURL } from 'node:url';
const mod = await import(pathToFileURL(process.env.RUNNER_PATH).href);
const records = JSON.parse(process.env.RECORDS).map(([data, emits]) => ({ data, emits, context: {}, extraction: {} }));
const transformer = { performTransform: async rec => rec.emits.map(data => ({ data })) };
console.log(JSON.stringify(await mod.transformExtractedRecords(records, { keyOf: () => 'k' }, transformer)));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "RUNNER_PATH": str(RUNNER_SCRIPT), "RECORDS": json.dumps(records)},
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _compare_run(raw: list[dict], run: dict, *, occurrences: bool = True) -> dict:
    """Compare a runner result and check that every emitted action is counted and listed exactly once."""
    kwargs = {"transformed_occurrences": run["transformed_occurrences"]} if occurrences else {}
    cmp = compare_three_layers(raw, run["extracted"], run["transformed_by_id"], **kwargs)
    listed = sum(r["transformed_actions"] for r in cmp["per_row"])
    unexpected = sum(u["transformed_actions"] for u in cmp["unexpected_extracted_ids"])
    emitted = sum(len(o["actions"]) for o in run["transformed_occurrences"])
    assert listed == cmp["counts"]["transformed_actions_matched"]
    assert unexpected == cmp["counts"]["transformed_actions_unexpected"]
    assert listed + unexpected == cmp["counts"]["transformed_actions_total"] == emitted
    assert sum(cmp["counts"]["transformed_actions_by_type"].values()) == emitted
    return cmp


# Record.data with an invalid ID, and the valid ID whose text group it lands in inside the JS runner.
INVALID_EXTRACTIONS = [
    pytest.param({"visit_id": [7]}, 7, id="list"),
    pytest.param({"visit_id": [[7]]}, "7", id="nested-list"),
    pytest.param({"visit_id": True}, "true", id="bool"),
    pytest.param({"visit_id": 7.5}, "7.5", id="float"),
    # Python writes this float as 1e-07, so only the runner's own output shows where it was grouped.
    pytest.param({"visit_id": 1e-7}, "1e-7", id="small-float"),
    pytest.param({"visit_id": [1e-7]}, "1e-7", id="small-float-list"),
    pytest.param({"visit_id": None}, "null", id="null"),
    pytest.param({}, "undefined", id="missing"),
    pytest.param({"visit_id": {"id": 7}}, "[object Object]", id="object"),
]


@pytest.mark.parametrize("invalid_first", [False, True])
@pytest.mark.parametrize(("invalid", "valid_id"), INVALID_EXTRACTIONS)
def test_runner_actions_of_an_invalid_id_extraction_are_never_credited_to_the_valid_one(invalid, valid_id, invalid_first):
    own = _view(sourceId=str(valid_id))
    control = ({"visit_id": 8}, [_view(sourceId="8", obj={"url": "https://example.test/q"})])

    def run(valid_emits, invalid_emits):
        pair = [({"visit_id": valid_id}, valid_emits), (invalid, invalid_emits)]
        return _run_real_runner(*(reversed(pair) if invalid_first else pair), control)

    raw = _raw_rows(valid_id, 8)
    stray = {
        "id": None,
        "extraction_index": 0 if invalid_first else 1,
        "extracted_count": 1,
        "transformed_actions": 1,
        "transformed_types": ["ViewAction"],
    }
    for valid_emits, invalid_emits in (([], [own]), ([own], []), ([own], [own])):
        result = run(valid_emits, invalid_emits)
        assert result["transformed_by_id"][str(valid_id)] == valid_emits + invalid_emits

        # The runner's occurrences say which extraction emitted what.
        cmp = _compare_run(raw, result)
        row, unrelated = cmp["per_row"]
        assert cmp["counts"]["missing_extracted_ids"] == 1
        assert row["transformed_actions"] == len(valid_emits)
        assert row["losses"] == ([] if valid_emits else ["filtered_at_transformer:empty_output"])
        assert cmp["counts"]["dropped_at_transformer"] == (0 if valid_emits else 1)
        assert cmp["unexpected_extracted_ids"] == ([stray] if invalid_emits else [])
        assert unrelated["losses"] == []

        # Without them the invalid extraction's group is unknown, so no row with actions is verified.
        for row in _compare_run(raw, result, occurrences=False)["per_row"]:
            assert row["losses"] == [ID_LOSS]
            assert row["transformer_identity_gaps"] == ["actions_may_belong_to_1_invalid_id_extractions"]


def test_runner_actions_are_not_credited_to_a_raw_row_that_only_an_invalid_id_resembles():
    result = _run_real_runner(({"visit_id": [7]}, [_view(sourceId="7")]))
    cmp = _compare_run(_raw_rows(7), result)
    assert cmp["per_row"][0]["status"] == "dropped_at_extractor"
    assert cmp["per_row"][0]["losses"] == ["filtered_at_extractor:unknown"]
    assert cmp["counts"]["transformed_actions_unexpected"] == 1

    # Grouped data alone marks the association, whether or not a raw row has that text as its ID.
    gap = ["actions_may_belong_to_1_invalid_id_extractions"]
    assert _compare_run(_raw_rows(7), result, occurrences=False)["per_row"][0]["transformer_identity_gaps"] == gap
    unexpected = _compare_run(_raw_rows(8), result, occurrences=False)["unexpected_extracted_ids"]
    assert [(u["id"], u["transformer_identity_gaps"]) for u in unexpected] == [("7", gap)]


def test_grouped_data_is_enough_when_every_extracted_id_is_valid():
    result = _run_real_runner(({"visit_id": "1e-7"}, []), ({"visit_id": 7}, [_view(sourceId="7")]))
    raw = _raw_rows("1e-7", 7)
    grouped_only = _compare_run(raw, result, occurrences=False)
    assert grouped_only == _compare_run(raw, result)
    assert [r["losses"] for r in grouped_only["per_row"]] == [["filtered_at_transformer:empty_output"], []]


@pytest.mark.parametrize("occurrences", [True, False])
@pytest.mark.parametrize(
    ("raw_id", "text"),
    [(True, "True"), (None, "None"), (7.0, "7.0"), ([7], "[7]"), ({"id": 7}, "{'id': 7}"), ("", "7")],
    ids=["bool", "null", "float", "list", "object", "empty"],
)
def test_invalid_raw_id_is_unverified_and_does_not_affect_the_row_with_that_text(raw_id, text, occurrences):
    result = _run_real_runner(({"visit_id": text}, [_view(sourceId=text)]))
    for raw_ids in ((raw_id, text), (text, raw_id)):
        cmp = _compare_run(_raw_rows(*raw_ids), result, occurrences=occurrences)
        invalid, legitimate = cmp["per_row"] if raw_ids[1] == text else reversed(cmp["per_row"])
        assert (invalid["id"], invalid["status"], invalid["transformed_actions"]) == (None, "unverified", 0)
        assert invalid["losses"] == [ID_LOSS]
        assert len(invalid["transformer_identity_gaps"]) == 1
        assert (legitimate["id"], legitimate["status"], legitimate["transformed_actions"]) == (text, "kept", 1)
        assert legitimate["losses"] == []
        assert cmp["counts"]["raw_total"] == 2
        assert cmp["counts"]["raw_ids_unique"] == cmp["counts"]["unique_extracted_matched"] == 1

    # On its own the invalid raw ID matches nothing, so the extraction is unexpected.
    alone = _compare_run(_raw_rows(raw_id), result, occurrences=occurrences)
    assert alone["per_row"][0]["status"] == "unverified"
    assert alone["counts"]["unique_extracted_matched"] == alone["counts"]["raw_ids_unique"] == 0
    assert [(u["id"], u["extracted_count"], u["transformed_actions"]) for u in alone["unexpected_extracted_ids"]] == [(text, 1, 1)]


@pytest.mark.parametrize("occurrences", [True, False])
@pytest.mark.parametrize("value", [True, None, "", [7], 7.5])
def test_equal_invalid_ids_in_every_layer_are_still_not_an_identity(value, occurrences):
    result = _run_real_runner(({"visit_id": value}, [_view(sourceId=value)]))
    cmp = _compare_run(_raw_rows(value), result, occurrences=occurrences)
    assert cmp["per_row"][0]["status"] == "unverified"
    assert cmp["counts"]["missing_extracted_ids"] == 1
    assert cmp["counts"]["transformed_actions_unexpected"] == 1


@pytest.mark.parametrize(
    ("emits", "gap", "gap_without_occurrences"),
    [
        ([1, 1], None, None),
        ([2, 0], "primary_actions_split_2_0_across_extractions", None),
        ([0, 2], "primary_actions_split_0_2_across_extractions", None),
        ([1, 0], "primary_actions_1_for_extractions_2", "primary_actions_1_for_extractions_2"),
    ],
)
def test_runner_occurrences_show_which_repeated_extraction_lacks_its_action(emits, gap, gap_without_occurrences):
    result = _run_real_runner(*(({"visit_id": 7}, [_view(sourceId="7")] * n) for n in emits))
    for occurrences, expected in ((True, gap), (False, gap_without_occurrences)):
        cmp = _compare_run(_raw_rows(7), result, occurrences=occurrences)
        row = cmp["per_row"][0]
        assert cmp["duplicate_extracted_ids"] == [{"id": "7", "count": 2}]
        assert row.get("transformer_identity_gaps") == ([expected] if expected else None)
        assert row["losses"].count(ID_LOSS) == (1 if expected else 0)

    # Raw rows sharing the ID stay unverified whatever the occurrences say.
    shared = _compare_run(_raw_rows(7, "7"), result)
    assert [r["transformed_actions"] for r in shared["per_row"]] == [sum(emits), 0]
    assert all("raw_id_shared_by_2_rows" in r["transformer_identity_gaps"] for r in shared["per_row"])


def test_occurrences_that_contradict_the_other_inputs_verify_nothing():
    result = _run_real_runner(({"visit_id": 7}, [_view(sourceId="7")]), ({"visit_id": 8}, [_view(sourceId="8")]))
    first, second = result["transformed_occurrences"]
    raw = _raw_rows(7, 8)

    def compare(occurrences, extracted=result["extracted"]):
        return compare_three_layers(raw, extracted, result["transformed_by_id"], transformed_occurrences=occurrences)

    # The list order is irrelevant, because each entry names its extraction.
    assert [r["losses"] for r in compare([second, first])["per_row"]] == [[], []]

    for broken in (
        compare([]),
        compare([first]),
        compare([first, second, second]),
        compare([first, {**second, "index": 0}]),
        compare([first, {**second, "index": 2}]),
        *(compare([first, {**second, "index": index}]) for index in (True, 1.0, "1", None)),
        *(compare([first, {**second, "id": occ_id}]) for occ_id in ("9", 8, True, None)),
        compare([first, {**second, "actions": []}]),
        *(compare([first, {k: v for k, v in second.items() if k != missing}]) for missing in ("index", "id", "actions")),
        compare([first, second], extracted=result["extracted"][::-1]),
    ):
        for row in broken["per_row"]:
            assert row["losses"] == [ID_LOSS]
            assert row["transformer_identity_gaps"] == ["transformed_occurrences_inconsistent"]
        assert broken["counts"]["transformed_actions_matched"] == broken["counts"]["transformed_actions_total"] == 2


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(("emitted", "altered"), [(True, 1), (1, True), (1, 1.0), (1, "1")])
def test_occurrences_that_differ_from_the_groups_only_in_type_are_contradictory(emitted, altered, nested):
    def identity(value):
        return {"object": {"url": "https://example.test/p", "sourceId": value}} if nested else {"sourceId": value}

    # The [1] extraction shares the group "1": its action must not be moved on contradictory evidence.
    result = _run_real_runner(({"visit_id": 1}, [_view(**identity(emitted))]), ({"visit_id": [1]}, [_navigate()]))
    before = _compare_run(_raw_rows(1), result)
    assert before["per_row"][0]["losses"] == ([ID_LOSS] if emitted is True else [])
    assert before["counts"]["transformed_actions_unexpected"] == 1

    result["transformed_occurrences"][0]["actions"][0].update(identity(altered))
    cmp = _compare_run(_raw_rows(1), result)
    row = cmp["per_row"][0]
    assert row["losses"] == [ID_LOSS]
    assert row["transformer_identity_gaps"] == ["transformed_occurrences_inconsistent"]
    assert (row["transformed_actions"], cmp["unexpected_extracted_ids"]) == (2, [])


@pytest.mark.parametrize(
    ("filename", "section", "id_field", "declared_path", "raw_total", "kept", "actions"),
    [
        ("baseline_6caefe2.json", "smoke_three_layer", "visit_id", None, 8, 3, 4),
        ("chrome_fidelity_6caefe2.json", "primary_19_row_comparison", "visit_id", None, 19, 11, 16),
        ("apple_notes_fidelity_6caefe2.json", "primary_15_note_comparison", "id", "object.sourceId", 15, 13, 26),
    ],
)
def test_committed_identity_losses_are_reproduced_from_the_keys_recorded_beside_them(
    filename, section, id_field, declared_path, raw_total, kept, actions
):
    """Rebuild each kept row's actions from its stored '@key' values and compare the ID verdict again."""
    evidence = json.loads((EVIDENCE_PATH.parent / filename).read_text(encoding="utf-8"))
    committed = evidence[section]["comparison"]
    rows = [r for r in committed["per_row"] if r["status"] == "kept"]
    assert len(rows) == kept
    transformed: dict[str, list[dict]] = {}
    for row in rows:
        for stored in row["transformer_action_keys"]:
            action: dict = {"@key": stored["key_fields"]}
            for path, value in zip(stored["key_fields"], stored["resolved_key"], strict=True):
                *parents, leaf = path.split(".")
                node = action
                for part in parents:
                    node = node.setdefault(part, {})
                node[leaf] = value
            transformed.setdefault(row["id"], []).append(action)

    replayed, grouped_only = (
        compare_three_layers(
            [{id_field: r["id"]} for r in committed["per_row"]],
            [{"data": {id_field: r["id"]}} for r in rows],
            transformed,
            transformed_occurrences=occurrences,
            raw_id_key=id_field,
            extracted_id_key=id_field,
            primary_action_type="ViewAction" if declared_path is None else "UpdateAction",
        )
        for occurrences in (
            [{"index": i, "id": r["id"], "actions": transformed[r["id"]]} for i, r in enumerate(rows)],
            None,
        )
    )
    assert replayed == grouped_only
    assert replayed["counts"] == committed["counts"]
    counts = replayed["counts"]
    assert (counts["raw_total"], counts["extracted"], counts["transformed_actions_total"]) == (raw_total, kept, actions)
    label = f"field_dropped_at_transformer:{id_field}"
    replayed_rows = [r for r in replayed["per_row"] if r["status"] == "kept"]
    for stored, row in zip(rows, replayed_rows, strict=True):
        assert row["losses"].count(label) == stored["losses"].count(label) == (1 if declared_path is None else 0)
        assert row["transformer_action_keys"] == stored["transformer_action_keys"]
        for optional in ("transformer_identity_mismatches", "transformer_identity_gaps"):
            assert optional not in row and optional not in stored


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
    assert counts["transformed_actions_matched"] == 4
    assert counts["transformed_actions_unexpected"] == 0
    assert counts["transformed_actions_total"] == 4
    assert counts["transformed_actions_matched_by_type"] == {"NavigateAction": 1, "ViewAction": 3}
    assert counts["transformed_actions_unexpected_by_type"] == {}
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
        "group_action_key_collisions",
        "strip_volatile_extraction_fields",
        "transformed_occurrences",
        "transformed_actions_matched",
        "transformed_actions_unexpected",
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
    assert live_counts["transformed_actions_matched"] == 4
    assert live_counts["transformed_actions_unexpected"] == 0
    assert live_counts["transformed_actions_total"] == 4
    live_dropped = {d["id"]: d["reason"] for d in live["smoke_three_layer"]["comparison"]["dropped_at_extractor"]}
    assert live_dropped["99"] == "filtered_at_extractor:unmatched_url_reference"
    assert live["wal_and_snapshot_probe"]["chrome_extractor_missed_uncheckpointed_wal"] is True

    # Runner regression: pass visit 7 through the real Chronicle transformer twice and confirm
    # every transformed action is preserved (5 total, not 4) while legitimate multi-action visit 3
    # (ViewAction + NavigateAction) is preserved without being flagged as a duplicate extraction.
    dup_fixture = build_baseline_smoke_fixture(tmp_path / "dup_runner")
    dup_live = run_live_chronicle(
        cdir,
        "chrome-history",
        tmp_path / "dup_work",
        extra_args=["--history-path", dup_fixture["history_path"], "--repeat-visit-id", "7"],
    )
    assert len(dup_live["extracted"]) == 4
    assert [r["data"]["visit_id"] for r in dup_live["extracted"]] == [7, 7, 3, 1]
    assert len(dup_live["transformed_occurrences"]) == 4
    independent_action_sum = sum(len(o["actions"]) for o in dup_live["transformed_occurrences"])
    assert independent_action_sum == 5
    assert len(dup_live["transformed_by_id"]["7"]) == 2
    assert len(dup_live["transformed_by_id"]["3"]) == 2
    assert len(dup_live["transformed_by_id"]["1"]) == 1

    dup_cmp = compare_three_layers(
        dup_fixture["raw_rows"],
        strip_volatile_extraction_fields(dup_live["extracted"]),
        dup_live["transformed_by_id"],
        transformed_occurrences=dup_live["transformed_occurrences"],
        raw_id_key="visit_id",
        extracted_id_key="visit_id",
        skip_classifier=classify_chrome_skip_reason,
    )
    assert dup_cmp["counts"]["duplicate_extracted_ids"] == 1
    assert dup_cmp["duplicate_extracted_ids"] == [{"id": "7", "count": 2}]
    assert dup_cmp["counts"]["unexpected_extracted_ids"] == 0
    assert dup_cmp["counts"]["transformed_actions_matched"] == 5
    assert dup_cmp["counts"]["transformed_actions_unexpected"] == 0
    assert dup_cmp["counts"]["transformed_actions_total"] == 5
    assert dup_cmp["counts"]["transformed_actions_by_type"] == {"NavigateAction": 1, "ViewAction": 4}
    assert sum(r["transformed_actions"] for r in dup_cmp["per_row"]) == 5
    row7 = next(r for r in dup_cmp["per_row"] if r["id"] == "7")
    assert row7["extracted_count"] == 2
    assert row7["transformed_actions"] == 2
    assert "duplicate_or_unexpected_extracted_id:duplicate_count_2" in row7["losses"]
    row3 = next(r for r in dup_cmp["per_row"] if r["id"] == "3")
    assert row3["extracted_count"] == 1
    assert row3["transformed_actions"] == 2
    assert row3["transformed_types"] == ["ViewAction", "NavigateAction"]
    assert not any(l.startswith("duplicate_or_unexpected_extracted_id:") for l in row3["losses"])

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
