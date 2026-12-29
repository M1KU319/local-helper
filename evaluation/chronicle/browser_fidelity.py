"""#39 Primary browser (Chrome) fidelity evaluation using the #38 Chronicle 6caefe2 harness.

Evaluates Chrome (@chronicle.app/chrome at 6caefe2) across:
  1. 19-row primary fidelity fixture (same-second/same-ms collisions, 3-hop redirect,
     form submit, opener_visit, back/forward, synced visit_source=0, untitled page,
     and all 8 Extractor skip filters)
  2. Before/after mutable title history experiment (extract initial title -> update
     urls.title & append later visit -> re-extract) plus unchanged-title control
  3. Redirect depth cap (MAX_REDIRECTS=20) & pre-2022 legacy schema (no opener_visit)
  4. Multi-profile separation (Default, signed-out Profile 1 with last_gaia_id,
     never-signed-in Profile 2, System Profile exclusion, full-action declared @key
     collision detection across all visits including collisions after the first row)
  5. Strict since/until boundary timestamps, sub-ms boundary asymmetry, and limit caps
  6. 10,000-visit 90-day scale & incremental scan cost (indexed vs unindexed)

Safari (@chronicle.app/safari) is explicitly NOT verified by this module.

Usage:
    PYTHONPATH=. python -m evaluation.chronicle.browser_fidelity \
        --chronicle-dir /path/to/chronicle-6caefe2 \
        --write evaluation/chronicle/chrome_fidelity_6caefe2.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from .harness import (
    CORE_AUTO_SUBFRAME,
    CORE_FORM_SUBMIT,
    CORE_KEYWORD_GENERATED,
    CORE_LINK,
    CORE_MANUAL_SUBFRAME,
    CORE_TYPED,
    MIN_NODE_VERSION,
    PINNED_COMMIT,
    PINNED_LICENSE,
    QUAL_CHAIN_END,
    QUAL_CHAIN_START,
    QUAL_FORWARD_BACK,
    QUAL_FROM_ADDRESS_BAR,
    QUAL_SERVER_REDIRECT,
    UPSTREAM_REPO,
    attribute_actions,
    classify_chrome_skip_reason,
    compare_three_layers,
    group_action_key_collisions,
    init_chrome_history_schema,
    read_raw_chrome_visits,
    record_id_text,
    resolve_action_key,
    run_live_chronicle,
    strip_volatile_extraction_fields,
    unix_ms_to_chrome_us,
)

# Pinned #38 harness revision in this repository (PR #103 revised head)
HARNESS_BASELINE_COMMIT = "55f23871c0baf4e29d7df04e698dcaf7057825a1"

# 2025-03-01T12:00:00.000Z
BASE_MS = 1_740_830_400_000
BOUNDARY_SINCE_MS = BASE_MS + 10_000
BOUNDARY_UNTIL_MS = BASE_MS + 20_000
BOUNDARY_SINCE_ISO = "2025-03-01T12:00:10.000Z"
BOUNDARY_UNTIL_ISO = "2025-03-01T12:00:20.000Z"


def _write_prefs(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def build_primary_chrome_fixture(profile_dir: Path) -> dict[str, Any]:
    """Construct the 19-row synthetic Chrome History DB exercising fidelity & skip edge cases."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    _write_prefs(
        profile_dir / "Preferences",
        {
            "sync": {"gaia_id": "gaia-primary-1"},
            "account_info": [
                {
                    "gaia": "gaia-primary-1",
                    "email": "Primary.Synth@Example.test",
                    "full_name": "Primary Synthetic",
                },
                {
                    "gaia": "gaia-web-other",
                    "email": "WebOnly.Other@Example.test",
                    "full_name": "Web Signed In Only",
                },
            ],
        },
    )

    urls = [
        (1, "https://example.test/home", "Home", 1, 0),
        (2, "https://example.test/page-a", "Page A (Current Title)", 2, 0),
        (3, "https://example.test/page-b", "Page B", 3, 0),
        (4, "https://example.test/go", "", 1, 0),
        (5, "https://example.test/hop2", "", 1, 0),
        (6, "https://example.test/final", "Final Destination", 2, 0),
        (7, "https://example.test/search?q=1", "Search Results", 1, 0),
        (8, "https://example.test/tab", "Opened In New Tab", 1, 0),
        (9, "https://example.test/mobile-doc", "", 1, 0),
        (10, "https://example.test/subframe-auto", "Auto Frame", 1, 0),
        (11, "https://example.test/subframe-manual", "Manual Frame", 1, 0),
        (12, "https://example.test/keyword-gen", "Keyword Gen", 1, 0),
        (13, "file:///synthetic/local-note.html", "Local HTML", 1, 1),
        (14, "https://example.test/ext-added", "Extension Visit", 1, 0),
        (15, "https://example.test/safari-imported", "Safari Import", 1, 0),
    ]

    visits = [
        # v1: normal local visit with sub-ms µs
        (1, 1, unix_ms_to_chrome_us(BASE_MS + 1_000, 123), 0, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 15_000_000, None),
        # v2: same-second (T+2.100s) visit to page-a
        (2, 2, unix_ms_to_chrome_us(BASE_MS + 2_100, 0), 1, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 8_000_000, None),
        # v3: same-second AND same-ms (T+2.100s + 400µs) visit to DIFFERENT url page-b
        (3, 3, unix_ms_to_chrome_us(BASE_MS + 2_100, 400), 1, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 4_000_000, None),
        # v4: same-second (T+2.650s + 100µs) second visit to page-b (different ms from v3)
        (4, 3, unix_ms_to_chrome_us(BASE_MS + 2_650, 100), 0, 0, CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FROM_ADDRESS_BAR, 2_000_000, 1),
        # v5: SAME url (page-b) AND SAME ms (T+2.650s + 750µs) -> Transformer @key COLLISION with v4
        (5, 3, unix_ms_to_chrome_us(BASE_MS + 2_650, 750), 0, 0, CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FROM_ADDRESS_BAR, 1_500_000, 1),
        # v6 -> v7 -> v8: 3-hop redirect chain from v1 (/home -> /go -> /hop2 -> /final)
        (6, 4, unix_ms_to_chrome_us(BASE_MS + 3_000, 0), 1, 0, CORE_LINK | QUAL_CHAIN_START, 0, None),
        (7, 5, unix_ms_to_chrome_us(BASE_MS + 3_050, 0), 6, 0, CORE_LINK | QUAL_SERVER_REDIRECT, 0, None),
        (8, 6, unix_ms_to_chrome_us(BASE_MS + 3_120, 333), 7, 0, CORE_LINK | QUAL_CHAIN_END | QUAL_SERVER_REDIRECT, 20_000_000, None),
        # v9: form submit from v8 -> NavigateAction without references
        (9, 7, unix_ms_to_chrome_us(BASE_MS + 4_000, 0), 8, 0, CORE_FORM_SUBMIT | QUAL_CHAIN_START | QUAL_CHAIN_END, 5_000_000, None),
        # v10: new tab opened via opener_visit=8 (from_visit=0)
        (10, 8, unix_ms_to_chrome_us(BASE_MS + 4_500, 0), 0, 8, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 9_000_000, None),
        # v11: back/forward navigation (QUAL_FORWARD_BACK -> NOT_FOLLOWED, navigation=null)
        (11, 6, unix_ms_to_chrome_us(BASE_MS + 5_000, 0), 10, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FORWARD_BACK, 3_000_000, None),
        # v12: synced from another device (visit_source=0), untitled
        (12, 9, unix_ms_to_chrome_us(BASE_MS + 6_000, 0), 0, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, 0),
        # v13..v15: skipped core types (3, 4, 10)
        (13, 10, unix_ms_to_chrome_us(BASE_MS + 6_100, 0), 8, 0, CORE_AUTO_SUBFRAME | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, None),
        (14, 11, unix_ms_to_chrome_us(BASE_MS + 6_200, 0), 8, 0, CORE_MANUAL_SUBFRAME | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, None),
        (15, 12, unix_ms_to_chrome_us(BASE_MS + 6_300, 0), 0, 0, CORE_KEYWORD_GENERATED | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, None),
        # v16: later visit to url_id=2
        (16, 2, unix_ms_to_chrome_us(BASE_MS + 7_000, 0), 0, 0, CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FROM_ADDRESS_BAR, 11_000_000, None),
        # v17: file:// scheme dropped
        (17, 13, unix_ms_to_chrome_us(BASE_MS + 7_100, 0), 0, 0, CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, None),
        # v18: extension-added visit_source=2 dropped
        (18, 14, unix_ms_to_chrome_us(BASE_MS + 7_200, 0), 0, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, 2),
        # v19: Safari-imported visit_source=5 dropped
        (19, 15, unix_ms_to_chrome_us(BASE_MS + 7_300, 0), 0, 0, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END, 0, 5),
    ]

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        for uid, url, title, vcount, tcount in urls:
            conn.execute(
                "INSERT INTO urls (id, url, title, visit_count, typed_count, last_visit_time) VALUES (?, ?, ?, ?, ?, ?)",
                (uid, url, title, vcount, tcount, unix_ms_to_chrome_us(BASE_MS + 7_500)),
            )
        for vid, uid, vtime, fvid, ovid, trans, dur, vsrc in visits:
            conn.execute(
                "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition, visit_duration)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (vid, uid, vtime, fvid, ovid, trans, dur),
            )
            if vsrc is not None:
                conn.execute("INSERT INTO visit_source (id, source) VALUES (?, ?)", (vid, vsrc))
        conn.commit()
    finally:
        conn.close()

    return {"history_path": str(db_path), "raw_rows": read_raw_chrome_visits(db_path)}


def build_title_history_fixture(profile_dir: Path) -> dict[str, Any]:
    """Create initial 'before' DB for the before/after title mutation + unchanged control test.

    Phase 1 (before):
      - url 1 ('https://example.test/mutable-article'): title='Original Title v1', visit 1
      - url 2 ('https://example.test/stable-control'):  title='Stable Control Title', visit 2
    Phase 2 (mutated by run_chronicle.mjs on the exact same SQLite file after Phase 1 extract):
      - url 1 title updated to 'Renamed Title v2', visit 3 appended
      - url 2 title left untouched ('Stable Control Title'), visit 4 appended
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        conn.execute(
            "INSERT INTO urls (id, url, title, visit_count, typed_count, last_visit_time)"
            " VALUES (1, 'https://example.test/mutable-article', 'Original Title v1', 1, 0, ?),"
            "        (2, 'https://example.test/stable-control', 'Stable Control Title', 1, 0, ?)",
            (unix_ms_to_chrome_us(BASE_MS + 1_000), unix_ms_to_chrome_us(BASE_MS + 2_000)),
        )
        trans = CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END
        conn.execute(
            "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition, visit_duration)"
            " VALUES (1, 1, ?, 0, 0, ?, 5000000), (2, 2, ?, 0, 0, ?, 4000000)",
            (unix_ms_to_chrome_us(BASE_MS + 1_000), trans, unix_ms_to_chrome_us(BASE_MS + 2_000), trans),
        )
        conn.commit()
    finally:
        conn.close()
    return {"history_path": str(db_path), "before_raw_rows": read_raw_chrome_visits(db_path)}


def build_redirect_limit_fixture(profile_dir: Path) -> dict[str, Any]:
    """Construct a 22-hop redirect chain (exceeds ChromeExtractor MAX_REDIRECTS=20)."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        conn.execute(
            "INSERT INTO urls (id, url, title, last_visit_time) VALUES (1, 'https://example.test/origin', 'Origin', ?)",
            (unix_ms_to_chrome_us(BASE_MS),),
        )
        conn.execute(
            "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition) VALUES (1, 1, ?, 0, 0, ?)",
            (unix_ms_to_chrome_us(BASE_MS), CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END),
        )
        for hop in range(2, 24):
            url = f"https://example.test/chain/{hop}"
            title = "Chain Final" if hop == 23 else ""
            conn.execute(
                "INSERT INTO urls (id, url, title, last_visit_time) VALUES (?, ?, ?, ?)",
                (hop, url, title, unix_ms_to_chrome_us(BASE_MS + hop * 10)),
            )
            if hop == 2:
                trans = CORE_LINK | QUAL_CHAIN_START
            elif hop == 23:
                trans = CORE_LINK | QUAL_CHAIN_END | QUAL_SERVER_REDIRECT
            else:
                trans = CORE_LINK | QUAL_SERVER_REDIRECT
            conn.execute(
                "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition) VALUES (?, ?, ?, ?, 0, ?)",
                (hop, hop, unix_ms_to_chrome_us(BASE_MS + hop * 10), hop - 1, trans),
            )
        conn.commit()
    finally:
        conn.close()
    return {"history_path": str(db_path), "raw_rows": read_raw_chrome_visits(db_path)}


def build_legacy_pre2022_fixture(profile_dir: Path) -> dict[str, Any]:
    """Construct a pre-2022 Chrome History schema without visits.opener_visit."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=False)
        conn.execute(
            "INSERT INTO urls (id, url, title, last_visit_time) VALUES (1, 'https://example.test/legacy', 'Legacy Page', ?)",
            (unix_ms_to_chrome_us(BASE_MS + 1_000),),
        )
        conn.execute(
            "INSERT INTO visits (id, url, visit_time, from_visit, transition) VALUES (1, 1, ?, 0, ?)",
            (unix_ms_to_chrome_us(BASE_MS + 1_000), CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END),
        )
        conn.commit()
    finally:
        conn.close()
    return {"history_path": str(db_path), "raw_rows": read_raw_chrome_visits(db_path)}


def build_multi_profile_fixture(user_data_dir: Path) -> dict[str, Any]:
    """Construct a synthetic Chrome User Data dir testing discovery, accounts, and all-row @key checks.

    Each of Default and Profile 1 has 3 visits (extracted newest-first: v3, v2, v1):
      - First extracted row (v3) is DISTINCT across profiles (no first-row collision).
      - Second extracted row (v2, AFTER the first row) hits the exact same URL and millisecond
        in both Default and Profile 1, linked from v1 so BOTH ViewAction AND NavigateAction collide.
      - Third extracted row (v1) is distinct across profiles.
    Profile 2 has no Preferences (omits agent). System Profile is absent from Local State (skipped).
    """
    user_data_dir.mkdir(parents=True, exist_ok=True)
    _write_prefs(
        user_data_dir / "Local State",
        {
            "profile": {
                "info_cache": {
                    "Default": {"name": "Work Synthetic"},
                    "Profile 1": {"name": "Personal SignedOut"},
                    "Profile 2": {"name": "Local Only"},
                }
            }
        },
    )

    t0 = BASE_MS + 3_600_000  # 2025-03-01T13:00:00.000Z

    def write_profile_db(
        folder: str,
        rows: list[tuple[int, str, str, int, int]],
        prefs: dict[str, Any] | None,
    ) -> Path:
        pdir = user_data_dir / folder
        pdir.mkdir(parents=True, exist_ok=True)
        db = pdir / "History"
        if db.exists():
            db.unlink()
        conn = sqlite3.connect(db)
        try:
            init_chrome_history_schema(conn, include_opener=True)
            for idx, (vid, url, title, t_ms, from_vid) in enumerate(rows, 1):
                conn.execute(
                    "INSERT INTO urls (id, url, title, last_visit_time) VALUES (?, ?, ?, ?)",
                    (idx, url, title, unix_ms_to_chrome_us(t_ms)),
                )
                conn.execute(
                    "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition)"
                    " VALUES (?, ?, ?, ?, 0, ?)",
                    (vid, idx, unix_ms_to_chrome_us(t_ms), from_vid, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END),
                )
            conn.commit()
        finally:
            conn.close()
        if prefs is not None:
            _write_prefs(pdir / "Preferences", prefs)
        return db

    write_profile_db(
        "Default",
        [
            (1, "https://example.test/origin-default", "Default Origin", t0 + 10_000, 0),
            (2, "https://example.test/shared-after-first", "Shared Doc", t0 + 20_000, 1),
            (3, "https://example.test/default-newest", "Default Newest", t0 + 30_000, 0),
        ],
        {
            "sync": {"gaia_id": "gaia-work-1"},
            "account_info": [
                {"gaia": "gaia-work-1", "email": "Work.Synth@Example.test", "full_name": "Work User"}
            ],
        },
    )
    write_profile_db(
        "Profile 1",
        [
            (1, "https://example.test/origin-profile1", "Profile 1 Origin", t0 + 11_000, 0),
            (2, "https://example.test/shared-after-first", "Shared Doc", t0 + 20_000, 1),
            (3, "https://example.test/profile1-newest", "Profile 1 Newest", t0 + 31_000, 0),
        ],
        {
            "sync": {"gaia_id": ""},
            "google": {"services": {"last_gaia_id": "gaia-old-synced"}},
            "account_info": [
                {"gaia": "gaia-web-guest", "email": "Guest.Web@Example.test", "full_name": "Web Guest"},
                {"gaia": "gaia-old-synced", "email": "Old.Synced@Example.test", "full_name": "Old Synced"},
            ],
        },
    )
    write_profile_db(
        "Profile 2",
        [(1, "https://example.test/local-profile", "Local Profile Page", t0 + 25_000, 0)],
        None,
    )
    write_profile_db(
        "System Profile",
        [(1, "https://example.test/system", "System", t0 + 26_000, 0)],
        None,
    )
    return {"user_data_dir": str(user_data_dir)}


def analyze_cross_profile_actions(profiles_live: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Resolve EVERY relevant action's own declared '@key' across ALL profiles using #38's helpers.

    Retains structured profile identity on each action and delegates collision partitioning to
    #38's shared group_action_key_collisions(..., scope_field='profile') so cross-profile
    collisions require >= 2 distinct profiles while same-profile duplicates remain separately
    observable.

    An action gets the visit ID, with its extracted type, only when #38's attribute_actions() shows
    which extraction emitted it. Otherwise its `visit_id` is None, `identity_gap` says why, and
    `extraction_index` or `transformed_group` (the runner's text key) says where it was found.
    """
    profile_summaries: dict[str, Any] = {}
    all_action_entries: list[dict[str, Any]] = []

    for pname in sorted(profiles_live):
        pdata = profiles_live[pname]
        recs = strip_volatile_extraction_fields(pdata["extracted"])
        extracted_order = [r["data"].get("visit_id") for r in recs]
        actions_summary: list[dict[str, Any]] = []
        any_profile_in_data = any("profile" in r["data"] for r in recs)
        any_profile_in_key = False

        groups = pdata["transformed_by_id"]
        per_extraction, gaps = attribute_actions(extracted_order, groups, pdata.get("transformed_occurrences"))
        # (visit ID, label part, where and why if that ID is unknown, actions)
        action_streams: list[tuple[Any, str, dict[str, Any], list[dict[str, Any]]]] = []
        if per_extraction is not None:
            for ext_index, (vid, actions) in enumerate(zip(extracted_order, per_extraction, strict=True)):
                if record_id_text(vid) is not None:
                    action_streams.append((vid, f"visit#{vid}", {}, actions))
                else:
                    unknown = {"extraction_index": ext_index, "identity_gap": "extracted_id_invalid"}
                    action_streams.append((None, f"extraction#{ext_index}", unknown, actions))
        else:
            # Walk each text group once, extracted IDs first, so repeated visit IDs never double-count.
            visits: dict[str, Any] = {}
            for vid in extracted_order:
                if (text := record_id_text(vid)) is not None:
                    visits.setdefault(text, vid)
            for text in [*visits, *sorted(set(groups) - set(visits))]:
                gap = gaps.get(text) or (None if text in visits else "transformed_without_extracted")
                if gap is None:
                    action_streams.append((visits[text], f"visit#{text}", {}, groups.get(text, [])))
                else:
                    unknown = {"transformed_group": text, "identity_gap": gap}
                    action_streams.append((None, f"group#{text}", unknown, groups.get(text, [])))

        for vid, origin, unknown, actions in action_streams:
            for idx, act in enumerate(actions):
                kfields, kvalues = resolve_action_key(act)
                if any("profile" in f for f in kfields):
                    any_profile_in_key = True
                label = f"{pname}:{origin}#{idx}:{act.get('@type')}"
                all_action_entries.append(
                    {
                        "label": label,
                        "profile": pname,
                        "visit_id": vid,
                        "action_index": idx,
                        **unknown,
                        "action": act,
                    }
                )
                actions_summary.append(
                    {
                        "visit_id": vid,
                        **unknown,
                        "action_type": act.get("@type"),
                        "key_fields": kfields,
                        "resolved_key": kvalues,
                        "agent_handle": (act.get("agent") or {}).get("handle"),
                    }
                )

        profile_summaries[pname] = {
            "extracted_count": len(recs),
            "extracted_order_visit_ids": extracted_order,
            "account_context": recs[0]["context"].get("account") if recs else None,
            "transformer_agent_handle": actions_summary[0]["agent_handle"] if actions_summary else None,
            "profile_in_record_data": any_profile_in_data,
            "profile_in_declared_transformer_key": any_profile_in_key,
            "actions": actions_summary,
        }

    grouped = group_action_key_collisions(all_action_entries, scope_field="profile")
    return {
        "profiles": profile_summaries,
        "total_actions_checked": len(all_action_entries),
        "cross_profile_transformer_collisions": grouped["cross_profile_collisions"],
        "same_profile_transformer_collisions": grouped["same_profile_collisions"],
        "within_profile_duplicate_groups": grouped["within_profile_duplicate_groups"],
    }


def build_boundary_fixture(profile_dir: Path) -> dict[str, Any]:
    """Construct 5 visits testing strict > / < boundaries and sub-ms truncation at since."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    visits = [
        (1, "https://example.test/b1-exact-since", unix_ms_to_chrome_us(BOUNDARY_SINCE_MS, 0)),
        (2, "https://example.test/b2-since-plus-500us", unix_ms_to_chrome_us(BOUNDARY_SINCE_MS, 500)),
        (3, "https://example.test/b3-midpoint", unix_ms_to_chrome_us(BOUNDARY_SINCE_MS + 5_000, 0)),
        (4, "https://example.test/b4-before-until", unix_ms_to_chrome_us(BOUNDARY_UNTIL_MS - 1, 900)),
        (5, "https://example.test/b5-exact-until", unix_ms_to_chrome_us(BOUNDARY_UNTIL_MS, 0)),
    ]

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        for vid, url, vtime in visits:
            conn.execute(
                "INSERT INTO urls (id, url, title, last_visit_time) VALUES (?, ?, ?, ?)",
                (vid, url, f"Boundary {vid}", vtime),
            )
            conn.execute(
                "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition) VALUES (?, ?, ?, 0, 0, ?)",
                (vid, vid, vtime, CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END),
            )
        conn.commit()
    finally:
        conn.close()
    return {"history_path": str(db_path), "raw_rows": read_raw_chrome_visits(db_path)}


def build_scale_fixture(profile_dir: Path, *, count: int = 10_000, create_index: bool = True) -> dict[str, Any]:
    """Build a synthetic 10,000-visit History DB spanning 90 days for incremental cost measurement."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    ninety_days_ms = 90 * 86_400_000
    start_ms = BASE_MS - ninety_days_ms
    step_ms = ninety_days_ms // count
    trans = CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        if create_index:
            conn.execute("CREATE INDEX visits_time_index ON visits (visit_time)")
            conn.execute("CREATE INDEX visits_url_index ON visits (url)")
        url_rows = [
            (u, f"https://example.test/doc/{u}", f"Synthetic Doc {u}", 10, 0, unix_ms_to_chrome_us(BASE_MS))
            for u in range(1, 1001)
        ]
        conn.executemany(
            "INSERT INTO urls (id, url, title, visit_count, typed_count, last_visit_time) VALUES (?, ?, ?, ?, ?, ?)",
            url_rows,
        )
        visit_rows = [
            (i, ((i - 1) % 1000) + 1, unix_ms_to_chrome_us(start_ms + i * step_ms), 0, 0, trans, 5_000_000)
            for i in range(1, count + 1)
        ]
        conn.executemany(
            "INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition, visit_duration)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            visit_rows,
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "history_path": str(db_path),
        "db_bytes": db_path.stat().st_size,
        "count": count,
        "last_day_since_iso": "2025-02-28T12:00:00.000Z",
    }


def _summarize_title_phase(phase: dict[str, Any]) -> dict[str, dict[str, Any]]:
    recs = strip_volatile_extraction_fields(phase["extracted"])
    out: dict[str, dict[str, Any]] = {}
    for rec in recs:
        vid = str(rec["data"]["visit_id"])
        view = next(a for a in phase["transformed_by_id"][vid] if a.get("@type") == "ViewAction")
        out[vid] = {
            "url": rec["data"]["url"],
            "extracted_title": rec["data"]["title"],
            "transformer_object_name": view.get("object", {}).get("name"),
        }
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def run_chrome_fidelity_evaluation(
    chronicle_dir: Path,
    *,
    allow_unpinned: bool = False,
    include_scale_benchmark: bool = True,
) -> dict[str, Any]:
    """Build all #39 synthetic Chrome fixtures, run pinned Chronicle 6caefe2, and reconcile all 3 layers."""
    with tempfile.TemporaryDirectory(prefix="lh-chronicle-39-") as tmp:
        root = Path(tmp)
        primary_fx = build_primary_chrome_fixture(root / "primary")
        build_title_history_fixture(root / "title_history")
        redirect_fx = build_redirect_limit_fixture(root / "redirect_limit")
        legacy_fx = build_legacy_pre2022_fixture(root / "legacy_pre2022")
        build_multi_profile_fixture(root / "user_data")
        boundary_fx = build_boundary_fixture(root / "boundary")

        extra = [
            "--fixture-root",
            str(root),
            "--boundary-since",
            BOUNDARY_SINCE_ISO,
            "--boundary-until",
            BOUNDARY_UNTIL_ISO,
        ]
        scale_meta: dict[str, Any] | None = None
        if include_scale_benchmark:
            idx_meta = build_scale_fixture(root / "scale_10k_indexed", count=10_000, create_index=True)
            unidx_meta = build_scale_fixture(root / "scale_10k_unindexed", count=10_000, create_index=False)
            extra.extend(["--scale-since", idx_meta["last_day_since_iso"]])
            scale_meta = {
                "visit_count": 10_000,
                "span_days": 90,
                "indexed_db_bytes": idx_meta["db_bytes"],
                "unindexed_db_bytes": unidx_meta["db_bytes"],
                "incremental_since_iso": idx_meta["last_day_since_iso"],
            }

        live = run_live_chronicle(
            chronicle_dir,
            "chrome-fidelity",
            root / "work",
            allow_unpinned=allow_unpinned,
            extra_args=extra,
        )

    # 1. Reconcile 19-row primary fixture using #38 shared helpers
    primary_ext = strip_volatile_extraction_fields(live["primary"]["extracted"])
    primary_cmp = compare_three_layers(
        primary_fx["raw_rows"],
        primary_ext,
        live["primary"]["transformed_by_id"],
        transformed_occurrences=live["primary"]["transformed_occurrences"],
        raw_id_key="visit_id",
        extracted_id_key="visit_id",
        skip_classifier=classify_chrome_skip_reason,
    )

    # 2. Before/after title mutation + unchanged-title control
    th_before = _summarize_title_phase(live["title_history"]["before"])
    th_after = _summarize_title_phase(live["title_history"]["after"])
    title_history_evidence = {
        "before_mutation": th_before,
        "after_mutation": th_after,
        "mutable_visit_1_before_title": th_before["1"]["extracted_title"],
        "mutable_visit_1_after_title": th_after["1"]["extracted_title"],
        "mutable_visit_3_after_title": th_after["3"]["extracted_title"],
        "mutable_visit_1_retroactively_overwritten": (
            th_before["1"]["extracted_title"] == "Original Title v1"
            and th_after["1"]["extracted_title"] == "Renamed Title v2"
        ),
        "control_visit_2_before_title": th_before["2"]["extracted_title"],
        "control_visit_2_after_title": th_after["2"]["extracted_title"],
        "control_visit_4_after_title": th_after["4"]["extracted_title"],
        "unchanged_control_preserved": (
            th_before["2"]["extracted_title"] == "Stable Control Title"
            and th_after["2"]["extracted_title"] == "Stable Control Title"
            and th_after["4"]["extracted_title"] == "Stable Control Title"
        ),
    }

    # 3. Redirect depth cap (>20 hops) & legacy pre-2022 schema
    redir_ext = strip_volatile_extraction_fields(live["redirect_limit"]["extracted"])
    redir_landing = next(r for r in redir_ext if r["data"]["visit_id"] == 23)
    legacy_ext = strip_volatile_extraction_fields(live["legacy_pre2022"]["extracted"])

    # 4. Multi-profile separation & full-action declared @key collision check via #38 helpers
    mp = live["multi_profile"]
    cross_profile = analyze_cross_profile_actions(mp["profiles"])

    # 5. Boundary & limit results
    bl = live["boundary_and_limits"]
    windowed_ext = strip_volatile_extraction_fields(bl["windowed"]["extracted"])
    boundary_summary = {
        "raw_visit_ids": [r["visit_id"] for r in boundary_fx["raw_rows"]],
        "since_iso": bl["since_iso"],
        "until_iso": bl["until_iso"],
        "windowed_visit_ids": [r["data"]["visit_id"] for r in windowed_ext],
        "exact_since_excluded": 1 not in [r["data"]["visit_id"] for r in windowed_ext],
        "sub_ms_after_since_included_and_truncated": any(
            r["data"]["visit_id"] == 2 and r["data"]["unix_ms"] == BOUNDARY_SINCE_MS for r in windowed_ext
        ),
        "exact_until_excluded": 5 not in [r["data"]["visit_id"] for r in windowed_ext],
        "limit_2_visit_ids": [r["data"]["visit_id"] for r in bl["limit_2"]["extracted"]],
        "limit_0_visit_ids": [r["data"]["visit_id"] for r in bl["limit_0"]["extracted"]],
    }

    return {
        "upstream": {
            "repo": UPSTREAM_REPO,
            "pinned_commit": live["upstream_commit"],
            "license": PINNED_LICENSE,
            "min_node_version": MIN_NODE_VERSION,
            "verified_node_version": live["node_version"],
            "harness_baseline_commit": HARNESS_BASELINE_COMMIT,
        },
        "selection": {
            "evaluated_primary_browser": "chrome",
            "evaluated_plugin": "@chronicle.app/chrome",
            "unverified_browser": "safari",
            "unverified_plugin": "@chronicle.app/safari",
            "unverified_note": "Safari was NOT empirically tested on synthetic fixtures in #39; cited only from static source audit in #38 for selection rationale.",
        },
        "primary_19_row_comparison": {
            "determine_count": live["primary"]["determine_count"],
            "survey": live["primary"]["survey"],
            "comparison": primary_cmp,
        },
        "title_history_before_after": title_history_evidence,
        "redirect_depth_and_legacy_schema": {
            "chain_raw_rows": len(redirect_fx["raw_rows"]),
            "chain_extracted_ids": [r["data"]["visit_id"] for r in redir_ext],
            "landing_visit_navigation_after_21_hops": redir_landing["data"]["navigation"],
            "landing_visit_action_types": [
                a["@type"] for a in live["redirect_limit"]["transformed_by_id"]["23"]
            ],
            "legacy_pre2022_extracted_ids": [r["data"]["visit_id"] for r in legacy_ext],
            "legacy_pre2022_supported_without_opener_visit": len(legacy_ext) == 1,
        },
        "multi_profile_separation": {
            "locator_discovered_profiles": mp["located"],
            "system_profile_excluded_by_locator": all(
                p["profile"] != "System Profile" for p in mp["located"]
            ),
            **cross_profile,
        },
        "boundary_and_limits": boundary_summary,
        "scale_and_incremental_cost": {
            "fixture": scale_meta,
            "measurements": live["scale_benchmark"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run #39 Chrome browser fidelity evaluation against pinned Chronicle 6caefe2")
    ap.add_argument("--chronicle-dir", required=True, type=Path, help="Path to built Chronicle 6caefe2 checkout")
    ap.add_argument("--write", type=Path, help="Optional output path for sanitized JSON evidence")
    ap.add_argument("--allow-unpinned", action="store_true", help="Allow commit other than 6caefe2")
    ap.add_argument("--no-scale", action="store_true", help="Skip 10k-visit scale benchmark")
    args = ap.parse_args(argv)

    result = run_chrome_fidelity_evaluation(
        args.chronicle_dir,
        allow_unpinned=args.allow_unpinned,
        include_scale_benchmark=not args.no_scale,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.write:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
