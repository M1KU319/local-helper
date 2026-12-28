"""Reusable Chronicle upstream baseline & three-layer comparison harness (Refs #38)."""

from .harness import (
    CHROME_EPOCH_OFFSET_MS,
    LOSS_REASONS,
    MIN_NODE_VERSION,
    PINNED_COMMIT,
    PINNED_LICENSE,
    PINNED_SHORT,
    UPSTREAM_REPO,
    build_baseline_smoke_fixture,
    compare_three_layers,
    run_live_chronicle,
    unix_ms_to_chrome_us,
)

__all__ = [
    "CHROME_EPOCH_OFFSET_MS",
    "LOSS_REASONS",
    "MIN_NODE_VERSION",
    "PINNED_COMMIT",
    "PINNED_LICENSE",
    "PINNED_SHORT",
    "UPSTREAM_REPO",
    "build_baseline_smoke_fixture",
    "compare_three_layers",
    "run_live_chronicle",
    "unix_ms_to_chrome_us",
]
