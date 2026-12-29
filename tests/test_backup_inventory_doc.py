"""Static consistency, synonym seed, wrong-class, and #32 compatibility checks for docs/backup-inventory.md (Refs #21)."""

from __future__ import annotations

import os
import re
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from local_helper import cjk
from local_helper.config import PATHS
from local_helper.projections.registry import REGISTRY

ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = ROOT / "docs" / "backup-inventory.md"
SQL_DIR = ROOT / "local_helper" / "sql"

AUTH_TABLES_036 = {"permissions", "destinations"}
REQUIRED_CLASS_A_ALWAYS = {
    "schema_migrations",
    "synonyms",
    "records",
    "blobs",
    "batches",
    "sources",
    "tombstones",
    "erase_scopes",
    "erased_blobs",
    "tool_access",
}
REQUIRED_CLASS_B_ALWAYS = {
    "search_docs",
    "chunks",
    "ts_points",
    "events",
    "screen_segments",
    "screen_summaries",
}
EXPECTED_CLASS_D = {"pair_codes", "seen_requests", "uploads", "uploaded", "tool_pages"}

_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_0-9]+)",
    re.IGNORECASE,
)
_TABLE_ROW_RE = re.compile(r"^\|\s*`([a-z_0-9]+)`\s*\|", re.MULTILINE)
_SYNONYM_PAIR_RE = re.compile(r"\('([^']+)'\s*,\s*'([^']+)'\)")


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


def validate_inventory_against_sql(text: str, sql_dir: Path = SQL_DIR) -> tuple[set[str], set[str], set[str]]:
    """Validate that docs/backup-inventory.md classifies every SQL table into its required class."""
    set_a, set_b, set_d = _documented_baseline_tables(text)
    actual = _schema_tables(sql_dir)
    documented = set_a | set_b | set_d
    assert actual == documented, (
        f"missing={sorted(actual - documented)} extra={sorted(documented - actual)}"
    )

    # Authoritative tables (including synonyms seed data) must stay in Class A.
    missing_a = REQUIRED_CLASS_A_ALWAYS - set_a
    assert not missing_a, f"required Class A tables misclassified or missing: {sorted(missing_a)}"
    assert "synonyms" not in set_b, "synonyms must not be optional Class B while migrate() skips 001"
    assert REQUIRED_CLASS_B_ALWAYS <= set_b
    assert EXPECTED_CLASS_D == set_d

    # When migration 036 authorization tables exist in the schema, both MUST be in Class A.
    present_auth = AUTH_TABLES_036 & actual
    if present_auth:
        missing_auth_a = present_auth - set_a
        assert not missing_auth_a, (
            f"authorization tables present in schema must be Class A (not B/D): {sorted(missing_auth_a)}"
        )
        assert not (present_auth & set_b), f"authorization tables forbidden in Class B: {sorted(present_auth & set_b)}"
        assert not (present_auth & set_d), f"authorization tables forbidden in Class D: {sorted(present_auth & set_d)}"
    else:
        # Migration 035 baseline has exactly 53 tables and must not pre-declare nonexistent 036 tables.
        assert len(actual) == 53
        assert len(set_a) == 29
        assert len(set_b) == 19
        assert len(set_d) == 5
        assert not (AUTH_TABLES_036 & documented)

    return set_a, set_b, set_d


def _inject_rows_into_section(text: str, heading: str, rows: list[str]) -> str:
    sec = _section(text, heading)
    lines = sec.splitlines()
    last_row_idx = max(i for i, line in enumerate(lines) if line.startswith("|"))
    updated_lines = lines[: last_row_idx + 1] + rows + lines[last_row_idx + 1 :]
    updated_sec = "\n".join(updated_lines) + ("\n" if sec.endswith("\n") else "")
    return text.replace(sec, updated_sec, 1)


def _check_proposed_32_compatibility(
    doc_text: str,
    base_sql_dir: Path,
    proposed_path: Path | None,
    tmp_path: Path,
) -> dict[str, object]:
    """Run #32 migration 036 compatibility check, working cleanly BOTH before and after #107 integrates."""
    base_tables = _schema_tables(base_sql_dir)

    if AUTH_TABLES_036 <= base_tables:
        # Post-integration path: migration 036 is already in base_sql_dir.
        # Transition directly to validating the integrated baseline and Class A membership.
        set_a, set_b, set_d = validate_inventory_against_sql(doc_text, base_sql_dir)
        assert AUTH_TABLES_036 <= set_a
        assert len(base_tables) == 55
        if proposed_path is not None:
            iso_sql = tmp_path / "post_iso_sql"
            iso_sql.mkdir(parents=True, exist_ok=True)
            for sql_file in sorted(base_sql_dir.glob("[0-9][0-9][0-9]_*.sql")):
                shutil.copy2(sql_file, iso_sql / sql_file.name)
            shutil.copy2(proposed_path, iso_sql / proposed_path.name)
            combined_tables = _schema_tables(iso_sql)
            assert combined_tables == base_tables
        return {"mode": "post_integration", "table_count": len(base_tables), "delta": set()}

    # Pre-integration path: migration 036 is not yet on main; compare against proposed SQL in isolation.
    assert proposed_path is not None
    assert proposed_path.is_file(), f"PROPOSED_32_SQL file not found: {proposed_path}"

    iso_sql = tmp_path / "pre_iso_sql"
    iso_sql.mkdir(parents=True, exist_ok=True)
    for sql_file in sorted(base_sql_dir.glob("[0-9][0-9][0-9]_*.sql")):
        shutil.copy2(sql_file, iso_sql / sql_file.name)
    shutil.copy2(proposed_path, iso_sql / proposed_path.name)

    combined_tables = _schema_tables(iso_sql)
    delta = combined_tables - base_tables
    assert delta == AUTH_TABLES_036
    assert len(combined_tables) == len(base_tables) + 2 == 55

    # Baseline 035 doc must fail against combined 036 schema until final adaptation lands
    with pytest.raises(AssertionError, match="missing="):
        validate_inventory_against_sql(doc_text, iso_sql)

    # Section 2.4 must reserve both delta tables as Class A with zero overlap on baseline tables
    set_a, set_b, set_d = validate_inventory_against_sql(doc_text, base_sql_dir)
    baseline_doc = set_a | set_b | set_d
    sec_32 = _section(doc_text, "2.4 与 #32")
    for tbl in sorted(delta):
        assert f"`{tbl}`" in sec_32
        assert tbl not in baseline_doc
    assert (baseline_doc | delta) == combined_tables

    # Adapted doc placing permissions & destinations in Class A passes; placing them in Class B fails
    adapted_class_a = _inject_rows_into_section(
        doc_text,
        "2.1 A 类",
        [
            "| `permissions` | `036` | synthetic Class A check |",
            "| `destinations` | `036` | synthetic Class A check |",
        ],
    )
    a_after, _, _ = validate_inventory_against_sql(adapted_class_a, iso_sql)
    assert AUTH_TABLES_036 <= a_after

    wrong_class_b = _inject_rows_into_section(
        doc_text,
        "2.2 B 类",
        [
            "| `permissions` | `036` | wrong | wrong |",
            "| `destinations` | `036` | wrong | wrong |",
        ],
    )
    with pytest.raises(AssertionError, match="Class A"):
        validate_inventory_against_sql(wrong_class_b, iso_sql)

    return {"mode": "pre_integration", "table_count": len(combined_tables), "delta": delta}


def _extract_001_synonym_seed() -> list[tuple[str, str]]:
    sql_001 = (SQL_DIR / "001_schema.sql").read_text(encoding="utf-8")
    match = re.search(
        r"INSERT\s+INTO\s+synonyms\s*\(term,\s*alt\)\s*VALUES(.*?);",
        sql_001,
        re.IGNORECASE | re.DOTALL,
    )
    assert match is not None, "INSERT INTO synonyms seed block missing from 001_schema.sql"
    return _SYNONYM_PAIR_RE.findall(match.group(1))


def test_every_database_table_is_classified_once():
    """Independent all-table & class-membership check against current migrations."""
    text = DOC_PATH.read_text(encoding="utf-8")
    validate_inventory_against_sql(text, SQL_DIR)


def test_synonym_seed_controls_search_equivalence_offline():
    """Verify 001_schema.sql seeds 28 synonyms and omitting them breaks '酒店' -> 'hotel' expansion."""
    pairs = _extract_001_synonym_seed()
    assert len(pairs) == 28
    assert ("酒店", "hotel") in pairs

    syn_map: dict[str, list[str]] = defaultdict(list)
    for term, alt in pairs:
        syn_map[cjk.normalize(term)].append(alt)

    def doc_lexemes(doc_text: str) -> set[str]:
        return {lex for lex, _ in cjk.positioned_tokens(doc_text)}

    # Synthetic search-equivalence control corpus (#23)
    hotel_en_doc = doc_lexemes("Confirmation for your hotel booking in Tokyo")
    hotel_zh_doc = doc_lexemes("已完成酒店预订确认")
    unrelated_doc = doc_lexemes("明日天气预报多云转晴")

    # 1. Retained seed (restored DB preserves synonyms data): '酒店' expands to include 'hotel'
    with_seed_tsq = cjk.build_tsquery("酒店", syn_map)
    assert with_seed_tsq is not None
    assert "'hotel'" in with_seed_tsq
    assert "'酒店'" in with_seed_tsq
    with_seed_terms = cjk.query_terms("酒店", syn_map)
    assert "hotel" in with_seed_terms
    assert any(t in hotel_en_doc for t in with_seed_terms)
    assert "酒店" in hotel_zh_doc
    assert not any(t in unrelated_doc for t in with_seed_terms)

    # 2. Omitted seed (restored DB preserves schema_migrations so migrate() skips 001 -> 0 rows)
    without_seed_tsq = cjk.build_tsquery("酒店", {})
    assert without_seed_tsq == "(('酒店'))"
    assert "'hotel'" not in without_seed_tsq
    without_seed_terms = cjk.query_terms("酒店", {})
    assert without_seed_terms == ["酒店"]
    # Counterexample: '酒店' no longer expands to match 'hotel', while literal Chinese & negative control stay unchanged
    assert not any(t in hotel_en_doc for t in without_seed_terms)
    assert "酒店" in hotel_zh_doc
    assert not any(t in unrelated_doc for t in without_seed_terms)


def test_wrong_class_controls_reject_auth_tables_and_synonyms_in_class_b(tmp_path):
    """Wrong-class controls: placing permissions/destinations or synonyms in Class B MUST fail."""
    text = DOC_PATH.read_text(encoding="utf-8")

    # 1. Build an isolated 036 schema (reusing existing 036 if already merged, else synthetic minimal 036)
    iso_036 = tmp_path / "sql_036"
    iso_036.mkdir()
    for sql_file in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        shutil.copy2(sql_file, iso_036 / sql_file.name)
    if not (AUTH_TABLES_036 <= _schema_tables(iso_036)):
        (iso_036 / "036_authorizations.sql").write_text(
            "CREATE TABLE permissions (seq bigint PRIMARY KEY);\n"
            "CREATE TABLE destinations (seq bigint PRIMARY KEY);\n",
            encoding="utf-8",
        )

    # Remove permissions/destinations from base doc if already merged, to build clean test variants
    base_no_036 = "\n".join(
        line
        for line in text.splitlines()
        if not re.match(r"^\|\s*`(permissions|destinations)`\s*\|", line)
    )

    # Wrong-class control A: both authorization tables in Class B -> MUST fail
    both_in_b = _inject_rows_into_section(
        base_no_036,
        "2.2 B 类",
        [
            "| `permissions` | `036` | wrong | wrong |",
            "| `destinations` | `036` | wrong | wrong |",
        ],
    )
    with pytest.raises(AssertionError, match="Class A"):
        validate_inventory_against_sql(both_in_b, iso_036)

    # Wrong-class control B: split (permissions in A, destinations in B) -> MUST fail
    split_a_b = _inject_rows_into_section(
        _inject_rows_into_section(
            base_no_036,
            "2.1 A 类",
            ["| `permissions` | `036` | auth |"],
        ),
        "2.2 B 类",
        ["| `destinations` | `036` | wrong | wrong |"],
    )
    with pytest.raises(AssertionError, match="Class A"):
        validate_inventory_against_sql(split_a_b, iso_036)

    # Positive control: both authorization tables in Class A -> PASSES & post-integration check transitions cleanly
    both_in_a = _inject_rows_into_section(
        base_no_036,
        "2.1 A 类",
        [
            "| `permissions` | `036` | auth |",
            "| `destinations` | `036` | auth |",
        ],
    )
    set_a, set_b, set_d = validate_inventory_against_sql(both_in_a, iso_036)
    assert AUTH_TABLES_036 <= set_a
    assert len(set_a | set_b | set_d) == 55

    # Verify the #32 compatibility test helper transitions cleanly AFTER integration (no empty-delta failure!)
    post_result = _check_proposed_32_compatibility(
        both_in_a,
        iso_036,
        iso_036 / "036_authorizations.sql",
        tmp_path / "post_transition",
    )
    assert post_result == {"mode": "post_integration", "table_count": 55, "delta": set()}

    # Wrong-class control C: moving synonyms out of Class A into Class B -> MUST fail
    syn_in_b = "\n".join(
        line for line in text.splitlines() if not re.match(r"^\|\s*`synonyms`\s*\|", line)
    )
    syn_in_b = _inject_rows_into_section(
        syn_in_b,
        "2.2 B 类",
        ["| `synonyms` | `001` | wrong | wrong |"],
    )
    with pytest.raises(AssertionError, match="synonyms"):
        validate_inventory_against_sql(syn_in_b, SQL_DIR)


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
        "Search-Equivalence Control",
        "酒店",
        "hotel",
        "28 条种子记录",
        "docs/README.md",
        "后合入 `main` 的 PR 完成最终适配",
        "默认未配置即停用",
        "默认不自动清理",
    ):
        assert required_token in text, f"required backup spec topic missing: {required_token}"

    sec_32 = _section(text, "2.4 与 #32")
    for token in ("permissions", "destinations", "public_visible", "PR #107", "A 类", "docs/README.md"):
        assert token in sec_32, f"missing #32 compatibility item in section 2.4: {token}"

    # No real host user paths or live secrets in public spec
    assert "/Users/" not in text
    assert "lh_" not in text
    assert "BEGIN PRIVATE KEY" not in text


def test_isolated_proposed_32_migration_delta_compatibility(tmp_path):
    """Read-only #32 migration 036 compatibility check that works both before and after #107 integrates."""
    text = DOC_PATH.read_text(encoding="utf-8")
    proposed_env = os.environ.get("PROPOSED_32_SQL")
    proposed_path = Path(proposed_env) if proposed_env else None

    if AUTH_TABLES_036 <= _schema_tables(SQL_DIR):
        result = _check_proposed_32_compatibility(text, SQL_DIR, proposed_path, tmp_path)
        assert result["mode"] == "post_integration"
        return

    if proposed_path is None:
        pytest.skip("PROPOSED_32_SQL not set; skipping isolated proposed #32 migration 036 check")

    result = _check_proposed_32_compatibility(text, SQL_DIR, proposed_path, tmp_path)
    assert result["mode"] == "pre_integration"
    assert result["delta"] == AUTH_TABLES_036
    assert result["table_count"] == 55
