"""测试库的入口（testdb.py）：连错了库，第一条会写的语句以前就停下。

拿来试的只有测试库自己：去掉标记（用完补回）、或者当它是 .env 里正式用的那个。正式库连都不连。"""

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

ROOT = Path(__file__).resolve().parent.parent
NAME = conninfo_to_dict(DSN)["dbname"]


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
        testdb.reset(DSN.replace(f"/{NAME}", f"/local_helper_test_written?dbname={NAME}"))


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


@contextmanager
def another_program() -> Iterator[subprocess.Popen]:
    """占着这个库的另一个程序：这个进程先放开，它不是这个进程的上级。"""
    testdb._held.pop(DSN).close()
    p = subprocess.Popen([sys.executable, "-c", "import sys, testdb; testdb.hold(testdb.DSN); print('占着', flush=True); sys.stdin.read()"],
                         cwd=ROOT / "tests", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "占着\n"
        yield p
    finally:
        p.kill()
        p.communicate()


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
    nowhere = {f"LOCAL_HELPER_{k}": "http://127.0.0.1:9/v1" for k in ("VISION_URL", "EMBED_URL")} | {"LOCAL_HELPER_VISION_MODEL": "编的"}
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
    """清库、删库、建库只在 testdb.py 里；断连接只断自己这个库的。"""
    found = [(name, m[0]) for name, text in [*sources("tests", "scripts", "collectors", "errand", "app", "launchd", "local_helper"),
                                             *((n, (ROOT / n).read_text()) for n in ("ask", "do"))]
             for m in re.finditer(r"(?i)\b(?:(?:drop|create|alter)\s+(?:schema|database)|dropdb|createdb|truncate\s+\S+|delete\s+from\s+records)\b", text)
             # 投影器清自己从总账算出来的表；028 里的是拦它的触发器
             if not (m[0].startswith("TRUNCATE ") and name.startswith("local_helper/projections/"))
             and not (name == "local_helper/sql/028_append_only.sql" and m[0] == "TRUNCATE ON")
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
