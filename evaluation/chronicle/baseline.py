"""Run the #38 Chronicle 6caefe2 baseline comparison suite and emit sanitized JSON evidence.

Usage:
    PYTHONPATH=. python -m evaluation.chronicle.baseline --chronicle-dir /path/to/chronicle
    PYTHONPATH=. python -m evaluation.chronicle.baseline --chronicle-dir /path/to/chronicle --write evaluation/chronicle/baseline_6caefe2.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .harness import (
    MIN_NODE_VERSION,
    PINNED_COMMIT,
    PINNED_LICENSE,
    UPSTREAM_REPO,
    build_baseline_smoke_fixture,
    classify_chrome_skip_reason,
    compare_three_layers,
    run_live_chronicle,
)


def _strip_volatile_extraction_time(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip wall-clock extraction.assertedAt so repeated live runs compare deterministically."""
    cleaned = []
    for rec in records:
        extraction = dict(rec.get("extraction", {}))
        extraction.pop("assertedAt", None)
        cleaned.append({**rec, "extraction": extraction})
    return cleaned


def run_baseline_comparison(chronicle_dir: Path, *, allow_unpinned: bool = False) -> dict[str, Any]:
    """Build synthetic fixtures, execute real Chronicle 6caefe2, and produce sanitized evidence."""
    with tempfile.TemporaryDirectory(prefix="lh-chronicle-38-") as tmp:
        tmp_path = Path(tmp)
        smoke_dir = tmp_path / "smoke_profile"
        fixture = build_baseline_smoke_fixture(smoke_dir)
        live = run_live_chronicle(
            chronicle_dir,
            "baseline",
            tmp_path / "probes",
            allow_unpinned=allow_unpinned,
            extra_args=["--history-path", fixture["history_path"]],
        )

    smoke = live["smoke_three_layer"]
    extracted_clean = _strip_volatile_extraction_time(smoke["extracted"])
    comparison = compare_three_layers(
        fixture["raw_rows"],
        extracted_clean,
        smoke["transformed_by_id"],
        raw_id_key="visit_id",
        extracted_id_key="visit_id",
        skip_classifier=classify_chrome_skip_reason,
    )

    return {
        "upstream": {
            "repo": UPSTREAM_REPO,
            "pinned_commit": live["upstream_commit"],
            "license": PINNED_LICENSE,
            "min_node_version": MIN_NODE_VERSION,
            "verified_node_version": live["node_version"],
        },
        "smoke_three_layer": {
            "scope_note": "Minimal 7-row synthetic Chrome smoke fixture validating the 3-layer diff method (#38). Full primary browser fidelity evaluation is tracked in #39.",
            "determine_count": smoke["determine_count"],
            "survey": smoke["survey"],
            "comparison": comparison,
        },
        "wal_and_snapshot_probe": live["wal_and_snapshot_probe"],
        "schema_drift_probe": live["schema_drift_probe"],
        "time_range_probe": live["time_range_probe"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run #38 Chronicle 6caefe2 baseline comparison")
    ap.add_argument("--chronicle-dir", required=True, type=Path, help="Path to built Chronicle 6caefe2 checkout")
    ap.add_argument("--write", type=Path, help="Optional output path to write sanitized JSON evidence")
    ap.add_argument("--allow-unpinned", action="store_true", help="Allow commit other than pinned 6caefe2 (upgrade check)")
    args = ap.parse_args(argv)

    result = run_baseline_comparison(args.chronicle_dir, allow_unpinned=args.allow_unpinned)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.write:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
