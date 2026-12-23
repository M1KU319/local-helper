"""测试库的入口（testdb.py）：连错了库，第一条会写的语句以前就停下。

拿来试的只有测试库自己：去掉标记（用完补回）、或者当它是 .env 里正式用的那个。正式库连都不连。"""

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
import testdb
from conftest import DSN
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from local_helper.config import Settings
from local_helper.db import make_pool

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
    monkeypatch.setattr(testdb, "NAME", testdb.re.compile("local_helper_test_written"))
    with pytest.raises(testdb.NotATestDatabase, match=f"连到的是库 {NAME}"):
        testdb.reset(DSN.replace(f"/{NAME}", f"/local_helper_test_written?dbname={NAME}"))


@pytest.mark.parametrize("name", ["local_helper", "local_helper_", "local_helper_prod", "local_helper_e2e2", "local_helper_testé", "postgres",
                                  "my_local_helper_test", "local_helper_test\n", "LOCAL_HELPER_TEST", ""])
def test_names_that_are_not_test_databases(name):
    assert not testdb.NAME.fullmatch(name)
    with pytest.raises(testdb.NotATestDatabase, match="不建"):
        testdb.create(make_conninfo(DSN, dbname=name))


def test_nothing_in_a_test_process_connects_anywhere_else(kept, caplog):
    """不经清库的那一步，直接起连接池、直接连：一样连不上。"""
    with unmarked():
        with pytest.raises(testdb.NotATestDatabase):
            psycopg.Connection.connect(DSN)
        pool = psycopg.Connection                            # 连接池叫的就是它
        assert make_pool.__globals__["ConnectionPool"].__init__.__kwdefaults__["connection_class"] is pool
        monkey = pytest.MonkeyPatch()
        monkey.setattr("psycopg_pool.ConnectionPool.open", lambda self, wait, timeout: None)
        try:
            p = make_pool(DSN)
        finally:
            monkey.undo()
        with pytest.raises(testdb.NotATestDatabase):
            p._connect()


def test_the_environment_of_the_terminal_does_not_leak_in(monkeypatch):
    for k in ("LOCAL_HELPER_DSN", "LOCAL_HELPER_BLOB_DIR", "LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN", "LOCAL_HELPER_APNS_TEAM_ID"):
        monkeypatch.setenv(k, "正式的")
    monkeypatch.setenv("LOCAL_HELPER_TEST_DSN", DSN)
    testdb.forget_env()
    s = Settings.from_env()
    assert (s.dsn, s.blob_dir, s.apns_team_id) == (DSN, Settings().blob_dir, None)
    assert "正式的" not in os.environ.values() and os.environ["LOCAL_HELPER_TEST_DSN"] == DSN


def test_pytest_stops_at_the_first_test(kept):
    with unmarked():
        r = subprocess.run([sys.executable, "-O", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_end_to_end.py"], cwd=ROOT,
                           env={**os.environ, "LOCAL_HELPER_TEST_DSN": DSN}, capture_output=True, text=True)
    assert r.returncode == 1 and "没有测试标记" in r.stdout and "1 error in" in r.stdout and "failed" not in r.stdout, r.stdout + r.stderr
