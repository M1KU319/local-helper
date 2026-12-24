"""常驻任务照 launchd/ 里的参数原样起（只换端口、环境变量）：起不来就要退出，launchd 才会再拉起来。不许端口开着、什么都不干。"""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import psycopg
import pytest
from plists import argv
from test_secretary import DSN

from local_helper.secretary.server import ONE_ENTRANCE

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def start(name: str, tmp: Path, dsn: str) -> subprocess.Popen:
    args = argv(name)
    if "--port" in args:
        args[args.index("--port") + 1] = str(free_port())
    keys = tmp / "secretary"
    keys.mkdir(mode=0o700, exist_ok=True)                                 # 目录已有：不跑 tmutil
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "PYTHONPATH": str(ROOT), "LOCAL_HELPER_DSN": dsn,
           "LOCAL_HELPER_BLOB_DIR": str(tmp / "blobs"), "LOCAL_HELPER_SECRETARY_DIR": str(keys),
           "LOCAL_HELPER_DIARY_DIR": str(tmp / "总结"), "LOCAL_HELPER_DICTIONARY": str(tmp / "词典.md"),
           "LOCAL_HELPER_PAIR_SOCKET": str(tmp / "pair.sock"), "LOCAL_HELPER_ABOUT_ME": str(tmp / "关于我.md"),
           "LOCAL_HELPER_HABITS": str(tmp / "我的习惯.md"), "LOCAL_HELPER_CHECKLIST": str(tmp / "检查清单.md"),
           "LOCAL_HELPER_ERASE_RULES": str(tmp / "删除规则.md"), "LOCAL_HELPER_ERRAND_DIR": str(tmp / "errand"),
           "LOCAL_HELPER_URL": "http://127.0.0.1:9", "LOCAL_HELPER_TOKEN": "fake"}
    return subprocess.Popen(args, cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def ended(p: subprocess.Popen, timeout: float) -> str:
    """等它自己退出，返回它写的日志；没退出就是空壳。"""
    try:
        return p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        p.kill()
        out = p.communicate()[0]
        pytest.fail(f"没有退出，还开着：{out[-600:]}")


def test_everything_that_needs_the_database_exits_when_it_is_not_there(tmp_path):
    """开机时 PostgreSQL 还没起来：入口、接口、投影器都退出，退出码不是 0。"""
    dsn = f"postgresql://x:x@127.0.0.1:{free_port()}/local_helper_test"
    ps = {}
    for name in ("secretary", "api", "projector"):
        (tmp_path / name).mkdir()
        ps[name] = start(name, tmp_path / name, dsn)
    try:
        out = {n: ended(p, 60) for n, p in ps.items()}                    # 接口、投影器先等数据库 30 秒
    finally:
        for p in ps.values():
            p.kill()
    assert all(p.returncode not in (0, -9) for p in ps.values()), {n: p.returncode for n, p in ps.items()}
    assert "入口起不来：OperationalError" in out["secretary"] and "Traceback" not in out["secretary"]


def test_a_second_entrance_on_the_same_database_exits_and_says_why(env, tmp_path):
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert conn.execute("SELECT pg_try_advisory_lock(%s)", (ONE_ENTRANCE,)).fetchone()[0]
        p = start("secretary", tmp_path, DSN)
        out = ended(p, 30)
    assert p.returncode not in (0, -9) and "已经有一个入口在跑" in out
