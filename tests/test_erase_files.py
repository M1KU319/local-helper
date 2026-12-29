"""传上来、没有记录用的文件（local_helper/erase.py 的 sweep_unused、_clean_tmp，blobstore.keep）：批次没来、被拒收了、
放进文件库还没登记就断电了，都不能一直留着，也不能把别的文件一起删了。真的接口、数据库，数据是编的：要删的字都带 kd7。"""

from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
from conftest import note
from late import everywhere
from test_erase import fake_screenpipe, utc
from test_erase_screenpipe import background
from test_screenpipe_collector import FakeScreenpipe, no_jpeg_copies, sync  # noqa: F401（fixture）
from test_secretary import Lh
from test_secretary_upload import T, memo, sweep

from local_helper import erase, ingest
from local_helper.blobstore import blob_key
from local_helper.client import Client
from local_helper.erase import Scope
from local_helper.projections import summary
from local_helper.secretary import uploads

D = "2026-12-08T"


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def older(env, hours: int) -> None:
    """登记、tmp/ 里的文件都过了这么久。"""
    with env.pool.connection() as conn:
        conn.execute("UPDATE blobs SET created_at = created_at - make_interval(hours => %s)", (hours,))
    for p in Path(env.ctx.blobs.tmp_dir()).iterdir():
        os.utime(p, (time.time() - hours * 3600,) * 2)


def left(env) -> dict:
    return everywhere(env, ["kd7"], env.ctx.blobs.root)


def registered(env) -> int:
    return env.scalar("SELECT count(*) FROM blobs")


# ───────────── 登记着，没有记录用 ─────────────

def test_a_file_whose_batch_never_came(env):
    """8090 传完文件，采集器就没了；这段时间删过；那一批再也没来。"""
    kept = env.w.put_blob("别的记录在用的".encode(), "text/plain")
    env.w.upload([note("n1", "别的", blobs=[{"sha256": kept, "role": "original", "mime": "text/plain"}])])
    env.w.put_blob("kd7 邮件原文".encode(), "message/rfc822")
    erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "00:00:00"), utc(D + "00:01:00")), by="测试", screenpipe=fake_screenpipe([]))
    older(env, 23)
    background(env, None)
    assert registered(env) == 2
    older(env, 2)
    state = background(env, None)
    assert left(env) == {} and registered(env) == 1 and env.ctx.blobs.has(blob_key(kept))
    assert state["state"]["files_errors"] is None and state["progress"]["pending"]["files"] == 0


def test_a_file_of_a_refused_record(env):
    """按编号删掉的一条后来又送来，带着没见过的文件：记录拒收，文件一天以后没有了。"""
    env.w.upload([note("n1", "kd7 原来的")])
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO tombstones (source_id, kind, ext_id) SELECT source_id, kind, 'n2' FROM records WHERE ext_id = 'n1'")
        conn.execute("DELETE FROM tombstones WHERE ext_id <> 'n2'")
    sha = env.w.put_blob("kd7 附件".encode(), "text/plain")
    assert env.w.upload([note("n2", "又来了", blobs=[{"sha256": sha, "role": "original", "mime": "text/plain"}])])["refused"] == 1
    older(env, 25)
    background(env, None)
    assert not env.ctx.blobs.has(blob_key(sha)) and registered(env) == 0


def test_the_mover_died_between_the_segment_and_its_batch(env, monkeypatch, no_jpeg_copies):
    """搬运器传完 MP4、还没交那一批，8090 停了；按时间段删，Screenpipe 那边整段也没了：搬运器再来时没有这一段，文件不能留着。"""
    class Died(BaseException):
        pass
    sp, real = FakeScreenpipe(), Client.put_blob
    sp.add(1, D + "14:00:00+00:00", "WeChat", "小王", "小王：kd7")
    cursor = sync(sp.client(), env.w, {})
    sp.compact([1])

    def dies(self, data, mime=None, *, source):
        real(self, data, mime, source=source)
        if mime == "video/mp4":
            raise Died
    with monkeypatch.context() as m:
        m.setattr(Client, "put_blob", dies)
        with pytest.raises(Died):
            sync(sp.client(), env.w, cursor)
    env.project()
    erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "13:50:00"), utc(D + "14:10:00")), by="测试", screenpipe=fake_screenpipe([]))
    sp.db.execute("DELETE FROM frames")
    sp.db.execute("DELETE FROM video_chunks")
    sync(sp.client(), env.w, cursor)
    older(env, 25)
    env.project()
    background(env, None)
    assert left(env) == {} and [p for p in (env.ctx.blobs.root / "blobs").rglob("*") if p.is_file()] == []


CHORES = ((erase, "sweep_unused"), (erase, "finish_files"), (summary, "write_diaries"), (erase, "drop_errands"),
          (ingest, "clean_pending"), (erase, "clear_titles"), (erase, "drop_ranges"), (erase, "check_files"))


def chores(monkeypatch, broken: str, work) -> list[str]:
    """后台活的几样都记下叫过没有；broken 那一样改成做 work。"""
    called = []
    for owner, name in CHORES:
        def wrapped(*a, _name=name, _real=getattr(owner, name)):
            called.append(_name)
            return work(*a) if _name == broken else _real(*a)
        monkeypatch.setattr(owner, name, wrapped)
    return called


@pytest.mark.parametrize("broken", [name for _, name in CHORES])
def test_one_chore_that_fails_does_not_stop_the_others(env, monkeypatch, broken):
    """后台活每分钟的几样，哪一样出错都记下来（不带内容），别的照做，照规则删图那一样也照做。"""
    def fails(*a):
        raise ValueError("天王盖地虎")
    called = chores(monkeypatch, broken, fails)
    state = background(env, None)["state"]
    assert called == [name for _, name in CHORES] and state["ran_at"]
    (error,) = state["files_errors"]
    assert error["error"].startswith("ValueError（") and "天王盖地虎" not in str(state)
    assert ("files_check" in state) == (broken != "check_files")


def test_the_chores_stop_when_the_database_is_gone(env, monkeypatch):
    called = chores(monkeypatch, "sweep_unused", lambda conn: conn.execute("SELECT pg_terminate_backend(pg_backend_pid())"))
    with pytest.raises(psycopg.OperationalError):
        background(env, None)
    assert called == ["sweep_unused"]


def test_only_plain_files_are_cleaned_out_of_tmp(env, monkeypatch):
    """tmp/ 里有个旧文件夹、一个链接，还有一个打不开的旧文件：前两样不是程序留下的，不动；打不开的记下来；别的旧文件照删，Screenpipe 照叫。"""
    env.w.upload([note("n1", "kd7", D + "14:01:00")])
    erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "14:00:00"), utc(D + "14:02:00")), by="测试", screenpipe=fake_screenpipe([], status=500))
    tmp, calls = Path(env.ctx.blobs.tmp_dir()), []
    (tmp / "a-folder").mkdir()
    (tmp / "b-link").symlink_to(tmp / "a-folder")
    (tmp / "c-locked").write_bytes(b"kd7")
    (tmp / "d-left").write_bytes(b"kd7")
    older(env, 7)
    os.utime(tmp / "b-link", (1, 1), follow_symlinks=False)
    (tmp / "c-locked").chmod(0)
    state = background(env, fake_screenpipe(calls))
    assert sorted(p.name for p in tmp.iterdir()) == ["a-folder", "b-link", "c-locked"] and len(calls) == 1
    assert [e["key"] for e in state["state"]["files_errors"]] == ["tmp/c-locked"] and state["progress"]["pending"]["screenpipe"] == 0


def test_a_wrong_folder_loses_nothing(env):
    """库和文件夹配错了：文件夹里有、库里没登记的一个都不动。"""
    stray = env.ctx.blobs.root / blob_key("a" * 64)
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"another store")
    older(env, 25)
    background(env, None)
    assert stray.exists()


def test_a_file_dropped_twice_is_not_opened_again(lh, env):
    """经入口传完、记录被拒收、文件已经扫掉了：之后清理、吊销再碰到它，不把做完的删除又打开（文件不在，会一直报“没见过”）。"""
    c = lh.client()
    t0 = datetime.fromtimestamp(T / 1000 - 600, timezone.utc)
    erase.execute(env.pool, env.ctx.blobs, Scope(t0, datetime.fromtimestamp(T / 1000 + 600, timezone.utc), source="iphone:voice"), by="测试", screenpipe=None)
    sha = c.put_file(os.urandom(3000), "audio/mp4")
    assert c.upload([memo("M-9", sha)])["refused"] == 1 and not env.ctx.blobs.has(blob_key(sha))
    with env.pool.connection() as conn:
        conn.execute("UPDATE devices SET revoked_at = now() WHERE device_id = %s", (c.device_id,))
    uploads.gc(env.pool, env.ctx.blobs)
    assert sweep(env) == 0 and env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    with env.pool.connection() as conn, conn.transaction():
        assert erase.drop_files(conn.cursor(), [sha]) == []


# ───────────── 放进文件库了，没登记 ─────────────

class Killed(BaseException):
    """进程没了。"""


def test_power_cut_between_the_file_and_its_registration(env, monkeypatch):
    """文件放进了文件库、还没登记就断电：登记回滚了，文件还在正式的位置。照 tmp/ 里留着的那一个认出来，两个一起删；
    登记好的、等着删的旧文件，tmp/ 里碰巧有一样的，只删 tmp/ 里的。"""
    good = env.w.put_blob("别的记录在用的".encode(), "text/plain")
    env.w.upload([note("n1", "别的", blobs=[{"sha256": good, "role": "original", "mime": "text/plain"}])])
    data = "kd7 传到最后断电".encode()
    sha = hashlib.sha256(data).hexdigest()
    store = env.ctx.blobs
    tmp = Path(store.tmp_dir())
    with monkeypatch.context() as m:
        m.setattr(ingest, "register_blob", lambda *a, **kw: (_ for _ in ()).throw(Killed()))
        from local_helper import blobstore
        (tmp / "in1").write_bytes(data)
        with pytest.raises(Killed), env.pool.connection() as conn:
            blobstore.keep(conn, store, sha, str(tmp / "in1"), len(data), "text/plain", sha, "mac:files")
    assert store.has(blob_key(sha)) and registered(env) == 1
    (tmp / "in2").write_bytes("别的记录在用的".encode())
    waiting = hashlib.sha256(b"old mp4").hexdigest()
    store.put_bytes(blob_key(waiting), b"old mp4")
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO erase_files (key, after_seq) VALUES (%s, 1000000)", (blob_key(waiting),))
    (tmp / "in3").write_bytes(b"old mp4")
    background(env, None)
    assert len(list(tmp.iterdir())) == 3 and store.has(blob_key(sha))          # 可能还在传：先不动
    older(env, 7)
    background(env, None)
    assert list(tmp.iterdir()) == [] and left(env) == {}
    assert store.has(blob_key(good)) and store.has(blob_key(waiting)) and not store.has(blob_key(sha))


@pytest.mark.parametrize("by", ["8090", "入口"])
def test_registering_failed_then_sent_again(lh, env, monkeypatch, by):
    """登记那一步失败（500）：放进去的那一份留着痕迹，再传一遍照常登记，没有剩下的；不再传的，过六小时两个都没有了。"""
    c, data = lh.client(), "kd7 登记失败".encode() * 100
    sha, tmp = hashlib.sha256(data).hexdigest(), Path(env.ctx.blobs.tmp_dir())
    send = (lambda: env.w.put_blob(data, "audio/mp4")) if by == "8090" else (lambda: c.put_file(data, "audio/mp4"))

    def fails() -> None:
        with monkeypatch.context() as m:
            m.setattr(ingest, "register_blob", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("编的：数据库断了")))
            with pytest.raises(Exception):  # noqa: B017 —— 两头的客户端各抛各的
                send()
        assert env.ctx.blobs.has(blob_key(sha)) and registered(env) == 0
        assert len([f for f in tmp.iterdir() if not f.name.startswith(ingest.PENDING)]) == 1          # 秘书起来时记过一批，那一批的标记不算
    fails()
    send()
    older(env, 7)
    background(env, None)
    assert registered(env) == 1 and env.ctx.blobs.get_bytes(blob_key(sha)) == data and list(tmp.iterdir()) == []
    older(env, 25)
    background(env, None)
    assert left(env) == {} and registered(env) == 0
    fails()
    older(env, 7)
    background(env, None)
    uploads.gc(env.pool, env.ctx.blobs)
    assert left(env) == {} and list(tmp.iterdir()) == []
