"""命令行（local-helper …、local-helper secretary …）：没办成就说没办成，退出码不是 0。真的数据库，例子是编的。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
import pytest
from conftest import DSN
from test_secretary import lh  # noqa: F401 —— 夹具

from local_helper import auth, db
from local_helper.cli import main
from local_helper.secretary import cli


@pytest.fixture(autouse=True)
def to_the_test_database(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", str(tmp_path / "archive"))


@pytest.mark.parametrize("command", [["revoke"], ["secretary", "revoke"]])
def test_revoking_a_device_that_is_not_there_fails_and_lists_the_ones_that_are(lh, env, capsys, command):      # noqa: F811
    c = lh.client(name="编的手机")
    with env.pool.connection() as conn, conn.transaction():
        mac = auth.create_device(conn, "编的搬运器", "server")
        auth.create_token(conn, mac, ["write"])
    wrong = c.device_id[:-1] + ("0" if c.device_id[-1] != "0" else "1")      # 抄错一位
    assert main([*command, wrong]) == 1
    out = capsys.readouterr()
    assert "吊销了" not in out.out + out.err and "作废" not in out.out + out.err
    assert wrong in out.err and c.device_id in out.err and "编的手机" in out.err and mac in out.err and "编的搬运器" in out.err
    assert "dev_secretary" not in out.err                                    # 程序自己用的不列
    c.hello()                                                                # 那台还能用，他得知道


@pytest.mark.parametrize("command", [["revoke"], ["secretary", "revoke"]])
def test_revoking_says_which_one_and_twice_keeps_the_first_time(lh, env, capsys, command):      # noqa: F811
    c = lh.client(name="编的手机")
    assert main([*command, c.device_id]) == 0
    assert c.device_id in (first := capsys.readouterr().out) and "编的手机" in first
    at = env.scalar("SELECT revoked_at FROM devices WHERE device_id = %s", c.device_id)
    assert at and main([*command, c.device_id]) == 0
    assert env.scalar("SELECT revoked_at FROM devices WHERE device_id = %s", c.device_id) == at


@pytest.mark.parametrize("at,utc", [
    ("2026-12-28T09:00+08:00", "2026-12-28T01:00Z"), ("2026-12-28T09:00Z", "2026-12-28T09:00Z"),      # 写了偏移的照偏移算
    ("2026-07-28T09:00", "2026-07-28T08:00Z"), ("2026-12-28T09:00", "2026-12-28T09:00Z")])            # 没写的是 --tz 的当地时刻
def test_a_time_with_an_offset_is_that_moment(lh, env, capsys, at, utc):      # noqa: F811
    assert main(["secretary", "remind", "--at", at, "--tz", "Europe/London", "--repeat", "daily", "--until", "2027-01-03T08:30+08:00", "编的：吃药"]) == 0
    p = env.scalar("SELECT payload FROM records WHERE kind = 'chat.reminder' ORDER BY seq DESC LIMIT 1")
    assert p["due_ms"] == datetime.fromisoformat(utc).timestamp() * 1000 and p["tz"] == "Europe/London"
    assert "UNTIL=20270103T003000" in p["repeat"]["rule"]                     # 8:30+08:00 是伦敦的 0:30
    assert f"{datetime.fromisoformat(utc).astimezone(ZoneInfo('Europe/London')):%Y-%m-%d %H:%M}:00（Europe/London）" in capsys.readouterr().out


@pytest.mark.parametrize("start", ["2026-10-25T00:30+01:00", "2027-03-28T00:30+00:00"])                 # 伦敦这一夜往回拨、往前拨
def test_two_hours_from_now_is_two_hours_when_the_clocks_change(lh, env, monkeypatch, start):      # noqa: F811
    now = datetime.fromisoformat(start)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(cli, "datetime", Clock)
    p = cli.remind(env.pool, lh.settings, "编的：关炉子", within="2h", tz="Europe/London")
    assert p["due_ms"] / 1000 - now.timestamp() == 2 * 3600


def test_a_failed_upgrade_leaves_nothing_half_done(env, tmp_path, monkeypatch):
    """migrate：没跑过的脚本一起提交。后一个出错，前一个也不留下。"""
    (tmp_path / "901_a.sql").write_text("CREATE TABLE made_up (x int)")
    (tmp_path / "902_b.sql").write_text("SELECT 1/0")
    monkeypatch.setattr(db, "SQL_DIR", tmp_path)
    with pytest.raises(psycopg.errors.DivisionByZero):
        db.migrate(DSN)
    assert env.scalar("SELECT to_regclass('made_up') IS NULL") and env.scalar("SELECT max(version) FROM schema_migrations") < 900
