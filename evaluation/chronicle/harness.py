"""Pinned Chronicle 6caefe2 baseline & three-layer (Raw DB vs Extractor vs Transformer) harness.

Research-only tooling under evaluation/chronicle/. No production integration into local_helper/.
Uses synthetic fixtures and sanitized outputs only.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Sequence

UPSTREAM_REPO = "https://github.com/chronicle-app/chronicle"
PINNED_COMMIT = "6caefe2734d561217a746235a9d395fad7429a33"
PINNED_SHORT = "6caefe2"
PINNED_LICENSE = "MIT"
MIN_NODE_VERSION = "22.16.0"

CHROME_EPOCH_OFFSET_MS = 11_644_473_600_000

# Chromium ui::PageTransition constants (matching plugins/chrome/src/connectors/ChromeExtractor.ts)
CORE_LINK = 0
CORE_TYPED = 1
CORE_AUTO_SUBFRAME = 3
CORE_MANUAL_SUBFRAME = 4
CORE_FORM_SUBMIT = 7
CORE_RELOAD = 8
CORE_KEYWORD_GENERATED = 10

QUAL_FORWARD_BACK = 0x01_00_00_00
QUAL_FROM_ADDRESS_BAR = 0x02_00_00_00
QUAL_CHAIN_START = 0x10_00_00_00
QUAL_CHAIN_END = 0x20_00_00_00
QUAL_CLIENT_REDIRECT = 0x40_00_00_00
QUAL_SERVER_REDIRECT = 0x80_00_00_00

LOSS_REASONS: dict[str, str] = {
    "filtered_at_extractor": "Row dropped by Extractor SQL WHERE clause, inner join, or post-read filter",
    "filtered_at_transformer": "Record dropped by Transformer returning [] or failing schema validation",
    "field_dropped_at_extractor": "Raw database column not selected or discarded before emitting Record.data",
    "field_dropped_at_transformer": "Extractor Record.data field omitted from Chronicle Schema Action output, or row ID not verifiably equal there",
    "precision_truncated": "Timestamp precision truncated (e.g. microseconds to ms or float seconds to integer seconds)",
    "mutable_field_overwrites_history": "Raw DB stores mutable latest attribute (e.g. urls.title) rather than per-event value",
    "key_collision_at_transformer": "Distinct raw rows map to identical Transformer @key identity tuple",
    "boundary_excluded_strict_range": "Row on exact since/until instant excluded by strict > / < comparator",
    "wal_not_copied_by_custom_snapshot": "Uncheckpointed -wal rows missed when copier only copies main DB file",
    "hardcoded_or_inferred_metadata": "Extractor/Transformer injects current account or hardcoded device metadata not proven per row",
    "schema_rejected": "Database refused due to missing required table or column",
    "duplicate_or_unexpected_extracted_id": "Extractor or Transformer emitted duplicate visit IDs or IDs absent from the raw table",
}

RUNNER_SCRIPT = Path(__file__).resolve().parent / "run_chronicle.mjs"


def unix_ms_to_chrome_us(unix_ms: int, sub_ms_us: int = 0) -> int:
    """Convert Unix milliseconds + optional sub-millisecond microseconds (0..999) to Chrome epoch µs."""
    if not 0 <= sub_ms_us < 1000:
        raise ValueError(f"sub_ms_us must be in 0..999, got {sub_ms_us}")
    return (unix_ms + CHROME_EPOCH_OFFSET_MS) * 1000 + sub_ms_us


def strip_volatile_extraction_fields(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shared volatile-field normalization: remove wall-clock extraction.assertedAt.

    Deterministic event-derived timestamps such as Action['@assertedAt'] are preserved.
    """
    cleaned: list[dict[str, Any]] = []
    for rec in records:
        extraction = dict(rec.get("extraction", {}))
        extraction.pop("assertedAt", None)
        cleaned.append({**rec, "extraction": extraction})
    return cleaned


def _resolve_path_value(obj: Any, path: str) -> Any:
    """Resolve one dotted key segment path (including '[*]' array projections) on an action."""
    parts = path.split(".")

    def walk(cur: Any, idx: int) -> Any:
        if idx >= len(parts):
            return cur
        part = parts[idx]
        if part.endswith("[*]"):
            field = part[:-3]
            items = cur.get(field) if isinstance(cur, dict) else None
            if not isinstance(items, list):
                return None
            return [walk(item, idx + 1) for item in items]
        if isinstance(cur, dict):
            return walk(cur.get(part), idx + 1)
        return None

    return walk(obj, 0)


def resolve_action_key(action: dict[str, Any]) -> tuple[list[str], list[Any]]:
    """Resolve an action's own declared '@key' fields without hard-coding field lists."""
    raw_fields = action.get("@key")
    if not isinstance(raw_fields, list):
        return [], []
    fields = [str(f) for f in raw_fields]
    values = [_resolve_path_value(action, field) for field in fields]
    return fields, values


def record_id_text(value: Any) -> str | None:
    """Text form of a record ID, or None if the value cannot be one.

    Only non-empty strings and integers are IDs, so 7 and "7" are the same. Null, bools, floats and
    containers are refused, because str() would make True equal the text "True" and [7] the text "[7]".
    """
    if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
        return str(value) or None
    return None


def _actions_per_extraction(
    ids: list[str | None], transformed_by_id: dict[str, list[dict[str, Any]]], occurrences: Sequence[dict[str, Any]]
) -> list[list[dict[str, Any]]] | None:
    """Actions of each extraction by index, or None if the runner's occurrences contradict the other inputs."""

    def as_json(groups: dict[str, list[dict[str, Any]]]) -> str:
        # JSON text keeps true, 1 and 1.0 apart, while == calls them equal.
        return json.dumps({text: actions for text, actions in groups.items() if actions}, sort_keys=True)

    if not all(
        type(occ.get("index")) is int and isinstance(occ.get("id"), str) and isinstance(occ.get("actions"), list)
        for occ in occurrences
    ):
        return None
    ordered = sorted(occurrences, key=lambda occ: occ["index"])
    if [occ["index"] for occ in ordered] != list(range(len(ids))):
        return None
    if any(rid not in (None, occ["id"]) for rid, occ in zip(ids, ordered, strict=True)):
        return None
    regrouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for occ in ordered:
        regrouped[occ["id"]].extend(occ["actions"])
    return [occ["actions"] for occ in ordered] if as_json(regrouped) == as_json(transformed_by_id) else None


def attribute_actions(
    extracted_ids: Sequence[Any],
    transformed_by_id: dict[str, list[dict[str, Any]]],
    occurrences: Sequence[dict[str, Any]] | None,
) -> tuple[list[list[dict[str, Any]]] | None, dict[str, str]]:
    """Say which extraction emitted which actions, as (actions per extraction index, gap per text group).

    `transformed_by_id` groups by text, so extractions 7 and [7] share the group "7". Only `occurrences`
    (the runner's `transformed_occurrences`) can separate them. If they are missing or contradictory the
    first value is None, the groups stay as they are, and the gaps name those that cannot be attributed:
    without occurrences that is every non-empty group as soon as one extraction has an invalid ID, since
    the group its actions went to is unknown.
    """
    ids = [record_id_text(value) for value in extracted_ids]
    if occurrences is None:
        invalid = ids.count(None)
        gap = f"actions_may_belong_to_{invalid}_invalid_id_extractions"
        return None, {text: gap for text, actions in transformed_by_id.items() if actions and invalid}
    per_extraction = _actions_per_extraction(ids, transformed_by_id, occurrences)
    if per_extraction is None:
        return None, dict.fromkeys({*transformed_by_id, *filter(None, ids)}, "transformed_occurrences_inconsistent")
    return per_extraction, {}


def _check_transformed_identity(
    raw_id: Any, action: dict[str, Any], candidate_paths: Sequence[str], mapped_paths: Sequence[str] | None
) -> tuple[bool, dict[str, Any]]:
    """Compare the ID values an action carries with the raw row's ID.

    Declared paths are the caller's `mapped_paths`, else the `candidate_paths` named in the action's
    own '@key'. Every declared path must hold the ID, so a null or empty one is an incomplete identity
    and other paths are ignored. With nothing declared, empty candidates are merely unused, and all
    non-empty ones must agree, since nothing says which of two conflicting values is the identity.

    Returns (retained, observed values). Null is kept in the latter only at a declared path.
    """
    key_fields, _ = resolve_action_key(action)
    declared = mapped_paths or [path for path in candidate_paths if path in key_fields]
    observed = {path: _resolve_path_value(action, path) for path in mapped_paths or candidate_paths}
    values = [observed[path] for path in declared] or [v for v in observed.values() if v not in (None, "")]
    expected = record_id_text(raw_id)
    retained = bool(expected) and bool(values) and all(record_id_text(v) == expected for v in values)
    return retained, {path: v for path, v in observed.items() if v is not None or path in declared}


def find_action_key_collisions(
    labeled_actions: list[tuple[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Detect collisions across any labeled actions using each action's own declared '@key'."""
    buckets: dict[str, dict[str, Any]] = {}
    for label, action in labeled_actions:
        fields, values = resolve_action_key(action)
        if not fields:
            continue
        bucket_id = json.dumps({"fields": fields, "values": values}, sort_keys=True, ensure_ascii=False)
        entry = buckets.setdefault(
            bucket_id,
            {
                "action_type": action.get("@type"),
                "key_fields": fields,
                "transformer_key": values,
                "colliding_labels": [],
            },
        )
        entry["colliding_labels"].append(label)

    return [
        entry
        for _, entry in sorted(buckets.items())
        if len(entry["colliding_labels"]) > 1
    ]


def group_action_key_collisions(
    entries: list[dict[str, Any]],
    *,
    scope_field: str = "profile",
) -> dict[str, list[dict[str, Any]]]:
    """Partition action '@key' collisions using structured scope identity (e.g. profile).

    Each item in `entries` must carry:
      - 'action': transformed action dict (key fields resolved via resolve_action_key)
      - 'label': human-readable member identifier
      - optional `scope_field` (default 'profile'): structured scope string or None
      - optional structured metadata such as 'visit_id' and 'action_index', and for a member whose
        visit is unknown 'extraction_index' or 'transformed_group' with its 'identity_gap'

    Distinguishes:
      - cross_profile_collisions: collision groups spanning >= 2 distinct non-null scopes
      - same_profile_collisions: collision groups whose members all share exactly 1 scope
      - unscoped_collisions: collision groups where no member carries a non-null scope
      - within_profile_duplicate_groups: every (scope, key) pair appearing >= 2 times,
        including within-profile duplicates inside a mixed cross-profile group
      - all_collisions: all collision groups (disjoint union of cross/same/unscoped)
    """
    buckets: dict[str, dict[str, Any]] = {}
    for item in entries:
        action = item["action"]
        fields, values = resolve_action_key(action)
        if not fields:
            continue
        bucket_id = json.dumps({"fields": fields, "values": values}, sort_keys=True, ensure_ascii=False)
        bucket = buckets.setdefault(
            bucket_id,
            {
                "action_type": action.get("@type"),
                "key_fields": fields,
                "transformer_key": values,
                "members": [],
            },
        )
        member: dict[str, Any] = {
            "label": item["label"],
            scope_field: item.get(scope_field),
        }
        for meta_key in ("visit_id", "action_index", "extraction_index", "transformed_group", "identity_gap"):
            if meta_key in item:
                member[meta_key] = item[meta_key]
        bucket["members"].append(member)

    cross_profile: list[dict[str, Any]] = []
    same_profile: list[dict[str, Any]] = []
    unscoped: list[dict[str, Any]] = []
    within_profile_duplicates: list[dict[str, Any]] = []
    all_collisions: list[dict[str, Any]] = []

    for _, bucket in sorted(buckets.items()):
        members = bucket["members"]
        if len(members) <= 1:
            continue

        counts_by_scope: dict[str, int] = defaultdict(int)
        members_by_scope: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for member in members:
            scope_val = member.get(scope_field)
            if scope_val is not None:
                counts_by_scope[str(scope_val)] += 1
                members_by_scope[str(scope_val)].append(member)

        distinct_scopes = sorted(counts_by_scope.keys())
        sorted_counts = {s: counts_by_scope[s] for s in distinct_scopes}
        has_within_dups = any(c > 1 for c in sorted_counts.values())

        group: dict[str, Any] = {
            "action_type": bucket["action_type"],
            "key_fields": bucket["key_fields"],
            "transformer_key": bucket["transformer_key"],
            "distinct_profiles": distinct_scopes,
            "counts_by_profile": sorted_counts,
            "has_within_profile_duplicates": has_within_dups,
            "members": members,
            "colliding_labels": [m["label"] for m in members],
        }
        all_collisions.append(group)

        is_cross = len(distinct_scopes) >= 2
        if is_cross:
            cross_profile.append(group)
        elif len(distinct_scopes) == 1:
            same_profile.append({**group, scope_field: distinct_scopes[0]})
        else:
            unscoped.append(group)

        for scope_name in distinct_scopes:
            scope_members = members_by_scope[scope_name]
            if len(scope_members) > 1:
                within_profile_duplicates.append(
                    {
                        "action_type": bucket["action_type"],
                        "key_fields": bucket["key_fields"],
                        "transformer_key": bucket["transformer_key"],
                        scope_field: scope_name,
                        "count": len(scope_members),
                        "also_cross_profile": is_cross,
                        "members": scope_members,
                        "colliding_labels": [m["label"] for m in scope_members],
                    }
                )

    return {
        "cross_profile_collisions": cross_profile,
        "same_profile_collisions": same_profile,
        "unscoped_collisions": unscoped,
        "within_profile_duplicate_groups": within_profile_duplicates,
        "all_collisions": all_collisions,
    }


def check_timestamp_precision(raw: dict[str, Any], ext_data: dict[str, Any]) -> str | None:
    """Compare raw sub-millisecond timestamp against actual extracted time fields.

    Returns a precision_truncated loss tag only when the raw row carries a non-zero
    sub-millisecond remainder AND the extracted record fails to retain it.
    """
    sub_ms = int(raw.get("sub_ms_us", 0) or 0)
    if sub_ms == 0:
        return None

    raw_chrome_us = raw.get("visit_time_chrome_us")
    raw_unix_ms = raw.get("unix_ms_floor")
    expected_unix_us = (raw_unix_ms * 1000 + sub_ms) if isinstance(raw_unix_ms, int) else None

    # 1. Exact integer microsecond column retained directly
    for key in ("visit_time_chrome_us", "visit_time_us"):
        if raw_chrome_us is not None and ext_data.get(key) == raw_chrome_us:
            return None
    if expected_unix_us is not None and ext_data.get("unix_us") == expected_unix_us:
        return None

    # 2. Explicit ms + sub-ms remainder retained together
    if (
        isinstance(ext_data.get("unix_ms"), int)
        and (raw_unix_ms is None or ext_data.get("unix_ms") == raw_unix_ms)
        and ext_data.get("sub_ms_us") == sub_ms
    ):
        return None

    # 3. Fractional millisecond float retaining the microsecond remainder
    ext_ms = ext_data.get("unix_ms")
    if isinstance(ext_ms, float):
        base_ms = int(ext_ms)
        frac_us = round((ext_ms - base_ms) * 1000)
        if (raw_unix_ms is None or base_ms == raw_unix_ms) and frac_us == sub_ms:
            return None

    return f"precision_truncated:sub_ms_us_{sub_ms}_dropped_to_ms"


def init_chrome_history_schema(conn: sqlite3.Connection, *, include_opener: bool = True) -> None:
    """Create a minimal synthetic Chromium History SQLite schema (modern or pre-2022 legacy)."""
    opener_col = ", opener_visit INTEGER NOT NULL DEFAULT 0" if include_opener else ""
    conn.executescript(
        f"""
        CREATE TABLE urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url LONGVARCHAR NOT NULL,
            title LONGVARCHAR,
            visit_count INTEGER NOT NULL DEFAULT 0,
            typed_count INTEGER NOT NULL DEFAULT 0,
            last_visit_time INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url INTEGER NOT NULL,
            visit_time INTEGER NOT NULL,
            from_visit INTEGER NOT NULL DEFAULT 0,
            transition INTEGER NOT NULL DEFAULT 0,
            segment_id INTEGER NOT NULL DEFAULT 0,
            visit_duration INTEGER NOT NULL DEFAULT 0
            {opener_col}
        );
        CREATE TABLE visit_source (
            id INTEGER PRIMARY KEY,
            source INTEGER NOT NULL
        );
        """
    )


def build_baseline_smoke_fixture(profile_dir: Path) -> dict[str, Any]:
    """Create the 8-row synthetic Chrome fixture used by #38 to prove the 3-layer method.

    Includes visit 99 referencing unmatched url_id=999 so the independent raw reference
    explicitly preserves and classifies visits dropped by Extractor's INNER JOIN urls.
    Full primary browser fidelity scenarios live in #39.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "History"
    if db_path.exists():
        db_path.unlink()

    prefs_path = profile_dir / "Preferences"
    prefs_path.write_text(
        json.dumps(
            {
                "sync": {"gaia_id": "gaia-synth-baseline-1"},
                "account_info": [
                    {
                        "gaia": "gaia-synth-baseline-1",
                        "email": "Synth.Baseline@Example.test",
                        "full_name": "Synthetic Baseline",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Base time: 2025-02-01T10:00:00.000Z = 1738404000000 ms
    base_ms = 1_738_404_000_000

    urls = [
        (1, "https://example.test/start", "Start Page", 1, 0),
        (2, "https://example.test/redir", "", 1, 0),
        (3, "https://example.test/dest", "Destination Page", 1, 0),
        (4, "https://example.test/embed", "Embedded Frame", 1, 0),
        (5, "chrome://settings", "Settings", 1, 1),
        (6, "https://example.test/imported", "Imported Page", 1, 0),
        (7, "https://example.test/untitled", "", 1, 0),
    ]

    # (id, url_id, visit_time_us, from_visit, opener_visit, transition, duration_us, visit_source, expected_note)
    visits = [
        (
            1,
            1,
            unix_ms_to_chrome_us(base_ms + 1_000, 789),
            0,
            0,
            CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END,
            12_000_000,
            None,
            "normal_local_visit_with_subms",
        ),
        (
            2,
            2,
            unix_ms_to_chrome_us(base_ms + 2_100, 0),
            1,
            0,
            CORE_LINK | QUAL_CHAIN_START,
            0,
            1,
            "redirect_hop_without_chain_end",
        ),
        (
            3,
            3,
            unix_ms_to_chrome_us(base_ms + 2_250, 450),
            2,
            0,
            CORE_LINK | QUAL_CHAIN_END | QUAL_SERVER_REDIRECT,
            5_500_000,
            0,
            "redirect_landing_synced_with_subms",
        ),
        (
            4,
            4,
            unix_ms_to_chrome_us(base_ms + 3_000, 0),
            3,
            0,
            CORE_AUTO_SUBFRAME | QUAL_CHAIN_START | QUAL_CHAIN_END,
            0,
            None,
            "auto_subframe_skipped",
        ),
        (
            5,
            5,
            unix_ms_to_chrome_us(base_ms + 4_000, 0),
            0,
            0,
            CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FROM_ADDRESS_BAR,
            1_000_000,
            None,
            "non_http_scheme_skipped",
        ),
        (
            6,
            6,
            unix_ms_to_chrome_us(base_ms + 5_000, 0),
            0,
            0,
            CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END,
            2_000_000,
            3,
            "imported_from_firefox_skipped",
        ),
        (
            7,
            7,
            unix_ms_to_chrome_us(base_ms + 6_000, 0),
            0,
            0,
            CORE_TYPED | QUAL_CHAIN_START | QUAL_CHAIN_END | QUAL_FROM_ADDRESS_BAR,
            3_000_000,
            None,
            "untitled_web_page_kept",
        ),
        (
            99,
            999,
            unix_ms_to_chrome_us(base_ms + 7_000, 0),
            0,
            0,
            CORE_LINK | QUAL_CHAIN_START | QUAL_CHAIN_END,
            1_000_000,
            None,
            "unmatched_url_reference_dropped_by_inner_join",
        ),
    ]

    conn = sqlite3.connect(db_path)
    try:
        init_chrome_history_schema(conn, include_opener=True)
        for uid, url, title, vcount, tcount in urls:
            conn.execute(
                "INSERT INTO urls (id, url, title, visit_count, typed_count, last_visit_time) VALUES (?, ?, ?, ?, ?, ?)",
                (uid, url, title, vcount, tcount, unix_ms_to_chrome_us(base_ms + uid * 1_000)),
            )
        for vid, uid, vtime, fvid, ovid, trans, dur, vsrc, _ in visits:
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

    raw_rows = read_raw_chrome_visits(db_path)
    return {
        "history_path": str(db_path),
        "preferences_path": str(prefs_path),
        "raw_rows": raw_rows,
    }


def read_raw_chrome_visits(db_path: Path) -> list[dict[str, Any]]:
    """Independently read every row in visits, preserving rows with missing urls/visit_source.

    Derives the authoritative count and ID set directly from `visits` without joins first,
    then attaches optional `urls` and `visit_source` columns via LEFT JOIN so orphaned URL
    references are retained and classified rather than silently omitted.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        direct_count = conn.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]
        direct_ids = [r["id"] for r in conn.execute("SELECT id FROM visits ORDER BY id ASC").fetchall()]
        if len(direct_ids) != direct_count:
            raise AssertionError(f"Direct visits count mismatch: count={direct_count}, ids={len(direct_ids)}")

        rows = conn.execute(
            """
            SELECT v.id AS visit_id,
                   v.url AS url_id,
                   u.id AS matched_url_id,
                   u.url,
                   u.title,
                   v.visit_time AS visit_time_chrome_us,
                   (v.visit_time / 1000 - ?) AS unix_ms_floor,
                   (v.visit_time % 1000) AS sub_ms_us,
                   v.from_visit,
                   v.transition,
                   (v.transition & 255) AS core_type,
                   ((v.transition & ?) != 0) AS is_chain_start,
                   ((v.transition & ?) != 0) AS is_chain_end,
                   v.visit_duration AS visit_duration_us,
                   vs.source AS visit_source
            FROM visits v
            LEFT JOIN urls u ON u.id = v.url
            LEFT JOIN visit_source vs ON vs.id = v.id
            ORDER BY v.id ASC
            """,
            (CHROME_EPOCH_OFFSET_MS, QUAL_CHAIN_START, QUAL_CHAIN_END),
        ).fetchall()

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(visits)").fetchall()}
        opener_map: dict[int, int] = {}
        if "opener_visit" in cols:
            opener_map = {
                r["id"]: r["opener_visit"]
                for r in conn.execute("SELECT id, opener_visit FROM visits").fetchall()
            }

        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            matched_url = item.pop("matched_url_id")
            item["url_row_missing"] = matched_url is None
            item["opener_visit"] = opener_map.get(item["visit_id"], 0)
            item["is_chain_start"] = bool(item["is_chain_start"])
            item["is_chain_end"] = bool(item["is_chain_end"])
            out.append(item)

        joined_ids = [r["visit_id"] for r in out]
        if len(out) != direct_count or joined_ids != direct_ids:
            raise AssertionError(
                f"LEFT JOIN visit set diverged from direct visits table: direct={direct_ids}, joined={joined_ids}"
            )
        return out
    finally:
        conn.close()


def classify_chrome_skip_reason(raw_row: dict[str, Any]) -> str | None:
    """Explain deterministically why Chronicle 6caefe2 ChromeExtractor drops a raw visit."""
    if raw_row.get("url_row_missing") or raw_row.get("url") is None:
        return "filtered_at_extractor:unmatched_url_reference"
    if not raw_row["is_chain_end"]:
        return "filtered_at_extractor:redirect_hop_without_chain_end"
    if raw_row["core_type"] in (CORE_AUTO_SUBFRAME, CORE_MANUAL_SUBFRAME, CORE_KEYWORD_GENERATED):
        return f"filtered_at_extractor:skipped_core_type_{raw_row['core_type']}"
    if raw_row["visit_source"] is not None and raw_row["visit_source"] not in (0, 1):
        return f"filtered_at_extractor:non_browsed_visit_source_{raw_row['visit_source']}"
    if not (raw_row["url"].startswith("http://") or raw_row["url"].startswith("https://")):
        scheme = raw_row["url"].split(":", 1)[0]
        return f"filtered_at_extractor:non_http_scheme_{scheme}"
    return None


def compare_three_layers(
    raw_rows: list[dict[str, Any]],
    extracted_records: list[dict[str, Any]],
    transformed_by_id: dict[str, list[dict[str, Any]]],
    *,
    transformed_occurrences: Sequence[dict[str, Any]] | None = None,
    raw_id_key: str = "visit_id",
    extracted_id_key: str = "visit_id",
    transformed_id_paths: Sequence[str] | None = None,
    skip_classifier: Callable[[dict[str, Any]], str | None] | None = None,
    primary_action_type: str = "ViewAction",
    flag_agent_as_inferred: bool = True,
    extra_loss_analyzer: Callable[[dict[str, Any], dict[str, Any], list[dict[str, Any]]], list[str]] | None = None,
) -> dict[str, Any]:
    """Reconcile Raw DB vs Extractor vs Transformer outputs, row-by-row and field-by-field.

    - Preserves all raw rows (including rows with missing relation targets).
    - Reports duplicate extracted IDs and unexpected extracted/transformed IDs instead of
      silently overwriting or ignoring them.
    - Preserves legitimate multiple transformed actions per single visit.
    - Checks actual emitted time fields before flagging precision truncation.
    - Resolves every transformed action's own declared '@key' via resolve_action_key().
    - Reports the row ID as dropped at the Transformer (once per row) unless every primary action
      carries an equal value and a repeated extraction has exactly one primary action per occurrence.
      `transformed_id_paths` names where a source's Transformer puts that ID when it is not the
      same-named field or a direct/object/result `sourceId`. Values that did not verify are kept in
      the row's optional `transformer_identity_mismatches`, missing or unattributable evidence in
      its optional `transformer_identity_gaps`.
    - Never verifies rows that share one raw ID, and lists and counts their actions only once.
    - Never matches a raw row or extraction whose ID is invalid (see record_id_text). Such a raw row
      gets status `unverified`. `transformed_by_id` groups by text, so pass the runner's
      `transformed_occurrences`, indexed like `extracted_records`, to tell the actions of extraction
      [7] from those of 7. Without it, one invalid extraction leaves every row with actions unverified.
    """
    id_candidates = (extracted_id_key, "sourceId", "object.sourceId", "result.sourceId")
    raw_id_counts = Counter(rid for r in raw_rows if (rid := record_id_text(r[raw_id_key])) is not None)
    raw_id_set = set(raw_id_counts)
    extracted_ids = [(rec.get("data") or {}).get(extracted_id_key) for rec in extracted_records]
    per_extraction, attribution_gaps = attribute_actions(extracted_ids, transformed_by_id, transformed_occurrences)
    actions_split: dict[str, list[list[dict[str, Any]]]] = defaultdict(list)
    stray_actions: list[tuple[int, list[dict[str, Any]]]] = []
    if per_extraction is not None:
        for ext_index, (value, ext_actions) in enumerate(zip(extracted_ids, per_extraction, strict=True)):
            if (rid := record_id_text(value)) is not None:
                actions_split[rid].append(ext_actions)
            elif ext_actions:
                stray_actions.append((ext_index, ext_actions))
        transformed_by_id = {rid: [a for acts in split for a in acts] for rid, split in actions_split.items()}

    extracted_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    missing_extracted_id_count = 0
    for rec in extracted_records:
        data = rec.get("data") or {}
        ext_id = record_id_text(data.get(extracted_id_key))
        if ext_id is None:
            missing_extracted_id_count += 1
            continue
        extracted_by_id[ext_id].append(rec)

    duplicate_extracted_ids = [
        {"id": rid, "count": len(items)}
        for rid, items in sorted(extracted_by_id.items())
        if len(items) > 1
    ]
    unexpected_ids_set = (set(extracted_by_id.keys()) | set(transformed_by_id.keys())) - raw_id_set
    unexpected_extracted_ids: list[dict[str, Any]] = []
    unexpected_actions_total = 0
    unexpected_action_type_counts: dict[str, int] = defaultdict(int)
    for rid in sorted(unexpected_ids_set):
        u_actions = transformed_by_id.get(rid, [])
        unexpected_actions_total += len(u_actions)
        for act in u_actions:
            unexpected_action_type_counts[act.get("@type", "unknown")] += 1
        unexpected_extracted_ids.append(
            {
                "id": rid,
                "extracted_count": len(extracted_by_id.get(rid, [])),
                "transformed_actions": len(u_actions),
                "transformed_types": [a.get("@type") for a in u_actions],
                **({"transformer_identity_gaps": [attribution_gaps[rid]]} if rid in attribution_gaps else {}),
            }
        )
    for ext_index, u_actions in stray_actions:
        unexpected_actions_total += len(u_actions)
        for act in u_actions:
            unexpected_action_type_counts[act.get("@type", "unknown")] += 1
        unexpected_extracted_ids.append(
            {
                "id": None,
                "extraction_index": ext_index,
                "extracted_count": 1,
                "transformed_actions": len(u_actions),
                "transformed_types": [a.get("@type") for a in u_actions],
            }
        )

    per_row: list[dict[str, Any]] = []
    dropped_at_extractor: list[dict[str, Any]] = []
    dropped_at_transformer: list[dict[str, Any]] = []
    labeled_actions_for_collision: list[tuple[str, dict[str, Any]]] = []

    matched_actions_total = 0
    matched_action_type_counts: dict[str, int] = defaultdict(int)
    listed_ids: set[str] = set()

    for raw in raw_rows:
        rid = record_id_text(raw[raw_id_key])
        if rid is None:
            # Nothing can be matched to this row, which does not prove that it was dropped.
            kind = "empty" if raw[raw_id_key] == "" else type(raw[raw_id_key]).__name__
            per_row.append(
                {
                    "id": None,
                    "status": "unverified",
                    "raw_url": raw.get("url"),
                    "extracted": False,
                    "extracted_count": 0,
                    "transformed_actions": 0,
                    "transformed_types": [],
                    "transformer_identity_gaps": [f"raw_id_invalid_{kind}"],
                    "losses": [f"field_dropped_at_transformer:{extracted_id_key}"],
                }
            )
            continue
        ext_list = extracted_by_id.get(rid, [])
        emitted = transformed_by_id.get(rid, [])
        # Rows sharing one raw ID all face the same emitted actions: list and count those only once.
        actions = [] if rid in listed_ids else emitted
        listed_ids.add(rid)
        matched_actions_total += len(actions)
        for act in actions:
            matched_action_type_counts[act.get("@type", "unknown")] += 1

        losses: list[str] = []
        identity_gaps = [attribution_gaps[rid]] if rid in attribution_gaps else []
        if not ext_list:
            reason = (skip_classifier(raw) if skip_classifier else None) or "filtered_at_extractor:unknown"
            losses.append(reason)
            if emitted:
                losses.append("duplicate_or_unexpected_extracted_id:transformed_without_extracted")
            dropped_at_extractor.append(
                {
                    "id": rid,
                    "url": raw.get("url"),
                    "url_id": raw.get("url_id"),
                    "reason": reason,
                }
            )
            per_row.append(
                {
                    "id": rid,
                    "status": "dropped_at_extractor",
                    "raw_url": raw.get("url"),
                    "url_id": raw.get("url_id"),
                    "url_row_missing": bool(raw.get("url_row_missing", False)),
                    "extracted": False,
                    "extracted_count": 0,
                    "transformed_actions": len(actions),
                    "transformed_types": [a.get("@type") for a in actions],
                    **({"transformer_identity_gaps": identity_gaps} if identity_gaps else {}),
                    "losses": losses,
                }
            )
            continue

        if len(ext_list) > 1:
            losses.append(f"duplicate_or_unexpected_extracted_id:duplicate_count_{len(ext_list)}")

        ext = ext_list[0]
        ext_data = ext["data"]

        # Actual timestamp precision check (only report when precision was genuinely lost)
        precision_loss = check_timestamp_precision(raw, ext_data)
        if precision_loss:
            losses.append(precision_loss)

        if "visit_source" in raw and "visit_source" not in ext_data:
            losses.append(f"field_dropped_at_extractor:visit_source={raw['visit_source']}")
        if "visit_duration_us" in raw and "visit_duration" not in ext_data and "visit_duration_us" not in ext_data:
            losses.append("field_dropped_at_extractor:visit_duration")
        if raw.get("from_visit") and ext_data.get("navigation") is None:
            losses.append("field_dropped_at_extractor:from_visit_unemitted_as_navigation")

        action_keys: list[dict[str, Any]] = []
        primary_resolved_key: list[Any] | None = None
        identity_mismatches: list[dict[str, Any]] = []
        if not emitted:
            losses.append("filtered_at_transformer:empty_output")
            dropped_at_transformer.append({"id": rid, "reason": "filtered_at_transformer:empty_output"})
        else:
            # Other action types never vouch for the ID, even when no primary action was emitted.
            primaries = [(idx, a) for idx, a in enumerate(emitted) if a.get("@type") == primary_action_type]
            primary = primaries[0][1] if primaries else emitted[0]
            if raw_id_counts[rid] > 1:
                identity_gaps.append(f"raw_id_shared_by_{raw_id_counts[rid]}_rows")
            # Repeated extractions need one primary action each. Without per-extraction evidence only the
            # total can be checked; the row keeps its duplicate_count loss either way.
            split = [sum(a.get("@type") == primary_action_type for a in acts) for acts in actions_split.get(rid, [])]
            if not primaries or (len(ext_list) > 1 and len(primaries) != len(ext_list)):
                identity_gaps.append(f"primary_actions_{len(primaries)}_for_extractions_{len(ext_list)}")
            elif len(ext_list) > 1 and any(n != 1 for n in split):
                identity_gaps.append(f"primary_actions_split_{'_'.join(map(str, split))}_across_extractions")
            identity_retained = not identity_gaps
            for idx, act in primaries if actions else []:
                retained, observed_ids = _check_transformed_identity(
                    raw[raw_id_key], act, id_candidates, transformed_id_paths
                )
                if not retained:
                    identity_retained = False
                    if observed_ids:
                        identity_mismatches.append({"action_index": idx, "observed": observed_ids})
            if not identity_retained:
                losses.append(f"field_dropped_at_transformer:{extracted_id_key}")
            if "transition" in ext_data and "transition" not in primary:
                losses.append("field_dropped_at_transformer:transition")
            if flag_agent_as_inferred and primary.get("agent") is not None:
                losses.append("hardcoded_or_inferred_metadata:current_profile_account_applied_as_agent")

            if actions:
                _, primary_resolved_key = resolve_action_key(primary)
            for idx, act in enumerate(actions):
                kfields, kvalues = resolve_action_key(act)
                action_keys.append(
                    {
                        "action_type": act.get("@type"),
                        "key_fields": kfields,
                        "resolved_key": kvalues,
                    }
                )
                labeled_actions_for_collision.append((f"{rid}#{idx}:{act.get('@type')}", act))

        if extra_loss_analyzer is not None:
            for extra_loss in extra_loss_analyzer(raw, ext_data, emitted):
                if extra_loss not in losses:
                    losses.append(extra_loss)

        per_row.append(
            {
                "id": rid,
                "status": "kept",
                "raw_url": raw.get("url"),
                "raw_title": raw.get("title"),
                "extracted": True,
                "extracted_count": len(ext_list),
                "extracted_unix_ms": ext_data.get("unix_ms"),
                "extracted_title": ext_data.get("title"),
                "extracted_navigation": ext_data.get("navigation"),
                "transformed_actions": len(actions),
                "transformed_types": [a.get("@type") for a in actions],
                "transformer_primary_key": primary_resolved_key,
                "transformer_action_keys": action_keys,
                **({"transformer_identity_mismatches": identity_mismatches} if identity_mismatches else {}),
                **({"transformer_identity_gaps": identity_gaps} if identity_gaps else {}),
                "losses": losses,
            }
        )

    all_action_type_counts: dict[str, int] = defaultdict(int)
    for act_type, count in matched_action_type_counts.items():
        all_action_type_counts[act_type] += count
    for act_type, count in unexpected_action_type_counts.items():
        all_action_type_counts[act_type] += count
    total_actions = matched_actions_total + unexpected_actions_total

    raw_collisions = find_action_key_collisions(labeled_actions_for_collision)
    collisions = [
        {
            "action_type": c["action_type"],
            "key_fields": c["key_fields"],
            "transformer_key": c["transformer_key"],
            "colliding_raw_ids": [lbl.split("#", 1)[0] for lbl in c["colliding_labels"]],
            "colliding_labels": c["colliding_labels"],
        }
        for c in raw_collisions
    ]

    return {
        "counts": {
            "raw_total": len(raw_rows),
            "raw_ids_unique": len(raw_id_set),
            "extracted": len(extracted_records),
            "unique_extracted_matched": len(set(extracted_by_id.keys()) & raw_id_set),
            "dropped_at_extractor": len(dropped_at_extractor),
            "duplicate_extracted_ids": len(duplicate_extracted_ids),
            "unexpected_extracted_ids": len(unexpected_extracted_ids),
            "missing_extracted_ids": missing_extracted_id_count,
            "transformed_source_rows": sum(1 for r in per_row if r["transformed_actions"] > 0),
            "transformed_actions_matched": matched_actions_total,
            "transformed_actions_unexpected": unexpected_actions_total,
            "transformed_actions_total": total_actions,
            "transformed_actions_matched_by_type": dict(sorted(matched_action_type_counts.items())),
            "transformed_actions_unexpected_by_type": dict(sorted(unexpected_action_type_counts.items())),
            "transformed_actions_by_type": dict(sorted(all_action_type_counts.items())),
            "dropped_at_transformer": len(dropped_at_transformer),
            "transformer_key_collisions": len(collisions),
        },
        "dropped_at_extractor": dropped_at_extractor,
        "dropped_at_transformer": dropped_at_transformer,
        "duplicate_extracted_ids": duplicate_extracted_ids,
        "unexpected_extracted_ids": unexpected_extracted_ids,
        "transformer_key_collisions": collisions,
        "per_row": per_row,
    }


def run_live_chronicle(
    chronicle_dir: Path,
    suite: str,
    work_dir: Path,
    *,
    allow_unpinned: bool = False,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Run the real compiled Chronicle Node checkout on a synthetic suite and parse its JSON report."""
    cmd = [
        "node",
        str(RUNNER_SCRIPT),
        "--chronicle-dir",
        str(chronicle_dir),
        "--suite",
        suite,
        "--work-dir",
        str(work_dir),
        "--expected-commit",
        PINNED_COMMIT,
    ]
    if allow_unpinned:
        cmd.append("--allow-unpinned")
    if extra_args:
        cmd.extend(extra_args)

    proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"run_chronicle.mjs failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout)
