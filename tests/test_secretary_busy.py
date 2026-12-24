"""别的活把线程、数据库连接都占满的时候（docs/秘书后台.md）：到点的提醒、验签查设备、断开吊销的照常，不排在后面。
真的 uvicorn + 真的数据库 + 参考客户端。话全是编的。"""

from __future__ import annotations

import asyncio
import os
import threading
import time

import pytest
from test_secretary import lh, revoke  # noqa: F401 —— lh 是夹具

from local_helper.secretary import cli
from local_helper.secretary.client import OuterError


@pytest.fixture()
def busy(lh):      # noqa: F811
    """busy()：入口默认的线程池全占着，后面还排着几个；busy(connections=True)：数据库的连接池也全占着。用完放开。"""
    gate, held = threading.Event(), []

    def fill(connections: bool = False) -> None:
        workers = min(32, (os.process_cpu_count() or 1) + 4)               # asyncio 默认的个数
        started = threading.Semaphore(0)

        def sit():
            started.release()
            gate.wait(60)
        for _ in range(workers + 4):
            asyncio.run_coroutine_threadsafe(asyncio.to_thread(sit), lh.app.loop)
        for _ in range(workers):
            assert started.acquire(timeout=10)
        while connections and len(held) < lh.app.pool.max_size:
            held.append(lh.app.pool.getconn())
    yield fill
    for conn in held:
        lh.app.pool.putconn(conn)
    gate.set()


def test_a_reminder_goes_off_on_time_while_everything_else_waits(lh, env, busy):      # noqa: F811
    busy()
    p = cli.remind(env.pool, lh.settings, "编的：吃药", within="1s")
    late = lh.wait(lambda: env.scalar("SELECT fired_ms - due_ms FROM chat_reminders WHERE reminder_id = %s", p["reminder_id"]))
    assert late < 1500


def test_a_revoked_device_is_cut_off_at_once_while_everything_else_waits(lh, env, busy, monkeypatch):      # noqa: F811
    c, got, looked, sync = lh.client(), {}, threading.Event(), lh.app._sync
    cursor = c.sync("0")["cursor"]

    def once(*args):
        out = sync(*args)
        looked.set()
        return out
    monkeypatch.setattr(lh.app, "_sync", once)

    def poll():
        try:
            c.sync(cursor, wait=40)
        except OuterError as e:
            got["status"] = e.status
    t = threading.Thread(target=poll)
    t.start()
    assert looked.wait(10)                                                 # 第一次查完了，正在等新的
    busy(connections=True)
    t0 = time.monotonic()
    revoke(env, c.device_id)
    t.join(10)
    with pytest.raises(OuterError) as e:
        c.hello()
    assert got == {"status": 401} and e.value.status == 401 and time.monotonic() - t0 < 3
