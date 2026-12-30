"""只使用标记过的 PostgreSQL 测试库和每次新建的临时文件目录。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import NAMESPACE_OID, uuid5

import pytest
import testdb
from fastapi.testclient import TestClient
from testdb import DSN

from local_helper import auth
from local_helper.api import create_app
from local_helper.client import Client
from local_helper.config import Settings


def pytest_configure(config):
    testdb.forget_env()


@dataclass
class Env:
    http: TestClient
    w: Client
    r: Client
    pool: object
    ctx: SimpleNamespace

    def scalar(self, sql: str, *args):
        """第一行的第一列；没有行：None（wait(lambda: scalar(...)) 等后台线程写出那一行时，写出来以前就是没有行）。"""
        with self.pool.connection() as conn:
            row = conn.execute(sql, args).fetchone()
            return row and next(iter(row.values()))


@pytest.fixture()
def env(tmp_path, request):
    try:
        testdb.fresh(DSN)
        if "unapproved" not in request.keywords:
            testdb.approve(DSN)
    except (testdb.NotATestDatabase, testdb.InUse) as e:
        request.session.shouldfail = str(e)                 # 后面的一项都不跑
        raise
    (tmp_path / "archive").mkdir()
    (tmp_path / "总结").mkdir()  # 旧档目录可核对，测试库无历史日记
    (tmp_path / "词典.md").write_text("# 词典\n")
    settings = Settings(dsn=DSN, stale_hours=24 * 30, blob_dir=str(tmp_path / "archive"), diary_dir=str(tmp_path / "总结"),
                        dictionary=str(tmp_path / "词典.md"), erase_rules=str(tmp_path / "删除规则.md"),
                        about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md"), checklist=str(tmp_path / "检查清单.md"),
                        secretary_dir=str(tmp_path / "secretary"), errand_dir=str(tmp_path / "errand"))
    app = create_app(settings)
    with TestClient(app) as http:
        pool = app.state.pool
        with pool.connection() as conn:
            dev = auth.create_device(conn, "测试设备", "macos")
            wt = auth.create_token(conn, dev, ["write"])
            rt = auth.create_token(conn, dev, ["read"])
        yield Env(http, Client(token=wt, http=http), Client(token=rt, http=http), pool, SimpleNamespace(blobs=app.state.blobs))


def ms(iso: str) -> int:
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def uid(value: str) -> str:
    return str(uuid5(NAMESPACE_OID, value))


def note(ext_id: str, text: str, t: str = "2026-12-01T08:00:00", **extra) -> dict:
    return {"source": "mac:manual", "kind": "owner.note", "ext_id": uid(ext_id),
            "t_event_ms": ms(t), "payload": {"text": text}, **extra}
