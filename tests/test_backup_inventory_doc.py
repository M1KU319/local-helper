"""Static consistency checks for docs/backup-inventory.md (Refs #21)."""

from __future__ import annotations

import re
from pathlib import Path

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


def _schema_tables() -> set[str]:
    tables = {"schema_migrations"}
    for sql_file in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        tables.update(_CREATE_TABLE_RE.findall(sql_file.read_text(encoding="utf-8")))
    return tables


def test_every_database_table_is_classified_once():
    text = DOC_PATH.read_text(encoding="utf-8")
    class_a = _TABLE_ROW_RE.findall(_section(text, "2.1 A 类"))
    class_b = _TABLE_ROW_RE.findall(_section(text, "2.2 B 类"))
    class_d = _TABLE_ROW_RE.findall(_section(text, "2.3 D 类"))

    for label, group in (("Class A", class_a), ("Class B", class_b), ("Class D", class_d)):
        assert len(group) == len(set(group)), f"duplicate table in {label}: {group}"

    set_a, set_b, set_d = set(class_a), set(class_b), set(class_d)
    assert not (set_a & set_b), f"tables in both A and B: {sorted(set_a & set_b)}"
    assert not (set_a & set_d), f"tables in both A and D: {sorted(set_a & set_d)}"
    assert not (set_b & set_d), f"tables in both B and D: {sorted(set_b & set_d)}"

    actual = _schema_tables()
    documented = set_a | set_b | set_d
    assert actual == documented, (
        f"missing={sorted(actual - documented)} extra={sorted(documented - actual)}"
    )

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


def test_required_acceptance_topics_and_sanitization():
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
        "#37",
        "默认未配置即停用",
        "默认不自动清理",
    ):
        assert required_token in text, f"required backup spec topic missing: {required_token}"

    # No real host user paths or live secrets in public spec
    assert "/Users/" not in text
    assert "lh_" not in text
    assert "BEGIN PRIVATE KEY" not in text
