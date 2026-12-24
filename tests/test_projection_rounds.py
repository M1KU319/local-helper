"""投影器轮着来：一个忙、一个出错，别的照常；同一个错不刷屏；后台活的线程出什么错都不停。"""

from __future__ import annotations

import json
import logging

import psycopg
import psycopg.errors as E
import pytest
from conftest import note

from local_helper import projections
from local_helper.projections import Projector, RetryLater, _work, request_replay, run_all
from local_helper.projections.search import SearchProjector

LOG = "local_helper.projections"


class Counting(Projector):
    """只数经过它的记录；seen：（投影器，编号）按经过的先后。"""
    def __init__(self, name: str, seen: list, *, batch_size: int = 500, error=None, on: bool | Exception = True) -> None:
        self.name, self.seen, self.batch_size, self.error, self.on = name, seen, batch_size, error, on

    def enabled(self, ctx) -> bool:
        if isinstance(self.on, Exception):
            raise self.on
        return self.on

    def fingerprint(self, ctx) -> str:
        if self.error:
            raise self.error
        return ""

    def project(self, ctx, cur, head) -> None:
        self.seen.append((self.name, head["seq"]))

    def clear(self, cur, rec, seqs) -> None:
        pass


def notes(a: int, b: int) -> list[dict]:
    return [note(f"n{i}", f"第 {i} 条") for i in range(a, b)]


def error_of(env, name: str):
    return env.scalar("SELECT last_error FROM projections WHERE name = %s", name)


def test_a_projector_far_behind_does_not_hold_the_others(env):
    """一个从头重放、一批只做 5 条，追到一半来了新记录：别的投影器在它追完以前就处理了新来的。"""
    seen: list = []
    env.w.upload(notes(0, 100))
    fast = Counting("fast", seen)
    run_all(env.pool, env.ctx, [fast])

    class Slow(Counting):
        def project(self, ctx, cur, head):
            super().project(ctx, cur, head)
            if head["seq"] == 20:
                env.w.upload(notes(100, 101))
    done = run_all(env.pool, env.ctx, [Slow("slow", seen, batch_size=5), fast])
    assert seen.index(("fast", 101)) < seen.index(("slow", 30))
    assert done == {"slow": 101, "fast": 1} and seen[-1] == ("slow", 101)


@pytest.mark.parametrize("error", [RuntimeError("坏了"), KeyError("x"), RetryLater("连不上"), OSError("磁盘")])
@pytest.mark.parametrize("backoff", [None, {}])
def test_any_error_stops_only_that_projector(env, error, backoff):
    """出什么错都只停它自己，原因写进 last_error；排在后面的照样追完。常驻时不抛；一次跑完的，不是暂时的错最后抛出来。"""
    env.w.upload(notes(0, 12))
    seen: list = []
    ps = [Counting("a", seen, batch_size=5), Counting("bad", seen, error=error), Counting("b", seen, batch_size=5)]
    if backoff is None and not isinstance(error, RetryLater):
        with pytest.raises(type(error)):
            run_all(env.pool, env.ctx, ps, backoff=backoff)
    else:
        run_all(env.pool, env.ctx, ps, backoff=backoff)
    assert [sum(n == x for n, _ in seen) for x in ("a", "bad", "b")] == [12, 0, 12]
    said = error_of(env, "bad")          # 我们自己写的话照存；别的错只写类型和位置：里面的话挂不到记录上，彻底删除清不到
    assert said == "连不上" if isinstance(error, RetryLater) else said.startswith(f"{type(error).__name__}（test_projection_rounds.py:")
    assert error_of(env, "a") is None
    ps[1].error = None
    if backoff is not None:
        assert run_all(env.pool, env.ctx, ps, backoff=backoff) == {"a": 0, "b": 0}      # 还没到再试的时候
        backoff["bad"].due = 0
    assert run_all(env.pool, env.ctx, ps, backoff=backoff)["bad"] == 12
    assert error_of(env, "bad") is None and not backoff


def test_enabled_that_raises_stops_only_that_projector(env):
    env.w.upload(notes(0, 2))
    seen: list = []
    run_all(env.pool, env.ctx, [Counting("bad", seen, on=ValueError("配错了")), Counting("off", seen, on=False), Counting("b", seen)], backoff={})
    assert seen == [("b", 1), ("b", 2)] and error_of(env, "bad").startswith("ValueError（")


def test_a_stopped_one_is_tried_again_while_another_catches_up(env, monkeypatch):
    """别的还在补很长的一段：到了再试的时候就试，不用等它补完。"""
    env.w.upload(notes(0, 60))
    seen: list = []
    clock = [0.0]
    monkeypatch.setattr(projections.time, "monotonic", lambda: clock[0])
    bad = Counting("bad", seen, error=RetryLater("连不上"))

    class Slow(Counting):
        def project(self, ctx, cur, head):
            super().project(ctx, cur, head)
            if head["seq"] == 20:
                bad.error, clock[0] = None, 6.0
    run_all(env.pool, env.ctx, [bad, Slow("slow", seen, batch_size=5)], backoff={})
    assert seen.index(("bad", 1)) < seen.index(("slow", 30))


def test_the_same_error_is_logged_once(env, caplog):
    """同一个错不刷屏：再试还是它，不再写日志；换了一个错才写。日志、last_error 里都没有错的内容（可能带着记录里的字）。"""
    env.w.upload(notes(0, 1))
    bad, backoff = Counting("bad", [], error=RuntimeError("天王盖地虎")), {}
    with caplog.at_level(logging.WARNING, LOG):
        for _ in range(5):
            run_all(env.pool, env.ctx, [bad], backoff=backoff)
            backoff["bad"].due = 0
        assert len(caplog.records) == 1 and backoff["bad"].wait == 80
        bad.error = KeyError("宝塔镇河妖")
        run_all(env.pool, env.ctx, [bad], backoff=backoff)
        assert len(caplog.records) == 2
    assert "天王" not in caplog.text and "宝塔" not in caplog.text and error_of(env, "bad") in caplog.records[1].getMessage()


def test_many_records_with_the_same_error(env, caplog):
    """一批里很多条投不出来：日志里一行，说几条；每条的原因在 projection_errors。"""
    class Boom(SearchProjector):
        name = "boom"

        def project(self, ctx, cur, head):
            raise RuntimeError("坏在\0" + head["payload"]["text"] + "\ud83d")
    env.w.upload(notes(0, 50))
    with caplog.at_level(logging.WARNING, LOG):
        assert run_all(env.pool, env.ctx, [Boom()]) == {"boom": 50}
    assert len(caplog.records) == 1 and "50 条" in caplog.text and "第 3 条" not in caplog.text
    assert env.scalar("SELECT error FROM projection_errors WHERE record_seq = 4") == "RuntimeError: 坏在第 3 条\ufffd"


@pytest.mark.parametrize("error", [E.DiskFull, E.DeadlockDetected, E.OutOfMemory, E.QueryCanceled, psycopg.OperationalError])
@pytest.mark.parametrize("at", ["project", "flush", "清掉旧的那版"])
def test_trouble_of_the_database_counts_on_no_record(env, error, at):
    """投一条时数据库出了毛病：不记在这一条上，位置不动；下一轮做成。"""
    env.w.upload([note("n0", "第一条")])
    env.w.upload([{**note("n1", x), "t_captured_ms": t} for t, x in ((1, "旧的"), (2, "新的"))])
    once, cleared = [error("编的：带着字")], []

    class Shaky(SearchProjector):
        name = "shaky"

        def project(self, ctx, cur, head):
            if at == "清掉旧的那版" and once and head["ext_id"] == "n1":
                raise ValueError("投不出来")
            super().project(ctx, cur, head)
            if at == "project" and once and head["ext_id"] == "n1":
                raise once.pop()

        def clear(self, cur, rec, seqs):
            cleared.append(rec["seq"])
            if at == "清掉旧的那版" and once and len(cleared) == 3:      # 整批一次、单独一次、记错以前清旧的那版一次
                raise once.pop()
            super().clear(cur, rec, seqs)

        def flush(self, cur, ctx=None):
            super().flush(cur, ctx)
            if at == "flush" and once:
                raise once.pop()
    p = Shaky()
    run_all(env.pool, env.ctx, [p])                  # 暂时的：不抛
    where = env.scalar("SELECT json_build_array(cursor_seq, last_error) FROM projections WHERE name = 'shaky'")
    assert where[0] == 0 and where[1].startswith(f"数据库出错：{error.__name__}（") and "带着字" not in where[1]
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0 and not once
    assert run_all(env.pool, env.ctx, [p]) == {"shaky": 3}
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0 and error_of(env, "shaky") is None
    assert env.scalar("SELECT array_agg(body ORDER BY body) FROM search_docs") == ["新的", "第一条"]


def test_a_record_too_big_for_an_index_is_its_own_trouble(env):
    """一条的字太长，数据库建不成索引（54000，也是 OperationalError）：再试也一样，记在这一条上，别的照常。"""
    class Big(SearchProjector):
        name = "big"

        def project(self, ctx, cur, head):
            if head["ext_id"] == "n1":
                cur.execute("SELECT to_tsvector('simple', (SELECT string_agg(md5(i::text), ' ') FROM generate_series(1, 60000) i))")
            super().project(ctx, cur, head)
    env.w.upload(notes(0, 3))
    assert run_all(env.pool, env.ctx, [Big()]) == {"big": 3} and error_of(env, "big") is None
    assert env.scalar("SELECT array_agg(record_seq) FROM projection_errors WHERE error LIKE 'ProgramLimitExceeded%%'") == [2]


def test_an_error_the_database_cannot_store(env):
    """错的文字里有空字符、半个字：照样记得下来，不因为记不下来停掉别的。"""
    env.w.upload(notes(0, 1))
    seen: list = []
    run_all(env.pool, env.ctx, [Counting("bad", seen, error=RetryLater("a\0b\ud83d")), Counting("b", seen)], backoff={})
    assert error_of(env, "bad") == "ab\ufffd" and seen == [("b", 1)]


def test_erase_is_not_held_up_by_a_replay(env):
    """删除记录：向量在从头补（很慢），全文照样在它补完以前清掉。"""
    env.w.upload(notes(0, 40))
    env.project()
    order: list = []

    class Search(SearchProjector):
        def clear(self, cur, rec, seqs):
            order.append("search")
            super().clear(cur, rec, seqs)
    with env.pool.connection() as conn, conn.transaction():
        dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
        batch = env.scalar("SELECT batch_sha256 FROM batches LIMIT 1")
        conn.execute("INSERT INTO sources (source_id) VALUES ('local-helper') ON CONFLICT DO NOTHING")
        seq = conn.execute("INSERT INTO records (source_id, kind, ext_id, content_sha256, t_event, t_captured, device_id, batch_sha256, payload)"
                           " VALUES ('local-helper', 'ledger.erase', 'e1', 'x', now(), now(), %s, %s, '{}') RETURNING seq", (dev, batch)).fetchone()["seq"]
        conn.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:3', erased_by = %s WHERE seq = 3", (seq,))
        request_replay(conn, "slow")

    class Slow(Counting):
        def project(self, ctx, cur, head):
            order.append(head["seq"])
    run_all(env.pool, env.ctx, [Slow("slow", [], batch_size=5), Search()])
    assert order.index("search") < order.index(10)
    assert env.scalar("SELECT count(*) FROM search_docs WHERE record_seq = 3") == 0


# ───────────── 后台活的线程 ─────────────

class Stop(BaseException):
    pass


def work(env, monkeypatch, steps: list) -> list[float]:
    """跑 _work，steps 一个一个来：数是隔几秒再调，异常就抛。返回每次睡了几秒。"""
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        if not steps:
            raise Stop
    monkeypatch.setattr(projections.time, "sleep", sleep)

    def step() -> float:
        x = steps.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    with pytest.raises(Stop):
        _work(env.pool, SearchProjector(), step)
    return slept


def state(env) -> dict:
    return env.scalar("SELECT state FROM projections WHERE name = 'search'") or {}


def test_worker_errors(env, monkeypatch, caplog):
    """出错隔得越来越久再试，记进 state.error；做成一次就清掉，上次运行留下的也清；同一个错日志里一行。"""
    env.project()
    with env.pool.connection() as conn:
        conn.execute("UPDATE projections SET state = %s WHERE name = 'search'", (json.dumps({"error": "上次留下的", "note": "在忙"}),))
    assert work(env, monkeypatch, [3.0]) == [3.0]
    assert state(env) == {"error": None, "error_at": None, "note": "在忙"}
    with caplog.at_level(logging.WARNING, LOG):
        assert work(env, monkeypatch, [RuntimeError("甲"), RuntimeError("甲"), RuntimeError("甲")]) == [5.0, 10.0, 20.0]
    assert state(env)["error"].startswith("RuntimeError（test_projection_rounds.py:") and len(caplog.records) == 1
    assert work(env, monkeypatch, [RuntimeError("甲"), 1.0]) == [5.0, 1.0] and state(env)["error"] is None


def test_worker_survives_a_database_that_is_down(env, monkeypatch):
    """出了错，连错都记不进库：线程不停，接着试，好了以后把错清掉。"""
    env.project()
    real, down = projections.save_state, [True, True]

    def save(conn, p, state):
        if down:
            down.pop()
            raise OSError("数据库断了")
        real(conn, p, state)
    monkeypatch.setattr(projections, "save_state", save)
    assert work(env, monkeypatch, [RuntimeError("甲"), RuntimeError("甲"), RuntimeError("乙"), 1.0]) == [5.0, 10.0, 20.0, 1.0]
    assert state(env)["error"] is None
