"""命令行（local-helper …、local-helper secretary …）：没办成就说没办成，退出码不是 0。真的数据库，例子是编的。"""

from __future__ import annotations

import pytest
from conftest import DSN
from test_secretary import lh  # noqa: F401 —— 夹具

from local_helper import auth
from local_helper.cli import main


@pytest.fixture(autouse=True)
def to_the_test_database(monkeypatch):
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)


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
