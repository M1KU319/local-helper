"""测试库：清库、建库只在这里做，测试和 scripts/ 里会写库的脚本都从这里进。

正式库和测试库在同一个 PostgreSQL 里。测试用自己的角色 local_helper_test：不是超级用户，没有权限连正式库，所以没引入这个模块的程序
拿着测试的 DSN、改了库名，也进不去正式库。引入这个模块以后，这个进程只连得上测试库：每个连接一连上就核对实际连到的那个库、实际
用的角色（问数据库，不看 DSN 里写的），有一样不对就断开、报错，一条会写的语句都没跑。认不出来的就当不是。

要六样都对：
  · 库名是 local_helper_test…… 或 local_helper_e2e；
  · 不是正式用的那个（主目录 .env 里的 LOCAL_HELPER_DSN，只比库名）；
  · 库上有测试标记：COMMENT ON DATABASE …… IS 'local-helper test database'。标记在库上，不在 schema 里，清空以后还在；
  · 角色不是超级用户，也变不成超级用户；
  · 角色没有权限连正式用的那个库；
  · 库归这个角色：别的角色建的，清不动。

用哪个库由 LOCAL_HELPER_TEST_DSN 说，没有默认的。一个库同一时间只归一个程序：清库以前先占下（hold），占到这个进程结束；
有别人占着就报错，什么都不动。

  python tests/testdb.py create local_helper_test11      建一个测试库（在 LOCAL_HELPER_TEST_DSN 那个 PostgreSQL 里），没有测试角色先建角色
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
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

from local_helper import authorization  # noqa: E402
from local_helper.config import PATHS, Settings, home  # noqa: E402
from local_helper.db import SQL_DIR, migrate  # noqa: E402

MARK = "local-helper test database"
ROLE = "local_helper_test"         # 测试用的角色，密码同名：只在本机，只进得去测试库
NAME = re.compile(r"local_helper_(test[a-z0-9_]*|e2e)")
SERVICES = ("external:venue.example", "external:gmail.googleapis.com", "external:form.example.test", "external:forms.example.test")      # what the tests' external tools send to
MODEL = "http://192.168.1.169:8080/v1"                       # the model address most tests give
LAN, CLOUD = "lan:model", "external:generativelanguage.googleapis.com"      # where the tests' models are (approve)
LOCK = 727277       # 占库的咨询锁，两个键的那一种：（这个号，占着的进程号）。和总账、入口、记忆那三把（727274 到 727276，一个键）不在一个空间里
AWAY = 727278       # 占着、可没有连着的另一个测试库：（这个号，那个库的 oid），锁在占着 DSN 的那条连接上（vacate）


class NotATestDatabase(Exception):
    """连到的不是测试库，或者没说是哪个：什么都没动。"""


class InUse(Exception):
    """这个测试库正有别的程序在用：什么都没动。"""


DSN = os.environ.get("LOCAL_HELPER_TEST_DSN", "")
if not DSN:
    raise NotATestDatabase("没有设 LOCAL_HELPER_TEST_DSN，不知道用哪个测试库（用的时候会清空它，所以没有默认的）。先设成一个没人在用的："
                           "export LOCAL_HELPER_TEST_DSN=postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_test")


def production() -> str:
    """正式用的那个库的名字。.env 里那一行读不懂：报错，不带出它的内容。"""
    try:
        d = conninfo_to_dict(dotenv_values(home() / ".env").get("LOCAL_HELPER_DSN") or Settings().dsn)
        return d.get("dbname") or d["user"]                 # 没写库名：连的是和用户同名的那个
    except (psycopg.ProgrammingError, KeyError):
        raise NotATestDatabase(".env 里的 LOCAL_HELPER_DSN 读不懂，分不清哪个是正式的库。什么都没动。") from None


def too_strong(conn: psycopg.Connection, role: str) -> str | None:
    """这个角色哪里权限太大，不能拿来测试；没有就是 None。同一个 PostgreSQL 里没有正式用的那个库，就谈不上连不连得进去。"""
    boss, inside = conn.cursor(row_factory=tuple_row).execute(
        "SELECT EXISTS (SELECT FROM pg_roles WHERE rolsuper AND pg_has_role(%(role)s, oid, 'MEMBER')),"     # 超级用户自己、能变成它的，都算
        " EXISTS (SELECT FROM pg_database WHERE datname = %(production)s AND has_database_privilege(%(role)s, oid, 'CONNECT'))",
        {"role": role, "production": production()}).fetchone()
    if boss:
        return f"角色 {role} 是超级用户（或者能变成超级用户），哪个库都进得去。LOCAL_HELPER_TEST_DSN 里的用户和密码都写 {ROLE}，见 docs/mac.md 第 3 步"
    if inside:
        return f"角色 {role} 有权连 .env 里正式用的那个库。先收回：docs/mac.md 第 2 步的 REVOKE 那一条"
    return None


def check(conn: psycopg.Connection) -> None:
    """核对这个连接实际连到的库、实际用的角色，有一样不对就报错。"""
    name, mark, owner, role = conn.cursor(row_factory=tuple_row).execute(
        "SELECT datname, shobj_description(oid, 'pg_database'), pg_get_userbyid(datdba)::text, session_user::text FROM pg_database"
        " WHERE datname = current_database()").fetchone()
    strong = too_strong(conn, role)
    conn.rollback()                                         # 查这几下开的事务不留着
    if not NAME.fullmatch(name):
        why = "测试库叫 local_helper_test…… 或 local_helper_e2e"
    elif name == production():
        why = ".env 里正式用的就是它"
    elif mark != MARK:
        why = "它没有测试标记，见 docs/mac.md「跑测试用的库」"
    elif strong:
        raise NotATestDatabase(f"连着库 {name} 的{strong}。什么都没动。")
    elif owner != role:
        raise NotATestDatabase(f"测试库 {name} 归角色 {owner}，不归 {role}，清不动。里面只有测试的数据，删掉重建："
                               f"dropdb {name} && python tests/testdb.py create {name}。什么都没动。")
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
                pids = {r[0] for r in conn.execute(                                  # 在这个库里占着的，和占着别的库、把这个库记在那边的（vacate）
                    "WITH here AS (SELECT oid FROM pg_database WHERE datname = current_database()),"
                    " taken AS (SELECT database, classid, objid, pid FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 2)"
                    " SELECT objid::int FROM taken WHERE classid = %s AND objid <> 0 AND (database = (SELECT oid FROM here)"
                    "  OR pid IN (SELECT pid FROM taken WHERE classid = %s AND objid = (SELECT oid FROM here)))", (LOCK, AWAY))}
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
    """清空测试库：public，和升级脚本 036 在它旁边放视图的那个。占、核对、清空在同一个连接上：连接断了，占就没了，清空也跟着报错。"""
    conn = hold(dsn)
    check(conn)
    conn.execute("DROP SCHEMA IF EXISTS public_visible CASCADE")
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")


def vacate(dsn: str) -> None:
    """清空 DSN 以外的另一个测试库，清完自己也不连着它：恢复演练只收没有别人连着的空库。有人占着、连着就报错，什么都不动。
    占还占着，到这个进程结束：改记在占着 DSN 的那条连接上，hold 一样认。先记上再断开，中间没有空当。
    DSN 自己不行：占就记在它的连接上，断不得。连都不连就报错。"""
    if conninfo_to_dict(dsn).get("dbname") == conninfo_to_dict(DSN).get("dbname"):
        raise InUse(f"库 {conninfo_to_dict(DSN).get('dbname')} 是 LOCAL_HELPER_TEST_DSN 自己，这个进程一直连着它，不能这样清（用 reset）。什么都没动。")
    own, conn = hold(DSN), hold(dsn)
    try:
        quiet(dsn, conn.info.backend_pid)
        reset(dsn)
        own.execute("SELECT pg_advisory_lock_shared(%s, oid::int) FROM pg_database WHERE datname = %s", (AWAY, conn.info.dbname))
    finally:
        _held.pop(dsn).close()
    quiet(dsn)


def quiet(dsn: str, mine: int = 0) -> None:
    """等到没有别人连着这个库：断开的连接还要挂一会儿。mine：自己的那一条，不算。"""
    name = conninfo_to_dict(dsn)["dbname"]
    for _ in range(100):
        if hold(DSN).execute("SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND usesysid IS NOT NULL AND pid <> %s", (name, mine)).fetchone() == (0,):
            return
        time.sleep(0.05)
    raise InUse(f"库 {name} 上有别的连接，等了 5 秒还没断开。")


@contextmanager
def one_more_schema(dsn: str) -> Iterator[None]:
    """库里多一个空的 schema，出来就没了：给要认得出它的测试用。"""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA one_more")
    try:
        yield
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA one_more")


SHAPE = """SELECT md5(string_agg(x, ' ' ORDER BY x)) FROM (
  SELECT concat_ws('/', 'schema', oid, xmin) FROM pg_namespace WHERE nspname = 'public'
  UNION ALL SELECT concat_ws('/', 'class', oid, relname, relkind, relowner, relacl, reloptions) FROM pg_class WHERE relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'column', a.attrelid, a.attnum, a.xmin) FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid WHERE c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'default', d.oid, d.xmin) FROM pg_attrdef d JOIN pg_class c ON c.oid = d.adrelid WHERE c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'index', i.indexrelid, i.xmin) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'trigger', t.oid, t.xmin) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'view', r.oid, r.xmin) FROM pg_rewrite r JOIN pg_class c ON c.oid = r.ev_class WHERE c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'constraint', oid, xmin) FROM pg_constraint WHERE connamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'function', oid, xmin) FROM pg_proc WHERE pronamespace = 'public'::regnamespace
  UNION ALL SELECT concat_ws('/', 'type', oid, xmin) FROM pg_type WHERE typnamespace = 'public'::regnamespace) s(x)"""


class _Built:
    """建表脚本刚跑完的样子：有哪几张表，脚本自己放进去的几行，各个编号走到哪。"""

    def __init__(self, conn: psycopg.Connection):
        self.tables = [r[0] for r in conn.execute(
            "SELECT oid::regclass::text FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p') ORDER BY oid")]
        self.used = "SELECT array_remove(ARRAY[" + ", ".join(f"CASE WHEN EXISTS (SELECT FROM {t}) THEN '{t}' END" for t in self.tables) + "], NULL)"
        self.rows = []
        for t in conn.execute(self.used).fetchone()[0]:
            # 默认是「现在」的那几列不留：放回去的时候又是现在，和重新跑一遍脚本一样
            cols = conn.execute("SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) FROM pg_attribute LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum"
                                " WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND attgenerated = ''"
                                " AND coalesce(pg_get_expr(adbin, adrelid), '') NOT LIKE '%%now()%%'", (t,)).fetchone()[0]
            with conn.cursor().copy(f"COPY {t} ({cols}) TO STDOUT") as c:
                self.rows.append((f"COPY {t} ({cols}) FROM STDIN", b"".join(c)))
        self.numbers = self._numbers(conn)
        self.shape = conn.execute(SHAPE).fetchone()[0]

    @staticmethod
    def _numbers(conn: psycopg.Connection) -> dict[str, tuple[int, bool]]:
        return {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT format('%I.%I', schemaname, sequencename), coalesce(last_value, start_value), last_value IS NOT NULL FROM pg_sequences WHERE schemaname = 'public'")}

    def empty(self, conn: psycopg.Connection) -> None:
        """有行的表清空，脚本放进去的几行放回去，编号退回去。总账不许清空的那个触发器（028）先关上，清完就开。"""
        guards = conn.execute("SELECT tgrelid::regclass::text, quote_ident(tgname) FROM pg_trigger WHERE NOT tgisinternal AND tgtype & 32 <> 0 AND tgrelid = ANY(%s::regclass[])",
                              (self.tables,)).fetchall()
        with conn.transaction():
            for t, name in guards:
                conn.execute(f"ALTER TABLE {t} DISABLE TRIGGER {name}")
            if used := conn.execute(self.used).fetchone()[0]:
                conn.execute(f"TRUNCATE {', '.join(used)} CASCADE")
            for t, name in guards:
                conn.execute(f"ALTER TABLE {t} ENABLE TRIGGER {name}")
            for copy, data in self.rows:
                with conn.cursor().copy(copy) as c:
                    c.write(data)
            for name, now in self._numbers(conn).items():
                if now != self.numbers[name]:
                    conn.execute("SELECT setval(%s::regclass, %s, %s)", (name, *self.numbers[name]))
        self.shape = conn.execute(SHAPE).fetchone()[0]


_built: dict[str, _Built] = {}


def fresh(dsn: str) -> None:
    """一个刚建好表的空测试库，每个测试前都要一次。头一次，和上一个测试动过表、索引、触发器、函数的时候：清空，建表脚本从头跑一遍（要一秒左右）。
    别的时候表和刚建好时一模一样（SHAPE），只把有行的清空、脚本自己放的几行放回去（几十毫秒）：测试用的时间原来一半以上花在一遍遍建一样的表上。"""
    conn = hold(dsn)
    check(conn)
    if (b := _built.get(dsn)) and conn.execute(SHAPE).fetchone()[0] == b.shape:
        return b.empty(conn)
    reset(dsn)
    migrate(dsn)
    _built[dsn] = _Built(conn)


def approve(dsn: str, *urls: str) -> None:
    """Approve every source for every activity and device, at the model addresses most tests give and at urls.
    For tests and evaluations that are about something else: tests/test_authorization.py starts without it."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = [("collect", "this-machine"), ("retain", "this-machine"), ("access", "*"),
                *((a, at) for a in ("analyze", "disclose") for at in (LAN, CLOUD)), ("analyze", "this-machine"),
                *(("disclose", at) for at in SERVICES)]
        conn.cursor().executemany("INSERT INTO permissions (source, activity, party, effect) VALUES ('*', %s, %s, 'allow')", rows)
    declare(dsn, MODEL, LAN)
    declare(dsn, "http://127.0.0.1:11434/v1", "this-machine")          # and the embedding address
    for url in urls:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            if (at := authorization.load(conn).destination(url)).startswith("external:"):
                conn.cursor().executemany("INSERT INTO permissions (source, activity, party, effect) VALUES ('*', %s, %s, 'allow')",
                                          [("analyze", at), ("disclose", at)])
                continue
        declare(dsn, url, LAN)


def known(conn: psycopg.Connection, source: str) -> None:
    """The archive has this source. For tests that write derived rows directly: an upload registers it otherwise, and reads return only known sources."""
    conn.execute("INSERT INTO sources (source_id) VALUES (%s) ON CONFLICT DO NOTHING", (source,))


def declare(dsn: str, url: str, destination: str) -> str:
    """A fake server on this machine stands for destination (LAN or CLOUD). Returns url, to use in place."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        authorization.declare(conn, url, destination)
    return url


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
        if number <= "024":                                  # 024 起这一行还要写回执
            conn.execute("INSERT INTO batches (batch_sha256, device_id, record_count, new_records, byte_size, object_key)"
                         " SELECT 'x', device_id, 5, 3, 1, 'inbox/x' FROM devices LIMIT 1")
        yield conn, lambda: run([p for p in scripts if p.name >= number])


def admin(dsn: str, dbname: str = "postgres") -> psycopg.Connection:
    """用超级用户连 dsn 那个 PostgreSQL，不核对：和 `psql postgres` 一个身份，这台 Mac 的用户名，不用密码。只给建库用。"""
    at = {k: v for k, v in conninfo_to_dict(dsn).items() if k in ("host", "hostaddr", "port")}
    return _connect(psycopg.Connection, dbname=dbname, autocommit=True, **at)


def create(dsn: str) -> None:
    """没有这个库就建一个，归测试角色，装好 vector 扩展，打上标记；没有测试角色先建角色。已经有的库不动，也不替它打标记：不对的照样报错。

    扩展要超级用户才能装，所以在这里装，装在 public 以外：清空 public 时它还在，升级脚本里的 CREATE EXTENSION IF NOT EXISTS 就什么都不用做。
    标记最后打：建到一半断了，那个库没有标记，谁都不会用它。"""
    d = conninfo_to_dict(dsn)
    name, user = d.get("dbname", ""), d.get("user")
    if not NAME.fullmatch(name) or name == production():
        raise NotATestDatabase(f"不建 {name}：测试库叫 local_helper_test…… 或 local_helper_e2e，不能是 .env 里正式用的那个。")
    if user != ROLE:
        raise NotATestDatabase(f"不建 {name}：测试用 {ROLE} 这个角色，DSN 里写的是 {user}。用户和密码都写 {ROLE}，见 docs/mac.md 第 3 步。")
    role, db = sql.Identifier(ROLE), sql.Identifier(name)
    with admin(dsn) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone():
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN CREATEDB PASSWORD {}").format(role, sql.Literal(ROLE)))
        if strong := too_strong(conn, ROLE):
            raise NotATestDatabase(f"不建 {name}：{strong}。")
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(db, role))
            with admin(dsn, name) as new, new.transaction():
                new.execute("CREATE SCHEMA extensions")
                new.execute(sql.SQL("GRANT USAGE ON SCHEMA extensions TO {}").format(role))
                new.execute("CREATE EXTENSION vector SCHEMA extensions")
                new.execute(sql.SQL("ALTER DATABASE {} SET search_path = public, extensions").format(db))
                new.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(db, sql.Literal(MARK)))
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
    print(f"{sys.argv[2]} 有了，归 {ROLE}，打着测试标记")
