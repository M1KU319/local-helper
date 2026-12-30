"""数据库连接和建表。"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SQL_DIR = Path(__file__).resolve().parent / "sql"

# 隔离标记：public 的注释里单独一行，恢复以前写上，所以恢复断在哪一步它都在。REHEARSAL 由恢复演练写（rehearsal.py），COLD 由所有者手工恢复时用 SQL 写。
# 程序里没有去掉它的地方。换注释会把它冲掉，所以往有标记的库里恢复要用 pg_restore --no-comments。
_PREFIX = "local-helper quarantine:"
REHEARSAL, COLD = f"{_PREFIX} rehearsal", f"{_PREFIX} cold restore"
_COMMENT = "SELECT obj_description('public'::regnamespace, 'pg_namespace') AS text"


class Quarantined(Exception):
    """这个库隔离着，这件事不能在上面做：什么都没读、没改、没签发。"""


def quarantine(conn: psycopg.Connection) -> str | None:
    """库上的隔离标记（conn 要用 dict_row）。写得不一样的、不止一种的都当 REHEARSAL：管得最严的那种。"""
    text = conn.execute(_COMMENT).fetchone()["text"] or ""
    found = {line for line in text.splitlines() if _PREFIX in line.casefold()}
    return None if not found else COLD if found == {COLD} else REHEARSAL


def mark_rehearsal(conn: psycopg.Connection) -> None:
    """把库标成演练副本，原来的注释留着，已经有标记的不动。是不是空库由 rehearsal.py 先核对；public 不归这个角色就报错。"""
    if quarantine(conn) is None:
        text = conn.execute(_COMMENT).fetchone()["text"]
        conn.execute(sql.SQL("COMMENT ON SCHEMA public IS {}").format(sql.Literal(f"{text}\n{REHEARSAL}" if text else REHEARSAL)))


def _admit(conn: psycopg.Connection, allowed: str | None) -> None:
    """有标记、又不是 allowed 的，断开、报错。"""
    mark = quarantine(conn)
    conn.rollback()                                         # 查这一下开的事务不留着
    if mark and mark != allowed:
        conn.close()
        raise Quarantined("这个库是手工恢复的，还没核对完：可删除、用 local-helper revoke 吊销设备、查看决定、拒绝、撤回允许和升级。什么都没动。" if mark == COLD else
                          "这个库是恢复演练的副本，永远不能启用，也不能在上面签发、授权。什么都没动。")


def make_pool(dsn: str, max_size: int = 10, *, cold: bool = False) -> ConnectionPool:
    """隔离着的库报 Quarantined。cold：手工恢复还没核对完的也连，只给 cli.py 里只会收紧的那几个命令；演练副本怎么都不连。"""
    allowed = COLD if cold else None
    with suppress(psycopg.OperationalError):                # 先查一次，不对当场报错。数据库还没起来的，下面的连接池会等
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _admit(conn, allowed)
    pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row},
        configure=lambda conn: _admit(conn, allowed),       # 以后每条新连接都查：服务跑着的时候，这个名字下面可能换成了恢复出来的库
        open=False,
    )
    pool.open(wait=True, timeout=30)
    return pool


def _scripts() -> dict[int, Path]:
    return {int(p.name[:3]): p for p in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))}


def migrate(dsn: str, quarantined: str = COLD) -> list[int]:
    """按文件名顺序执行 sql/NNN_*.sql，已执行的跳过。本次缺少的版本在同一事务中升级，失败时一起回滚。
    quarantined：隔离着的库里，哪一种也可以升级。演练副本只有 rehearsal.py 自己升级。"""
    applied: list[int] = []
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        _admit(conn, quarantined)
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
                if version == 36 and quarantine(conn) == COLD:
                    from . import authorization
                    authorization.withdraw_inferred_grants(conn)
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            applied.append(version)
    return applied
