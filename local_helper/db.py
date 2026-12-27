"""数据库连接和建表。"""

from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SQL_DIR = Path(__file__).resolve().parent / "sql"


def vector_literal(vec: list[float]) -> str:
    """Bind an already computed pgvector value without loading an embedding client."""
    return "[" + ",".join(f"{v:.7g}" for v in vec) + "]"


def make_pool(dsn: str, max_size: int = 10) -> ConnectionPool:
    pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row},
        open=False,
    )
    pool.open(wait=True, timeout=30)
    return pool


def _scripts() -> dict[int, Path]:
    return {int(p.name[:3]): p for p in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))}


def unapplied(dsn: str) -> list[int]:
    """还没执行的建表脚本。"""
    with psycopg.connect(dsn) as conn:
        done = {v for v, in conn.execute("SELECT version FROM schema_migrations")}
    return [v for v in _scripts() if v not in done]


def migrate(dsn: str) -> list[int]:
    """按文件名顺序执行 sql/NNN_*.sql，已执行的跳过。没执行过的一起提交：有一个出错，这一次的全都不算。"""
    applied: list[int] = []
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version int PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        conn.commit()
        done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
        for version, path in _scripts().items():
            if version in done:
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))  # type: ignore[arg-type]
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            applied.append(version)
    return applied
