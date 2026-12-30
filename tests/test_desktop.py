"""collectors/desktop.py 和 collectors/foreground.py，不用数据库，也不问这台机器任何事：探针、时钟、服务器都是假的，应用名是编的。

真的：发件箱、采集器、客户端、批次解析、每种记录的样子、授权规则。假的：服务器（Server），记录放在内存里，删除的规则是照着重写的。

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_desktop.py"""

from __future__ import annotations

import ctypes
import json
import os
import plistlib
import re
import sqlite3
import stat
import sys
import time
import uuid
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collectors import desktop, foreground
from collectors.desktop import ASK_MS, DRIFT_MS, GRANT_MS, LIMIT_MS, SAVE_MS, SPAN_MS, Courier, Recorder, Spool, Stopped, connect, mark, run
from collectors.foreground import APP, GAP, IDLE_MS, Unavailable
from local_helper import capture, ingest
from local_helper.authorization import ALLOW, ANY, COLLECT, DENY, HERE, RETAIN, Rules

T = 1_796_810_400_000
SOURCE = "mac:activity"
EDITOR, READER = (APP, "com.example.editor"), (APP, "Reader.exe")
LOCKED, IDLE = (GAP, "locked"), (GAP, "idle")
URL = "http://127.0.0.1:8090"
ROOT = Path(__file__).resolve().parents[1]
ROUND = [None] * (ASK_MS // 2000 + 2)                   # 走这么多步，一定又问过一次，也有了结果
YES = {"sources": {SOURCE: None}, "denied": []}
NO = {"source": SOURCE, "activity": COLLECT, "party": HERE, "reason": "revoked"}


@pytest.fixture(autouse=True)
def no_host(monkeypatch):
    """哪个测试忘了换掉探针，就在这里停，不会去问这台机器。"""
    def never(*_):
        raise AssertionError("测试不许问真的系统")
    monkeypatch.setattr(desktop, "here", never)
    monkeypatch.setattr(foreground, "here", never)


class FakeClock:
    def __init__(self, wall: int = T, mono: int = 5_000):
        self.wall, self.mono, self.tz = wall, mono, 480

    def read(self):
        return self.wall, self.mono

    def offset(self):
        return self.tz

    def sleep(self, seconds):
        self.go(int(seconds * 1000))

    def go(self, ms, wall=None):
        self.mono += ms
        self.wall += ms if wall is None else wall


class CommandClock(FakeClock):
    """真的有另一个线程在送，让它一下。该停没停的，在这里报错，不会一直转下去。"""
    turns = 1000

    def sleep(self, seconds):
        super().sleep(seconds)
        self.turns -= 1
        assert self.turns, "该停没停"
        time.sleep(0.005)


class FakeProbe:
    source = SOURCE

    def __init__(self, now=EDITOR):
        self.now, self.asked = now, 0

    def sample(self):
        self.asked += 1
        if isinstance(self.now, Exception):
            raise self.now
        return self.now


class Here:
    """同一个线程里当场做完。"""

    def submit(self, f, *args):
        done = Future()
        try:
            done.set_result(f(*args))
        except Exception as e:
            done.set_exception(e)
        return done


class Later:
    """交给它的先放着，叫它做才做：回答在路上。"""

    def __init__(self):
        self.jobs = []

    def submit(self, f, *args):
        self.jobs.append((done := Future(), f, args))
        return done

    def finish(self):
        for done, f, args in self.jobs:
            try:
                done.set_result(f(*args))
            except Exception as e:
                done.set_exception(e)
        self.jobs = []


class Server:
    """5.5 的服务器，记录放在内存里。准许就正好回 {"sources": {来源: null}, "denied": []}。down：连不上，或者回这个状态码。

    本人删一段时间（erase）：活动的一段 [开始, 结束) 和它有重叠就整条不留，刚好挨着的不算，以后再送来也不收。这是照 local_helper/erase.py 的
    SPANS 重写的：那边是 SQL，要数据库才能跑。这里只看采集器记的几条碰上这个规则会少掉多少，不证明服务器真的这样删。"""

    def __init__(self):
        self.rows, self.erased, self.receipts = {}, [], {}          # rows：编号 → 送来的那一行
        self.decisions = {(ANY, a, HERE): (ALLOW, None) for a in (COLLECT, RETAIN)}
        self.down, self.before_put, self.calls = None, None, []

    @property
    def rules(self):
        return Rules(datetime.now(timezone.utc), self.decisions)

    def decide(self, effect, activity=COLLECT):
        self.decisions[(SOURCE, activity, HERE)] = (effect, None)

    def erase(self, start, end):
        self.erased.append((T + start, T + end))
        self.rows = {i: r for i, r in self.rows.items() if self.keeps(r)}

    def keeps(self, r):
        return not any(r["t_event_ms"] < end and r["t_event_end_ms"] > start for start, end in self.erased)

    def answer(self, request):
        if isinstance(self.down, Exception):
            raise self.down
        if self.down:
            return httpx.Response(self.down, json={"detail": "x"})
        self.calls.append(request.method)
        if request.url.path == "/v1/exchange":
            asked = json.loads(request.content)["sources"]
            return httpx.Response(200, json={"sources": dict.fromkeys(asked), "denied": [vars(r) for r in self.rules.storing(asked)]})
        assert request.method == "PUT" and request.url.path == f"/v1/batches/sha256:{ingest.sha256_hex(request.content)}"
        if hook := self.before_put:
            self.before_put = None
            hook()
        return self.accept(request.content)

    def accept(self, raw):
        batch = ingest.parse_batch(raw, 1 << 20, ingest._from_outside)
        assert set(json.loads(batch.head)) == {"local_helper_batch", "created_ms"}      # 没有书签：两台设备同一个来源，互不相干
        records = [json.loads(r["raw"]) for r in batch.records]
        if denied := self.rules.storing({r["source"] for r in records}):
            return httpx.Response(403, json={"error": "not_authorized", "denied": [vars(r) for r in denied]})
        if (sha := ingest.sha256_hex(raw)) in self.receipts:
            return httpx.Response(200, json={**self.receipts[sha], "status": "duplicate"})
        for r in records:
            capture.validate(r)
        kept = [r for r in records if self.keeps(r)]
        new = [r for r in kept if ingest.identity(r) not in self.rows]
        for r in kept:
            assert self.rows.setdefault(ingest.identity(r), r) == r, "同一个编号，内容不一样"
        self.receipts[sha] = {"status": "stored", "records": len(records), "new": len(new), "same": len(kept) - len(new), "refused": len(records) - len(kept)}
        return httpx.Response(200, json=self.receipts[sha])


class Desk:
    """一台设备：探针、时钟、发件箱目录。"""

    def __init__(self, folder: Path):
        self.folder, self.probe, self.clock = folder, FakeProbe(), FakeClock()
        self.mark = mark(SOURCE, of(Server()))
        self.start()

    def start(self):
        self.spool = Spool(str(self.folder))
        self.recorder = Recorder(self.probe, self.clock, self.spool)

    def crash(self):
        """没有收尾：内存里的全没了，只剩文件。"""
        self.spool.close()

    def see(self, now, ms=2000, wall=None):
        """跳过服务器直接看一眼。真的要先问到准许才看，那时发件箱已经归了 device-a，这里照样先归它。"""
        self.spool.bind(self.mark)
        self.clock.go(ms, wall)
        self.probe.now = now
        self.recorder.tick()

    def records(self):
        return [r for _, r in self.spool.waiting()]

    def told(self):
        return [(*r["payload"].values(), r["t_event_ms"] - T, r["t_event_end_ms"] - T) for r in self.records()]

    def run(self, client, *steps, pool=None):
        """每一轮开头做一步，做完了停。None：什么都不变。"""
        todo = iter(steps)

        def stopping():
            step = next(todo, "stop")
            if callable(step):
                step()
            elif isinstance(step, (tuple, Exception)):
                self.probe.now = step
            if step == "stop" and isinstance(pool, Later):
                pool.finish()                           # 停的时候会等在路上的那一次
            return step == "stop"
        run(self.probe, self.clock, self.spool, client, pool or Here(), stopping)


@pytest.fixture
def desk(tmp_path):
    d = Desk(tmp_path / "spool")
    yield d
    d.spool.close()


def of(ledger: Server, token: str = "device-a"):
    return connect(URL, token, httpx.MockTransport(ledger.answer))


def saying(exchange, upload=None, asked=None):
    """问准不准、送一批，各有一个写死的回答。upload 没写就不许送。"""
    def answer(request):
        if asked is not None:
            asked.append(request.url.path)
        if request.url.path == "/v1/exchange":
            return exchange if isinstance(exchange, httpx.Response) else httpx.Response(200, content=json.dumps(exchange))
        assert upload is not None, "没有准许就送了"
        return upload
    return connect(URL, "device-a", httpx.MockTransport(answer))


def timeline(ledger: Server, desk: Desk) -> list[tuple]:
    """送到的和还在发件箱里的合起来，按时间排。一条不能两边都有。"""
    here, there = desk.records(), list(ledger.rows.values())
    assert not {r["ext_id"] for r in here} & stored(ledger)
    return spans([*here, *there])


def spans(records) -> list[tuple]:
    return sorted(((r["payload"].get("app") or r["payload"]["reason"], r["t_event_ms"] - T, r["t_event_end_ms"] - T) for r in records), key=lambda x: x[1])


def joined(told: list[tuple]) -> bool:
    """首尾相接：不留洞，不重叠。"""
    return all(a[-1] == b[-2] for a, b in zip(told, told[1:]))


def stored(ledger: Server) -> set[str]:
    return {key[2] for key in ledger.rows}


def conforms(r: dict) -> None:
    """5.5 采集约定里这两种记录的样子，一个字段也不多。"""
    assert set(r) == {"source", "kind", "ext_id", "t_event_ms", "t_event_end_ms", "t_captured_ms", "tz_offset_min", "payload"}
    assert r["source"] in ("mac:activity", "windows:activity") and str(uuid.UUID(r["ext_id"])) == r["ext_id"]
    assert all(type(r[k]) is int for k in r if k.endswith(("_ms", "_min"))) and r["t_event_ms"] < r["t_event_end_ms"]
    if r["kind"] == "activity.interval":
        assert set(r["payload"]) == {"app", "actor"} and r["payload"]["actor"] == "unknown"
        assert 0 < len(r["payload"]["app"]) <= 255 and not re.search(r"[/\\]", r["payload"]["app"])
    else:
        assert r["kind"] == "activity.gap" and set(r["payload"]) == {"reason"}
        assert r["payload"]["reason"] in ("offline", "restart", "locked", "idle", "unavailable", "clock")


def test_the_code_under_test_is_this_working_copy():
    assert Path(desktop.__file__).is_relative_to(ROOT) and Path(foreground.__file__).is_relative_to(ROOT)


# ───────────── 连成段 ─────────────

def test_intervals_and_gaps_leave_no_hole(desk):
    for now in (EDITOR, EDITOR, READER, LOCKED, LOCKED, IDLE, Unavailable("没有前台窗口"), EDITOR):
        desk.see(now)
    desk.recorder.close()
    assert desk.told() == [("com.example.editor", "unknown", 2000, 6000), ("Reader.exe", "unknown", 6000, 8000), ("locked", 8000, 12000),
                           ("idle", 12000, 14000), ("unavailable", 14000, 16000)]           # 最后一段只看到一眼，没有长度，不记
    for r in desk.records():
        conforms(r)
    assert len({r["ext_id"] for r in desk.records()}) == 5


@pytest.mark.parametrize("name", ["", "  ", "/Applications/Example.app", "C:\\Example\\a.exe", "x" * 256, "a\0b", "\ud800", None, 7])
def test_a_name_that_is_no_name_is_unavailable(desk, name):
    desk.see((APP, name))
    desk.see(EDITOR)
    assert desk.told() == [("unavailable", 2000, 4000)]


@pytest.mark.parametrize("name", ["What?", "a:b", "a*b", 'a"b', "<a", "a>", "a|b", " a", "a ", "\u3000a", ".", "...", "a\nb", "a\x1f", "a\x7f", "a\x85b"])
def test_a_name_the_archive_refuses_becomes_a_gap_and_its_neighbour_is_kept(desk, name):
    """没有 bundle id 的用可执行文件名，里面什么字都可能有。总账不收的记成缺口，不留一条永远送不出去的；像它、但是收得下的名字照记。"""
    good = "What 2.0 (测试)…"
    for now in ((APP, name), (APP, good), EDITOR):
        desk.see(now)
    assert desk.told() == [("unavailable", 2000, 4000), (good, "unknown", 4000, 6000)]
    kept = desk.records()[1]
    capture.validate(kept)
    with pytest.raises(ValueError):                     # 对照：服务器确实不收这个名字
        capture.validate({**kept, "payload": {**kept["payload"], "app": name}})
    ledger = Server()
    desk.run(of(ledger), None, None)
    assert spans(ledger.rows.values())[:2] == [("unavailable", 2000, 4000), (good, 4000, 6000)]
    assert desk.spool.left() == len(desk.records())     # 没有哪一条被服务器点名、搁在一边


def test_a_probe_that_fails_does_not_stop_the_collector(desk, caplog):
    desk.see(EDITOR)
    desk.see(RuntimeError("private words"))
    desk.see(RuntimeError("private words"))
    desk.see(EDITOR)
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("unavailable", 4000, 8000)]
    assert "private words" not in caplog.text and len(caplog.records) == 1


def test_a_probe_that_hangs_proves_nothing(desk):
    desk.see(EDITOR)

    class Slow(FakeProbe):
        def sample(self):
            desk.clock.go(LIMIT_MS + 1)
            return EDITOR
    desk.recorder.probe = Slow()
    desk.recorder.tick()
    desk.recorder.probe = desk.probe
    desk.see(EDITOR)
    assert desk.told() == [("offline", 2000, 12001), ("unavailable", 12001, 14001)]


# ───────────── 一条最长 5 分钟 ─────────────

NAME = "com.example.editor"


def test_an_app_that_stays_in_front_is_a_row_of_adjoining_intervals(desk):
    for _ in range(400):
        desk.see(EDITOR)
    assert desk.told() == [(NAME, "unknown", 2000, 302_000), (NAME, "unknown", 302_000, 602_000)]      # 没换应用，满 5 分钟的已经记下
    desk.see(READER)
    assert desk.told()[2:] == [(NAME, "unknown", 602_000, 802_000)]
    for r in desk.records():
        conforms(r)
        capture.validate(r)
    assert len({r["ext_id"] for r in desk.records()}) == 3


@pytest.mark.parametrize("last, closed", [(SPAN_MS - 1, False), (SPAN_MS, True), (SPAN_MS + 1, True)])
def test_it_ends_at_the_first_look_at_or_after_five_minutes(desk, last, closed):
    desk.see(EDITOR)
    for _ in range(37):
        desk.see(EDITOR, 8000)
    assert desk.records() == []
    desk.see(EDITOR, last - 37 * 8000)
    assert desk.told() == ([(NAME, "unknown", 2000, 2000 + last)] if closed else [])                   # 算到看见的那一刻，不是正好 5 分钟
    assert desk.spool.state()["open"]["from"] == T + 2000 + (last if closed else 0)


def test_the_longest_one_is_five_minutes_and_one_late_look(desk):
    desk.see(EDITOR)
    for _ in range(37):
        desk.see(EDITOR, 8000)
    desk.see(EDITOR, SPAN_MS - 1 - 37 * 8000)
    desk.see(EDITOR, LIMIT_MS, LIMIT_MS + DRIFT_MS)     # 这一次最晚，钟又往前对了一点，都还算连着
    ((_, _, start, end),) = desk.told()
    assert end - start == SPAN_MS - 1 + LIMIT_MS + DRIFT_MS


def test_another_app_starts_its_own_five_minutes(desk):
    for now, looks in ((EDITOR, 100), (READER, 151), (EDITOR, 1)):
        for _ in range(looks):
            desk.see(now)
    assert desk.told() == [(NAME, "unknown", 2000, 202_000), ("Reader.exe", "unknown", 202_000, 502_000), ("Reader.exe", "unknown", 502_000, 504_000)]


def test_a_change_at_five_minutes_is_one_end_not_two(desk):
    for _ in range(150):
        desk.see(EDITOR)
    desk.see(READER)
    desk.see(EDITOR)
    assert desk.told() == [(NAME, "unknown", 2000, 302_000), ("Reader.exe", "unknown", 302_000, 304_000)]


@pytest.mark.parametrize("now", [LOCKED, IDLE, Unavailable("没有前台窗口")])
def test_a_gap_is_never_cut(desk, now):
    for _ in range(400):
        desk.see(now)
    desk.see(EDITOR)
    assert [t[1:] for t in desk.told()] == [(2000, 802_000)]


def test_a_touch_neither_cuts_nor_stretches_an_interval(desk):
    """真的次序和 5 分钟闲置，编的输入：第 4 分钟碰了一下，再碰是第 20 分钟。"""
    clock, touched = desk.clock, [0]

    class Touched(foreground.Probe):
        source = SOURCE

        def locked(self):
            return False

        def idle_ms(self):
            return clock.wall - T - touched[0]

        def app(self):
            return NAME
    desk.recorder.probe = Touched()
    for ms in range(2000, 1_300_000, 2000):
        if ms in (240_000, 1_200_000):
            touched[0] = ms
        clock.go(2000)
        desk.recorder.tick()
    assert desk.told() == [(NAME, "unknown", 2000, 302_000), (NAME, "unknown", 302_000, 240_000 + IDLE_MS), ("idle", 240_000 + IDLE_MS, 1_200_000)]


def test_a_night_just_before_five_minutes_is_not_part_of_it(desk):
    for _ in range(149):
        desk.see(EDITOR)
    desk.see(EDITOR, 8 * 3600_000)
    morning = 298_000 + 8 * 3600_000
    assert desk.told() == [(NAME, "unknown", 2000, 298_000), ("offline", 298_000, morning)]            # 只到最后看到的；缺口一整条
    for _ in range(150):
        desk.see(EDITOR)
    assert desk.told()[2:] == [(NAME, "unknown", morning, morning + SPAN_MS)]                          # 从再看到的那一刻重新算


@pytest.mark.parametrize("jump, gap", [(3600_000, (240_000, 3_840_000)), (-3600_000, (-3_360_000, 240_000))])
def test_a_clock_that_was_set_does_not_count_as_five_minutes(desk, jump, gap):
    for _ in range(120):
        desk.see(EDITOR)
    desk.see(EDITOR, 2000, jump)
    now = 240_000 + jump
    assert desk.told() == [(NAME, "unknown", 2000, 240_000), ("clock", *gap)]
    for _ in range(150):
        desk.see(EDITOR)
    assert desk.told()[2:] == [(NAME, "unknown", now, now + SPAN_MS)]


def test_a_small_correction_at_five_minutes_leaves_no_overlap(desk):
    for _ in range(150):
        desk.see(EDITOR)
    desk.see(EDITOR, 1000, -500)                        # 快满的时候对时往回 1.5 秒：时间停在 300 秒，不倒着走
    assert desk.records() == []
    for _ in range(3):
        desk.see(EDITOR)
    desk.see(READER)
    assert desk.told() == [(NAME, "unknown", 2000, 303_500), (NAME, "unknown", 303_500, 307_500)]


def test_a_crash_after_five_minutes_keeps_both_halves(desk):
    for _ in range(151):
        desk.see(EDITOR)
    first = desk.records()
    desk.crash()
    desk.start()
    assert desk.records() == first and desk.spool.state()["open"]["from"] == T + 302_000               # 记下一条和开下一条是同一次存盘
    desk.see(EDITOR, 5000)
    assert desk.told() == [(NAME, "unknown", 2000, 302_000), ("restart", 302_000, 307_000)]


def test_a_full_disk_at_five_minutes_loses_nothing(desk, monkeypatch):
    for _ in range(150):
        desk.see(EDITOR)

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")
    with monkeypatch.context() as m:
        m.setattr(desk.spool, "commit", full)
        with pytest.raises(sqlite3.OperationalError):
            desk.see(EDITOR)
    desk.recorder.close()
    assert desk.told() == [(NAME, "unknown", 2000, 300_000)]


def test_what_stays_in_front_arrives_while_it_still_is(desk):
    ledger, late = Server(), []

    def note():
        ends = [r["t_event_end_ms"] for r in ledger.rows.values()]
        late.append(desk.clock.wall - max(ends, default=T))
    desk.run(of(ledger), *[note] * (3600 // 2))
    assert len(ledger.rows) >= 10 and max(late) <= SPAN_MS + ASK_MS + 10_000                           # 晚一条，加上等下一次问
    told = timeline(ledger, desk)
    assert {t[0] for t in told} == {NAME} and joined(told) and told[-1][2] - told[0][1] > 3_590_000
    assert max(end - start for _, start, end in told) <= SPAN_MS + 2000


@pytest.mark.parametrize("sent", [True, False], ids=["already there", "still to come"])
@pytest.mark.parametrize("window, gone", [
    ((400_000, 410_000), [(302_000, 602_000)]),                                                        # 删 10 秒：它所在的整条
    ((302_000, 602_000), [(302_000, 602_000)]),                                                        # 正好一条：前后挨着的都留着
    ((301_000, 303_000), [(2000, 302_000), (302_000, 602_000)]),                                       # 跨过接缝：两条
    ((302_000, 302_001), [(302_000, 602_000)])])
def test_erasing_a_moment_takes_only_the_intervals_it_meets(desk, sent, window, gone):
    ledger = Server()
    for _ in range(601):
        desk.see(EDITOR)
    whole = spans(desk.records())
    assert len(whole) == 4 and joined(whole)
    if not sent:
        ledger.erase(*window)
    desk.run(of(ledger), None, None, None)
    if sent:
        assert spans(ledger.rows.values()) == whole
        ledger.erase(*window)
    assert spans(ledger.rows.values()) == [t for t in whole if t[1:] not in gone]
    lost = min(a for a, _ in gone), max(b for _, b in gone)
    assert window[0] - lost[0] <= SPAN_MS + 2000 and lost[1] - window[1] <= SPAN_MS + 2000              # 每一头最多多丢一条


# ───────────── 时间 ─────────────

def test_sleep_is_offline(desk):
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.see(EDITOR, 8 * 3600_000)
    desk.see(READER)
    night = 4000 + 8 * 3600_000
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("offline", 4000, night), ("com.example.editor", "unknown", night, night + 2000)]


def test_a_night_with_an_imprecise_clock_is_still_offline(desk):
    desk.see(EDITOR)
    desk.see(EDITOR, 8 * 3600_000, 8 * 3600_000 + 5000)
    assert [r["payload"] for r in desk.records()] == [{"reason": "offline"}]


@pytest.mark.parametrize("away", [2000, 3 * 3600_000])
def test_a_pause_is_offline_however_short(desk, away):
    desk.recorder.pause()                               # 还没看过，没有什么可停的
    assert desk.spool.state()["last"] is None
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.recorder.pause()
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000)]               # 当场存下，不等再连上
    desk.recorder.pause()
    desk.see(EDITOR, away)
    desk.see(READER)
    back = 4000 + away
    assert desk.told()[1:] == [("offline", 4000, back), ("com.example.editor", "unknown", back, back + 2000)]
    for r in desk.records():
        conforms(r)


def test_a_small_correction_during_a_pause_never_runs_back(desk):
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.recorder.pause()
    desk.see(READER, 1000, -500)
    desk.see(EDITOR)
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("Reader.exe", "unknown", 4000, 5500)]


@pytest.mark.parametrize("jump, gap", [(3600_000, (4000, 3_604_000)), (-3600_000, (-3_596_000, 4000))])
def test_a_clock_that_was_set_is_a_gap(desk, jump, gap):
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.see(EDITOR, 2000, jump)
    desk.see(READER)
    now = 4000 + jump
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("clock", *gap), ("com.example.editor", "unknown", now, now + 2000)]
    for r in desk.records():
        conforms(r)


def test_a_small_correction_is_no_gap_and_time_never_runs_back(desk):
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.see(READER, 1000, -500)                        # 对时往回 1.5 秒
    desk.see(EDITOR)
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("Reader.exe", "unknown", 4000, 5500)]


def test_slow_drift_never_adds_up_to_a_gap(desk):
    for _ in range(300):
        desk.see(EDITOR, 2000, 2040)                    # 一共差 12 秒
    desk.see(READER)
    told = desk.told()
    assert {t[0] for t in told} == {"com.example.editor"} and joined(told) and (told[0][-2], told[-1][-1]) == (2040, 2040 * 300 + 2000)


def test_the_zone_is_the_one_at_the_start(desk):
    desk.see(EDITOR)
    desk.clock.tz = -300
    desk.see(READER)
    desk.see(EDITOR)
    assert [r["tz_offset_min"] for r in desk.records()] == [480, -300]


def test_an_unknown_zone_is_left_out(desk):
    desk.clock.tz = None
    desk.see(EDITOR)
    desk.see(READER)
    assert "tz_offset_min" not in desk.records()[0]


# ───────────── 崩溃和重启 ─────────────

def test_a_crash_keeps_what_was_finished_and_the_open_one_up_to_the_last_save(desk):
    desk.see(EDITOR)
    desk.see(READER)
    first = desk.records()
    for _ in range(SAVE_MS // 2000 + 3):                # 存过一次以后又看了 3 次
        desk.see(READER)
    desk.crash()
    desk.start()
    assert desk.records() == first
    desk.see(EDITOR, 60_000)
    saved = 4000 + SAVE_MS
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("Reader.exe", "unknown", 4000, saved), ("restart", saved, saved + 6000 + 60_000)]
    assert desk.records()[0] == first[0]


def test_a_crash_before_the_first_look_changes_nothing(desk):
    desk.see(EDITOR)
    desk.see(READER)
    for _ in range(3):
        before = desk.records(), desk.spool.state()
        desk.crash()
        desk.start()
        assert (desk.records(), desk.spool.state()) == before


def test_a_stop_ends_the_interval_and_the_next_start_names_the_gap(desk):
    desk.see(EDITOR)
    desk.see(EDITOR)
    desk.recorder.close()
    desk.recorder.close()
    desk.crash()
    desk.clock.mono = 100                               # 重启过，单调时钟从头来
    desk.start()
    desk.see(EDITOR, 5000)
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000), ("restart", 4000, 9000)]


def test_a_restart_with_an_earlier_clock_is_a_clock_gap(desk):
    desk.see(EDITOR)
    desk.crash()
    desk.start()
    desk.see(EDITOR, 2000, -60_000)
    assert desk.told() == [("clock", -58_000, 2000)]


def test_a_full_disk_loses_nothing(desk, monkeypatch):
    desk.see(EDITOR)
    desk.see(EDITOR)
    commit = desk.spool.commit

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(desk.spool, "commit", full)
    with pytest.raises(sqlite3.OperationalError):
        desk.see(READER)
    monkeypatch.setattr(desk.spool, "commit", commit)
    desk.recorder.close()
    assert desk.told() == [("com.example.editor", "unknown", 2000, 4000)]       # 没存下的那一眼不算，它以前的都在


def test_a_failed_commit_leaves_neither_half(desk):
    desk.see(EDITOR)
    before = desk.records(), desk.spool.state()
    with pytest.raises(TypeError):
        desk.spool.commit([{"a": 1}], {"last": object()})
    assert (desk.records(), desk.spool.state()) == before
    desk.see(READER)
    assert len(desk.records()) == 1


# ───────────── 发件箱 ─────────────

@pytest.mark.skipif(os.name != "posix", reason="Windows 没有这种权限位")
def test_the_spool_is_private(desk, tmp_path):
    assert stat.S_IMODE(desk.folder.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in desk.folder.iterdir())
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o750)
    link = tmp_path / "link"
    link.symlink_to(desk.folder)
    for folder in (str(shared), str(link), "relative", str(tmp_path / "missing" / "deep"), str(desk.folder / "spool.sqlite3")):
        with pytest.raises(Stopped):
            Spool(folder)
    assert list(shared.iterdir()) == [] and not (ROOT / "relative").exists()


def test_a_linked_file_is_not_followed(tmp_path):
    folder, other = tmp_path / "own", tmp_path / "other"
    folder.mkdir(mode=0o700)
    (folder / "spool.sqlite3").symlink_to(other)
    with pytest.raises(Stopped):
        Spool(str(folder))
    assert not other.exists()


def test_one_collector_for_one_spool(desk):
    desk.see(EDITOR)
    with pytest.raises(Stopped, match="另一个采集器"):
        Spool(str(desk.folder))
    desk.see(READER)
    assert len(desk.records()) == 1


def test_a_broken_spool_is_left_alone(tmp_path):
    folder = tmp_path / "own"
    folder.mkdir(mode=0o700)
    (folder / "spool.sqlite3").write_bytes(b"not a database" * 100)
    with pytest.raises(Stopped, match="没有动它"):
        Spool(str(folder))
    assert (folder / "spool.sqlite3").read_bytes() == b"not a database" * 100


def test_what_was_acknowledged_leaves_no_bytes(desk):
    desk.see((APP, "com.example.delivered"))
    desk.see(READER)
    desk.see(EDITOR)
    rows = desk.spool.waiting()
    on_disk = lambda: b"".join(f.read_bytes() for f in desk.folder.iterdir())          # noqa: E731
    assert b"com.example.delivered" in on_disk()
    desk.spool.delete([rows[0][0]])
    assert b"com.example.delivered" not in on_disk() and b"Reader.exe" in on_disk()
    assert desk.spool.waiting() == rows[1:]


# ───────────── 送 ─────────────

def test_records_arrive_once_and_only_then_leave_the_spool(desk):
    ledger = Server()
    desk.run(of(ledger), None, None, READER, None, LOCKED, *ROUND, EDITOR, *ROUND)
    kinds = sorted((key[1], *r["payload"].values()) for key, r in ledger.rows.items())
    assert kinds == [("activity.gap", "locked"), ("activity.interval", "Reader.exe", "unknown"), ("activity.interval", "com.example.editor", "unknown")]
    assert desk.told()[0][0] == "com.example.editor" and len(desk.told()) == 1          # 停下时才结束的一段，下次送


def test_an_answer_that_was_lost_is_sent_again_as_the_same(desk):
    ledger = Server()
    desk.see(EDITOR)
    desk.see(READER)
    lost = []

    def answer(request):
        r = ledger.answer(request)
        if request.method == "PUT" and not lost:
            lost.append(r)
            raise httpx.ReadTimeout("gone")
        return r
    client = connect(URL, "device-a", httpx.MockTransport(answer))
    sent = desk.records()[0]["ext_id"]
    desk.run(client, *ROUND, None, None)
    assert lost and sent in stored(ledger) and sent not in {r["ext_id"] for r in desk.records()}
    assert "offline" not in {r["payload"].get("reason") for r in desk.records()}        # 问到了准许，只是没送成：照看


# ───────────── 发件箱只归一次登记 ─────────────

FOREIGN = "不是用这个令牌、为这个来源建的"
UNOWNED = "没写归哪次登记"


def everything(desk: Desk) -> tuple:
    """发件箱里的每一样，连同文件的每个字节。"""
    tables = [desk.spool.db.execute(f"SELECT * FROM {t}").fetchall() for t in ("pending", "state", "bound")]
    return tables, (desk.folder / "spool.sqlite3").read_bytes()


def refused(desk: Desk, ledger: Server, token: str, caplog, said: str = FOREIGN) -> str:
    """用这个令牌来跑，因为 said 不开始：没问、没送、没看，发件箱一个字节都没动，话里没有令牌、记号和地址。"""
    before, asked, calls, stored_ = everything(desk), desk.probe.asked, list(ledger.calls), dict(ledger.rows)
    with pytest.raises(Stopped, match=said) as e:
        desk.run(of(ledger, token), *ROUND)
    assert (everything(desk), desk.probe.asked, ledger.calls, ledger.rows) == (before, asked, calls, stored_)
    for secret in (token, "synthetic-a", mark(desk.probe.source, of(ledger, token)), *(m for _, m in before[0][2]), URL):
        assert secret not in str(e.value) + caplog.text
    return str(e.value)


def test_a_new_registration_never_takes_over_what_waits(desk, caplog):
    """原来的缺陷：A 没送完，重新登记成 B，用同一个 --spool，A 的两条就算成了 B 的。"""
    ledger = Server()
    desk.run(of(ledger, "synthetic-a"), None, None, READER, None, None)
    kept = desk.records()
    assert len(kept) == 2 and ledger.rows == {}
    desk.crash()
    desk.start()
    assert "用回原来的令牌" in refused(desk, ledger, "synthetic-b", caplog)
    desk.crash()
    desk.start()                                        # 对照：用回原来的，照样送到，一条不少，编号和内容都没变
    desk.run(of(ledger, "synthetic-a"), None, None, None)
    assert [r for r in ledger.rows.values() if r["ext_id"] in {k["ext_id"] for k in kept}] == kept


def only_open(desk, ledger):
    desk.run(of(ledger, "synthetic-a"), None, None)
    desk.spool.db.execute("DELETE FROM pending")
    desk.recorder = Recorder(desk.probe, desk.clock, desk.spool)
    desk.recorder.tick()
    assert desk.records()[0]["payload"] == {"reason": "restart"}
    desk.spool.db.execute("DELETE FROM pending")
    assert desk.spool.left() == 0 and desk.spool.state()["open"]


def set_aside(desk, ledger):
    desk.run(of(ledger, "synthetic-a"), None, None, READER, None)
    desk.spool.set_aside([desk.spool.waiting()[0][0]])
    assert desk.spool.left() == 2 and len(desk.records()) == 1


def all_sent(desk, ledger):
    desk.run(of(ledger, "synthetic-a"), None, None, READER, None)
    desk.spool.delete([n for n, _ in desk.spool.waiting()])
    assert desk.spool.left() == 0 and desk.spool.state()["open"] is None and desk.spool.state()["last"]


def only_granted(desk, ledger):
    desk.run(of(ledger, "synthetic-a"), None)           # 停的时候才听到准许，一眼没看
    assert desk.probe.asked == 0 and desk.spool.state()["last"] is None


@pytest.mark.parametrize("left", [only_open, set_aside, all_sent, only_granted])
def test_whatever_is_left_belongs_to_the_first_registration(desk, left, caplog):
    """不只是没送的：正开着的一段、服务器不收的、最后看到几点，换了登记都不接着用。"""
    ledger = Server()
    left(desk, ledger)
    desk.crash()
    desk.start()
    refused(desk, ledger, "synthetic-b", caplog)
    desk.crash()
    desk.start()
    asked = desk.probe.asked
    desk.run(of(ledger, "synthetic-a"), *ROUND)
    assert desk.probe.asked > asked and len(desk.spool.waiting()) == desk.spool.left()          # 原来的接着用，不收的也再试过


def test_the_same_token_for_another_source_is_refused(desk, caplog):
    ledger = Server()
    desk.run(of(ledger, "synthetic-a"), None, None, READER, None)
    desk.probe.source = "windows:activity"
    refused(desk, ledger, "synthetic-a", caplog)
    desk.probe.source = SOURCE
    desk.run(of(ledger, "synthetic-a"), None, None, None)
    assert len(ledger.rows) >= 2


@pytest.mark.parametrize("trouble", [401, 403, 404, 503, httpx.ConnectError("x"), "not allowed"])
def test_an_empty_spool_is_nobodys_until_the_server_says_yes(desk, trouble):
    """令牌抄错了、还没授权、连不上：空的发件箱不归它，改对了接着用同一个目录。"""
    ledger = Server()
    if trouble == "not allowed":
        ledger.decide(DENY)
    else:
        ledger.down = trouble
    try:
        desk.run(of(ledger, "synthetic-typo"), *ROUND)
    except Stopped as e:
        assert FOREIGN not in str(e) and UNOWNED not in str(e)
    assert desk.probe.asked == 0 and everything(desk)[0] == [[], [], []]
    desk.crash()
    desk.start()
    ledger.down = None
    ledger.decide(ALLOW)
    desk.run(of(ledger, "synthetic-a"), None, None, READER, *ROUND)
    assert ledger.rows and everything(desk)[0][2] == [(1, mark(SOURCE, of(ledger, "synthetic-a")))]


@pytest.mark.parametrize("looks", [1, 2], ids=["open", "pending"])
def test_what_belongs_to_nobody_known_is_not_sent(desk, looks, caplog):
    """有东西却没写归谁：说不清是哪台设备看见的，不猜，也不归给来试的令牌。没有“原来的令牌”可用，不叫人去找。"""
    for now in (EDITOR, READER)[:looks]:
        desk.probe.now = now
        desk.clock.go(2000)
        desk.recorder.tick()
    assert desk.spool.left() == looks - 1 and desk.spool.state()["open"]
    for token in ("synthetic-a", "synthetic-b", "synthetic-a"):
        said = refused(desk, Server(), token, caplog, UNOWNED)
        assert "原来的令牌" not in said and "换一个新目录，旧的留着" in said and everything(desk)[0][2] == []


def test_whose_it_is_is_stored_before_anything_is_looked_at(desk, monkeypatch):
    ledger = Server()

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")
    with monkeypatch.context() as m:
        m.setattr(desk.spool, "bind", full)
        with pytest.raises(sqlite3.OperationalError):
            desk.run(of(ledger, "synthetic-a"), *ROUND)
    assert desk.probe.asked == 0 and ledger.calls == ["POST"] and everything(desk)[0] == [[], [], []]


def test_the_same_registration_at_another_address_goes_on(desk):
    ledger = Server()
    desk.run(of(ledger, "synthetic-a"), None, None, READER, None)
    kept = {r["ext_id"] for r in desk.records()}
    desk.crash()
    desk.start()
    desk.run(connect("https://archive.example.invalid", "synthetic-a", httpx.MockTransport(ledger.answer)), None, None, None)
    assert kept and kept <= stored(ledger)


def test_what_is_kept_about_the_registration_gives_nothing_away(desk, caplog):
    ledger, token = Server(), "lh_synthetic-token-that-is-made-up"
    caplog.set_level("DEBUG")
    desk.run(of(ledger, token), None, None, READER, *ROUND)
    (_, kept), = everything(desk)[0][2]
    assert re.fullmatch(r"[0-9a-f]{64}", kept)
    on_disk = b"".join(f.read_bytes() for f in desk.folder.iterdir())
    for secret in (token, URL, "127.0.0.1", ingest.sha256_hex(token.encode()), ingest.sha256_hex(f"Bearer {token}".encode())):
        assert secret.encode() not in on_disk           # 也不是服务器存的那个指纹：拿到发件箱，对不上服务器的令牌表
    assert ledger.rows and kept not in json.dumps([*ledger.rows.values(), *desk.records()]) + caplog.text


# ───────────── 准许：只听一种回答 ─────────────

NOT_A_GRANT = {
    "nothing": {}, "a list": [], "a word": "ok", "null": None,
    "echo": {"sources": [SOURCE]}, "echo with denied": {"sources": [SOURCE], "denied": []}, "sources is a string": {"sources": SOURCE, "denied": []},
    "sources is null": {"sources": None, "denied": []}, "no sources": {"denied": []}, "no such source": {"sources": {}, "denied": []},
    "another source": {"sources": {"windows:activity": None}, "denied": []}, "one more source": {"sources": {SOURCE: None, "mac:screen": None}, "denied": []},
    "a value": {"sources": {SOURCE: {"cursor": None}}, "denied": []}, "false": {"sources": {SOURCE: False}, "denied": []},
    "no denied": {"sources": {SOURCE: None}}, "denied is null": {"sources": {SOURCE: None}, "denied": None}, "denied is a map": {"sources": {SOURCE: None}, "denied": {}},
    "denied is a string": {"sources": {SOURCE: None}, "denied": ""}, "denied is false": {"sources": {SOURCE: None}, "denied": False},
    "one more field": {**YES, "error": "x"},
    **{f"denied holds {d!r}": {"sources": {SOURCE: None}, "denied": [d]} for d in (
        None, SOURCE, [], {}, {"source": SOURCE}, {**NO, "source": "mac:screen"}, {**NO, "reason": None}, {**NO, "activity": ""}, {**NO, "more": "x"})},
    "one good refusal, one bad": {"sources": {SOURCE: None}, "denied": [NO, None]}}


@pytest.mark.parametrize("answer", NOT_A_GRANT.values(), ids=NOT_A_GRANT)
@pytest.mark.parametrize("waiting", [False, True])
def test_an_answer_that_is_no_grant_allows_nothing(desk, answer, waiting):
    if waiting:                                         # 上次留下的：也不能拿去送，换来一个“准许”
        desk.see(EDITOR)
        desk.see(READER)
    seen, kept, asked = desk.probe.asked, desk.records(), []
    with pytest.raises(Stopped, match="不当成准许"):
        desk.run(saying(answer, asked=asked), *ROUND)
    assert desk.probe.asked == seen and desk.records()[:1] == kept and asked == ["/v1/exchange"]


@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>hello</html>"), httpx.Response(204), httpx.Response(307, headers={"location": "http://192.0.2.1/"}, json=YES),
    httpx.Response(302, json=YES), httpx.Response(404, json=YES), httpx.Response(422, json=YES)])
def test_a_reply_that_is_no_success_allows_nothing(desk, answer):
    asked = []
    with pytest.raises(Stopped):
        desk.run(saying(answer, asked=asked), *ROUND)
    assert desk.probe.asked == 0 and asked == ["/v1/exchange"]


def test_a_service_that_echoes_allows_nothing(desk):
    desk.see(EDITOR)
    desk.see(READER)
    kept, bodies = desk.records(), []

    def echo(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=request.content, headers={"content-type": "application/json"})
    with pytest.raises(Stopped, match="不当成准许"):
        desk.run(connect(URL, "device-a", httpx.MockTransport(echo)), *ROUND)
    assert desk.probe.asked == 2 and bodies == [{"sources": [SOURCE]}]                  # 它没见到一条记录
    assert desk.records()[:1] == kept


def test_the_one_answer_that_is_a_grant(desk):
    desk.run(saying(YES), None, None, None)
    assert desk.probe.asked == 2


@pytest.mark.parametrize("activity", ["collect", "retain", "access"])
def test_any_refusal_is_no_grant(desk, activity):
    with pytest.raises(Stopped, match="没有准许"):
        desk.run(saying({"sources": {SOURCE: None}, "denied": [{**NO, "activity": activity}]}), *ROUND)
    assert desk.probe.asked == 0


def test_an_answer_that_turns_bad_later_ends_the_grant(desk):
    answers = iter([YES, {"sources": [SOURCE]}])
    client = connect(URL, "device-a", httpx.MockTransport(lambda r: httpx.Response(200, json=next(answers))))
    with pytest.raises(Stopped, match="不当成准许"):
        desk.run(client, *ROUND, None)
    assert desk.probe.asked <= ASK_MS // 2000 + 1


# ───────────── 断线：准许会过期 ─────────────

def test_nothing_is_looked_at_before_the_server_allowed_it(desk):
    ledger = Server()
    ledger.decide(DENY)
    with pytest.raises(Stopped, match="没有准许"):
        desk.run(of(ledger), *[None] * 9)
    assert desk.probe.asked == 0 and desk.records() == []
    ledger.down = httpx.ConnectError("x")
    desk.run(of(ledger), *[None] * 90)
    assert desk.probe.asked == 0 and desk.records() == []


@pytest.mark.parametrize("trouble", [httpx.ConnectError("x"), httpx.ReadTimeout("x"), 500, 503, 429])
def test_an_outage_stops_the_looking_and_becomes_an_offline_gap(desk, trouble, caplog):
    ledger = Server()
    seen, at = [], {}

    def fall():
        ledger.down, at["down"] = trouble, desk.clock.wall

    def later():
        seen.append((desk.probe.asked, desk.records()))
    hours = [None] * (3 * 3600 // 2)
    desk.run(of(ledger), None, None, READER, fall, *ROUND, later, *hours, later, lambda: setattr(ledger, "down", None), *ROUND, EDITOR, *ROUND)
    assert seen[0] == seen[1] and seen[0][0] <= GRANT_MS // 2000                        # 三个小时里一眼也没有多看，攒着的一条没少
    assert [r["payload"]["app"] for r in seen[0][1]] == ["com.example.editor", "Reader.exe"]
    assert {r["ext_id"] for r in seen[0][1]} <= stored(ledger)

    told = timeline(ledger, desk)
    assert [t[0] for t in told] == ["com.example.editor", "Reader.exe", "offline", "Reader.exe", "com.example.editor"]
    assert joined(told)
    gap = told[2]
    assert gap[1] - (at["down"] - T) <= GRANT_MS and gap[2] - gap[1] >= 3 * 3600_000     # 从最后一眼，到再看到为止
    assert sum("问不到准不准" in r.getMessage() for r in caplog.records) == 1            # 几个小时只说一次


@pytest.mark.parametrize("trouble", [httpx.ConnectError("x"), 503])
def test_a_failed_refresh_ends_the_grant_at_once(desk, trouble):
    """知道没问到，就不再看了，不等上一次的准许用满 1 分钟。"""
    ledger = Server()
    desk.run(of(ledger), None, None, lambda: setattr(ledger, "down", trouble), *ROUND * 3)
    assert ASK_MS + 2000 < GRANT_MS and timeline(ledger, desk) == [("com.example.editor", 2000, ASK_MS)]


def test_an_answer_that_never_comes_does_not_stretch_the_grant(desk):
    ledger, pool = Server(), Later()
    asked = []

    def note():
        asked.append(desk.probe.asked)
    desk.run(of(ledger), None, pool.finish, *[None] * 200, note, pool.finish, *[None] * 3, note, pool.finish, *[None] * 3, note, pool=pool)
    # 第一次问到就开始看，最多看 1 分钟。第二次的回答在路上 5 分钟：是准许，可已经过期，要重新问
    assert asked[0] <= GRANT_MS // 2000 and asked[1] == asked[0] < asked[2]
    first, gap, again = timeline(ledger, desk)
    assert (first[0], gap[0], again[0]) == ("com.example.editor", "offline", "com.example.editor") and first[2] == gap[1] and gap[2] == again[1]
    assert first[2] - first[1] < GRANT_MS and gap[2] - gap[1] > 300_000


def test_nothing_is_looked_at_after_a_sleep_before_asking_again(desk):
    ledger = Server()
    seen = []

    def night():
        desk.clock.go(8 * 3600_000)
        ledger.down = httpx.ConnectError("x")
        seen.append(desk.probe.asked)
    desk.run(of(ledger), None, None, None, night, *ROUND, lambda: seen.append(desk.probe.asked), lambda: setattr(ledger, "down", None), *ROUND)
    assert seen[0] == seen[1] < desk.probe.asked
    told = timeline(ledger, desk)
    assert [t[0] for t in told] == ["com.example.editor", "offline", "com.example.editor"] and told[0][2] == told[1][1] and told[1][2] == told[2][1]


def test_slow_answers_do_not_break_the_line(desk):
    """回答每次晚 8 秒：到期前问，所以不断。"""
    class Slow(Later):
        def submit(self, f, *args):
            self.ready = desk.clock.mono + 8000
            return super().submit(f, *args)
    ledger, pool = Server(), Slow()

    def arrive():
        if pool.jobs and desk.clock.mono >= pool.ready:
            pool.finish()
    desk.run(of(ledger), *[arrive] * 300, pool=pool)
    told = timeline(ledger, desk)
    assert len(ledger.calls) > 10 and {t[0] for t in told} == {"com.example.editor"} and joined(told) and told[-1][2] == 598_000


def test_a_crash_during_an_outage_keeps_what_waits(desk):
    ledger = Server()
    desk.run(of(ledger), None, None, READER, lambda: setattr(ledger, "down", 503), *ROUND * 3)
    kept = desk.records()
    assert len(kept) == 2 and ledger.rows == {}
    desk.crash()
    desk.start()
    assert desk.records() == kept
    ledger.down = None
    desk.run(of(ledger), *ROUND)
    assert {r["ext_id"] for r in kept} <= stored(ledger)
    assert "restart" in {r["payload"].get("reason") for r in ledger.rows.values()}


# ───────────── 撤权 ─────────────

@pytest.mark.parametrize("activity", [COLLECT, RETAIN])
def test_a_withdrawn_grant_stops_it_and_keeps_what_waits(desk, activity):
    ledger = Server()
    with pytest.raises(Stopped, match="没有准许"):
        desk.run(of(ledger), None, None, lambda: ledger.decide(DENY, activity), READER, *[None] * 90)
    asked, kept = desk.probe.asked, desk.records()
    assert asked <= ASK_MS // 2000 + 1 and ledger.rows == {} and "PUT" not in ledger.calls
    assert [r["payload"]["app"] for r in kept] == ["com.example.editor", "Reader.exe"]
    desk.crash()
    desk.start()
    with pytest.raises(Stopped):
        desk.run(of(ledger), *[None] * 9)
    assert desk.probe.asked == asked and desk.records() == kept and "PUT" not in ledger.calls
    ledger.decide(ALLOW, activity)
    desk.run(of(ledger), None, None, None)
    assert stored(ledger) == {r["ext_id"] for r in kept}


def test_withdrawn_during_an_outage_sends_nothing_and_starts_nothing(desk):
    ledger = Server()
    seen = []

    def back():
        ledger.decide(DENY)
        ledger.down = None
        seen.append((desk.probe.asked, desk.records(), desk.spool.state()))
    with pytest.raises(Stopped, match="没有准许"):
        desk.run(of(ledger), None, None, READER, lambda: setattr(ledger, "down", 503), *ROUND * 20, back, *ROUND)
    assert seen == [(desk.probe.asked, desk.records(), desk.spool.state())]             # 没有新的一段，也没有把那段时间编成什么
    assert [r["payload"]["app"] for r in desk.records()] == ["com.example.editor", "Reader.exe"]
    assert ledger.rows == {} and "PUT" not in ledger.calls and desk.spool.state()["open"] is None


def test_a_queue_that_was_removed_before_allowing_again_is_never_sent(desk):
    """docs/desktop.md 写的做法：停了，删掉整个目录，再重新准许。"""
    ledger = Server()
    with pytest.raises(Stopped):
        desk.run(of(ledger), None, None, lambda: ledger.decide(DENY), READER, *ROUND)
    kept = {r["ext_id"] for r in desk.records()}
    desk.crash()
    for f in desk.folder.iterdir():
        f.unlink()
    desk.folder.rmdir()
    ledger.decide(ALLOW)
    desk.start()
    desk.run(of(ledger), None, None, None, EDITOR, *ROUND, READER, *ROUND)
    assert kept and ledger.rows and not kept & stored(ledger)


def test_withdrawn_between_the_answer_and_the_batch_keeps_it(desk):
    ledger = Server()
    desk.see(EDITOR)
    desk.see(READER)
    kept = desk.records()
    ledger.before_put = lambda: ledger.decide(DENY)
    with pytest.raises(Stopped, match="没有准许"):
        desk.run(of(ledger), *ROUND)
    assert ledger.calls == ["POST", "PUT"] and ledger.rows == {} and desk.records()[:1] == kept


def test_a_receipt_is_no_grant(desk):
    """送成了一批，不等于还准许：准许只从问的那一刻算起。"""
    desk.see(EDITOR)
    desk.see(READER)
    ledger, pool = Server(), Here()
    courier = Courier(SOURCE, of(ledger), desk.spool, pool)
    courier.step(100)
    assert not courier.granted(100)                     # 还没看回答
    courier.step(100)
    assert courier.granted(100 + GRANT_MS - 1) and not courier.granted(100 + GRANT_MS)
    courier.step(40_000)
    assert ledger.calls == ["POST", "PUT"] and desk.records() == []
    assert courier.granted(100 + GRANT_MS - 1) and not courier.granted(100 + GRANT_MS)


@pytest.mark.parametrize("status", [401, 403])
def test_a_token_that_was_revoked_stops_it(desk, status):
    desk.see(EDITOR)
    desk.see(READER)
    with pytest.raises(Stopped, match="令牌"):
        desk.run(saying(httpx.Response(status, json={"detail": "令牌无效或已作废"})), None, None, None)
    assert desk.probe.asked == 2 and len(desk.records()) == 1

    ledger = Server()
    with pytest.raises(Stopped, match="令牌"):          # 运行中作废
        desk.run(of(ledger), None, None, None, None, lambda: setattr(ledger, "down", status), EDITOR, *ROUND)
    assert desk.probe.asked <= 2 + ASK_MS // 2000 + 1 and desk.records()


@pytest.mark.parametrize("answer", [
    httpx.Response(307, headers={"location": "http://192.0.2.1/"}, json={"status": "stored", "records": 1, "new": 1, "same": 0, "refused": 0}),
    httpx.Response(200, json={"status": "stored", "records": 1, "new": 0, "same": 0, "refused": 0}),
    httpx.Response(200, json={"status": "stored", "records": 2, "new": 2, "same": 0, "refused": 0}),
    httpx.Response(200, json={"status": "stored", "records": 1, "new": True, "same": 0, "refused": 0}),
    httpx.Response(200, json={"records": 1, "new": 1, "same": 0, "refused": 0}),
    httpx.Response(200, json=[]), httpx.Response(200, text="<html>hello</html>"), httpx.Response(413, json={"detail": "x"}),
    httpx.Response(422, json={"error": "bad_batch", "bad": []}), httpx.Response(422, json={"error": "bad_batch", "bad": [{"line": 1}]}),
    httpx.Response(422, json={"error": "bad_batch", "bad": [{"line": [2]}, 3]})])
def test_what_is_no_receipt_deletes_nothing(desk, answer):
    desk.see(EDITOR)
    desk.see(READER)
    before, asked = desk.records(), []
    with pytest.raises(Stopped):
        desk.run(saying(YES, answer, asked), None, None, None)
    assert desk.records()[:1] == before and len(asked) == 2 and asked[0] == "/v1/exchange" and asked[1].startswith("/v1/batches/sha256:")


def test_one_refused_record_does_not_hold_up_the_others(desk, caplog):
    ledger = Server()
    for now in (EDITOR, (APP, "com.example.odd"), READER, EDITOR):
        desk.see(now)
    strict = [True]

    def answer(request):
        if strict and request.method == "PUT":
            lines = desktop_lines(request.content)
            if bad := [{"line": n, "error": "x"} for n, r in enumerate(lines, 1) if r.get("payload", {}).get("app") == "com.example.odd"]:
                return httpx.Response(422, json={"error": "bad_batch", "detail": "x", "bad": bad})
        return ledger.answer(request)
    client = connect(URL, "device-a", httpx.MockTransport(answer))
    desk.run(client, *[None] * 5)
    assert [r["payload"]["app"] for r in ledger.rows.values() if "app" in r["payload"]] == ["com.example.editor", "Reader.exe"]
    assert desk.spool.left() == 1 + len(desk.records()) and "com.example" not in caplog.text            # 不收的那条还在，只是不再送
    (odd,), = desk.spool.db.execute("SELECT record FROM pending WHERE aside").fetchall()
    strict.clear()
    desk.crash()
    desk.start()
    refused(desk, ledger, "synthetic-b", caplog)        # 别的登记来，它还搁在一边
    desk.run(client, *[None] * 5)                       # 原来的登记再启动，再试一遍：还是那一条，编号和内容都没变
    assert json.loads(odd) in ledger.rows.values() and not desk.spool.db.execute("SELECT 1 FROM pending WHERE aside").fetchall()
    assert {r["payload"].get("app") for r in ledger.rows.values()} - {None} == {"com.example.editor", "com.example.odd", "Reader.exe"}


def desktop_lines(raw: bytes) -> list[dict]:
    return [json.loads(x) for x in ingest._decompress(raw, None)[0].splitlines()]


def test_an_erased_range_stays_erased(desk):
    ledger = Server()
    ledger.erase(0, 3000)
    desk.see(EDITOR)
    desk.see(READER)
    desk.see(EDITOR)
    desk.run(of(ledger), None, None, None)
    assert [r["payload"]["app"] for r in ledger.rows.values()] == ["Reader.exe"]
    assert all(r["t_event_ms"] > T + 3000 for r in desk.records())                      # 拒收也是有着落，不留、不再送


def test_an_upload_that_keeps_failing_is_said_once_and_collection_goes_on(desk, caplog):
    ledger = Server()

    def answer(request):
        return httpx.Response(503) if request.method == "PUT" else ledger.answer(request)
    desk.run(connect(URL, "device-a", httpx.MockTransport(answer)), None, None, READER, *ROUND * 4)
    assert [r["payload"]["app"] for r in desk.records()] == ["com.example.editor", "Reader.exe"]            # 问得到准许：没有断
    assert sum("这次没有确认" in r.getMessage() for r in caplog.records) == 1


def test_a_long_backlog_goes_out_without_waiting(desk, monkeypatch):
    monkeypatch.setattr(desktop, "PAGE", 3)
    ledger = Server()
    for n in range(11):
        desk.see((EDITOR, READER)[n % 2])
    desk.run(of(ledger), *[None] * 6)
    assert sum(key[1] == "activity.interval" for key in ledger.rows) == 10


@pytest.mark.parametrize("url", ["", "127.0.0.1:8090", "http://example.invalid", "http://localhost:8090", "http://192.168.1.2:8090", "http://10.0.0.1",
                                 "http://127.0.0.1@example.invalid/", "https://me:secret@example.invalid", "https://", "https:///x", "ftp://127.0.0.1",
                                 "https://example.invalid/?a=secret", "https://example.invalid/#secret", "file:///tmp/x"])
def test_which_addresses_are_refused(url):
    with pytest.raises(Stopped) as e:
        connect(url, "lh_example")
    assert "secret" not in str(e.value)


def test_how_it_connects(monkeypatch):
    made = []
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: made.append(k) or real(**k))
    for url in ("http://127.0.0.1:8090", "http://[::1]:8090", "https://archive.example.invalid"):
        connect(url, "lh_example").http.close()
    assert all(k["verify"] is True and k["trust_env"] is False and k["follow_redirects"] is False for k in made) and len(made) == 3
    for token in ("", "a b", "a\n", "令牌"):
        with pytest.raises(Stopped):
            connect(URL, token)


# ───────────── 命令 ─────────────

@pytest.fixture
def command(monkeypatch, tmp_path):
    """命令行，换掉服务器和探针，信号处理用完还原。"""
    ledger, probe = Server(), FakeProbe()
    real = connect
    monkeypatch.setattr(desktop, "connect", lambda url, token: real(url, token, httpx.MockTransport(ledger.answer)))
    monkeypatch.setattr(desktop, "here", lambda: probe)
    monkeypatch.setattr(desktop, "Clock", CommandClock)
    handlers = {}
    monkeypatch.setattr(desktop.signal, "signal", handlers.__setitem__)
    monkeypatch.setenv("LOCAL_HELPER_URL", URL)
    monkeypatch.setenv("LOCAL_HELPER_TOKEN", "device-a")
    return SimpleNamespace(ledger=ledger, probe=probe, handlers=handlers, folder=tmp_path / "spool", monkeypatch=monkeypatch)


def test_nothing_happens_without_the_owners_word(command, capsys):
    for args in ([], ["--spool", str(command.folder)], ["--opt-in"], ["--help"]):
        with pytest.raises(SystemExit) as e:
            desktop.main(args)
        assert e.value.code == (0 if args == ["--help"] else 2)
    assert "--opt-in" in capsys.readouterr().out
    command.monkeypatch.delenv("LOCAL_HELPER_TOKEN")
    with pytest.raises(SystemExit):
        desktop.main(["--opt-in", "--spool", str(command.folder)])
    assert not command.folder.exists() and command.probe.asked == 0


def test_the_command_stops_on_a_signal_and_goes_on_later(command, caplog):
    class Stops(FakeProbe):
        def sample(self):
            if self.asked == 5:
                command.handlers[desktop.signal.SIGTERM](15, None)
            return super().sample()
    probe = Stops()
    command.monkeypatch.setattr(desktop, "here", lambda: probe)
    args = ["--opt-in", "--spool", str(command.folder)]
    assert desktop.main(args) == 0
    assert command.ledger.rows == {}
    probe.asked = 0
    command.monkeypatch.setattr(desktop, "Clock", lambda: CommandClock(T + 3600_000))
    assert desktop.main(args) == 0
    assert len(command.ledger.rows) == 1                # 上次停下时结束的那一段
    spool = Spool(str(command.folder))
    assert [r["payload"] for _, r in spool.waiting()] == [{"reason": "restart"}, {"app": "com.example.editor", "actor": "unknown"}]
    spool.close()


def test_the_command_says_why_it_stopped(command, caplog):
    command.ledger.decisions[(SOURCE, COLLECT, HERE)] = (DENY, None)
    assert desktop.main(["--opt-in", "--spool", str(command.folder)]) == 1
    assert "没有准许" in caplog.records[-1].getMessage() and command.probe.asked == 0
    command.monkeypatch.setattr(desktop, "here", lambda: None)
    assert desktop.main(["--opt-in", "--spool", str(command.folder)]) == 1
    assert "只支持" in caplog.records[-1].getMessage()


def test_a_lost_reply_then_a_withdrawn_grant_claims_nothing_about_the_archive(command, caplog):
    """总账收下了，回答丢了，接着撤权：同一条两边都有，停下时不说它没送到。重新准许以后按原编号再送，总账里仍是一条，本机的才删。"""
    caplog.set_level("INFO", "collectors.desktop")
    ledger, accept = command.ledger, command.ledger.accept

    class Switches(FakeProbe):
        def sample(self):
            self.now = EDITOR if self.asked < 5 else READER
            return super().sample()
    probe = Switches()
    command.monkeypatch.setattr(desktop, "here", lambda: probe)

    def lost(raw):
        assert accept(raw).json()["new"] == 1
        ledger.accept = accept
        ledger.decide(DENY)
        raise httpx.ReadTimeout("gone")
    ledger.accept = lost

    def waiting():
        spool = Spool(str(command.folder))
        rows, left = [r for _, r in spool.waiting()], spool.left()
        spool.close()
        assert len(rows) == left
        return rows
    args = ["--opt-in", "--spool", str(command.folder)]
    assert desktop.main(args) == 1
    (sent,), kept = ledger.rows.values(), waiting()
    assert sent in kept and len(kept) > 1               # 两边都有的，和总账确实没有的，在发件箱里分不出来
    assert caplog.records[-1].getMessage() == f"不再采集：本人没有准许采集或保留这个来源（docs/authorization.md）。发件箱有 {len(kept)} 条待处理记录"

    ledger.decide(ALLOW)
    ledger.before_put = lambda: command.handlers[desktop.signal.SIGTERM](15, None)          # 再送的那一批在路上时停：等它有了结果
    command.monkeypatch.setattr(desktop, "Clock", lambda: CommandClock(T + 3600_000))
    assert desktop.main(args) == 0
    assert [r for r in ledger.rows.values() if r["ext_id"] == sent["ext_id"]] == [sent]
    assert [r["same"] for r in ledger.receipts.values()] == [0, 1]                          # 真的又送了一次，总账认出是同一条
    left = waiting()
    assert stored(ledger) == {r["ext_id"] for r in kept} and not stored(ledger) & {r["ext_id"] for r in left}
    assert caplog.records[-1].getMessage() == f"停了。发件箱有 {len(left)} 条待处理记录" and "没送到" not in caplog.text


def test_the_command_keeps_the_old_queue_after_registering_again(command, tmp_path, caplog):
    """docs/desktop.md 写的做法：旧目录留着，新令牌用新目录。旧令牌还有效，旧目录里的以后还能由它送。"""
    def once(folder, token):
        class Stops(FakeProbe):
            def sample(self):
                if self.asked == 5:
                    command.handlers[desktop.signal.SIGTERM](15, None)
                return super().sample()
        command.monkeypatch.setattr(desktop, "here", Stops)
        command.monkeypatch.setenv("LOCAL_HELPER_TOKEN", token)
        return desktop.main(["--opt-in", "--spool", str(folder)])
    assert once(command.folder, "synthetic-a") == 0 and command.ledger.rows == {}
    calls, before = list(command.ledger.calls), (command.folder / "spool.sqlite3").read_bytes()
    assert once(command.folder, "synthetic-b") == 1
    said = caplog.records[-1].getMessage()
    assert FOREIGN in said and said.endswith("。发件箱有 1 条待处理记录") and "synthetic" not in caplog.text
    assert command.ledger.calls == calls and (command.folder / "spool.sqlite3").read_bytes() == before
    assert once(tmp_path / "new", "synthetic-b") == 0 and command.ledger.rows == {}
    command.monkeypatch.setattr(desktop, "Clock", lambda: CommandClock(T + 3600_000))
    assert once(command.folder, "synthetic-a") == 0 and len(command.ledger.rows) == 1


# ───────────── 探针：编的系统回答 ─────────────

def test_the_order_of_the_questions():
    class Made(foreground.Probe):
        lock_apps = frozenset({"com.example.lock"})

        def __init__(self, locked, idle, app):
            self.said, self.asked = {"locked": locked, "idle_ms": idle, "app": app}, []
            for name in self.said:
                setattr(self, name, lambda name=name: self.asked.append(name) or self.said[name])
    for said, answer, asked in (((True, 0, "a"), LOCKED, 1), ((False, IDLE_MS, "a"), IDLE, 2), ((False, IDLE_MS - 1, "a"), (APP, "a"), 3),
                                ((False, 0, "com.example.lock"), LOCKED, 3)):
        probe = Made(*said)
        assert probe.sample() == answer and len(probe.asked) == asked       # 锁着、闲着，不问前台是谁


class Dlls:
    """编的 Windows。"""

    def __init__(self, path="C:\\Users\\Ada Example\\Private\\editor.exe", state=0, flags=1, level=1, tick=10_000, last=4_000, window=77, process=88, zone=2):
        self.closed, self.freed = [], []
        info = foreground._SessionInfo(level, 0, 1, state, flags)

        def owner(window, pid):
            pid._obj.value = 4242
            return 1

        def last_input(p):
            assert p._obj.size == 8
            p._obj.tick = last
            return 1

        def image(handle, flags, buffer, size):
            assert (handle, flags) == (process, 0)
            buffer.value = path or ""
            return int(path is not None)

        def query(server, session, what, data, size):
            assert (server, session, what) == (None, 0xFFFFFFFF, 25)
            data._obj.value, size._obj.value = ctypes.addressof(info), ctypes.sizeof(info)
            return 1

        def time_zone(p):
            p._obj.bias, p._obj.standard_bias, p._obj.daylight_bias = 300, 0, -60
            return zone
        self.made = {
            "user32": {"GetForegroundWindow": lambda: window, "GetWindowThreadProcessId": owner, "GetLastInputInfo": last_input},
            "kernel32": {"GetTickCount": lambda: tick, "OpenProcess": lambda access, inherit, pid: process if (access, inherit, pid) == (0x1000, 0, 4242) else 0,
                         "QueryFullProcessImageNameW": image, "CloseHandle": lambda h: self.closed.append(h) or 1, "GetTimeZoneInformation": time_zone},
            "wtsapi32": {"WTSQuerySessionInformationW": query, "WTSFreeMemory": lambda p: self.freed.append(p.value)}}
        self.keep = info

    def __call__(self, name):
        return SimpleNamespace(**self.made[name])


def test_windows_gives_only_the_file_name():
    dlls = Dlls()
    probe = foreground.Windows(dlls)
    assert probe.sample() == (APP, "editor.exe") and probe.source == "windows:activity"
    assert dlls.closed == [88] and len(dlls.freed) == 1


@pytest.mark.parametrize("made, answer", [
    ({"flags": 0}, LOCKED), ({"state": 4}, LOCKED), ({"path": "C:\\Windows\\SystemApps\\LockApp.exe"}, LOCKED),
    ({"tick": IDLE_MS + 5, "last": 5}, IDLE), ({"tick": 4, "last": 2**32 - IDLE_MS}, IDLE),
    ({"tick": 100, "last": 2**32 - 100}, (APP, "editor.exe")), ({"tick": 100, "last": 110}, (APP, "editor.exe"))])
def test_windows_locked_and_idle(made, answer):
    assert foreground.Windows(Dlls(**made)).sample() == answer


@pytest.mark.parametrize("made", [{"window": None}, {"process": None}, {"path": None}, {"path": "C:\\"}, {"flags": 0xFFFFFFFF}, {"level": 0}])
def test_windows_does_not_guess(made):
    with pytest.raises(Unavailable):
        foreground.Windows(Dlls(**made)).sample()


def test_windows_layouts_and_zone():
    assert ctypes.sizeof(foreground._TimeZone) == 172 and foreground._TimeZone.daylight_bias.offset == 168
    assert (foreground._SessionInfo.session.offset, foreground._SessionInfo.flags.offset) == (8, 16)
    assert [foreground._windows_offset(Dlls(zone=z)) for z in (0, 1, 2, 0xFFFFFFFF)] == [-300, -300, -240, None]


@pytest.mark.skipif(sys.platform != "darwin", reason="要 macOS 的库")
def test_mac_reads_objects_made_here(tmp_path, monkeypatch):
    """只装系统库，用这里造的对象走一遍转换：会话字典、应用包。不问会话、不问前台、不问输入。"""
    mac = foreground.Mac()
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    p = ctypes.c_void_p

    def send(target, name, *args):
        return ctypes.CFUNCTYPE(p, p, p, *[p] * len(args))(("objc_msgSend", objc))(target, mac._selector(name), *args)

    def text(s: str):
        return send(mac._class(b"NSString"), b"stringWithUTF8String:", ctypes.cast(ctypes.c_char_p(s.encode()), p))

    def session(**flags):
        made = send(mac._class(b"NSMutableDictionary"), b"new")
        for k, v in flags.items():
            number = ctypes.CFUNCTYPE(p, p, p, ctypes.c_bool)(("objc_msgSend", objc))(mac._class(b"NSNumber"), mac._selector(b"numberWithBool:"), v)
            send(made, b"setObject:forKey:", number, text(k))
        return made

    pool = mac._push()
    try:
        for flags, locked in (({"kCGSSessionOnConsoleKey": True}, False), ({"kCGSSessionOnConsoleKey": True, "CGSSessionScreenIsLocked": True}, True),
                              ({"kCGSSessionOnConsoleKey": True, "CGSSessionScreenIsLocked": False}, False), ({"kCGSSessionOnConsoleKey": False}, True)):
            monkeypatch.setattr(mac, "_session", lambda flags=flags: session(**flags))
            assert mac.locked() is locked
        for nothing in (lambda: session(), lambda: None):
            monkeypatch.setattr(mac, "_session", nothing)
            with pytest.raises(Unavailable):
                mac.locked()

        for name, info, answer in (("a", {"CFBundleIdentifier": "com.example.编辑"}, "com.example.编辑"), ("b", {}, "plain tool")):
            contents = tmp_path / f"{name}.app" / "Contents"
            (contents / "MacOS").mkdir(parents=True)
            (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "plain tool", "CFBundlePackageType": "APPL", **info}))
            (contents / "MacOS" / "plain tool").write_bytes(b"")
            (contents / "MacOS" / "plain tool").chmod(0o700)
            bundle = send(mac._class(b"NSBundle"), b"bundleWithPath:", text(str(contents.parent)))
            assert bundle
            monkeypatch.setattr(mac, "_front", lambda bundle=bundle: bundle)
            assert mac.app() == answer
        monkeypatch.setattr(mac, "_front", lambda: None)
        with pytest.raises(Unavailable):
            mac.app()
        asked = []
        monkeypatch.setattr(mac, "_since", lambda *a: asked.append(a) or 299.9994)
        assert mac.idle_ms() == 299_999 and asked == [(0, 0xFFFFFFFF)]
    finally:
        mac._pop(pool)
