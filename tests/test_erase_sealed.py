"""封存的批次（inbox/）和彻底删除（local_helper/ingest.py、erase.py）：删掉的内容不留在哪一份封存的文件里，回答里的数和总账对得上。
真的接口、数据库，数据是编的：要删的字都带 kd7。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import ms, note
from late import Job, everywhere, stop
from test_erase import fake_screenpipe, utc
from test_screen_descriptions import shot

from local_helper import erase, ingest
from local_helper.erase import Scope

D = "2026-12-01T"


def lines(*recs: dict) -> bytes:
    return b"".join((json.dumps(r, ensure_ascii=False) + "\n").encode() for r in recs)


def put(env, raw: bytes) -> dict:
    dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    with env.pool.connection() as conn:
        return ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 20)


def wipe(env, a: str, b: str, **kw) -> dict:
    return erase.execute(env.pool, env.ctx.blobs, Scope(utc(a), utc(b), **kw), by="测试", screenpipe=fake_screenpipe([]))


def left(env) -> dict:
    return everywhere(env, ["kd7"], env.ctx.blobs.root)


class Killed(BaseException):
    """进程没了。"""


def test_the_same_batch_sealed_again_in_another_month(env, monkeypatch):
    """封存以后、提交以前断了；同一批下个月才重来，封存在新的月份下面：旧月份的那一份后台活删掉，不能当成已经提交的留着。"""
    real, seal = ingest.datetime, ingest._seal

    class November(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc)

    def dies(*a):
        seal(*a)
        raise Killed
    raw = lines(note("n1", "kd7", "2026-11-30T12:00:00"))
    monkeypatch.setattr(ingest, "datetime", November)
    monkeypatch.setattr(ingest, "_seal", dies)
    with pytest.raises(Killed):
        put(env, raw)
    monkeypatch.setattr(ingest, "datetime", real)
    monkeypatch.setattr(ingest, "_seal", seal)
    assert put(env, raw)["new"] == 1
    inbox = lambda: sorted(p.parent.relative_to(env.ctx.blobs.root).as_posix() for p in (env.ctx.blobs.root / "inbox").rglob("*.jsonl"))      # noqa: E731
    (now,) = {k.rsplit("/", 1)[0] for k in [env.scalar("SELECT object_key FROM batches")]}
    assert inbox() == ["inbox/2026/11", now]
    with env.pool.connection() as conn:
        assert ingest.clean_pending(conn, env.ctx.blobs) == 1
    assert inbox() == [now]
    wipe(env, "2026-11-30T00:00:00", "2026-12-01T00:00:00", source="iphone:notes")
    assert left(env) == {}


def test_the_mark_is_on_disk_before_the_sealed_file(env, monkeypatch):
    """断电以后不会只剩封存的文件、没有标记（没提交的那一份就没人删了）：标记所在的 tmp/ 先落盘，才写封存的文件。"""
    steps = []
    sync, put_bytes = ingest.sync, env.ctx.blobs.put_bytes
    monkeypatch.setattr(ingest, "sync", lambda p: (steps.append((str(p), [x.name[:6] for x in Path(p).glob("batch-*")])), sync(p))[1])
    monkeypatch.setattr(env.ctx.blobs, "put_bytes", lambda key, data: (steps.append(key.split("/")[0]), put_bytes(key, data))[1])
    put(env, lines(note("n1", "别的")))
    assert steps == [(env.ctx.blobs.tmp_dir(), ["batch-"]), "inbox"]


def test_a_batch_that_began_before_the_first_copy(env, monkeypatch):
    """乙先开事务、后拿到锁：它那一批的时刻比甲早，里面有同一条的重复行。删的时候两份封存的都要去掉这一行。"""
    one, two = lines(note("n1", "kd7")), lines(note("n1", "kd7"), note("n2", "别的", "2026-12-05T08:00:00"))
    gate = stop(monkeypatch, ingest, "parse_batch", when=lambda raw, *a, **kw: raw == two)
    second = Job(late_transaction, env, two)
    gate.reached()
    put(env, one)
    gate.go.set()
    second.done()
    wipe(env, D + "00:00:00", "2026-12-02T00:00:00", source="iphone:notes")
    assert left(env) == {} and env.scalar("SELECT count(*) FROM batches WHERE new_records < record_count") == 1


def late_transaction(env, raw: bytes) -> None:
    """外面的事务早就开了（入口、网关那样），批次的时刻（received_at，默认 now()）是那时候的。"""
    dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT now()")
        ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 20)


def test_the_clock_went_back(env):
    """第二批到的时候这台 Mac 的钟往回拨过：它里面的重复行一样去掉。"""
    env.w.upload([note("n1", "kd7")])
    env.w.upload([note("n1", "kd7"), note("n2", "别的", "2026-12-05T08:00:00")])
    with env.pool.connection() as conn:
        conn.execute("UPDATE batches SET received_at = received_at - interval '1 minute' WHERE record_count = 2")
    wipe(env, D + "00:00:00", "2026-12-02T00:00:00", source="iphone:notes")
    assert left(env) == {} and env.scalar("SELECT count(*) FROM records WHERE ext_id = 'n2' AND erased_by IS NULL") == 1


def test_only_one_of_two_versions_is_refused(env):
    """一批里同一帧有两版（同一个时刻发生，后来 App 名认得不一样了）：一版落在按 App 删过的窗里，一版没有。
    回答里拒收一条、收下一条，和总账对得上。"""
    wipe(env, D + "10:00:00", D + "10:10:00", app="WeChat")
    a = {**shot(env, D + "10:01:00", "WeChat", "小王", "kd7"), "t_captured_ms": ms(D + "10:01:00")}
    b = {**shot(env, D + "10:01:00", "Claude", "Claude", "公开"), "t_captured_ms": ms(D + "10:02:00")}
    out = env.w.upload([a, b])
    assert (out["records"], out["new"], out["refused"]) == (2, 1, 1)
    assert env.scalar("SELECT string_agg(payload->>'app', ',') FROM records WHERE kind = 'screen.frame' AND erased_by IS NULL") == "Claude"
    assert left(env) == {}
