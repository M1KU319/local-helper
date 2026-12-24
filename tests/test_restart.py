"""8090 的接口重启以后（docs/秘书网关.md）：经它问的、上次没答完的那一轮补写成 interrupted。真的 uvicorn，照 plist 的参数。话是编的。"""

from __future__ import annotations

import contextlib
import threading

import plists
import pytest
import uvicorn
from conftest import DSN
from test_secretary import lh, uid  # noqa: F401 —— lh 是夹具

from local_helper import api, gateway
from local_helper.config import Settings
from local_helper.secretary import CONVERSATION, GATEWAY, SERVER, ledger


def head(env, ext_id: str) -> dict:
    return env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY t_captured DESC, seq DESC LIMIT 1", ext_id)


def write(env, conv: str, turn: int, status: str, device: str = GATEWAY) -> None:
    rec = {"conversation": conv, "turn": turn, "question": "编的问题", "status": status, "codes": [], "outgoing": {"messages": []}, "cloud_called": True}
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, device, [ledger.record(gateway.TURN, f"{conv}/{turn}", rec, ledger.now_ms(), source=gateway.SOURCE)], 10**7)


def restart(env, tmp_path) -> uvicorn.Server:
    """起一次、停掉；返回那个 server。"""
    settings = Settings(dsn=DSN, blob_dir=str(tmp_path / "archive"), diary_dir=str(tmp_path / "总结"), dictionary=str(tmp_path / "词典.md"),
                        erase_rules=str(tmp_path / "删除规则.md"), about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md"))
    s = uvicorn.Server(plists.config("api", api.create_app(settings, embedder=None), port=0, log_config=None))

    def run():
        with contextlib.suppress(SystemExit):              # 起不来时 uvicorn 这样退出
            s.run()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    while not s.started and t.is_alive():
        t.join(0.01)
    s.should_exit = True
    t.join(10)
    return s


def test_a_turn_cut_off_by_a_restart_is_closed(env, tmp_path):
    write(env, "c1", 1, "done")
    write(env, "c1", 2, "sent")
    assert restart(env, tmp_path).started
    p = head(env, "c1/2")
    assert (p["status"], p["error"], p["error_code"], p["cloud_called"], p["question"]) == ("failed", "interrupted", "interrupted", True, "编的问题")
    assert head(env, "c1/1")["status"] == "done"
    with env.pool.connection() as conn:
        assert gateway.next_turn(conn, "c1") == 3
    n = env.scalar("SELECT count(*) FROM records")
    restart(env, tmp_path)                                                  # 再起一次：没有要补的
    assert env.scalar("SELECT count(*) FROM records") == n


def test_turns_of_the_app_are_left_to_its_own_entrance(env, tmp_path):
    """App 的对话由 8091 补写（server.recover）；它可能正在答，8090 重启不能把它写成没答完。"""
    conv = uid()
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "编的"}, ledger.now_ms())], 10**7)
    write(env, conv, 1, "sent")
    assert restart(env, tmp_path).started
    assert head(env, f"{conv}/1")["status"] == "sent"


def test_the_interface_does_not_start_when_that_fails(env, tmp_path, monkeypatch, capfd, caplog):
    """补写不成：不开端口，退出（launchd 再拉起来）；日志里没有内容。"""
    def boom(*_a, **_k):
        raise RuntimeError("编的：李小满的药在银杏路")
    write(env, "c1", 1, "sent")
    monkeypatch.setattr(ledger, "append", boom)
    s = restart(env, tmp_path)
    out = capfd.readouterr()
    text = caplog.text + out.out + out.err
    assert not s.started and "李小满" not in text and "RuntimeError（test_restart.py:" in text
