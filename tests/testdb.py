"""测试库：清库、建库只在这里做，测试和 scripts/ 里会写库的脚本都从这里进。

正式库和测试库在同一个 PostgreSQL、同一个角色下，差的只是一个库名。引入这个模块以后，这个进程只连得上测试库：每个连接一连上
就核对实际连到的那个库（问数据库，不看 DSN 里写的），不是测试库就断开、报错，一条会写的语句都没跑。认不出来的就当不是。

是测试库，要三样都对：
  · 库名是 local_helper_test…… 或 local_helper_e2e；
  · 不是正式用的那个（主目录 .env 里的 LOCAL_HELPER_DSN，只比库名）；
  · 库上有测试标记：COMMENT ON DATABASE …… IS 'local-helper test database'。标记在库上，不在 schema 里，清空以后还在。

  python tests/testdb.py create local_helper_test11      建一个测试库，打上标记（在 LOCAL_HELPER_TEST_DSN 那个 PostgreSQL 里）
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import tuple_row

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from local_helper.config import Settings  # noqa: E402

DSN = os.environ.get("LOCAL_HELPER_TEST_DSN", "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test")
MARK = "local-helper test database"
NAME = re.compile(r"local_helper_(test[a-z0-9_]*|e2e)")


class NotATestDatabase(Exception):
    """连到的不是测试库：什么都没动。"""


def home() -> Path:
    """主目录：.env 只在那儿有，git worktree 里没有。"""
    git = ROOT / ".git"
    return Path(git.read_text().split(":", 1)[1].strip()).parents[2] if git.is_file() else ROOT


def production() -> str:
    """正式用的那个库的名字。.env 里那一行读不懂：报错，不带出它的内容。"""
    try:
        d = conninfo_to_dict(dotenv_values(home() / ".env").get("LOCAL_HELPER_DSN") or Settings().dsn)
        return d.get("dbname") or d["user"]                 # 没写库名：连的是和用户同名的那个
    except (psycopg.ProgrammingError, KeyError):
        raise NotATestDatabase(".env 里的 LOCAL_HELPER_DSN 读不懂，分不清哪个是正式的库。什么都没动。") from None


def check(conn: psycopg.Connection) -> None:
    """核对这个连接实际连到的库，不是测试库就报错。"""
    name, mark = conn.cursor(row_factory=tuple_row).execute(
        "SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()").fetchone()
    conn.rollback()                                         # 查这一下开的事务不留着
    if not NAME.fullmatch(name):
        why = "测试库叫 local_helper_test…… 或 local_helper_e2e"
    elif name == production():
        why = ".env 里正式用的就是它"
    elif mark != MARK:
        why = "它没有测试标记，见 docs/mac.md「跑测试用的库」"
    else:
        return
    raise NotATestDatabase(f"连到的是库 {name}，不是测试库：{why}。什么都没动。")


_connect = psycopg.Connection.connect.__func__


def _checked(cls, conninfo: str = "", **kwargs) -> psycopg.Connection:
    conn = _connect(cls, conninfo, **kwargs)
    try:
        check(conn)
    except BaseException:
        conn.close()
        raise
    return conn


# 连接池叫的是前一个，别处叫的是后一个
psycopg.Connection.connect = classmethod(_checked)
psycopg.connect = psycopg.Connection.connect


def verify(dsn: str) -> None:
    """不清空、接着用的：不是测试库当场报错（连接池会先重试满 30 秒）。"""
    psycopg.connect(dsn).close()


def reset(dsn: str) -> None:
    """清空测试库。核对和清空在同一个连接上。"""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")


def create(dsn: str) -> None:
    """没有这个库就建一个、打上标记。已经有的不动，也不替它打标记：没有标记的照样报错。"""
    name = conninfo_to_dict(dsn).get("dbname", "")
    if not NAME.fullmatch(name) or name == production():
        raise NotATestDatabase(f"不建 {name}：测试库叫 local_helper_test…… 或 local_helper_e2e，不能是 .env 里正式用的那个。")
    with _connect(psycopg.Connection, make_conninfo(dsn, dbname="postgres"), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            conn.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(MARK)))
    verify(dsn)


def forget_env() -> None:
    """这个终端里读进来的 .env（正式的库、文件库、推送钥匙……）都不要，只留测试库的地址。没给 DSN 的地方也连测试库；没给收件接口的
    地方连不上（errand/gate.py 环境变量里没有就去读 .env，会带着真的令牌往正式的总账里写）。"""
    for k in [k for k in os.environ if k.startswith("LOCAL_HELPER_") and k != "LOCAL_HELPER_TEST_DSN"]:
        del os.environ[k]
    os.environ |= {"LOCAL_HELPER_DSN": DSN, "LOCAL_HELPER_URL": "http://127.0.0.1:9", "LOCAL_HELPER_TOKEN": "fake",
                   "LOCAL_HELPER_READ_TOKEN": "fake"}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "create":
        sys.exit(__doc__)
    create(make_conninfo(DSN, dbname=sys.argv[2]))
    print(f"{sys.argv[2]} 有了，打着测试标记")
