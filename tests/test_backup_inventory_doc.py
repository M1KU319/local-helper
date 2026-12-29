"""Static consistency and #32 compatibility checks for docs/backup-inventory.md (Refs #21)."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from local_helper.config import PATHS
from local_helper.projections.registry import REGISTRY

ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = ROOT / "docs" / "backup-inventory.md"
SQL_DIR = ROOT / "local_helper" / "sql"

_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_0-9]+)",
    re.IGNORECASE,
)
_TABLE_ROW_RE = re.compile(r"^\|\s*`([a-z_0-9]+)`\s*\|", re.MULTILINE)


def _section(text: str, heading: str) -> str:
    pattern = re.compile(
        rf"^###\s+{re.escape(heading)}.*?(?=^###\s+|^##\s+|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    assert match is not None, f"missing section: {heading}"
    return match.group(0)


def _schema_tables(sql_dir: Path = SQL_DIR) -> set[str]:
    tables = {"schema_migrations"}
    for sql_file in sorted(sql_dir.glob("[0-9][0-9][0-9]_*.sql")):
        tables.update(_CREATE_TABLE_RE.findall(sql_file.read_text(encoding="utf-8")))
    return tables


def _documented_baseline_tables(text: str) -> tuple[set[str], set[str], set[str]]:
    class_a = _TABLE_ROW_RE.findall(_section(text, "2.1 A 类"))
    class_b = _TABLE_ROW_RE.findall(_section(text, "2.2 B 类"))
    class_d = _TABLE_ROW_RE.findall(_section(text, "2.3 D 类"))

    for label, group in (("Class A", class_a), ("Class B", class_b), ("Class D", class_d)):
        assert len(group) == len(set(group)), f"duplicate table in {label}: {group}"

    set_a, set_b, set_d = set(class_a), set(class_b), set(class_d)
    assert not (set_a & set_b), f"tables in both A and B: {sorted(set_a & set_b)}"
    assert not (set_a & set_d), f"tables in both A and D: {sorted(set_a & set_d)}"
    assert not (set_b & set_d), f"tables in both B and D: {sorted(set_b & set_d)}"
    return set_a, set_b, set_d


def test_every_database_table_is_classified_once():
    """Independent all-table check against current main baseline migrations (001-035)."""
    text = DOC_PATH.read_text(encoding="utf-8")
    set_a, set_b, set_d = _documented_baseline_tables(text)

    actual = _schema_tables(SQL_DIR)
    documented = set_a | set_b | set_d
    assert actual == documented, (
        f"missing={sorted(actual - documented)} extra={sorted(documented - actual)}"
    )

    # Current main baseline is migration 035 (53 tables): nonexistent #32 tables must NOT be
    # added prematurely to sections 2.1-2.3.
    if not any(SQL_DIR.glob("036_*.sql")):
        assert len(actual) == 53
        assert "permissions" not in documented
        assert "destinations" not in documented

    # Key authoritative tables must remain in Class A, rebuildable projections in Class B,
    # and transient state in Class D.
    assert {"records", "blobs", "batches", "sources", "tombstones", "erase_scopes", "erased_blobs", "tool_access"} <= set_a
    assert {"search_docs", "chunks", "ts_points", "events", "screen_segments", "screen_summaries"} <= set_b
    assert {"pair_codes", "seen_requests", "uploads", "uploaded", "tool_pages"} == set_d


def test_every_config_path_and_projector_is_documented():
    text = DOC_PATH.read_text(encoding="utf-8")
    for env_var in PATHS:
        assert env_var in text, f"config path env var missing from backup inventory: {env_var}"
    for projector in REGISTRY:
        assert f"`{projector.name}`" in text, f"projector missing from backup inventory: {projector.name}"


def test_secrets_are_isolated_from_ordinary_backups():
    text = DOC_PATH.read_text(encoding="utf-8")
    sec_c = _section(text, "3.3 C 类")
    for secret_item in (
        "LOCAL_HELPER_SECRETARY_DIR",
        "ohttp-*.pem",
        "push-*.pem",
        "LOCAL_HELPER_APNS_KEY_FILE_SANDBOX",
        "LOCAL_HELPER_APNS_KEY_FILE_PRODUCTION",
        ".env",
        "~/.pgpass",
        "tmutil addexclusion",
    ):
        assert secret_item in sec_c, f"secret asset missing from Class C section: {secret_item}"
    assert "严禁" in sec_c


def test_required_acceptance_topics_and_issue_32_compatibility_and_sanitization():
    text = DOC_PATH.read_text(encoding="utf-8")
    for required_token in (
        "LEDGER_LOCK",
        "MEMORY_LOCK",
        "erase_files",
        "RPO",
        "RTO-Core",
        "RTO-Full",
        "#22",
        "#23",
        "#32",
        "#37",
        "PR #107",
        "permissions",
        "destinations",
        "public_visible",
        "Destination Revalidation",
        "local-helper destination",
        "后合入 `main` 的 PR 完成最终适配",
        "默认未配置即停用",
        "默认不自动清理",
    ):
        assert required_token in text, f"required backup spec topic missing: {required_token}"

    sec_32 = _section(text, "2.4 与 #32")
    for token in ("permissions", "destinations", "public_visible", "PR #107", "A 类"):
        assert token in sec_32, f"missing #32 compatibility item in section 2.4: {token}"

    # No real host user paths or live secrets in public spec
    assert "/Users/" not in text
    assert "lh_" not in text
    assert "BEGIN PRIVATE KEY" not in text


def test_isolated_proposed_32_migration_delta_compatibility(tmp_path):
    """Read-only isolation check against proposed #32 migration 036 when available."""
    proposed = os.environ.get("PROPOSED_32_SQL")
    if not proposed:
        pytest.skip("PROPOSED_32_SQL not set; skipping isolated proposed #32 migration 036 check")

    proposed_path = Path(proposed)
    assert proposed_path.is_file(), f"PROPOSED_32_SQL file not found: {proposed_path}"

    # Copy current main SQL migrations + proposed 036 into an isolated temp directory
    iso_sql = tmp_path / "sql"
    iso_sql.mkdir()
    for sql_file in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        shutil.copy2(sql_file, iso_sql / sql_file.name)
    shutil.copy2(proposed_path, iso_sql / proposed_path.name)

    main_tables = _schema_tables(SQL_DIR)
    combined_tables = _schema_tables(iso_sql)
    delta = combined_tables - main_tables

    # Independent verification: proposed migration 036 adds exactly permissions & destinations
    assert delta == {"permissions", "destinations"}
    assert len(combined_tables) == len(main_tables) + 2 == 55

    # Verify our independent baseline guard detects the missing delta until final adaptation lands
    text = DOC_PATH.read_text(encoding="utf-8")
    set_a, set_b, set_d = _documented_baseline_tables(text)
    baseline_doc = set_a | set_b | set_d
    assert combined_tables - baseline_doc == {"permissions", "destinations"}

    # Verify section 2.4 reserves both delta tables as Class A with zero overlap
    sec_32 = _section(text, "2.4 与 #32")
    for tbl in sorted(delta):
        assert f"`{tbl}`" in sec_32
        assert tbl not in baseline_doc
    assert (baseline_doc | delta) == combined_tables
