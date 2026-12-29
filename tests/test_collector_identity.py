"""examples/collectors/time_window.py, append_only.py and snapshot.py: an id, a time or a deletion marker that says nothing usable is never turned
into one that does.

No database and no network: the real client, an in-memory transport, and the server's own parser (`ingest.parse_batch`) deciding what
is refused and which identity a record gets. All data is invented."""

from __future__ import annotations

import importlib.util
import json
import os
import re
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from local_helper import ingest
from local_helper.client import Client
from local_helper.query import bookmark

SCRIPTS = Path(__file__).parents[1] / "examples" / "collectors"
DAY, NEXT = "2026-12-09", "2026-12-10"
MISSING = object()
BAD_IDS = {"missing": MISSING, "null": None, "empty": "", "NUL inside": "x\0y", "only NUL": "\0", "half a pair": "x\ud800y", "number": 12, "zero": 0,
           "true": True, "false": False, "list": ["xy"], "object": {"id": "xy"}}
BAD_MARKERS = {"text false": "false", "text true": "true", "empty text": "", "null": None, "zero": 0, "one": 1, "list": [], "object": {"was": "SECRET"}}
GOOD_IDS = ["xy", " xy ", "XY", "12", "null", "x\ufffdy", "x\\u0000y", "\u00e9", "e\u0301", "\U0001f600", "x\ny", "k" * 501]
bad_ids = pytest.mark.parametrize("bad", BAD_IDS.values(), ids=BAD_IDS.keys())


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"identity_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


window, log, cards = load("time_window"), load("append_only"), load("snapshot")


def twice(item: str, name: str, first: object) -> str:
    """The JSON of an item with one more field in front, the same one again. `name` is given as it is spelled in the file."""
    return f'{{"{name}": {json.dumps(first)}, {item[1:]}'


class Server:
    """Accepts or refuses a whole batch as the service does. `items`: id → its versions as (captured, gone, payload).
    The batch number `fail_at` does not arrive. The one number `lost_at` is stored, and its answer does not arrive."""

    def __init__(self):
        self.cursors, self.items, self.sent, self.fail_at, self.lost_at = {}, {}, [], None, None
        self.client = Client(token="synthetic", http=httpx.Client(base_url="http://test", transport=httpx.MockTransport(self.answer)))

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/exchange":
            return httpx.Response(200, json={"sources": {s: {"cursor": self.cursors.get(s)} for s in json.loads(request.content)["sources"]}, "denied": []})
        if self.fail_at == len(self.sent):
            self.fail_at = None
            raise httpx.ConnectError("no answer")
        body = ingest._decompress(request.content, None)[0]
        self.sent.append(body)
        try:
            batch = ingest.parse_batch(body, 1 << 26)
        except ingest.BatchError as e:
            return httpx.Response(422, json={"error": "bad_batch", "detail": str(e), "bad": e.bad})
        new = 0
        for r in batch.records:
            versions, version = self.items.setdefault(r["ext_id"], []), (r["t_captured"], r["gone"], r["payload"])
            new += version not in versions
            versions += [version] if version not in versions else []
        self.cursors |= json.loads(json.dumps(batch.header.get("cursors") or {}))
        if self.lost_at == len(self.sent) - 1:
            self.lost_at = None
            raise httpx.ReadError("no answer")
        return httpx.Response(200, json={"status": "stored", "records": len(batch.records), "new": new, "same": len(batch.records) - new, "refused": 0})

    def gone(self) -> set[str]:
        return {i for i, versions in self.items.items() if any(v[1] for v in versions)}


def ms(minute: int, hour: int = 10) -> int:
    return window.ms(datetime.fromisoformat(f"2026-12-09T{hour:02}:{minute:02}:00+00:00"))


NOW = ms(0, 12)


def visit(i: object, minute: int, hour: int = 10, **over) -> dict:
    at = f"2026-12-09T{hour:02}:{minute:02}:00+00:00"
    v = {"id": i, "at": at, "updated_at": at, "title": f"visit {minute}", "minutes": 30, **over}
    return {k: x for k, x in v.items() if x is not MISSING}


class Visits:
    """The API's answer in a file, and the collector run on it."""

    def __init__(self, path: Path):
        self.path, self.server = path, Server()

    def run(self, *visits: dict | str, day: str = DAY, now: int = NOW, since: int | None = None, body: str | None = None) -> dict:
        """A visit given as text is written as it is, and so is `body`, instead of a list."""
        self.path.write_text(body if body is not None else f"[{', '.join(v if isinstance(v, str) else json.dumps(v) for v in visits)}]")
        return window.sync(self.server.client, str(self.path), now, day, since)

    def stops(self, *visits: dict | str, **more) -> str:
        with pytest.raises(SystemExit) as e:
            self.run(*visits, **more)
        return str(e.value)

    def breaks(self, how: str, k: int, *visits: dict | str, **more) -> None:
        """The kth batch of this run gets no answer. `how`: `fail_at` or `lost_at`."""
        setattr(self.server, how, len(self.server.sent) + k)
        with pytest.raises(httpx.TransportError):
            self.run(*visits, **more)

    @property
    def at(self) -> dict:
        return self.server.cursors[window.SOURCE]["visits"]


@pytest.fixture
def visits(tmp_path) -> Visits:
    return Visits(tmp_path / "visits.json")


no_answer = pytest.mark.parametrize("how", ["fail_at", "lost_at"], ids=["not stored", "stored"])


def line(i: object, n: int, **over) -> bytes:
    m = {"id": i, "at": f"2026-12-09T10:{n:02}:00+00:00", "role": "user", "text": f"message {n}", **over}
    return json.dumps({k: x for k, x in m.items() if x is not MISSING}).encode() + b"\n"


class Log:
    def __init__(self, path: Path):
        self.path, self.server = path, Server()

    def run(self, *lines: bytes, day: str = DAY) -> dict:
        self.path.write_bytes(b"".join(lines))
        return log.sync(self.server.client, str(self.path), day)

    @property
    def at(self) -> dict:
        return self.server.cursors[log.SOURCE][self.path.name]


@pytest.fixture
def session(tmp_path) -> Log:
    return Log(tmp_path / "a.jsonl")


# ───────────── one record ─────────────

def test_only_a_real_true_is_a_deletion():
    assert window.record(visit("a", 1, deleted=True)) | {"gone": True, "payload": {}} == window.record(visit("a", 1, deleted=True))
    for v in (visit("a", 1), visit("a", 1, deleted=False)):
        assert "gone" not in window.record(v) and window.record(v)["payload"] == {"title": "visit 1", "minutes": 30}


@pytest.mark.parametrize("marker", BAD_MARKERS.values(), ids=BAD_MARKERS.keys())
def test_any_other_marker_is_refused(marker):
    with pytest.raises(ValueError, match=r"^deleted is \w+, not true or false$"):
        window.record(visit("a", 1, deleted=marker))


@bad_ids
def test_an_unusable_id_is_refused(bad):
    for make in (lambda: window.record(visit(bad, 1)), lambda: window.record(visit(bad, 1, deleted=True)), lambda: log.record(line(bad, 1))):
        with pytest.raises((ValueError, KeyError)) as e:
            make()
        assert len(str(e.value)) < 60 and "xy" not in str(e.value) and "\0" not in str(e.value)


def test_a_real_id_is_sent_as_it_is_and_only_the_content_is_cleaned(visits, session):
    assert [window.record(visit(i, 1))["ext_id"] for i in GOOD_IDS] == [log.record(line(i, 1))["ext_id"] for i in GOOD_IDS] == GOOD_IDS
    assert window.record(visit("a", 1, title="a\0b\ud800"))["payload"]["title"] == log.record(line("a", 1, text="a\0b\ud800"))["payload"]["text"] == "ab\ufffd"
    # to the server they are as many different items
    assert visits.run(*(visit(i, n) for n, i in enumerate(GOOD_IDS)))["new"] == len(GOOD_IDS) == len(visits.server.items)
    assert session.run(*(line(i, n) for n, i in enumerate(GOOD_IDS)))["new"] == len(GOOD_IDS) == len(session.server.items)
    assert session.at["last"] == GOOD_IDS[-1]


# ───────────── time window: the deletion marker ─────────────

@pytest.mark.parametrize("marker", BAD_MARKERS.values(), ids=BAD_MARKERS.keys())
def test_window_an_unclear_marker_waits_in_stuck_and_deletes_nothing(visits, marker):
    known, other, dead = visit("known", 1), visit("other", 3), visit("dead", 4)
    assert visits.run(known, other, dead)["new"] == 3
    unclear = {"updated_at": "2026-12-09T11:00:00+00:00", "deleted": marker}
    now_dead = dead | {"updated_at": "2026-12-09T11:00:00+00:00", "deleted": True}
    got = visits.run(known | unclear, visit("fresh", 2) | unclear, other, now_dead)
    assert got == {"new": 1, "same": 1, "refused": 0, "stuck": 2, "lost": 0} and visits.server.gone() == {"dead"}
    why = f"deleted is {type(marker).__name__}, not true or false (since {DAY})"
    assert visits.at == {"newest_ms": ms(4), "stuck": {"known": why, "fresh": why}} and b"SECRET" not in b"".join(visits.server.sent)

    # days later, far outside the overlap: both are asked for by id. One turns out alive, the other deleted
    later = NOW + 72 * 3_600_000
    assert visits.run(known | unclear, visit("fresh", 2) | unclear, day=NEXT, now=later)["stuck"] == 2 and visits.at["stuck"]["fresh"] == why
    got = visits.run(known | unclear | {"deleted": True}, visit("fresh", 2) | unclear | {"deleted": False}, now=later)
    assert got == {"new": 2, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert visits.server.gone() == {"dead", "known"} and visits.server.items["fresh"][-1][2]["title"] == "visit 2"


# ───────────── time window: the id ─────────────

@bad_ids
@pytest.mark.parametrize("deleted", [False, True])
def test_window_a_visit_without_a_usable_id_holds_the_position(visits, bad, deleted):
    """The others are delivered, also the ones after it. It is not sent, not under another id and not as a deletion of `xy`."""
    first, last = visit("xy", 1), visit("z", 30, 11)
    broken = visit(bad, 20, title="SECRET", deleted=deleted)
    why = visits.stops(first, broken, last)
    assert why.startswith(f"visits: 1 without a usable id, the first at {ms(20)}: id ") and len(why) < 130
    assert set(visits.server.items) == {"xy", "z"} and not visits.server.gone()
    at = visits.at
    assert at == {"newest_ms": ms(20), "stuck": {}, "down": {"day": DAY, "why": why.removeprefix("visits: "), "last_ms": ms(20)}}

    # the next day nothing has changed: nothing new, the same position, and still since the first day
    assert visits.stops(first, broken, last, day=NEXT) == why and visits.at == at
    assert all(len(v) == 1 for v in visits.server.items.values()) and b"SECRET" not in b"".join(visits.server.sent)

    # corrected: delivered under its own id, and the position moves on
    got = visits.run(first, visit("corrected", 20, deleted=deleted), last, now=NOW + 72 * 3_600_000)
    assert got == {"new": 1, "same": 2, "refused": 0, "stuck": 0, "lost": 0}
    assert visits.at == {"newest_ms": ms(30, 11), "stuck": {}} and visits.server.gone() == ({"corrected"} if deleted else set())


def test_window_the_oldest_of_several_holds_the_position(visits):
    why = visits.stops(visit(None, 9), visit("a", 1), visit("x\0y", 5), visit("b", 7))
    assert f"2 without a usable id, the first at {ms(5)}: id has a NUL" in why and visits.at["newest_ms"] == ms(5)
    # one of them corrected: the other one holds it now
    assert f"1 without a usable id, the first at {ms(9)}" in visits.stops(visit(None, 9), visit("a", 1), visit("c", 5), visit("b", 7), visit("d", 11))
    assert visits.at["newest_ms"] == ms(9) and set(visits.server.items) == {"a", "b", "c", "d"}


def test_window_only_a_visit_without_an_id(visits):
    visits.stops(visit(None, 5))
    assert "newest_ms" not in visits.at and visits.server.items == {}
    assert visits.run(visit("a", 5))["new"] == 1 and visits.at == {"newest_ms": ms(5), "stuck": {}}


def test_window_one_that_turns_up_inside_the_overlap_does_not_move_the_position_back(visits):
    a, b = visit("a", 30), visit("b", 30, 11)
    visits.run(a)
    visits.stops(visit("", 10), a, b)
    assert visits.at["newest_ms"] == ms(30) and set(visits.server.items) == {"a", "b"}
    assert visits.run(visit("late", 10), a, b)["new"] == 1 and visits.at == {"newest_ms": ms(30, 11), "stuck": {}}


SAME = {"new": 0, "same": 1, "refused": 0, "stuck": 0, "lost": 0}


def test_window_backfill_keeps_the_live_position_and_what_it_found(visits):
    """Only a run that reads the place again settles it. Until then every run goes on from the live position and the status names it."""
    old, a = visit("x\0y", 1, 1, title="SECRET"), visit("a", 30)
    visits.run(a)
    at = visits.at
    assert "1 without a usable id" in visits.stops(old, a, since=ms(0, 0))
    again = "2026-12-09T01:01:00+00:00"
    why = f"without a usable id, use --since {again} after the correction: id has a NUL or half a surrogate pair"
    left = {"at": ms(1, 1), "down": {"day": DAY, "why": why}}
    assert visits.at == at | {"backfill": left} and ms(1, 1) == window.ms(datetime.fromisoformat(again))
    assert bookmark(visits.at) == ([f"backfill 整个停住了（{DAY} 起）：{why}"], {}) and b"SECRET" not in b"".join(visits.server.sent)

    # ordinary runs do not come there, whether it was corrected or not. The live position moves on
    new = visit("old", 1, 1)
    assert visits.run(old, a, day=NEXT) == visits.run(new, a, day=NEXT) == SAME and visits.at == at | {"backfill": left}
    b = visit("b", 40)
    assert visits.run(new, a, b)["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}, "backfill": left}

    # nor does one that begins a minute later, one that cannot be read, or one that still finds it: since the first day
    visits.run(new, a, b, since=ms(2, 1), day=NEXT)
    assert visits.at["backfill"] == left
    assert "cannot read" in visits.stops("{", since=ms(0, 0), day=NEXT) and visits.at["backfill"] == left and visits.at["down"]["day"] == NEXT
    assert visits.run(new, a, b)["same"] == 2 and visits.at == {"newest_ms": ms(40), "stuck": {}, "backfill": left}
    visits.stops("{", day=NEXT)
    visits.stops(visit(None, 1, 1), a, b, since=ms(1, 1), day=NEXT)
    now = {"at": ms(1, 1), "down": {"day": DAY, "why": why.split(": ")[0] + ": id is missing, null or empty"}}
    assert visits.at == {"newest_ms": ms(40), "stuck": {}, "backfill": now}         # the live stream itself could be read again

    # corrected and read again from exactly there
    assert visits.run(new, a, b, since=ms(1, 1)) == {"new": 1, "same": 2, "refused": 0, "stuck": 0, "lost": 0}
    assert visits.at == {"newest_ms": ms(40), "stuck": {}} and set(visits.server.items) == {"a", "b", "old"}


def test_window_backfill_the_oldest_one_stands_for_all(visits):
    """Two that only `--since` reaches and one that every run reads. The live position waits for that one alone."""
    a, first, second, live = visit("a", 30), visit("", 1, 1), visit("\0", 1, 5), visit(None, 40)
    visits.run(a)
    assert "3 without a usable id" in visits.stops(first, second, a, live, visit("b", 50), since=ms(0, 0))
    assert (visits.at["newest_ms"], visits.at["backfill"]["at"]) == (ms(40), ms(1, 1)) and "down" in visits.at
    fixed = [visit("f1", 1, 1), a, visit("f4", 40), visit("b", 50)]
    visits.run(*fixed)
    assert (visits.at["newest_ms"], visits.at["backfill"]["at"]) == (ms(50), ms(1, 1)) and "down" not in visits.at

    # reading from the second one does not settle the first. Reading from the first finds that the second is still wrong
    visits.stops(second, *fixed, since=ms(0, 5))
    assert visits.at["backfill"]["at"] == ms(1, 1)
    visits.stops(second, *fixed, since=ms(0, 1))
    assert visits.at["backfill"]["at"] == ms(1, 5) and "f1" in visits.server.items
    assert visits.run(visit("f2", 1, 5), *fixed, since=ms(1, 5))["new"] == 1 and "backfill" not in visits.at


def test_window_backfill_a_waiting_visit_may_be_the_one_without_an_id(visits):
    """It waits in `stuck`, then its id is damaged. It is not counted as lost before that place was read again."""
    waiting, a = visit("w", 1, 1, title=MISSING), visit("a", 30)
    visits.run(waiting, a)
    visits.stops(waiting | {"id": "w\0"}, a, since=ms(0, 0))
    assert visits.run(waiting | {"id": "w\0"}, a)["lost"] == 0 and set(visits.at["stuck"]) == {"w"}
    assert visits.run(visit("v", 1, 1), a, since=ms(0, 0)) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 1}
    assert visits.at["lost"]["last"] == "w" and "backfill" not in visits.at


@pytest.mark.parametrize("k", range(4))
def test_window_backfill_cut_short_is_not_settled(visits, monkeypatch, k):
    """No answer at the kth of three batches, or none of this (3). First while it is wrong, then while it is corrected."""
    monkeypatch.setattr(window, "PAGE", 2)
    old, a = [visit(f"o{n}", n, 1) for n in (1, 2, 4, 5)], visit("a", 30)
    visits.run(a)
    for item, error in ((visit("o3\0", 3, 1), SystemExit), (visit("o3", 3, 1), None)):
        visits.server.fail_at = len(visits.server.sent) + k
        if k < 3 or error:
            with pytest.raises(httpx.ConnectError if k < 3 else error):
                visits.run(*old, item, a, since=ms(0, 0))
        else:
            visits.run(*old, item, a, since=ms(0, 0))
        assert visits.at["newest_ms"] == ms(30) and ("backfill" in visits.at) == (k > 0 if error else k < 3)
        visits.server.fail_at = None
        if error:
            visits.stops(*old, item, a, since=ms(0, 0))
    assert visits.run(*old, visit("o3", 3, 1), a, since=ms(0, 0))["stuck"] == 0 and visits.at == {"newest_ms": ms(30), "stuck": {}}
    assert set(visits.server.items) == {"a", "o1", "o2", "o3", "o4", "o5"} and all(len(v) == 1 for v in visits.server.items.values())


@pytest.mark.parametrize("corrected", [False, True])
@pytest.mark.parametrize("until", [(0, 0), (30, 0), (1, 1)], ids=["empty", "before it", "exactly it"])
def test_window_backfill_survives_a_clock_set_back(visits, until, corrected):
    """The end of the window is not read. A run that ends at the visit or before it knows nothing about it."""
    old, a = visit(None, 1, 1), visit("a", 30)
    visits.run(a)
    visits.stops(old, a, since=ms(0, 0))
    at, new = visits.at, visit("old", 1, 1)
    for since in (ms(0, 0), ms(1, 1), None):
        assert visits.run(new if corrected else old, a, since=since, now=ms(*until), day=NEXT) == SAME | {"same": 0} and visits.at == at
    # the clock is right again: it is still named, the live position went on from where it was, and reading there settles it
    b = visit("b", 40)
    assert visits.run(new, a, b)["new"] == 1 and visits.at == at | {"newest_ms": ms(40)}
    assert visits.run(new, a, b, since=ms(1, 1))["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}}


def test_window_backfill_a_run_that_ends_between_two_settles_neither(visits):
    """The first is corrected, delivered, and named until the second was read too."""
    a, second = visit("a", 30), visit("\0", 5, 1)
    visits.run(a)
    visits.stops(visit(None, 1, 1), second, a, since=ms(0, 0))
    at, first = visits.at, visit("f1", 1, 1)
    for until in (ms(3, 1), ms(5, 1)):
        visits.run(first, second, a, since=ms(0, 0), now=until)
        assert visits.at == at and set(visits.server.items) == {"a", "f1"}
    # it ends after both, but not where every run begins: a third one could be there. The second is still wrong
    visits.stops(first, second, a, since=ms(0, 0), now=ms(6, 1))
    assert visits.at == at
    # nor does an older one that only now turns up take the place of the second for good
    visits.stops(visit("", 50, 0), first, second, a, since=ms(0, 0), now=ms(3, 1), day=NEXT)
    assert visits.at["backfill"]["at"] == ms(50, 0) and visits.at["backfill"]["down"]["day"] == DAY
    assert "--since 2026-12-09T00:50:00+00:00 after the correction: id is missing" in visits.at["backfill"]["down"]["why"]
    visits.stops(visit("f0", 50, 0), first, second, a, since=ms(50, 0))
    assert visits.at["backfill"]["at"] == ms(5, 1)
    assert visits.run(visit("f0", 50, 0), first, visit("f2", 5, 1), a, since=ms(5, 1))["new"] == 1 and visits.at == {"newest_ms": ms(30), "stuck": {}}
    assert set(visits.server.items) == {"a", "f0", "f1", "f2"} and all(len(v) == 1 for v in visits.server.items.values())


@pytest.mark.parametrize("k", range(4))
def test_window_backfill_cut_short_still_names_the_one_not_delivered(visits, monkeypatch, k):
    """The first is corrected, the second is not. No answer at the kth of three batches, or none of this (3). The first is in the second batch."""
    monkeypatch.setattr(window, "PAGE", 2)
    good, bad, a = [visit(f"o{n}", n, 1) for n in (1, 2, 4, 5)], visit(None, 8, 1), visit("a", 30)
    visits.run(a)
    visits.stops(*good, visit(None, 3, 1), bad, a, since=ms(0, 0))
    visits.server.fail_at = len(visits.server.sent) + k
    with pytest.raises(httpx.ConnectError if k < 3 else SystemExit):
        visits.run(*good, visit("o3", 3, 1), bad, a, since=ms(0, 0))
    assert visits.at["backfill"]["at"] == (ms(3, 1) if k < 3 else ms(8, 1)) and ("o3" in visits.server.items) == (k > 1)
    visits.server.fail_at = None
    again = datetime.fromisoformat(visits.at["backfill"]["down"]["why"].split("--since ")[1].split()[0])
    visits.run(*good, visit("o3", 3, 1), visit("o8", 8, 1), a, since=window.ms(again))
    assert visits.at == {"newest_ms": ms(30), "stuck": {}} and set(visits.server.items) == {"a", "o1", "o2", "o3", "o4", "o5", "o8"}


@pytest.mark.parametrize("first", [[], [visit("a", 30)]], ids=["nothing else", "after another"])
def test_window_a_clock_set_back_does_not_clear_the_live_report(visits, first):
    """Every run reads it again, but not one that ends before it. Until then nothing else is given up either."""
    waiting, b = visit("w", 32, title=MISSING), visit("b", 50)
    visits.run(*first, waiting)
    visits.stops(*first, waiting | {"id": "w\0"}, visit(None, 40), b)
    down = visits.at["down"]
    assert down["last_ms"] == ms(40)
    for until in (ms(20), ms(32), ms(40)):
        odd = () if until == ms(40) else (waiting | {"id": "w\0"},)       # the first of the two corrected, the second not read
        visits.run(*first, *odd, visit(None, 40), b, now=until, day=NEXT)
        assert visits.at["down"] == down and set(visits.at["stuck"]) == {"w"} and "lost" not in visits.at and "b" in visits.server.items
    visits.stops("{", now=ms(20))
    visits.run(*first, now=ms(20))
    assert visits.at["down"] == down                                    # with its own reason again
    visits.run(*first, visit("w", 32), visit("c", 40), b)
    assert visits.at == {"newest_ms": ms(50), "stuck": {}} and set(visits.server.items) == {"b", "c", "w", *(v["id"] for v in first)}


def test_window_a_clock_set_back_between_two_keeps_the_newer_one_reported(visits):
    first, second = visit(None, 20), visit("", 40)
    visits.stops(first, second)
    visits.stops(first, second, now=ms(30), day=NEXT)
    assert visits.at["down"]["last_ms"] == ms(40)
    assert visits.run(visit("f", 20), second, now=ms(35))["new"] == 1
    assert (visits.at["newest_ms"], visits.at["down"]["last_ms"], visits.at["down"]["day"]) == (ms(20), ms(40), DAY)
    assert visits.run(visit("f", 20), visit("s", 40))["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}}


def test_window_an_unreadable_answer_is_over_with_the_next_good_one(visits):
    """Also with the clock set back: that report is about no visit."""
    visits.stops("{")
    assert visits.run(now=ms(0, 0)) == SAME | {"same": 0} and visits.at == {"stuck": {}}


@pytest.mark.parametrize("since", [None, ms(0, 0)], ids=["ordinary", "backfill"])
@pytest.mark.parametrize("body", ['{}', '""', 'null', '0', 'false', '"SECRET"', '{"error": "SECRET"}', '{"visits": []}', '[null]', '[[]]', '["SECRET"]',
                                  f'[{json.dumps(visit("SECRET", 50))}, null]', '[{}]', "[" * 100_000], ids=lambda body: body[:12])
def test_window_an_answer_that_is_not_a_list_of_visits_is_not_an_empty_one(visits, body, since):
    """It settles nothing: the visit in `stuck` still exists, and both reports stay, with their reasons and since the first day."""
    b, a = visit("b", 2, 1, deleted="false"), visit("a", 30)
    visits.run(b, a)
    visits.stops(b, a, visit(None, 1, 1), visit("", 40), since=ms(0, 0))
    at = visits.at
    assert set(at) == {"newest_ms", "stuck", "backfill", "down"} and set(at["stuck"]) == {"b"}
    for day in (DAY, NEXT):                                 # the second one does not make the reason longer
        why = visits.stops(body=body, since=since, day=day)
        assert re.fullmatch(r"visits: cannot read the visits: \w+", why)
        assert visits.at == at | {"down": at["down"] | {"why": f"{why.removeprefix('visits: ')}; and before that {at['down']['why']}"}}
    assert set(visits.server.items) == {"a"} and b"SECRET" not in b"".join(visits.server.sent)

    # corrected: an ordinary run still asks for b by its id and sends the deletion. Only reading there settles the backfill
    fixed = [visit("old", 1, 1), b | {"updated_at": "2026-12-09T11:00:00+00:00", "deleted": True}, a, visit("live", 40)]
    assert visits.run(*fixed)["new"] == 2 and visits.server.gone() == {"b"}
    assert visits.at == {"newest_ms": ms(40), "stuck": {}, "backfill": at["backfill"]}
    assert visits.run(*fixed, since=ms(1, 1))["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}}


def test_window_an_empty_list_is_an_answer(visits):
    """The other side: nothing is there any more, so the backfill is settled and the waiting visit is lost, not deleted."""
    b, a = visit("b", 2, 1, deleted="false"), visit("a", 30)
    visits.run(b, a)
    visits.stops(b, a, visit(None, 1, 1), since=ms(0, 0))
    assert visits.run(since=ms(0, 0)) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 1} and not visits.server.gone()
    why = f"deleted is str, not true or false (since {DAY})"
    assert visits.at == {"newest_ms": ms(30), "stuck": {}, "lost": {"n": 1, "last": "b", "why": why, "day": DAY}}


def test_window_a_waiting_visit_is_not_lost_while_another_has_no_id(visits):
    """The nameless one may be the waiting one with a damaged id. Whether it left the source is decided once every visit has a name."""
    waiting, a = visit("w", 5, title=MISSING), visit("a", 6)
    assert visits.run(waiting, a)["stuck"] == 1
    visits.stops(waiting | {"id": "w\0"}, a)
    assert visits.at["stuck"] == {"w": f"KeyError (since {DAY})"} and "lost" not in visits.at
    assert visits.run(visit("w", 5), a) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 0}

    # and one that really left is still counted
    visits.run(waiting | {"id": "v"}, a)
    assert visits.run(a)["lost"] == 1 and visits.at["lost"]["last"] == "v"


def test_window_mixed_batch(visits, monkeypatch):
    """Over the limit, an unclear marker, a real deletion, a broken time, and no id, two to a page."""
    monkeypatch.setattr(window, "PAGE", 2)
    good = [visit(f"g{n}", n) for n in (1, 5, 9)]
    odd = [visit("large", 2, title="x" * 600_000), visit("unclear", 3, deleted="false"), visit("dead", 4, deleted=True), visit("clock", 6, updated_at="SECRET")]
    visits.stops(*good, *odd, visit("g1\0", 7))
    assert set(visits.server.items) == {"g1", "g5", "g9", "dead"} and visits.server.gone() == {"dead"} and visits.at["newest_ms"] == ms(7)
    assert visits.at["stuck"] == {"large": f"payload over 512 KiB (since {DAY})", "unclear": f"deleted is str, not true or false (since {DAY})",
                                  "clock": f"ValueError (since {DAY})"} and b"SECRET" not in b"".join(visits.server.sent)
    assert visits.run(*good, visit("large", 2), visit("unclear", 3), visit("dead", 4, deleted=True), visit("clock", 6), visit("g7", 7)) \
        == {"new": 4, "same": 4, "refused": 0, "stuck": 0, "lost": 0}


@pytest.mark.parametrize("name, first, then", [("id", "z", "x"), (r"\u0069d", "z", "x"), (r"i\u0064", "x", "z"), ("id", "SECRET", "x"), ("id", "x", "x"),
                                              ("id", None, "x"), ("id", "x", None), ("id", ["x"], "x")])
def test_window_an_id_written_twice_names_nothing(visits, name, first, then):
    """Python would keep the last value, so a deletion of z would be one of x. It holds the position like any visit without an id."""
    x, z = visit("x", 1), visit("z", 2)
    visits.run(x, z)
    deleted = {"updated_at": "2026-12-09T11:00:00+00:00", "deleted": True}
    odd, after = twice(json.dumps(visit(then, 20, title="SECRET", **deleted)), name, first), visit("after", 30)
    why = visits.stops(x, z, odd, after)
    assert why == f"visits: 1 without a usable id, the first at {ms(20)}: id is written more than once"
    assert set(visits.server.items) == {"x", "z", "after"} and not visits.server.gone() and visits.at["newest_ms"] == ms(20)
    at = visits.at
    assert visits.stops(x, z, odd, after, day=NEXT) == why and visits.at == at and b"SECRET" not in b"".join(visits.server.sent)

    fixed = [x, z | deleted, after]
    assert visits.run(*fixed) == {"new": 1, "same": 2, "refused": 0, "stuck": 0, "lost": 0} and visits.server.gone() == {"z"}
    assert visits.run(*fixed)["new"] == 0 and visits.at == {"newest_ms": ms(30), "stuck": {}} and len(visits.server.items["x"]) == 1


@pytest.mark.parametrize("name, first, then", [("deleted", False, True), (r"\u0064eleted", False, True), ("deleted", True, False), ("deleted", True, True),
                                              ("deleted", "SECRET", True), ("deleted", None, True)])
def test_window_a_marker_written_twice_deletes_nothing(visits, name, first, then):
    x, after = visit("x", 1), visit("after", 3)
    visits.run(x)
    edit = x | {"updated_at": "2026-12-09T11:00:00+00:00", "title": "edited"}
    odd = twice(json.dumps(edit | {"deleted": then}), name, first)
    assert visits.run(odd, after) == {"new": 1, "same": 0, "refused": 0, "stuck": 1, "lost": 0} and not visits.server.gone()
    assert visits.at == {"newest_ms": ms(3), "stuck": {"x": f"deleted is written more than once (since {DAY})"}}
    assert len(visits.server.items["x"]) == 1 and b"SECRET" not in b"".join(visits.server.sent)
    # asked for by its id long after the overlap
    for deleted in (False, True):
        fixed = edit | {"updated_at": f"2026-12-09T11:0{deleted:d}:00+00:00", "deleted": deleted}
        assert visits.run(fixed, after, now=NOW + 72 * 3_600_000)["stuck"] == 0 and visits.server.gone() == ({"x"} if deleted else set())
        visits.run(twice(json.dumps(edit | {"deleted": then}), name, first), after)


EARLIER, LATER = "2026-12-08T10:20:00+00:00", "2026-12-09T11:20:00+00:00"


@pytest.mark.parametrize("deleted", [MISSING, False, True])
@pytest.mark.parametrize("name, field, first, then", [
    ("at", "at", EARLIER, LATER), ("at", "at", LATER, EARLIER), ("at", "at", LATER, LATER), (r"\u0061t", "at", EARLIER, LATER), ("at", "at", "SECRET", LATER),
    ("at", "at", None, LATER), ("at", "at", LATER, None), ("at", "at", EARLIER, EARLIER), ("at", "at", LATER, "2027-01-01T00:00:00+00:00"),
    ("updated_at", "updated_at", EARLIER, LATER), ("updated_at", "updated_at", LATER, EARLIER), ("updated_at", "updated_at", LATER, LATER),
    (r"updated\u005fat", "updated_at", EARLIER, LATER), ("updated_at", "updated_at", "SECRET", LATER)])
def test_window_a_time_written_twice_is_not_chosen(visits, name, field, first, then, deleted):
    """No version, no deletion and no position from it. It has an id, so it waits under that, and the others go on."""
    x, z = visit("x", 1), visit("z", 2)
    visits.run(x, z)
    edit = visit("x", 1, title="edited", updated_at="2026-12-09T11:00:00+00:00", deleted=deleted)
    odd, after = twice(json.dumps(edit | {field: then}), name, first), visit("after", 30)
    for day in (DAY, NEXT):
        assert visits.run(z, odd, after, day=day)["stuck"] == 1 and not visits.server.gone() and len(visits.server.items["x"]) == 1
        assert visits.at == {"newest_ms": ms(30), "stuck": {"x": f"{field} is written more than once (since {DAY})"}}
    assert set(visits.server.items) == {"x", "z", "after"} and b"SECRET" not in b"".join(visits.server.sent)

    # corrected long after the overlap: found by its id, sent once, with its own time
    late = NOW + 72 * 3_600_000
    assert visits.run(z, edit, after, now=late)["new"] == 1 and visits.at == {"newest_ms": ms(30), "stuck": {}}
    assert visits.run(z, edit, after, now=late)["new"] == 0 and len(visits.server.items["x"]) == 2
    assert visits.server.items["x"][-1][0] == datetime.fromisoformat(edit["updated_at"]) and visits.server.gone() == ({"x"} if deleted is True else set())


def test_window_a_new_visit_with_two_times_is_named_before_the_position_moves(visits, monkeypatch):
    """Neither time is known to be right, so it is in the first batch, wherever they lie. The second batch gets no answer."""
    monkeypatch.setattr(window, "PAGE", 2)
    good = [visit(f"g{n}", n, 11) for n in (1, 2, 3)]
    odd = twice(json.dumps(visit("x", 59, 11, deleted=True)), "at", "2026-12-01T00:00:00+00:00")
    visits.server.fail_at = 1
    with pytest.raises(httpx.ConnectError):
        visits.run(*good, odd)
    assert visits.at == {"newest_ms": ms(1, 11), "stuck": {"x": f"at is written more than once (since {DAY})"}}
    assert visits.run(*good, visit("x", 0, 1, deleted=True))["stuck"] == 0 and visits.server.gone() == {"x"} and visits.at["newest_ms"] == ms(3, 11)


def test_window_only_a_visit_with_two_times_gives_no_position(visits):
    odd = twice(json.dumps(visit("x", 5)), "at", EARLIER)
    assert visits.run(odd)["stuck"] == 1 and "newest_ms" not in visits.at and visits.server.items == {}
    assert visits.run(visit("x", 5))["new"] == 1 and visits.at == {"newest_ms": ms(5), "stuck": {}}


@pytest.mark.parametrize("since", [None, ms(0, 0)])
@pytest.mark.parametrize("bad", [None, "x\0y", ("SECRET", "x")], ids=["null", "NUL inside", "written twice"])
def test_window_neither_a_name_nor_one_time_stops_the_run(visits, bad, since):
    """It cannot be asked for by id, and no position is known to lie before it. Nothing is sent, and what was known stays."""
    a, old, new = visit("a", 30), visit(None, 1, 1), visit("new", 40)
    visits.run(a)
    visits.stops(old, a, since=ms(0, 0))
    at = visits.at
    odd = twice(json.dumps(visit(bad[1] if isinstance(bad, tuple) else bad, 20, deleted=True)), "at", EARLIER)
    odd = twice(odd, "id", bad[0]) if isinstance(bad, tuple) else odd
    why = "cannot read the visits: one has no usable id, and its at is written more than once"
    for day in (DAY, NEXT):
        assert visits.stops(old, a, odd, new, since=since, day=day) == f"visits: {why}"
        assert visits.at == at | {"down": {"day": DAY, "why": why}} and set(visits.server.items) == {"a"}
    assert b"SECRET" not in b"".join(visits.server.sent)
    fixed = [visit("old", 1, 1), a, visit("x", 20, deleted=True), new]
    assert visits.run(*fixed)["new"] == 2 and visits.at == at | {"newest_ms": ms(40)} and visits.server.gone() == {"x"}
    assert visits.run(*fixed, since=ms(1, 1))["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}}


def test_window_no_id_and_two_versions_holds_the_position_by_its_time(visits):
    odd = twice(json.dumps(visit(None, 20, deleted=True)), "updated_at", EARLIER)
    assert visits.stops(odd, visit("b", 30)).endswith("id is missing, null or empty") and visits.at["newest_ms"] == ms(20)
    assert visits.run(visit("x", 20, deleted=True), visit("b", 30))["new"] == 1 and visits.server.gone() == {"x"}


def test_window_a_waiting_visit_whose_id_is_then_written_twice(visits):
    """It is long out of the window and still found by its id. It is not lost, and it holds nothing up."""
    waiting, a = visit("w", 1, 1, title=MISSING), visit("a", 30)
    visits.run(waiting, a)
    stuck = {"w": f"KeyError (since {DAY})"}
    for n, (first, then) in enumerate((("w", "z"), ("z", "w"), (["w"], "w")), 31):
        why = visits.stops(twice(json.dumps(visit(then, 1, 1)), "id", first), a, visit(f"v{n}", n))
        assert why.endswith("id is written more than once") and visits.at == {"newest_ms": ms(n), "stuck": stuck}
    assert visits.run(visit("w", 1, 1), a)["new"] == 1 and visits.at == {"newest_ms": ms(33), "stuck": {}}


def test_window_only_the_visit_itself_is_asked(visits):
    """Fields of an object inside it, and other fields of its own, are content or not read at all: as before, the last value counts."""
    inner = '{"id": 1, "id": 2, "deleted": 1, "deleted": 2, "at": 1, "at": 2, "updated_at": 1, "updated_at": 2}'
    odd = twice(json.dumps(visit("a", 1, title="INNER")).replace('"INNER"', inner), "note", inner)
    quoted = visit("b", 2, title=inner)                     # the same as text
    assert visits.run(twice(odd, "note", 1), quoted)["new"] == 2 and visits.at == {"newest_ms": ms(2), "stuck": {}}
    assert visits.server.items["a"][0][1:] == (False, {"title": {"id": 2, "deleted": 2, "at": 2, "updated_at": 2}, "minutes": 30})
    assert visits.server.items["b"][0][1:] == (False, {"title": inner, "minutes": 30})


@no_answer
@pytest.mark.parametrize("k", range(3))
def test_window_a_failed_delivery_then_a_correction(visits, monkeypatch, k, how):
    """No answer to the kth of three batches. The report is in the first one that is stored, and the position never passes the visit without an id."""
    monkeypatch.setattr(window, "PAGE", 2)
    good = [visit(f"g{n}", n) for n in (1, 2, 3, 5, 6, 7)]
    visits.breaks(how, k, *good, visit("g3\0", 4))
    stored = k + (how == "lost_at")
    down = {"day": DAY, "why": f"1 without a usable id, the first at {ms(4)}: id has a NUL or half a surrogate pair", "last_ms": ms(4)}
    if stored:
        assert visits.at == {"newest_ms": ms([2, 4, 4][stored - 1]), "stuck": {}, "down": down} and len(visits.server.items) == 2 * stored
    else:
        assert visits.server.cursors == {} == visits.server.items
    n = len(visits.server.sent)
    visits.stops(*good, visit("g3\0", 4), day=DAY)
    assert len(visits.server.sent) == n + 3 and visits.at["down"] == down       # three batches, and no other write that could fail
    visits.run(*good, visit("g4", 4), now=NOW + 72 * 3_600_000)
    assert set(visits.server.items) == {f"g{n}" for n in range(1, 8)} and visits.at == {"newest_ms": ms(7), "stuck": {}}
    assert all(len(v) == 1 for v in visits.server.items.values())


@no_answer
@pytest.mark.parametrize("pages", [1, 3])
def test_window_a_report_stays_until_the_last_batch(visits, pages, how):
    """With the real page size. The corrected visit is in the last batch. As long as that is not stored, a clock set back does not hide it."""
    good, x = [visit(str(i), i % 30) for i in range(100 * pages)], visit("x", 40)
    visits.stops(*good, visit(None, 40))
    at = visits.at
    for k in range(pages + 1):
        visits.breaks(how, k, *good, x, day=NEXT)
        if k == pages and how == "lost_at":
            break
        assert visits.at == at and "x" not in visits.server.items
        assert visits.run(*good, x, now=ms(40), day=NEXT)["new"] == 0 and visits.at == at
    assert visits.run(*good, x)["new"] == (how == "fail_at") and visits.at == {"newest_ms": ms(40), "stuck": {}}
    assert len(visits.server.items) == 100 * pages + 1 and all(len(v) == 1 for v in visits.server.items.values())


def test_window_cut_short_with_another_one_before_the_corrected_one(visits, monkeypatch):
    """The report names the new one and still reaches to the corrected one, which was not delivered."""
    monkeypatch.setattr(window, "PAGE", 1)
    a, x = visit("a", 1), visit("x", 40)
    visits.stops(a, visit(None, 40))
    visits.breaks("fail_at", 1, a, visit("", 10), x, day=NEXT)
    down = {"day": DAY, "why": f"1 without a usable id, the first at {ms(10)}: id is missing, null or empty", "last_ms": ms(40)}
    assert visits.at == {"newest_ms": ms(1), "stuck": {}, "down": down}
    assert visits.run(a, visit("y", 10), x, now=ms(40))["new"] == 1 and visits.at["down"] == down
    assert visits.run(a, visit("y", 10), x)["new"] == 1 and visits.at == {"newest_ms": ms(40), "stuck": {}}


@no_answer
@pytest.mark.parametrize("k", range(4))
def test_window_a_first_backfill_cut_short_begins_where_it_stopped(visits, monkeypatch, k, how):
    """The visit without an id is the newest one there. Good ones before it were not delivered either, so `--since` begins at the first of them."""
    monkeypatch.setattr(window, "PAGE", 2)
    good, a = [visit(f"o{n}", n, 1) for n in range(1, 7)], visit("a", 30)
    visits.run(a)
    at, stored = visits.at, k + (how == "lost_at")
    visits.breaks(how, k, *good, visit(None, 50, 1), a, since=ms(0, 0))
    fixed, since = [*good, visit("o50", 50, 1), a], [ms(0, 0), ms(3, 1), ms(5, 1), ms(50, 1), ms(50, 1)][stored]
    if stored:
        again = datetime.fromisoformat(visits.at["backfill"]["down"]["why"].split("--since ")[1].split()[0])
        assert visits.at == at | {"backfill": visits.at["backfill"]} and visits.at["backfill"]["at"] == window.ms(again) == since
        # neither an ordinary run nor one with the clock set back settles it, nor one that is cut short again
        at = visits.at
        visits.run(*fixed, day=NEXT)
        visits.run(*fixed, since=ms(0, 0), now=ms(2, 1), day=NEXT)
        visits.breaks("fail_at", 0, *fixed, since=since)
    assert visits.at == at
    visits.run(*fixed, since=since)
    assert visits.at == {"newest_ms": ms(30), "stuck": {}} and set(visits.server.items) == {v["id"] for v in fixed}
    assert all(len(v) == 1 for v in visits.server.items.values()) and not visits.server.gone()


# ───────────── growing file ─────────────

@bad_ids
@pytest.mark.parametrize("place", [0, 1, 2])
def test_append_a_line_without_a_usable_id_waits_at_its_position(session, bad, place):
    """First, in the middle, and last, where its id used to go into the bookmark and block the file."""
    good = [line("xy", 1), line("z", 2)]
    lines = [*good[:place], line(bad, 3, text="SECRET"), *good[place:]]
    assert session.run(*lines) == {"new": 2, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    at, spot = session.at, f"byte {sum(map(len, lines[:place]))}"
    assert set(session.server.items) == {"xy", "z"} and at["last"] == "z" and at["offset"] == sum(map(len, lines))
    assert list(at["stuck"]) == [spot] and at["stuck"][spot].endswith(f"(since {DAY})") and len(at["stuck"][spot]) < 70
    assert at["stuck"][spot].startswith("KeyError" if bad is MISSING else "id ") and b"SECRET" not in b"".join(session.server.sent)

    # nothing changed: nothing is sent and the bookmark is the same. A line added behind it goes on from there
    assert session.run(*lines, day=NEXT) == {"new": 0, "same": 0, "refused": 0, "stuck": 1, "lost": 0} and session.at == at
    assert session.run(*lines, line("more", 4))["new"] == 1

    # corrected in the file: another file now, read from the start. The old position is counted, as for any broken line
    lines[place] = line("corrected", 3)
    assert session.run(*lines, line("more", 4)) == {"new": 1, "same": 3, "refused": 0, "stuck": 0, "lost": 1}
    assert set(session.server.items) == {"xy", "z", "more", "corrected"} and all(len(v) == 1 for v in session.server.items.values())


@pytest.mark.parametrize("name, first, then", [("id", "a", "xy"), (r"\u0069d", "a", "xy"), ("id", "xy", "a"), ("id", "SECRET", "xy"), ("id", "xy", "xy"),
                                              ("id", None, "xy"), ("id", "xy", 12)])
def test_append_an_id_written_twice_names_nothing(session, name, first, then):
    before, after = line("xy", 1), line("b", 3)
    odd = twice(line(then, 2, text="SECRET").decode(), name, first).encode()
    assert session.run(before, odd, after) == {"new": 2, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    at = session.at
    assert at["stuck"] == {f"byte {len(before)}": f"id is written more than once (since {DAY})"} and at["last"] == "b"
    assert set(session.server.items) == {"xy", "b"} and len(session.server.items["xy"]) == 1 and b"SECRET" not in b"".join(session.server.sent)
    assert session.run(before, odd, after, day=NEXT)["new"] == 0 and session.at == at

    fixed = [before, line("a", 2), after]
    assert session.run(*fixed) == {"new": 1, "same": 2, "refused": 0, "stuck": 0, "lost": 1}
    assert session.run(*fixed)["new"] == 0 and set(session.server.items) == {"xy", "a", "b"} and session.at["stuck"] == {}


@pytest.mark.parametrize("name, first, then", [("at", EARLIER, LATER), ("at", LATER, EARLIER), ("at", LATER, LATER), (r"\u0061t", EARLIER, LATER),
                                              ("at", "SECRET", LATER), ("at", None, LATER)])
def test_append_a_time_written_twice_is_not_chosen(session, name, first, then):
    """`at` is the event time and the version, so a later one would replace the message."""
    before, after = line("a", 1), line("b", 3)
    odd = twice(line("a", 2, at=then, text="edited").decode(), name, first).encode()
    for day in (DAY, NEXT):
        assert session.run(before, odd, after, day=day)["stuck"] == 1
        assert session.at["stuck"] == {f"byte {len(before)}": f"at is written more than once (since {DAY})"} and session.at["last"] == "b"
    assert set(session.server.items) == {"a", "b"} and len(session.server.items["a"]) == 1 and b"SECRET" not in b"".join(session.server.sent)

    fixed = [before, line("a", 2, text="edited"), after]
    assert session.run(*fixed) == {"new": 1, "same": 2, "refused": 0, "stuck": 0, "lost": 1} and session.run(*fixed)["new"] == 0
    assert [v[2]["text"] for v in session.server.items["a"]] == ["message 1", "edited"]


def test_append_only_the_line_itself_is_asked_and_a_good_one_once(session, monkeypatch):
    seen, real = [], log.fields
    monkeypatch.setattr(log, "fields", lambda raw: seen.append(raw) or real(raw))
    inner = '{"id": 1, "id": 2, "at": 1, "at": 2}'
    odd = twice(line("a", 1, text="INNER").decode().replace('"INNER"', inner), "note", inner)
    lines = [twice(odd, "note", 1).encode(), line("b", 2, text=inner), line("c", 3)]
    assert session.run(*lines)["new"] == 3 and session.server.items["a"][0][2] == {"role": "user", "text": {"id": 2, "at": 2}} and seen == lines
    assert session.server.items["b"][0][2]["text"] == inner


@pytest.mark.parametrize("name", ["b\udce1.jsonl", "b\0.jsonl", ""])
def test_append_a_file_name_that_cannot_be_a_key(session, name):
    """Nothing is asked or sent, so no entry is made up for it and the other files keep theirs."""
    session.run(line("a", 1))
    at, sent = json.dumps(session.server.cursors), len(session.server.sent)
    with pytest.raises(SystemExit) as e:
        log.sync(session.server.client, f"{session.path.parent}/{name}" if name else "", DAY)
    assert str(e.value) == "the name of a log file is empty or not storable, so it cannot have a bookmark: rename the file"
    assert (json.dumps(session.server.cursors), len(session.server.sent)) == (at, sent)
    assert session.run(line("a", 1), line("b", 2))["new"] == 1


@pytest.mark.parametrize("k", range(3))
def test_append_a_failed_delivery_then_a_correction(session, monkeypatch, k):
    monkeypatch.setattr(log, "PAGE", 2)
    lines = [line("a", 1), line("a\0", 2), line("b", 3), line("c", 4), line("\0", 5), line("d", 6), line("e", 7)]
    session.server.fail_at = k
    with pytest.raises(httpx.ConnectError):
        session.run(*lines)
    assert log.SOURCE not in session.server.cursors if k == 0 else session.at["offset"] < sum(map(len, lines))
    assert session.run(*lines)["stuck"] == 2 and set(session.server.items) == {"a", "b", "c", "d", "e"}
    lines[1], lines[4] = line("a2", 2), line("c2", 5)
    assert session.run(*lines) == {"new": 2, "same": 5, "refused": 0, "stuck": 0, "lost": 2}
    assert all(len(v) == 1 for v in session.server.items.values())


def test_append_rotated_with_an_unusable_id_at_the_end(session):
    """The old file's last line has no usable id. The unread lines still come first, and the new file is read from its start."""
    session.run(line("a", 1))
    old = session.path.with_name("a.jsonl.1")
    old.write_bytes(line("a", 1) + line("b", 2) + line("b\0", 3))
    assert session.run(line("c", 4)) == {"new": 2, "same": 0, "refused": 0, "stuck": 0, "lost": 1}
    assert set(session.server.items) == {"a", "b", "c"} and session.at["lost"]["why"] == f"id has a NUL or half a surrogate pair (since {DAY})"


# ───────────── folder ─────────────

BAD_PATHS = {"a byte that is not UTF-8": "x\udce1y", "half a pair": "x\ud800y", "in a folder": "x\udce1y/c-9", "only that byte": "\udce1", "NUL": "x\0y"}
bad_paths = pytest.mark.parametrize("bad", BAD_PATHS.values(), ids=BAD_PATHS.keys())


def card(name: object, at: object = "2026-12-09T09:00:00+00:00") -> bytes:
    return json.dumps({"name": name, "phone": "555-0100", "updated_at": at}).encode()


class Folder:
    def __init__(self, path: Path):
        self.path, self.server, self.scans = path, Server(), 0
        path.mkdir()

    def run(self, changes: dict[str, bytes | None], day: str = DAY) -> dict:
        """The cards that changed since the last scan, an hour ago. None: the card disappeared."""
        for i, raw in changes.items():
            file = self.path / f"{i}.json"
            file.unlink() if raw is None else file.write_bytes(raw)
        self.scans += 1
        return cards.sync(self.server.client, str(self.path), NOW + self.scans * 3_600_000, day)

    @property
    def at(self) -> dict:
        return self.server.cursors[cards.SOURCE]["cards"]

    @property
    def times(self) -> dict:
        return {i: entry[1] for i, entry in self.at["cards"].items()}

    @property
    def deletions(self) -> dict:
        """Every deletion that was sent: id → its event time."""
        records = [json.loads(x) for body in self.server.sent for x in body.splitlines()[1:]]
        return {r["ext_id"]: r["t_event_ms"] for r in records if r.get("gone")}


@pytest.fixture
def folder(tmp_path) -> Folder:
    return Folder(tmp_path / "cards")


def event(at: str) -> int:
    return window.ms(datetime.fromisoformat(at))


@bad_paths
def test_snapshot_a_path_that_is_not_text_is_refused(bad):
    with pytest.raises(ValueError, match="^the path of a file is not storable text, so its card has no identity$"):
        cards.record(bad, card("a"), NOW)
    assert [cards.record(i, card("a\0b"), NOW)["ext_id"] for i in GOOD_IDS] == GOOD_IDS
    assert cards.record("x\ufffdy", card("a\0b\ud800"), NOW)["payload"]["name"] == "ab\ufffd"


@bad_paths
def test_snapshot_a_listing_with_such_a_path_is_not_used(tmp_path, monkeypatch, bad):
    """The listing is made up, because not every file system takes such a name. `x\ufffdy` is a real card that it must not be taken for."""
    d, server, real = tmp_path / "cards", Server(), os.walk
    d.mkdir()
    for i in ("x\ufffdy", "c-1", "c-2"):
        (d / f"{i}.json").write_bytes(card(i))
    run = lambda hour, day=DAY: cards.sync(server.client, str(d), NOW + hour * 3_600_000, day)
    assert run(0)["new"] == 3
    at = server.cursors[cards.SOURCE]["cards"]

    # c-2 is gone, perhaps because it is the one with the broken name; c-1 was edited; c-3 is new
    (d / "c-2.json").unlink()
    (d / "c-1.json").write_bytes(card("edited"))
    (d / "c-3.json").write_bytes(card("c-3"))
    folder, _, name = f"{bad}.json".rpartition("/")
    monkeypatch.setattr(os, "walk", lambda top, **more: [*real(top, **more), (os.path.join(top, folder), [], [name])])
    why = "the path of a file is not storable text, so its card has no identity"
    for hour, day in ((1, DAY), (2, NEXT)):
        with pytest.raises(SystemExit) as e:
            run(hour, day)
        assert str(e.value) == f"cards: {why}" and server.cursors[cards.SOURCE]["cards"] == at | {"down": {"day": DAY, "why": why}}
    assert set(server.items) == {"x\ufffdy", "c-1", "c-2"} and not server.gone() and all(len(v) == 1 for v in server.items.values())

    # renamed: everything that changed in between is found
    monkeypatch.setattr(os, "walk", real)
    (d / "c-4.json").write_bytes(card("c-4"))
    assert run(3) == {"new": 4, "same": 0, "refused": 0, "stuck": 0, "lost": 0} and run(4)["new"] == 0
    assert server.gone() == {"c-2"} and server.items["c-1"][-1][2]["name"] == "edited" and len(server.items["x\ufffdy"]) == 1
    assert "down" not in server.cursors[cards.SOURCE]["cards"] and set(server.cursors[cards.SOURCE]["cards"]["cards"]) == {"x\ufffdy", "c-1", "c-3", "c-4"}


READ, MARCH, DECEMBER = "2026-03-14T09:00:00+00:00", "2026-03-15T09:00:00+00:00", "2026-12-09T09:00:00+00:00"
TWO_TIMES = f"updated_at is written more than once (since {DAY})"


@pytest.mark.parametrize("name, first, then", [("updated_at", MARCH, DECEMBER), ("updated_at", DECEMBER, MARCH), ("updated_at", MARCH, MARCH),
                                              (r"\u0075pdated_at", MARCH, DECEMBER), (r"updated\u005fat", DECEMBER, MARCH),
                                              ("updated_at", "SECRET", DECEMBER), ("updated_at", DECEMBER, "SECRET"),
                                              ("updated_at", None, DECEMBER), ("updated_at", DECEMBER, None), ("updated_at", [MARCH], DECEMBER)])
def test_snapshot_a_time_written_twice_is_not_chosen(folder, name, first, then):
    """`a` was read before, `new` never. Beside them one card is edited, one is added and one is really gone."""
    odd = lambda who: twice(card(who, then).decode(), name, first).encode()
    assert folder.run({i: card(i, READ) for i in ("a", "b", "c")})["new"] == 3
    good = folder.at["cards"]["a"]
    changes = {"a": odd("SECRET"), "new": odd("SECRET"), "b": card("edited", MARCH), "c": None, "d": card("d", MARCH)}
    assert folder.run(changes) == {"new": 3, "same": 0, "refused": 0, "stuck": 2, "lost": 0}
    at = folder.at
    assert at["stuck"] == {"a": TWO_TIMES, "new": TWO_TIMES} and at["cards"]["a"] == good
    assert folder.times == {"a": event(READ), "b": event(MARCH), "d": event(MARCH)} and folder.deletions == {"c": event(READ)}
    assert set(folder.server.items) == {"a", "b", "c", "d"} and len(folder.server.items["a"]) == 1

    # not touched: named again with the first day, and nothing is sent
    assert folder.run({}, NEXT) == {"new": 0, "same": 0, "refused": 0, "stuck": 2, "lost": 0}
    assert folder.at == at | {"scan_ms": folder.at["scan_ms"]} and b"SECRET" not in b"".join(folder.server.sent)

    # corrected
    assert folder.run({"a": card("fixed", DECEMBER), "new": card("new", MARCH)}) == {"new": 2, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert folder.times == {"a": event(DECEMBER), "b": event(MARCH), "d": event(MARCH), "new": event(MARCH)} and folder.at["stuck"] == {}
    assert [v[2]["name"] for v in folder.server.items["a"]] == ["a", "fixed"] and folder.server.gone() == {"c"} and folder.run({})["new"] == 0


def test_snapshot_a_card_with_two_times_that_disappears(folder):
    """Read before: a deletion, at the last time that was read. Never read: nothing to delete, so it is counted."""
    odd = twice(card("x", DECEMBER).decode(), "updated_at", MARCH).encode()
    folder.run({"a": card("a", READ), "b": card("b", READ)})
    assert folder.run({"a": odd, "new": odd})["stuck"] == 2 and folder.deletions == {}
    assert folder.run({"a": None, "new": None}, NEXT) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 1}
    assert folder.deletions == {"a": event(READ)} and set(folder.server.items) == {"a", "b"} and folder.times == {"b": event(READ)}
    assert folder.at["lost"] == {"n": 1, "last": "new", "why": TWO_TIMES, "day": NEXT} and folder.at["stuck"] == {}


def test_snapshot_a_card_put_back_as_it_was_read(folder):
    """Its fingerprint was kept, so there is nothing to send, and a later deletion has its time."""
    folder.run({"a": card("a", READ)})
    at = folder.at
    assert folder.run({"a": twice(card("a", DECEMBER).decode(), "updated_at", READ).encode()})["stuck"] == 1
    assert folder.run({"a": card("a", READ)}) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert folder.at == at | {"scan_ms": folder.at["scan_ms"]} and folder.run({"a": None})["new"] == 1 and folder.deletions == {"a": event(READ)}


@pytest.mark.parametrize("k", range(3))
def test_snapshot_a_failed_delivery_then_a_correction(folder, monkeypatch, k):
    """No answer at the kth of three batches: an edit and a new card, another new card and a deletion, one more deletion."""
    monkeypatch.setattr(cards, "PAGE", 2)
    odd = twice(card("x", DECEMBER).decode(), "updated_at", MARCH).encode()
    folder.run({i: card(i, READ) for i in ("a", "b")})
    folder.run({i: card(i, READ) for i in ("y", "z")})
    before, folder.server.fail_at = folder.at, len(folder.server.sent) + k
    with pytest.raises(httpx.ConnectError):
        folder.run({"a": odd, "new": odd, "b": card("edited", MARCH), "c": card("c", MARCH), "d": card("d", MARCH), "y": None, "z": None})
    assert folder.at == before if k == 0 else folder.at["stuck"] == {"a": TWO_TIMES, "new": TWO_TIMES}
    assert folder.at["cards"]["a"] == before["cards"]["a"] and "new" not in folder.server.items and len(folder.server.items["a"]) == 1

    folder.run({"a": card("fixed", DECEMBER), "new": card("new", MARCH)})
    assert folder.times == {"a": event(DECEMBER), "b": event(MARCH), "c": event(MARCH), "d": event(MARCH), "new": event(MARCH)}
    assert folder.at["stuck"] == {} and "lost" not in folder.at and folder.deletions == {"y": event(READ), "z": event(READ)}
    assert {i: len(v) for i, v in folder.server.items.items()} == {"a": 2, "b": 2, "c": 1, "d": 1, "new": 1, "y": 2, "z": 2}


def test_snapshot_only_the_card_itself_is_asked(folder):
    """Fields of an object inside it, the same as text, and other fields of its own are as before: the last value counts."""
    inner = '{"updated_at": 1, "updated_at": 2}'
    nested = twice(card("INNER", MARCH).decode().replace('"INNER"', inner), "note", inner)
    odd = twice(nested, "updated_at", DECEMBER)             # an object lies between its two times
    raw = {"nested": twice(nested, "note", 1), "quoted": card(inner, MARCH).decode(), "odd": odd, "list": f"[{odd}]"}
    assert folder.run({i: x.encode() for i, x in raw.items()}) == {"new": 2, "same": 0, "refused": 0, "stuck": 2, "lost": 0}
    assert folder.at["stuck"] == {"odd": TWO_TIMES, "list": f"TypeError (since {DAY})"} and folder.times == {"nested": event(MARCH), "quoted": event(MARCH)}
    assert [folder.server.items[i][0][2]["name"] for i in ("nested", "quoted")] == [{"updated_at": 2}, inner]
