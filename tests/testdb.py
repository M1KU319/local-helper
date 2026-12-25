"""测试库：清库、建库只在这里做，测试和 scripts/ 里会写库的脚本都从这里进。

正式库和测试库在同一个 PostgreSQL、同一个角色下，差的只是一个库名。引入这个模块以后，这个进程只连得上测试库：每个连接一连上
就核对实际连到的那个库（问数据库，不看 DSN 里写的），不是测试库就断开、报错，一条会写的语句都没跑。认不出来的就当不是。

是测试库，要三样都对：
  · 库名是 local_helper_test…… 或 local_helper_e2e；
  · 不是正式用的那个（主目录 .env 里的 LOCAL_HELPER_DSN，只比库名）；
  · 库上有测试标记：COMMENT ON DATABASE …… IS 'local-helper test database'。标记在库上，不在 schema 里，清空以后还在。

用哪个库由 LOCAL_HELPER_TEST_DSN 说，没有默认的。一个库同一时间只归一个程序：清库以前先占下（hold），占到这个进程结束；
有别人占着就报错，什么都不动。

  python tests/testdb.py create local_helper_test11      建一个测试库，打上标记（在 LOCAL_HELPER_TEST_DSN 那个 PostgreSQL 里）
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row, tuple_row

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from local_helper.config import PATHS, Settings  # noqa: E402
from local_helper.db import SQL_DIR  # noqa: E402

MARK = "local-helper test database"
NAME = re.compile(r"local_helper_(test[a-z0-9_]*|e2e)")
LOCK = 727277       # 占库的咨询锁，两个键的那一种：（这个号，占着的进程号）。和总账、入口、记忆那三把（727274 到 727276，一个键）不在一个空间里


class NotATestDatabase(Exception):
    """连到的不是测试库，或者没说是哪个：什么都没动。"""


class InUse(Exception):
    """这个测试库正有别的程序在用：什么都没动。"""


DSN = os.environ.get("LOCAL_HELPER_TEST_DSN", "")
if not DSN:
    raise NotATestDatabase("没有设 LOCAL_HELPER_TEST_DSN，不知道用哪个测试库（用的时候会清空它，所以没有默认的）。先设成一个没人在用的："
                           "export LOCAL_HELPER_TEST_DSN=postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test")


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
    """不是测试库当场报错（连接池会先重试满 30 秒）。不占：给起着的联调入口搭把手的那几个命令用。"""
    psycopg.connect(dsn).close()


_held: dict[str, psycopg.Connection] = {}


def _above() -> set[int]:
    """这个进程的上级：起它的那个、再上面的……"""
    lines = subprocess.run(["ps", "-Ao", "pid=,ppid="], capture_output=True, text=True, check=True).stdout.splitlines()
    parent, pid, out = dict(map(int, x.split()) for x in lines), os.getpid(), set()
    while pid := parent.get(pid):
        out.add(pid)
    return out


def hold(dsn: str) -> psycopg.Connection:
    """占下这个测试库，一直到这个进程结束：锁在这条不关的连接上，进程没了（被杀也一样）数据库自己放掉。返回这条连接。

    占着的只要有一个不是自己的上级，就报错。测试起的子进程用同一个库就这样过，同一个上级起的两个还是互相挡着。"""
    if dsn not in _held:
        conn = psycopg.connect(dsn, autocommit=True)
        try:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s, 0)", (LOCK,))         # 看和占之间不许别人插进来
                pids = {r[0] for r in conn.execute(
                    "SELECT objid::int FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND objsubid = 2 AND objid <> 0"
                    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())", (LOCK,))}
                if others := pids - {os.getpid()} - (_above() if pids else set()):
                    who = "、".join(f"{p}（{_command(p)}）" for p in sorted(others))
                    raise InUse(f"库 {conn.info.dbname} 正有人在用：进程 {who}。什么都没动。等它跑完，或者把 LOCAL_HELPER_TEST_DSN 换成另一个测试库。")
                conn.execute("SELECT pg_advisory_lock_shared(%s, %s)", (LOCK, os.getpid()))
        except BaseException:
            conn.close()
            raise
        _held[dsn] = conn
    return _held[dsn]


def _command(pid: int) -> str:
    return subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def reset(dsn: str) -> None:
    """清空测试库。占、核对、清空在同一个连接上：连接断了，占就没了，清空也跟着报错。"""
    conn = hold(dsn)
    check(conn)
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")


@contextmanager
def upgrading(number: str) -> Iterator[tuple[psycopg.Connection, Callable[[], None]]]:
    """升级脚本 number（比如 024）的测试用。在另一个 schema 里从 001 跑到它前一个，带上 public 里的文件、设备，和登记过的一批 x；
    给出（连接，把剩下的脚本跑完）。都在一个事务里，出来就回滚，什么都不留。"""
    scripts = sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))

    def run(todo: list[Path]) -> None:
        for p in todo:
            conn.execute(p.read_text())
    with psycopg.connect(DSN, row_factory=dict_row) as conn, conn.transaction(force_rollback=True):
        conn.execute("CREATE SCHEMA upgrade")
        conn.execute("SET LOCAL search_path = upgrade, public, extensions")
        run([p for p in scripts if p.name < number])
        conn.execute("INSERT INTO blobs (sha256, byte_size) SELECT sha256, byte_size FROM public.blobs")
        conn.execute("INSERT INTO devices SELECT * FROM public.devices WHERE device_id NOT IN (SELECT device_id FROM devices)")
        conn.execute("INSERT INTO batches (batch_sha256, device_id, record_count, new_records, byte_size, object_key)"
                     " SELECT 'x', device_id, 5, 3, 1, 'inbox/x' FROM devices LIMIT 1")
        yield conn, lambda: run([p for p in scripts if p.name >= number])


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


NOWHERE = "/var/empty/local-helper-test"       # 不在、也建不出来的地方（/var/empty 是系统的空目录，谁都写不进去）


def forget_env() -> None:
    """这个终端里读进来的 .env（正式的库、文件库、推送钥匙、Screenpipe 的令牌、邮箱……）都不要，只留测试库的地址。没给 DSN 的地方也连测试库；
    没给收件接口的地方连不上（errand/gate.py 环境变量里没有就去读 .env，会带着真的令牌往正式的总账里写），Screenpipe 也连不上（按时间段删会
    连它那边一起删）；没给路径的地方（local-helper 的命令按环境变量找文件库、词典、日记）指到 NOWHERE，一用就报错，碰不到他的文件。"""
    for k in [k for k in os.environ if k.startswith(("LOCAL_HELPER_", "SCREENPIPE_", "IMAP_", "MAIL_", "ERRAND_")) and k != "LOCAL_HELPER_TEST_DSN"]:
        del os.environ[k]
    os.environ |= {"LOCAL_HELPER_DSN": DSN, "LOCAL_HELPER_URL": "http://127.0.0.1:9", "LOCAL_HELPER_TOKEN": "fake",
                   "LOCAL_HELPER_READ_TOKEN": "fake", "SCREENPIPE_URL": "http://127.0.0.1:9", **{name: f"{NOWHERE}/{field}" for name, (field, default) in PATHS.items() if default}}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "create":
        sys.exit(__doc__)
    create(make_conninfo(DSN, dbname=sys.argv[2]))
    print(f"{sys.argv[2]} 有了，打着测试标记")
