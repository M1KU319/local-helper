"""测试库的入口（testdb.py）：连错了库、用错了角色，第一条会写的语句以前就停下。

拿来试的只有测试库自己（去掉标记，用完补回；或者当它是 .env 里正式用的那个），和两个现建现删的库（SPARE、HIS）。正式库连都不连。"""

import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
import testdb
from conftest import DSN
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool

from local_helper.config import PATHS, Settings
from local_helper.db import migrate

ROOT = Path(__file__).resolve().parent.parent
NAME = conninfo_to_dict(DSN)["dbname"]
SPARE, HIS = "local_helper_test_role", "local_helper_test_role2"        # 试建库用的；当他的正式库用的


def raw(**over) -> psycopg.Connection:
    """不核对的连接：看库里还在不在、改标记用。"""
    return testdb._connect(psycopg.Connection, make_conninfo(DSN, **over), autocommit=True)


def mark(conn: psycopg.Connection, text: str | None) -> None:
    conn.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(NAME), sql.Literal(text)))


@pytest.fixture()
def kept() -> Iterator[None]:
    """库里放一张表；测完它还得在。"""
    testdb.reset(DSN)
    with raw() as c:
        c.execute("CREATE TABLE precious (x int)")
        c.execute("INSERT INTO precious VALUES (1)")
        yield
        assert c.execute("SELECT x FROM precious").fetchall() == [(1,)]
        assert c.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall() == [("precious",)]


@contextmanager
def unmarked() -> Iterator[None]:
    with raw() as c:
        mark(c, None)
        try:
            yield
        finally:
            mark(c, testdb.MARK)


def test_reset_clears_a_marked_test_database_and_the_mark_stays(env):
    assert env.scalar("SELECT count(*) FROM devices")
    testdb.reset(DSN)
    with psycopg.connect(DSN) as c:
        assert c.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone() == (0,)
        assert c.execute("SELECT to_regnamespace('public_visible')").fetchone() == (None,)       # 036 放视图的那个也清掉
    testdb.reset(DSN)


def test_a_database_without_the_mark_is_not_touched(kept):
    with unmarked():
        for use in (testdb.reset, testdb.create, psycopg.connect):
            with pytest.raises(testdb.NotATestDatabase, match=f"{NAME}，不是测试库：它没有测试标记"):
                use(DSN)
    with raw() as c:                                        # 别的字不算标记
        try:
            mark(c, "test")
            with pytest.raises(testdb.NotATestDatabase):
                testdb.reset(DSN)
        finally:
            mark(c, testdb.MARK)


def test_the_database_in_env_is_never_a_test_database(kept, monkeypatch, tmp_path):
    """名字像测试库、标记也打上了，可它就是 .env 里正式用的那个。"""
    monkeypatch.setattr(testdb, "home", lambda: tmp_path)
    for line in (f"LOCAL_HELPER_DSN=postgresql://u:secret@h/{NAME}", f'export LOCAL_HELPER_DSN="host=h dbname={NAME} password=secret"',
                 f"LOCAL_HELPER_DSN=postgresql://{NAME}:secret@h:1"):                                    # 最后一种没写库名：连的是和用户同名的那个
        (tmp_path / ".env").write_text(line + "\n")
        for use in (testdb.reset, testdb.create):
            with pytest.raises(testdb.NotATestDatabase) as e:
                use(DSN)
            assert ".env 里正式用的" in str(e.value) and "secret" not in str(e.value)
    (tmp_path / ".env").write_text("LOCAL_HELPER_DSN=secret 读不懂\n")
    with pytest.raises(testdb.NotATestDatabase, match="读不懂") as e:
        testdb.reset(DSN)
    assert "secret" not in str(e.value) and e.value.__suppress_context__
    (tmp_path / ".env").unlink()                            # 没有 .env：正式的是代码里默认的那个
    assert testdb.production() == "local_helper"


def test_what_counts_is_the_database_actually_connected_to(kept, monkeypatch):
    """DSN 里写着测试库的名字，连到的是另一个。"""
    monkeypatch.setattr(testdb, "NAME", re.compile("local_helper_test_written"))
    with pytest.raises(testdb.NotATestDatabase, match=f"连到的是库 {NAME}"):
        testdb.reset(f"{DSN.rpartition('/')[0]}/local_helper_test_written?dbname={NAME}")


@pytest.mark.parametrize("name", ["local_helper", "local_helper_", "local_helper_prod", "local_helper_e2e2", "local_helper_testé", "postgres",
                                  "my_local_helper_test", "local_helper_test\n", "LOCAL_HELPER_TEST", ""])
def test_names_that_are_not_test_databases(name):
    assert not testdb.NAME.fullmatch(name)
    with pytest.raises(testdb.NotATestDatabase, match="不建"):
        testdb.create(make_conninfo(DSN, dbname=name))


def test_nothing_in_a_test_process_connects_anywhere_else(kept):
    """不经清库的那一步，直接连、直接起连接池：一样连不上。"""
    with unmarked():
        for connect in (psycopg.connect, ConnectionPool(DSN, open=False).connection_class.connect):
            with pytest.raises(testdb.NotATestDatabase):
                connect(DSN)


@pytest.fixture()
def his(monkeypatch, tmp_path) -> Iterator[psycopg.Connection]:
    """现建一个库当他的正式库，谁都连得上（刚 createdb 出来就是这样）。给出超级用户的连接。两个库的名字写死，几份测试同时跑就排队用，用完删掉。"""
    assert NAME not in (SPARE, HIS)
    (tmp_path / ".env").write_text(f"LOCAL_HELPER_DSN=postgresql://u:secret@h/{HIS}\n")
    monkeypatch.setattr(testdb, "home", lambda: tmp_path)
    with testdb.admin(DSN) as c:
        c.execute("SELECT pg_advisory_lock(%s)", (testdb.LOCK,))
        try:
            for name in (SPARE, HIS):                       # 上一次被杀在半路，留下的
                c.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(HIS)))
            yield c
        finally:
            for name in (SPARE, HIS):
                c.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def revoke(c: psycopg.Connection) -> None:
    """docs/mac.md 第 2 步收回权限的那一条，库名换成 HIS。"""
    command = re.search(r'^psql postgres -c "(REVOKE CONNECT ON DATABASE )local_helper( FROM PUBLIC;)"', (ROOT / "docs/mac.md").read_text(), re.M)
    c.execute(command[1] + HIS + command[2])


def test_the_role_of_the_tests_cannot_enter_his_database(kept, his):
    """没引入 testdb 的程序拿着测试的 DSN、改了库名：数据库不让进。权限收回以前，测试一步都不走。"""
    for use in (testdb.reset, testdb.create, psycopg.connect):
        with pytest.raises(testdb.NotATestDatabase, match=f"角色 {testdb.ROLE} 有权连 .env 里正式用的那个库") as e:
            use(DSN)
        assert HIS not in str(e.value) and "secret" not in str(e.value)
    revoke(his)
    with pytest.raises(psycopg.OperationalError, match="CONNECT privilege"):
        raw(dbname=HIS)
    with raw() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):       # 能建库，也不能照着它复制一个出来
        c.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(SPARE), sql.Identifier(HIS)))
    testdb.verify(DSN)


def test_a_superuser_is_refused(kept):
    with testdb.admin(DSN, NAME) as c:
        dsn = make_conninfo(DSN, user=c.info.user)
        for use in (testdb.reset, psycopg.connect):
            with pytest.raises(testdb.NotATestDatabase, match=f"角色 {c.info.user} 是超级用户"):
                use(dsn)
        with pytest.raises(testdb.NotATestDatabase, match=f"测试用 {testdb.ROLE} 这个角色"):
            testdb.create(dsn)
        c.execute("BEGIN")                                  # 自己不是，可它能变成一个是的。check 自己回滚，这个角色从来没有提交过
        c.execute("CREATE ROLE local_helper_test_boss SUPERUSER")
        c.execute(sql.SQL("GRANT local_helper_test_boss TO {}").format(sql.Identifier(testdb.ROLE)))
        c.execute(sql.SQL("SET LOCAL SESSION AUTHORIZATION {}").format(sql.Identifier(testdb.ROLE)))
        with pytest.raises(testdb.NotATestDatabase, match=f"角色 {testdb.ROLE} 是超级用户（或者能变成超级用户）"):
            testdb.check(c)
        assert c.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'local_helper_test_boss'").fetchone() == (0,)


def test_create_makes_a_database_the_tests_can_clear_and_build_again(his):
    dsn, spare = make_conninfo(DSN, dbname=SPARE), sql.Identifier(SPARE)

    def there() -> tuple | None:
        return his.execute("SELECT pg_get_userbyid(datdba)::text, shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", (SPARE,)).fetchone()
    with pytest.raises(testdb.NotATestDatabase, match=f"不建 {SPARE}：角色 {testdb.ROLE} 有权连"):
        testdb.create(dsn)
    assert there() is None
    revoke(his)
    his.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(spare, sql.Identifier(testdb.ROLE)))          # 建到一半断了，剩下的就是这个
    with pytest.raises(testdb.NotATestDatabase, match="没有测试标记"):
        testdb.create(dsn)
    his.execute(sql.SQL("DROP DATABASE {}").format(spare))
    testdb.create(dsn)
    assert there() == (testdb.ROLE, testdb.MARK)
    try:
        for _ in range(2):                                  # 清空以后 vector 还在，升级脚本从头再跑一遍
            testdb.reset(dsn)
            assert migrate(dsn)[0] == 1
        with psycopg.connect(dsn) as c:
            assert c.execute("SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'vector'").fetchone() == ("extensions",)
    finally:
        testdb._held.pop(dsn).close()
    testdb.create(dsn)                                      # 已经有的不动
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT count(*) FROM schema_migrations").fetchone() != (0,)
    his.execute(sql.SQL("ALTER DATABASE {} OWNER TO CURRENT_USER").format(spare))
    for use in (testdb.reset, testdb.create):
        with pytest.raises(testdb.NotATestDatabase, match=f"测试库 {SPARE} 归角色 {his.info.user}，不归 {testdb.ROLE}.*dropdb {SPARE} && python tests/testdb.py create {SPARE}"):
            use(dsn)


@contextmanager
def another_program(take: str = "testdb.hold(testdb.DSN)") -> Iterator[subprocess.Popen]:
    """占着这个库（或者 take 占的那个）的另一个程序：这个进程先放开，它不是这个进程的上级。"""
    testdb.hold(DSN)
    testdb._held.pop(DSN).close()
    p = subprocess.Popen([sys.executable, "-c", f"import sys, testdb; {take}; print('占着', flush=True); sys.stdin.read()"],
                         cwd=ROOT / "tests", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "占着\n"
        yield p
    finally:
        p.kill()
        p.communicate()


def test_a_vacated_database_has_nobody_connected_and_is_still_taken(his):
    """恢复演练的目标：清空以前先看有没有人占着，清空以后自己不连着，可别的程序还是占不到它，也清不掉。"""
    revoke(his)
    dsn, there = make_conninfo(DSN, dbname=SPARE), f"testdb.make_conninfo(testdb.DSN, dbname='{SPARE}')"

    def connected() -> tuple:
        return his.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = %s", (SPARE,)).fetchone()

    def versions() -> int:
        with psycopg.connect(dsn) as c:
            return len(c.execute("SELECT version FROM schema_migrations").fetchall())
    testdb.create(dsn)
    built = len(migrate(dsn))
    with raw(dbname=SPARE), pytest.raises(testdb.InUse, match=f"库 {SPARE} 上有别的连接"):      # 没占，可是连着：也不清
        testdb.vacate(dsn)
    assert dsn not in testdb._held and versions() == built
    with another_program(f"testdb.hold({there})") as p:     # 别人正占着：不清
        with pytest.raises(testdb.InUse, match=re.escape(f"库 {SPARE} 正有人在用：进程 {p.pid}（")):
            testdb.vacate(dsn)
        assert dsn not in testdb._held and versions() == built
    with another_program(f"testdb.vacate({there}); testdb.migrate({there}); testdb.quiet({there})") as p:       # 别人清空过、没连着：一样占着
        assert connected() == (0,)
        for use in (testdb.reset, testdb.vacate):
            with pytest.raises(testdb.InUse, match=re.escape(f"进程 {p.pid}（")):
                use(dsn)
        assert versions() == built
    until = time.monotonic() + 10
    while his.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND objid = (SELECT oid FROM pg_database WHERE datname = %s)",
                      (testdb.AWAY, SPARE)).fetchone() != (0,):
        assert time.monotonic() < until                     # 它没了，占也没了
        time.sleep(0.01)
    for _ in range(2):                                      # 自己占着的，再清一次也行
        testdb.vacate(dsn)
        assert connected() == (0,) and dsn not in testdb._held
        with psycopg.connect(dsn) as c:
            assert c.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone() == (0,)
            assert c.execute("SELECT to_regnamespace('public_visible')").fetchone() == (None,)
        testdb.quiet(dsn)


@pytest.mark.parametrize("same", [DSN, make_conninfo(DSN, application_name="another spelling")])
def test_the_database_that_records_the_claims_is_never_vacated(monkeypatch, same):
    """换个写法也认得出是同一个库；连都没连，所以什么都没动。"""
    monkeypatch.setattr(testdb, "hold", lambda _: pytest.fail("connected"))
    with pytest.raises(testdb.InUse, match=f"库 {NAME} 是 LOCAL_HELPER_TEST_DSN 自己"):
        testdb.vacate(same)


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *cmd], cwd=ROOT, capture_output=True, text=True)


def test_a_database_someone_else_is_using_is_not_touched(kept):
    with another_program() as p:
        busy = f"库 {NAME} 正有人在用：进程 {p.pid}（"
        with pytest.raises(testdb.InUse, match=re.escape(busy) + ".*testdb.hold.*）。什么都没动"):
            testdb.reset(DSN)
        assert DSN not in testdb._held                      # 没占上，下一次还是要先占
        for cmd in (["-O", "scripts/bench.py"], ["-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_end_to_end.py"]):
            r = run(*cmd)                                   # 和它同一个上级，也不行
            assert r.returncode == 1 and busy in r.stdout + r.stderr, r.stdout + r.stderr


def test_a_killed_program_leaves_nothing_behind(kept):
    with another_program() as p, raw() as c:
        p.kill()
        until = time.monotonic() + 10
        while c.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND database = (SELECT oid FROM"
                        " pg_database WHERE datname = current_database())", (testdb.LOCK,)).fetchone() != (0,):
            assert time.monotonic() < until
            time.sleep(0.01)
        testdb.hold(DSN)


def test_a_child_may_use_the_database_its_parent_holds():
    testdb.reset(DSN)
    with raw() as c:
        c.execute("CREATE TABLE mine (x int)")
        r = run("-c", "import sys; sys.path.insert(0, 'tests'); import testdb; testdb.reset(testdb.DSN)")
        assert r.returncode == 0, r.stderr
        assert c.execute("SELECT to_regclass('mine')").fetchone() == (None,)


def test_the_environment_of_the_terminal_does_not_leak_in(monkeypatch):
    for k in ("LOCAL_HELPER_DSN", "LOCAL_HELPER_BLOB_DIR", "LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN", "LOCAL_HELPER_APNS_TEAM_ID", "SCREENPIPE_URL", "SCREENPIPE_TOKEN",
              "IMAP_PASSWORD", "ERRAND_RUN"):
        monkeypatch.setenv(k, "正式的")
    monkeypatch.setenv("LOCAL_HELPER_TEST_DSN", DSN)
    testdb.forget_env()
    s = Settings.from_env()
    assert (s.dsn, s.apns_team_id, s.screenpipe_url, s.screenpipe_token) == (DSN, None, "http://127.0.0.1:9", None)
    assert "正式的" not in os.environ.values() and os.environ["LOCAL_HELPER_TEST_DSN"] == DSN


def test_no_test_reaches_his_files():
    """他的词典、记住的事、文件库、日记、钥匙、配对的套接字：测试自己建的 Settings 没给的是空的，从环境变量来的指到一个建不出东西的地方。"""
    testdb.forget_env()
    assert {f for f, _ in PATHS.values() if getattr(Settings(), f)} == set()
    s = Settings.from_env()
    assert {f for f, default in PATHS.values() if default and getattr(s, f) != f"{testdb.NOWHERE}/{f}"} == set()
    with pytest.raises(OSError):
        Path(testdb.NOWHERE).mkdir()


def test_pytest_stops_at_the_first_test(kept):
    with unmarked():
        r = subprocess.run([sys.executable, "-O", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_end_to_end.py"], cwd=ROOT,
                           env={**os.environ, "LOCAL_HELPER_TEST_DSN": DSN}, capture_output=True, text=True)
    assert r.returncode == 1 and "没有测试标记" in r.stdout and "1 error in" in r.stdout and "failed" not in r.stdout, r.stdout + r.stderr


SCRIPTS = [["leak_eval.py", "--only", "c01"], ["inject_eval.py", "--part", "A", "--only", "a01"], ["public_eval.py", "--only", "d01"],
           ["local_answer_eval.py"], ["local_answer_eval.py", "--keep"], ["words_eval.py"], ["expert_eval.py"], ["expert_ask_eval.py"],
           ["errand_inject_eval.py", "--only", "a1"], ["bench.py"]]


def test_every_script_that_writes_stops_before_it_does(kept, tmp_path):
    """scripts/ 里会写库的，在没有标记的库上：没写、没清就退出。带 -O：assert 不算数。"""
    nowhere = {f"LOCAL_HELPER_{k}": "http://127.0.0.1:9/v1" for k in ("VISION_URL", "EMBED_URL")}
    with unmarked():
        running = [(cmd, subprocess.Popen([sys.executable, "-O", f"scripts/{cmd[0]}", *cmd[1:]], cwd=ROOT, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, text=True,
                                          env={**os.environ, **nowhere, "LOCAL_HELPER_TEST_DSN": DSN, "TMPDIR": str(tmp_path)}))
                   for cmd in SCRIPTS]
        for cmd, p in running:
            out = p.communicate()[0]
            assert p.returncode == 1 and f"连到的是库 {NAME}，不是测试库：它没有测试标记" in out.splitlines()[-1], (cmd, out[-2000:])


def test_there_is_no_default_database(kept):
    """没说用哪个库：测试和会写库的脚本都不往下走。"""
    for dsn in ({}, {"LOCAL_HELPER_TEST_DSN": ""}):
        env = {k: v for k, v in os.environ.items() if k != "LOCAL_HELPER_TEST_DSN"} | dsn
        running = [(cmd, subprocess.Popen([sys.executable, *cmd], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env))
                   for cmd in [["-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], ["tests/testdb.py", "create", NAME],
                               *([f"scripts/{c[0]}", *c[1:]] for c in SCRIPTS)]]
        for cmd, p in running:
            out = p.communicate()[0]
            assert p.returncode != 0 and "没有设 LOCAL_HELPER_TEST_DSN" in out and " passed" not in out, (cmd, out[-2000:])


def sources(*folders: str) -> Iterator[tuple[str, str]]:
    """这些文件夹里的程序：（相对路径，内容）。"""
    for folder in folders:
        for f in sorted((ROOT / folder).rglob("*")):
            if f.is_file() and ".build" not in f.parts and f != Path(__file__) and f != Path(testdb.__file__) and (       # .build：swift 编出来的
                    f.suffix in (".py", ".sh", ".mjs", ".js", ".sql", ".swift", ".yml", ".plist") or f.name in ("Makefile", "login")):
                yield str(f.relative_to(ROOT)), f.read_text()


def test_nothing_else_clears_or_drops_a_database():
    """清库、删库、建库、用超级用户连只在 testdb.py 里；断连接只断自己这个库的。"""
    found = [(name, m[0]) for name, text in [*sources("tests", "scripts", "collectors", "errand", "app", "launchd", "local_helper"),
                                             *((n, (ROOT / n).read_text()) for n in ("ask", "do"))]
             for m in re.finditer(r"(?i)\b(?:(?:drop|create|alter)\s+(?:schema|database)|dropdb|createdb|truncate\s+\S+|delete\s+from\s+records|testdb\.admin)\b", text)
             # 投影器清自己从总账算出来的表；028、036 里的是拦它的触发器，036 另外建放视图的 schema；test_authorization 试授权的两张表拦不拦得住
             if not (m[0].startswith("TRUNCATE ") and name.startswith("local_helper/projections/"))
             and (name, m[0]) not in {("local_helper/sql/028_append_only.sql", "TRUNCATE ON"), ("local_helper/sql/036_authorizations.sql", "TRUNCATE ON"),
                                      ("local_helper/sql/036_authorizations.sql", "CREATE SCHEMA"), ("tests/test_authorization.py", "TRUNCATE {table")}
             # 编的三个星期（life_clock.py）只动自己的那个 schema：拨过的钟
             and not (m[0] == "TRUNCATE life.clock" or re.match(r" IF (?:NOT )?EXISTS life\b", text[m.end():]))
             and not name == "tests/test_end_to_end.py"]                            # 那里试的是触发器拦不拦得住
    assert found == []
    for name, text in sources("tests", "scripts", "collectors", "errand", "app", "local_helper"):
        for m in re.finditer(r"pg_(?:terminate|cancel)_backend\((.{0,120})", text, re.S):
            assert m[1].startswith(("pid) FROM pg_stat_activity WHERE datname = current_database()", "pg_backend_pid())")), name        # 只断这个库的，或者只断它自己这一条


def test_every_script_that_can_reach_a_database_goes_through_testdb_or_only_reads():
    """scripts/ 里碰得到库的：引入 testdb（这个进程就只连得上测试库），或者在只读的事务里数正式的库。"""
    reach = {name: text for name, text in sources("scripts")
             if re.search(r"psycopg|make_pool|create_app|open_app|LOCAL_HELPER_DSN|\bbuild\(tmp", text)}
    only_reads = {name for name, text in reach.items() if 'conn.execute("SET TRANSACTION READ ONLY")' in text}
    assert only_reads == {f"scripts/{x}_stats.py" for x in ("name_scan", "names", "pseudonym")}
    through = {name for name, text in reach.items() if re.search(r"^import (testdb|leak_eval|errand_stage)\b", text, re.M)}
    assert set(reach) == only_reads | through


# ───────────── 测试之间只清空，不重新建（testdb.fresh） ─────────────

def everything(c: psycopg.Connection) -> dict[str, list]:
    """库里现在的样子：每一行（默认是「现在」的那几列只看有没有）、编号走到哪、表和列、索引、约束、触发器（开着没有）、函数、视图、类型。"""
    at = "relnamespace = 'public'::regnamespace"
    out = {k: sorted(map(repr, c.execute(q).fetchall())) for k, q in {
        "表": f"SELECT relname, relkind, relacl, reloptions FROM pg_class WHERE {at}",
        "列": f"SELECT relname, attname, format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, pg_get_expr(adbin, adrelid) FROM pg_class"
              f" JOIN pg_attribute ON attrelid = pg_class.oid AND NOT attisdropped LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum WHERE {at} AND attnum > 0",
        "索引": f"SELECT pg_get_indexdef(oid) FROM pg_class WHERE {at} AND relkind = 'i'",
        "视图": f"SELECT relname, pg_get_viewdef(oid) FROM pg_class WHERE {at} AND relkind = 'v'",
        "约束": "SELECT conrelid::regclass, conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE connamespace = 'public'::regnamespace",
        "触发器": f"SELECT pg_get_triggerdef(t.oid), tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = tgrelid WHERE {at} AND NOT tgisinternal",
        "函数": "SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace = 'public'::regnamespace",
        "类型": "SELECT typname FROM pg_type WHERE typnamespace = 'public'::regnamespace",
        "编号": "SELECT sequencename, start_value, last_value FROM pg_sequences WHERE schemaname = 'public'"}.items()}
    for t, cols in c.execute(
            f"SELECT quote_ident(relname), string_agg(CASE WHEN pg_get_expr(adbin, adrelid) LIKE '%now()%' THEN quote_ident(attname) || ' IS NULL' ELSE quote_ident(attname) END, ', ' ORDER BY attnum)"
            f" FROM pg_class JOIN pg_attribute ON attrelid = pg_class.oid AND NOT attisdropped LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum"
            f" WHERE {at} AND relkind = 'r' AND attnum > 0 GROUP BY relname").fetchall():
        out[f"行 {t}"] = sorted(map(repr, c.execute(f"SELECT {cols} FROM {t}").fetchall()))
    return out


def built(c: psycopg.Connection) -> list:
    """这几张表是哪一次建的。"""
    return c.execute("SELECT oid FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' ORDER BY oid").fetchall()


def test_an_emptied_database_is_the_same_as_a_new_one(env):
    """每个测试拿到的库：一行、一个编号都不差，总账照样不许删、不许清。"""
    testdb.reset(DSN)
    migrate(DSN)
    with raw() as c:
        new = everything(c)
    testdb.fresh(DSN)                                    # 上面自己重新建过，和记着的不是同一批表：从头建
    with raw() as c:
        assert everything(c) == new
        at = built(c)
        c.execute("INSERT INTO devices (device_id, name, platform) VALUES ('dev_x', 'x', 'server')")
        c.execute("INSERT INTO records (source_id, kind, ext_id, device_id, t_event, t_captured, payload, content_sha256, batch_sha256)"
                  " SELECT 's', 'k', g::text, 'dev_x', now(), now(), '{}', g::text, 'b' FROM generate_series(1, 50) g")
        c.execute("UPDATE devices SET name = 'y' WHERE device_id = 'dev_secretary'")
        c.execute("INSERT INTO permissions (source, activity, party, effect) VALUES ('s', 'collect', 'this-machine', 'allow')")
        c.execute("INSERT INTO destinations (endpoint, destination) VALUES ('127.0.0.1:1', 'this-machine')")
        c.execute("DELETE FROM synonyms")
        c.execute("DELETE FROM schema_migrations WHERE version = 1")
        with c.transaction(force_rollback=True):         # 没写成的也占掉编号
            c.execute("INSERT INTO events (type, data, source_id, kind, ext_id, record_seq, extractor, extractor_version) VALUES ('t', '{}', 's', 'k', '1', 1, 'x', 1)")
        assert everything(c)["编号"] != new["编号"]
    testdb.fresh(DSN)
    with raw() as c:
        assert everything(c) == new and built(c) == at
        for q in ("DELETE FROM records", "TRUNCATE records CASCADE"):
            with pytest.raises(psycopg.errors.RaiseException, match="不许删"):
                c.execute(q)
        for t in ("permissions", "destinations"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                c.execute(f"DELETE FROM {t}")
    with raw() as c:
        for (t,) in c.execute("SELECT oid::regclass::text FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'").fetchall():
            if t not in ("records", "permissions", "destinations"):
                c.execute(f"DELETE FROM {t}")            # 一行都不剩
    testdb.fresh(DSN)
    with raw() as c:
        assert everything(c) == new and built(c) == at


@pytest.mark.parametrize("change", [
    "ALTER TABLE records DISABLE TRIGGER records_append_only", "DROP TRIGGER records_append_only ON records",
    "CREATE OR REPLACE FUNCTION records_append_only() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'",
    "CREATE FUNCTION more() RETURNS int LANGUAGE sql AS 'SELECT 1'", "ALTER TABLE records ALTER t_received SET DEFAULT now() - interval '1 day'",
    "ALTER TABLE devices ADD COLUMN more int", "ALTER TABLE devices RENAME COLUMN name TO named", "ALTER TABLE devices ALTER name DROP NOT NULL",
    "ALTER TABLE devices ADD CONSTRAINT more CHECK (true)", "ALTER TABLE devices SET (fillfactor = 50)", "GRANT SELECT ON devices TO PUBLIC",
    "CREATE TABLE more (x int)", "DROP TABLE synonyms", "CREATE INDEX more ON records (kind)", "DROP INDEX {index}", "CREATE VIEW more AS SELECT 1 AS x",
    "CREATE SEQUENCE more", "CREATE TYPE more AS ENUM ('a')"])
def test_what_a_test_did_to_the_tables_themselves_is_gone_for_the_next(change):
    testdb.fresh(DSN)
    with raw() as c:
        new, at = everything(c), built(c)
        index, = c.execute("SELECT indexrelid::regclass::text FROM pg_index JOIN pg_class ON pg_class.oid = indexrelid WHERE relnamespace = 'public'::regnamespace"
                           " AND NOT indisunique ORDER BY 1 LIMIT 1").fetchone()
        c.execute(change.format(index=index))
        assert everything(c) != new
    testdb.fresh(DSN)
    with raw() as c:
        assert everything(c) == new and built(c) != at
