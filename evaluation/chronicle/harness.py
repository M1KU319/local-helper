"""Pinned Chronicle 6caefe2 baseline & three-layer (Raw DB vs Extractor vs Transformer) harness.

Research-only tooling under evaluation/chronicle/. No production integration into local_helper/.
Uses synthetic fixtures and sanitized outputs only.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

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
    "filtered_at_extractor": "Row dropped by Extractor SQL WHERE clause or post-read filter",
    "filtered_at_transformer": "Record dropped by Transformer returning [] or failing schema validation",
    "field_dropped_at_extractor": "Raw database column not selected or discarded before emitting Record.data",
    "field_dropped_at_transformer": "Extractor Record.data field omitted from Chronicle Schema Action output",
    "precision_truncated": "Timestamp precision truncated (e.g. microseconds to ms or float seconds to integer seconds)",
    "mutable_field_overwrites_history": "Raw DB stores mutable latest attribute (e.g. urls.title) rather than per-event value",
    "key_collision_at_transformer": "Distinct raw rows map to identical Transformer @key identity tuple",
    "boundary_excluded_strict_range": "Row on exact since/until instant excluded by strict > / < comparator",
    "wal_not_copied_by_custom_snapshot": "Uncheckpointed -wal rows missed when copier only copies main DB file",
    "hardcoded_or_inferred_metadata": "Extractor/Transformer injects current account or hardcoded device metadata not proven per row",
    "schema_rejected": "Database refused due to missing required table or column",
}

RUNNER_SCRIPT = Path(__file__).resolve().parent / "run_chronicle.mjs"


def unix_ms_to_chrome_us(unix_ms: int, sub_ms_us: int = 0) -> int:
    """Convert Unix milliseconds + optional sub-millisecond microseconds (0..999) to Chrome epoch µs."""
    if not 0 <= sub_ms_us < 1000:
        raise ValueError(f"sub_ms_us must be in 0..999, got {sub_ms_us}")
    return (unix_ms + CHROME_EPOCH_OFFSET_MS) * 1000 + sub_ms_us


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
    """Create the compact 7-row synthetic Chrome fixture used by #38 to prove the 3-layer method.

    This smoke fixture validates raw DB -> Extractor -> Transformer reconciliation and loss
    classification only; full browser fidelity scenarios live in #39.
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

    return {
        "history_path": str(db_path),
        "preferences_path": str(prefs_path),
        "raw_rows": read_raw_chrome_visits(db_path),
    }


def read_raw_chrome_visits(db_path: Path) -> list[dict[str, Any]]:
    """Read ground-truth raw visits joined with urls and visit_source directly from SQLite."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT v.id AS visit_id,
                   v.url AS url_id,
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
            JOIN urls u ON u.id = v.url
            LEFT JOIN visit_source vs ON vs.id = v.id
            ORDER BY v.id ASC
            """,
            (CHROME_EPOCH_OFFSET_MS, QUAL_CHAIN_START, QUAL_CHAIN_END),
        ).fetchall()
        # Check optional opener_visit column
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(visits)").fetchall()}
        opener_map: dict[int, int] = {}
        if "opener_visit" in cols:
            opener_map = {
                r["id"]: r["opener_visit"]
                for r in conn.execute("SELECT id, opener_visit FROM visits").fetchall()
            }
        out = []
        for r in rows:
            item = dict(r)
            item["opener_visit"] = opener_map.get(item["visit_id"], 0)
            item["is_chain_start"] = bool(item["is_chain_start"])
            item["is_chain_end"] = bool(item["is_chain_end"])
            out.append(item)
        return out
    finally:
        conn.close()


def classify_chrome_skip_reason(raw_row: dict[str, Any]) -> str | None:
    """Explain deterministically why Chronicle 6caefe2 ChromeExtractor drops a raw visit."""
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
    raw_id_key: str = "visit_id",
    extracted_id_key: str = "visit_id",
    skip_classifier: Callable[[dict[str, Any]], str | None] | None = None,
    primary_action_type: str = "ViewAction",
) -> dict[str, Any]:
    """Reconcile Raw DB vs Extractor vs Transformer outputs, row-by-row and field-by-field."""
    extracted_map = {str(r["data"][extracted_id_key]): r for r in extracted_records}

    per_row: list[dict[str, Any]] = []
    dropped_at_extractor: list[dict[str, Any]] = []
    dropped_at_transformer: list[dict[str, Any]] = []
    primary_keys: dict[str, list[str]] = defaultdict(list)

    total_actions = 0
    action_type_counts: dict[str, int] = defaultdict(int)

    for raw in raw_rows:
        rid = str(raw[raw_id_key])
        ext = extracted_map.get(rid)
        actions = transformed_by_id.get(rid, [])
        total_actions += len(actions)
        for act in actions:
            action_type_counts[act.get("@type", "unknown")] += 1

        losses: list[str] = []
        if ext is None:
            reason = (skip_classifier(raw) if skip_classifier else None) or "filtered_at_extractor:unknown"
            losses.append(reason)
            dropped_at_extractor.append({"id": rid, "url": raw.get("url"), "reason": reason})
            per_row.append(
                {
                    "id": rid,
                    "status": "dropped_at_extractor",
                    "raw_url": raw.get("url"),
                    "extracted": False,
                    "transformed_actions": 0,
                    "losses": losses,
                }
            )
            continue

        # Field & precision losses at Extractor
        ext_data = ext["data"]
        if raw.get("sub_ms_us", 0) != 0:
            losses.append(f"precision_truncated:sub_ms_us_{raw['sub_ms_us']}_dropped_to_ms")
        if "visit_source" in raw and "visit_source" not in ext_data:
            losses.append(f"field_dropped_at_extractor:visit_source={raw['visit_source']}")
        if "visit_duration_us" in raw and "visit_duration" not in ext_data:
            losses.append("field_dropped_at_extractor:visit_duration")
        if raw.get("from_visit") and ext_data.get("navigation") is None:
            losses.append("field_dropped_at_extractor:from_visit_unemitted_as_navigation")

        # Transformer checks
        if not actions:
            losses.append("filtered_at_transformer:empty_output")
            dropped_at_transformer.append({"id": rid, "reason": "filtered_at_transformer:empty_output"})
        else:
            primary = next((a for a in actions if a.get("@type") == primary_action_type), actions[0])
            if extracted_id_key in ext_data and extracted_id_key not in primary and "sourceId" not in primary:
                losses.append(f"field_dropped_at_transformer:{extracted_id_key}")
            if "transition" in ext_data and "transition" not in primary:
                losses.append("field_dropped_at_transformer:transition")
            if primary.get("agent") is not None:
                losses.append("hardcoded_or_inferred_metadata:current_profile_account_applied_as_agent")

            # Compute Transformer @key collision key from @key fields
            key_spec = primary.get("@key", [])
            key_tuple = _resolve_key_tuple(primary, key_spec)
            primary_keys[json.dumps(key_tuple, sort_keys=True)].append(rid)

        per_row.append(
            {
                "id": rid,
                "status": "kept",
                "raw_url": raw.get("url"),
                "raw_title": raw.get("title"),
                "extracted": True,
                "extracted_unix_ms": ext_data.get("unix_ms"),
                "extracted_title": ext_data.get("title"),
                "extracted_navigation": ext_data.get("navigation"),
                "transformed_actions": len(actions),
                "transformed_types": [a.get("@type") for a in actions],
                "transformer_primary_key": _resolve_key_tuple(
                    next((a for a in actions if a.get("@type") == primary_action_type), actions[0]),
                    next((a for a in actions if a.get("@type") == primary_action_type), actions[0]).get("@key", []),
                )
                if actions
                else None,
                "losses": losses,
            }
        )

    collisions = [
        {"transformer_key": json.loads(k), "colliding_raw_ids": ids}
        for k, ids in sorted(primary_keys.items())
        if len(ids) > 1
    ]

    return {
        "counts": {
            "raw_total": len(raw_rows),
            "extracted": len(extracted_records),
            "dropped_at_extractor": len(dropped_at_extractor),
            "transformed_source_rows": sum(1 for r in per_row if r["transformed_actions"] > 0),
            "transformed_actions_total": total_actions,
            "transformed_actions_by_type": dict(sorted(action_type_counts.items())),
            "dropped_at_transformer": len(dropped_at_transformer),
            "transformer_key_collisions": len(collisions),
        },
        "dropped_at_extractor": dropped_at_extractor,
        "dropped_at_transformer": dropped_at_transformer,
        "transformer_key_collisions": collisions,
        "per_row": per_row,
    }


def _resolve_key_tuple(obj: dict[str, Any], key_fields: list[str]) -> list[Any]:
    out = []
    for path in key_fields:
        cur: Any = obj
        for part in path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                cur = None
                break
        out.append(cur)
    return out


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
