"""What a collector states about its reading, and which pairs a caller is told about, without a database. All data is invented.

Real: the statement and its rules, the ranges, the decisions (authorization.Rules), the tool's own checks, the grant, the last check of both
surfaces, which tools a signed client has, collectors/streams.py. Faked: the rows, and storage in memory (test_stream_identity.Ledger).
The numbers, the scoped views, the API and the tool host are shown in tests/test_coverage_ledger.py against a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_coverage.py"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient
from test_stream_identity import DAY, Ledger

from collectors.streams import Found, Pending, Stream, open_stream
from local_helper import api, archive_tools, authorization, coverage, erase, execution, ingest, local_tools, observed, operations, query
from local_helper.agent_tools import signed
from local_helper.authorization import ACCESS, ALLOW, ANY, COLLECT, DENY, HERE, RETAIN, REVOKE, Rules
from local_helper.config import Settings
from local_helper.contracts import Conflict

ROOT = Path(__file__).parents[1]
PAGE = (ROOT / "docs" / "collector-contract.md").read_text(encoding="utf-8")
T, H = 1796810400000, 3_600_000
KIND, SOURCE, OTHER = "example.visit", "mac:example-browser", "mac:example-hidden"
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def span(a: int, b: int, **more) -> dict:
    """Hours after T."""
    return {"from_ms": T + a * H, "to_ms": T + b * H, **more}


def said(**over) -> dict:
    return {"kind": KIND, "tried_ms": T, "result": "read", "read_ms": T, **over}


def told(entry: dict) -> coverage.Scan:
    (kind, scan), = coverage.scans({"history": entry})
    assert kind == KIND
    return scan


def hours(ranges) -> list[tuple[float, float]]:
    return [tuple((x.timestamp() * 1000 - T) / H for x in (r.start, r.end)) for r in ranges]


def at(hour: float) -> datetime:
    return ingest.ms_to_dt(T + hour * H)


# ───────────── the statement ─────────────

def test_the_example_on_the_page():
    cursor = json.loads(re.search(r"<!-- example: observed -->\n```json\n(.*?)\n```", PAGE, re.S)[1])
    (kind, scan), = coverage.scans(cursor)
    assert (kind, scan.result, scan.available, scan.fidelity, scan.stuck_items, scan.lost_items, scan.stopped) == (KIND, "read", 120, "partial", 1, 0, False)
    assert hours(scan.observed) == [(-120, -96), (-95, -72), (-24, 0)]                    # the lost hour is cut out of the older range
    assert [(g.state, g.count) for g in scan.gaps] == [("lost", None), ("pending", None)]
    assert scan.read_at == scan.tried_at == ingest.ms_to_dt(T) and scan.reach == ingest.ms_to_dt(T - 120 * H)
    shown = scan.model_dump_json()
    assert not [x for x in ("history", "57", "42", "no usable time") if x in shown]         # no stream, position, item or reason
    # the readers that were there before see what they saw
    assert query.bookmark(cursor) == query.bookmark({"history": {k: v for k, v in cursor["history"].items() if k != "observed"}})


def test_a_good_last_try_does_not_hide_an_old_gap():
    scan = told({"id": 9, "observed": said(ranges=[span(-10, 0)], gaps=[span(-90, -80, state="pending"), span(-99, -95, state="lost", n=4)])})
    assert scan.result == "read" and hours(scan.observed) == [(-10, 0)]
    assert [(g.state, g.count) for g in scan.gaps] == [("lost", 4), ("pending", None)]


@pytest.mark.parametrize("ranges,gaps,expected", [
    ([(0, 5), (3, 8)], [], [(0, 8)]),                             # an overlap is covered once
    ([(3, 8), (0, 3)], [], [(0, 8)]),                             # a backfill that reaches the live range, in any order
    ([(0, 8), (2, 4)], [], [(0, 8)]),
    ([(5, 8), (0, 3)], [], [(0, 3), (5, 8)]),                     # nothing is filled in between
    ([(0, 8)], [(2, 4), (3, 5)], [(0, 2), (5, 8)]),
    ([(0, 8)], [(0, 1), (7, 9)], [(1, 7)]),
    ([(0, 2), (4, 6)], [(1, 5)], [(0, 1), (5, 6)]),
    ([(0, 8)], [(-1, 9)], []),
    ([(0, 2)], [(2, 4)], [(0, 2)]),                               # they only touch
    ([], [], []),
])
def test_ranges(ranges, gaps, expected):
    scan = told({"observed": said(ranges=[span(*r) for r in ranges], gaps=[span(*g, state="pending") for g in gaps])})
    assert hours(scan.observed) == expected


def test_what_was_not_stated_is_unknown():
    scan = told({"observed": said(result="failed", read_ms=None)})
    assert (scan.read_at, scan.observed, scan.gaps, scan.reach, scan.available, scan.fidelity) == (None,) * 6
    assert told({"observed": said(ranges=[], gaps=[], available=0)}).model_dump(include={"observed", "gaps", "available"}) == {"observed": [], "gaps": [], "available": 0}
    for cursor in (None, {}, 7, [], {"id": 57}, {"history": {"id": 57, "scan_ms": T, "stuck": {"1": "x"}}}, {"mailboxes": {"INBOX": {"last_uid": 41}}}):
        assert coverage.scans(cursor) == []                       # an older bookmark says nothing, whatever its times are


@pytest.mark.parametrize("result", ["partial", "not_enabled", "no_access", "failed"])
def test_a_bad_try_keeps_the_last_good_one(result):
    scan = told({"down": {"day": "2026-12-09", "why": "secret reason"}, "observed": said(result=result, tried_ms=T + H, ranges=[span(-5, 0)])})
    assert scan.result == result and scan.stopped and scan.read_at == ingest.ms_to_dt(T) < scan.tried_at and hours(scan.observed) == [(-5, 0)]
    assert "secret" not in scan.model_dump_json()


@pytest.mark.parametrize("lost,expected", [
    (None, 0), ({}, 0),                                           # no loss was stated
    ({"n": 3}, 3), ({"n": 3, "unknown": False}, 3),               # counted
    ({"n": 3, "unknown": True}, None), ({"n": 0, "unknown": True}, None), ({"unknown": True}, None),      # n proves nothing, not even a part
    ({"n": 4, "unproven": 0}, 4), ({"n": 4, "unknown": False, "unproven": 0}, 4),                         # every one is known to be lost
    ({"n": 4, "unproven": 3}, None), ({"n": 4, "unproven": 4}, None), ({"n": 4, "unknown": False, "unproven": 3}, None),      # an upper bound
    ({"n": 4, "unknown": True, "unproven": 3}, None), ({"n": 4, "unknown": True, "unproven": 0}, None), ({"unproven": 0}, None),
    ({"n": 0}, None), ({"why": "purged"}, None), ({"n": "many"}, None), ({"n": True}, None), ("x", None),
    ([], None), (0, None), (False, None), ("", None),             # not a loss, and not the statement that there is none
    ({"n": 3, "why": "3 and an unknown number"}, 3),              # an older statement: the reason is not interpreted
])
def test_a_loss_that_is_not_counted_is_unknown(lost, expected):
    assert told({"lost": lost, "observed": said()}).lost_items == expected
    assert told({"observed": said()}).lost_items == 0


@pytest.mark.parametrize("mark", [None, 0, 1, 0.0, "", "false", "true", [], [False], {}, {"n": 1}], ids=repr)
def test_a_mark_that_is_no_boolean_proves_no_number(mark):
    """Whoever wrote it had something to say about the total. An empty value is not the statement that all were counted."""
    for n in (1, 3, 4):
        assert told({"lost": {"n": n, "unknown": mark}, "observed": said()}).lost_items is None
        assert told({"lost": {"n": n, "unknown": False}, "observed": said()}).lost_items == n == told({"lost": {"n": n}, "observed": said()}).lost_items


@pytest.mark.parametrize("unproven", [None, False, True, 0.0, -1, "", "0", "3", [], {}], ids=repr)
def test_an_unproven_count_that_is_not_zero_proves_no_number(unproven):
    """Only the integer 0 says that every one is known to be lost."""
    assert told({"lost": {"n": 4, "unproven": unproven}, "observed": said()}).lost_items is None
    assert tuple(s.lost_items for _, s in coverage.scans(grouped(lost={"frame_id": {"n": 4, "unproven": unproven}, "display_layout_id": {"n": 4, "unproven": 0}}))) == (None, 4)


def test_an_unknown_total_stays_unknown_only_while_the_mark_is_kept():
    """A writer that adds to `n` has to carry the mark. Without it the entry is the same as an older one that was counted, and is told like it."""
    first = {"n": 2, "unknown": True, "last": 41, "why": "replaced", "day": DAY}
    for n in (3, 4):                                              # one more item, then a run of ids
        later = {**first, "n": n, "last": 41 + n, "why": "purged"}
        beside = {"observed": said(), "lost": {"n": 7}}
        got = coverage.scans({"history": {"lost": later, "observed": said()}, "marks": beside})
        assert [s.lost_items for _, s in got] == [None, 7]        # and the stream next to it keeps its own number
        dropped = {k: v for k, v in later.items() if k != "unknown"}
        assert told({"lost": dropped, "observed": said()}).lost_items == n


def test_the_mark_of_an_incomplete_count_changes_no_older_reader():
    lost = {"n": 3, "last": 41, "why": "purged", "day": DAY}
    (_, before), (_, after) = (query.bookmark({"history": {"id": 57, "lost": x}}) for x in (lost, {**lost, "unknown": True}))
    assert after["history"]["n"] == 3 and query.gone("history", after["history"]) == query.gone("history", before["history"])


@pytest.mark.parametrize("over", [
    {"extra": 1}, {"tried_ms": None}, {"tried_ms": str(T)}, {"tried_ms": float(T) + 0.5}, {"tried_ms": True}, {"tried_ms": 10**18}, {"result": "ok"},
    {"read_ms": T - 1}, {"read_ms": None}, {"available": -1}, {"fidelity": "good"}, {"ranges": [span(1, 1)]}, {"ranges": [span(2, 1)]}, {"ranges": [span(0, 1, n=1)]},
    {"ranges": [span(2 * i, 2 * i + 1) for i in range(observed.SPANS + 1)]}, {"gaps": [span(0, 1)]}, {"gaps": [span(0, 1, state="lost", n=0)]},
    {"gaps": [span(2 * i, 2 * i + 1, state="lost") for i in range(observed.SPANS + 1)]},
])
def test_what_breaks_the_rules_is_unknown(over):
    """Shown as a stream that says nothing: neither dropped, which would make the others look complete, nor half believed."""
    scan = told({"stuck": {"1": "x"}, "observed": said(**{"ranges": [span(0, 1)], **over})})
    assert scan == coverage.Scan(stopped=False, stuck_items=1, lost_items=0)


def test_the_most_an_entry_may_name():
    many = [span(2 * i, 2 * i + 1) for i in range(observed.SPANS)]
    assert len(told({"observed": said(ranges=many)}).observed) == observed.SPANS
    assert len(told({"observed": said(ranges=[span(0, 200)], gaps=[{**s, "state": "pending"} for s in many])}).observed) == observed.SPANS


@pytest.mark.parametrize("own", ["read", None, 5, [], {}, {"result": "read"}, {"kind": 5}, {"kind": "Not A Kind"}, {"kind": KIND + "\n"}])
def test_a_statement_without_a_kind_is_not_told(own):
    assert coverage.scans({"history": {"observed": own}, "present": {"observed": T}}) == []


MARKS = {"device": "d1", "account": "a1", "library": "b2", "conditional": True}       # what collectors/streams.py writes into its entries
NAMES = ("past", "observed", "device", "account", "library", "stuck", "down", "lost")


def test_a_library_that_was_left_says_nothing():
    """collectors/streams.py keeps the positions of the libraries that were replaced under `past`. No range there is one of the present library."""
    old = {"id": 80, "observed": said(ranges=[span(-500, -400)])}
    entry = {**MARKS, "id": 1, "observed": said(ranges=[span(-1, 0)]), "past": {"a1": old, "b2": [old, old]}}
    for name in ("history", *NAMES):
        assert [hours(s.observed) for _, s in coverage.scans({name: entry})] == [[(-1, 0)]]
        assert coverage.scans({name: {k: v for k, v in entry.items() if k != "observed"}}) == []


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("more", [{}, {"kind": KIND}, {**MARKS, "past": {}}], ids=["older", "with a kind of its own", "streams.py"])
def test_a_stream_or_a_mailbox_may_have_any_name(name, more):
    entry = {"last_uid": 4, **more, "observed": said(available=4)}
    beside = {"last_uid": 9, "observed": said(available=9)}
    for cursor in ({name: entry, "history": beside}, {"mailboxes": {"INBOX": beside, name: entry}}, {"mailboxes": {**dict.fromkeys(NAMES, entry), "INBOX": beside}}):
        found = sorted(s.available for _, s in coverage.scans(cursor))
        assert found == [4] * (len(cursor.get("mailboxes", cursor)) - 1) + [9]


def test_streams_of_several_kinds_at_any_depth():
    mail = {"INBOX": {"last_uid": 4, "observed": said(kind="email")}, "Sent": {"last_uid": 2, "observed": said(kind="email", result="failed", read_ms=None)}}
    got = coverage.scans({"mailboxes": mail, "history": {"observed": said()}})
    assert [(k, s.result) for k, s in got] == [("email", "read"), ("email", "failed"), (KIND, "read")]


# ───────────── a part of the time ─────────────

STATED = {"stuck": {"4": "x"}, "lost": {"n": 3}, "observed": said(ranges=[span(-12, 0)], gaps=[span(-5, -3, state="lost", n=3)], available=9)}


def cut(entry: dict, start: float | None, end: float | None) -> coverage.Scan:
    return coverage.within(told(entry), *(None if h is None else at(h) for h in (start, end)))


@pytest.mark.parametrize("start,end,read,gaps", [
    (-12, -8, [(-12, -8)], []),
    (-5, -3, [], [(-5, -3, 3)]),                                  # exactly the gap: its number still holds
    (-6, -2, [(-6, -5), (-3, -2)], [(-5, -3, 3)]),
    (-6, -4, [(-6, -5)], [(-5, -4, None)]),                       # a part of it: nobody stated how many of the three are here
    (-4, -2, [(-3, -2)], [(-4, -3, None)]),
    (-4.5, -3.5, [], [(-4.5, -3.5, None)]),
    (-8, -5, [(-8, -5)], []), (-3, -1, [(-3, -1)], []),           # they only touch
    (-1, 0, [(-1, 0)], []),
    (0, 1, [], []), (-99, -12, [], []),                           # nothing was stated about it
    (-99, 99, [(-12, -5), (-3, 0)], [(-5, -3, 3)]),
    (None, -4, [(-12, -5)], [(-5, -4, None)]), (-4, None, [(-3, 0)], [(-4, -3, None)]),
    (None, None, [(-12, -5), (-3, 0)], [(-5, -3, 3)]),
])
def test_ranges_and_gaps_are_cut_and_nothing_else(start, end, read, gaps):
    scan, whole = cut(STATED, start, end), told(STATED)
    assert hours(scan.observed) == read and [(*h, g.count) for h, g in zip(hours(scan.gaps), scan.gaps, strict=True)] == gaps
    assert all(g.state == "lost" for g in scan.gaps)
    assert scan.model_dump(exclude={"observed", "gaps"}) == whole.model_dump(exclude={"observed", "gaps"}) and scan.lost_items == 3
    assert (scan == whole) == (read == hours(whole.observed))


def test_unknown_stays_unknown_in_a_part():
    for start, end in ((-5, 0), (None, -5), (90, 99)):
        assert (cut({"observed": said()}, start, end).observed, cut({"observed": said()}, start, end).gaps) == (None, None)
        assert (cut({"observed": said(ranges=[], gaps=[])}, start, end).observed, cut({"observed": said(gaps=[])}, start, end).observed) == ([], None)
        assert cut({"observed": said(extra=1)}, start, end) == told({"observed": said(extra=1)})


def test_the_offset_of_the_question_changes_nothing():
    east = timezone(timedelta(hours=8))
    asked = at(-4).astimezone(east), at(-2).astimezone(east)
    assert coverage.within(told(STATED), *asked).model_dump_json() == cut(STATED, -4, -2).model_dump_json()
    far = query.parse_time("0001-01-01T00:00+14:00"), query.parse_time("9999-12-31T23:59-14:00")          # outside what UTC can name here
    assert coverage.within(told(STATED), *far) == told(STATED) and coverage.within(told(STATED), far[1], None).observed == []


# ───────────── several streams in one entry ─────────────

FRAME, LAYOUT = said(kind="screen.frame", available=1), said(kind="screen.layout", result="partial", read_ms=None, available=2)


def grouped(names=("frame_id", "display_layout_id"), **beside) -> dict:
    """Positions, `observed`, `late` and `lost`, each by the name of the stream."""
    return {**dict.fromkeys(names, 20), "library": "2026-12-01", "observed": dict(zip(names, (FRAME, LAYOUT))), **beside}


def beside(cursor) -> dict:
    return {kind: (s.result, s.stopped, s.stuck_items, s.lost_items) for kind, s in coverage.scans(cursor)}


def test_the_shared_example_on_the_page():
    cursor = json.loads(re.search(r"<!-- example: observed-shared -->\n```json\n(.*?)\n```", PAGE, re.S)[1])
    assert beside(cursor) == {KIND: ("read", False, 0, None), "example.mark": ("partial", False, 1, 0)}
    assert hours(coverage.scans(cursor)[0][1].observed) == [(-24, -22), (-21, 0)]
    assert query.bookmark(cursor) == query.bookmark({k: v for k, v in cursor.items() if k != "observed"})


def test_streams_that_share_one_entry():
    """Each gets its own scan with its own problems, and the older reader sees what it saw."""
    cursor = grouped(late={"display_layout_id": {"ahead": 30, "stuck": {"15": "private"}, "down": {"day": DAY, "why": "private"}}, "whole": {"down": {"why": "private"}}},
                     lost={"frame_id": {"n": 2, "unknown": True}})
    assert beside(cursor) == {"screen.frame": ("read", False, 0, None), "screen.layout": ("partial", True, 1, 0)} and len(coverage.scans(cursor)) == 2
    assert not [x for x in ("private", "frame_id", "layout_id", "15") if x in repr([s for _, s in coverage.scans(cursor)])]
    assert query.bookmark(cursor) == query.bookmark({k: v for k, v in cursor.items() if k != "observed"})
    assert beside(grouped()) == {"screen.frame": ("read", False, 0, 0), "screen.layout": ("partial", False, 0, 0)}
    first = {"observed": grouped()["observed"], "late": cursor["late"]}                     # stated before there is any position
    assert beside(first)["screen.layout"] == ("partial", True, 1, 0) and coverage.scans({"tables": cursor}) == coverage.scans(cursor)


def test_a_grouped_stream_is_told_like_one_with_its_own_entry():
    """A good last try next to a lost gap, and two streams of one kind that stay two."""
    one = said(ranges=[span(-9, 0)], gaps=[span(-5, -4, state="lost")])
    late, lost = {"stuck": {"4": "x"}}, {"n": 3}
    got = coverage.scans({"a": 1, "b": 1, "observed": {"a": one, "b": said(result="failed", read_ms=None)}, "late": {"a": late}, "lost": {"a": lost}})
    assert got == coverage.scans({"a": {"id": 1, "observed": one, **late, "lost": lost}, "b": {"id": 1, "observed": said(result="failed", read_ms=None)}})
    assert hours(got[0][1].observed) == [(-9, -5), (-4, 0)] and [k for k, _ in got] == [KIND, KIND]


@pytest.mark.parametrize("name", ["past", "kind", "down", "stuck", "device", "account", "result", "n", "unknown", "unproven"])
def test_a_grouped_stream_may_have_these_names(name):
    cursor = grouped((name, "other_id"), late={name: {"stuck": {"1": "x"}, "down": {"why": "x"}}}, lost={name: {"n": 2}})
    assert beside(cursor) == {"screen.frame": ("read", True, 1, 2), "screen.layout": ("partial", False, 0, 0)}


@pytest.mark.parametrize("lost,expected", [
    (None, (0, 0)), ({}, (0, 0)), ({"frame_id": {}}, (0, 0)), ({"frame_id": {"n": 2}}, (2, 0)), ({"frame_id": {"n": 2, "unknown": True}}, (None, 0)),
    ({"frame_id": {"n": 2}, "display_layout_id": "x"}, (2, None)),
    ({"n": 3, "last": 41, "why": "purged"}, (None, None)), ({"why": "purged"}, (None, None)),         # about the whole entry: nobody knows whose
    ("x", (None, None)), ([], (None, None)), (0, (None, None)), (False, (None, None)),
])
def test_a_loss_belongs_to_the_stream_it_names(lost, expected):
    assert tuple(s.lost_items for _, s in coverage.scans(grouped(lost=lost))) == expected


@pytest.mark.parametrize("late", [None, "x", [], 5, {"frame_id": "x"}, {"frame_id": {"stuck": [1], "down": None}}, {"stuck": {"1": "x"}, "down": {"why": "x"}}], ids=repr)
def test_a_late_that_names_no_stream_is_nobodys(late):
    assert [(s.stopped, s.stuck_items) for _, s in coverage.scans(grouped(late=late))] == [(False, 0)] * 2


def test_a_broken_statement_in_a_group_is_unknown_and_leaves_the_others():
    for broken in ({"kind": "screen.layout"}, {**LAYOUT, "page": 7}, {**LAYOUT, "tried_ms": "x"}):
        cursor = grouped(late={"display_layout_id": {"stuck": {"1": "x"}}})
        cursor["observed"]["display_layout_id"] = broken
        assert beside(cursor) == {"screen.frame": ("read", False, 0, 0), "screen.layout": (None, False, 1, 0)}
    assert [k for k, _ in coverage.scans({"observed": {"a": FRAME, "b": {"tried_ms": T}, "c": {}}})] == ["screen.frame"]         # no kind: nobody's


@pytest.mark.parametrize("own", [
    {"a": {"kind": "table", "id": 5}}, {"a": {**FRAME, "page": 7}}, {"a": {}}, {"a": {"b": FRAME}},                  # no valid statement by name
    {"last_uid": 4, "a": FRAME}, {"a": FRAME, "b": None}, {"a": FRAME, "b": [LAYOUT]}, {"tried_ms": T, "a": FRAME},     # not only statements
])
def test_what_is_no_group_states_nothing(own):
    assert coverage.scans({"a": 20, "observed": own}) == []


def test_a_group_is_never_read_twice():
    """A broken statement stays one, and what has an `observed` of its own is an entry: it is told there."""
    (kind, scan), = coverage.scans({"observed": {**said(), "a": FRAME}})
    assert (kind, scan.result) == (KIND, None)
    for home in ({"kind": "email", "observed": LAYOUT}, {"last_uid": 4, "observed": LAYOUT}):
        assert beside({"observed": {"work": FRAME, "home": home}}) == beside({"home": home}) == {"screen.layout": ("partial", False, 0, 0)}
    assert beside({"mailboxes": {"observed": {"last_uid": 4, "observed": FRAME}, "late": {"observed": LAYOUT}}}).keys() == {"screen.frame", "screen.layout"}


def test_an_entry_of_streams_py_is_one_stream():
    """There a map by name is the collector's own value, for the position and for the coverage, now and under `past`."""
    assert coverage.scans({"history": {**MARKS, **grouped(library="b2"), "past": {"a1": grouped()}}}) == []


# ───────────── next to a position of collectors/streams.py ─────────────

SRC = "mac-a:browser:account-1"


@pytest.fixture()
def lib():
    """lib("A") opens the stream in library A, with the owner's answer if one is needed. lib.asked: the positions the collector was asked about."""
    ledger = Ledger()

    def opened(born: str, token: str = "device-a") -> Stream:
        def open_():
            opened.asked.clear()
            return open_stream(ledger.client(token), SRC, "history", Found("account-1", born, lambda p: opened.asked.append(p) or True), DAY)
        try:
            return open_()
        except Pending as e:
            ledger.confirm(*e.ask)
            return open_()
    opened.asked, opened.ledger = [], ledger
    opened.entry = lambda: ledger.cursors[SRC]["history"]
    opened.told = lambda: [s for _, s in coverage.scans(ledger.cursors[SRC])]
    return opened


def heartbeat(ms: int, **over) -> dict:
    return said(**{"tried_ms": T + ms, "read_ms": T + ms, **over})


def test_a_statement_is_not_part_of_the_position(lib):
    """A is read, replaced by B, and returns. It stands where it was left, only the times of the reading are others."""
    lib("A").save([], {"id": 5, "stuck": {"4": "why"}, "observed": heartbeat(1000, ranges=[span(-9, 0)], gaps=[span(-8, -7, state="pending")])})
    assert lib.told()[0].lost_items == 0
    b = lib("B")
    assert set(b.state) == {"lost"}                                # nothing that was stated about A is carried over
    assert (b.state["lost"]["n"], b.state["lost"]["unknown"]) == (1, True)                          # item 4, and what came after 5
    b.save([], {**b.state, "id": 7, "observed": heartbeat(2000, ranges=[span(-1, 0)])})
    assert list(lib.entry()["past"].values()) == [{"id": 5}]
    now, = lib.told()
    assert (hours(now.observed), now.gaps, now.lost_items) == ([(-1, 0)], None, None)                # the gap of A cannot be filled now, and nobody knows how much is lost
    a = lib("A")
    assert a.unreached == [{"id": 5}] == lib.asked
    assert lib.told()[0].tried_at == ingest.ms_to_dt(T + 2000) and set(a.state) == {"lost"}           # until it is saved, B is what was read last
    a.save([], {**a.state, "id": 3, "observed": heartbeat(2500, result="partial", read_ms=None, ranges=[span(-9, -8)], gaps=[span(-8, 0, state="pending")])})
    assert a.unreached == [{"id": 5}] and lib("A").unreached == [{"id": 5}]                           # still on the way
    now, = lib.told()
    assert (now.result, hours(now.observed), [(g.state, g.count) for g in now.gaps], now.lost_items) == ("partial", [(-9, -8)], [("pending", None)], None)
    a = lib("A")
    a.save([], {**a.state, "id": 5, "observed": heartbeat(3000)})
    assert a.unreached == [] == lib("A").unreached and list(lib.entry()["past"].values()) == [{"id": 7}]
    now, = lib.told()
    assert now.tried_at == ingest.ms_to_dt(T + 3000) and lib.entry()["observed"] == heartbeat(3000)
    assert now.lost_items is None and lib.entry()["lost"]["n"] == 1                                   # what B had after 7 is gone, too


@pytest.mark.parametrize("seed", [{"unknown": True, "unproven": 3}, {"unproven": 3}, {"unproven": 0}, {}], ids=repr)
def test_a_new_library_keeps_what_was_unproven(lib, seed):
    """The next gap is added to it. Nothing else of the old `lost` comes along, and nothing of it is under `past`."""
    lib("A").save([], {"id": 5, "stuck": {"9": "why", "10": "why"}, "lost": {"n": 4, "last": 3, "why": "purged", "day": "2026-12-01", "page": "private", **seed},
                       "observed": heartbeat(1000)})
    exact = 4 if seed in ({"unproven": 0}, {}) else None
    assert lib.told()[0].lost_items == exact and lib("A").state["lost"]["n"] == 4                     # the same library: nothing changes
    b = lib("B")
    lost = b.state["lost"]
    kept = {"unproven": seed["unproven"]} if "unproven" in seed else {}
    assert b.state == {"lost": {"n": 6, "unknown": True, "last": "10", "day": DAY, "why": lost["why"], **kept}} and lost["why"] != "purged"      # the two set aside are known
    b.save([], {**b.state, "id": 7, "observed": heartbeat(2000)})
    assert lib.told()[0].lost_items is None and list(lib.entry()["past"].values()) == [{"id": 5}]
    # a writer that counts one more possible item and does not know `unknown`, like evaluation/chronicle/adapter.py
    b = lib("B")
    was = b.state["lost"]
    b.save([], {**b.state, "id": 9, "lost": {"n": was["n"] + 1, "last": 8, "why": "no row", "day": DAY, "unproven": was.get("unproven", 0) + 1}})
    assert (lib.entry()["lost"]["n"], lib.entry()["lost"]["unproven"], lib.told()[0].lost_items) == (7, seed.get("unproven", 0) + 1, None)
    assert lib("A").state["lost"]["unproven"] == seed.get("unproven", 0) + 1                          # and through the next change


def test_a_collector_loads_the_statement_and_not_the_server():
    """A new interpreter: this one has loaded everything already."""
    code = "import sys, collectors.streams as s; print(s.__file__); print(s.stated.__module__); print(*sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    assert Path(out[0]) == ROOT / "collectors" / "streams.py" and out[1] == observed.stated.__module__ == coverage.stated.__module__
    server = {"psycopg", "psycopg_pool", "fastapi", *(f"local_helper.{m}" for m in ("coverage", "ingest", "authorization", "blobstore", "query", "api"))}
    assert server.isdisjoint(out[2].split())


def test_heartbeats_do_not_add_up_and_an_empty_library_has_no_position(lib):
    lib("A").save([], {"observed": heartbeat(1000, available=0)})
    b = lib("B")
    b.save([], {"id": 7, "observed": heartbeat(1000)})
    assert lib("A").unreached == [] and lib.asked == [{}]
    lib("A").save([], {"id": 5})
    for n in range(2, 6):                                         # the replay of B never gets to 7
        b = lib("B")
        assert b.unreached[0] == {"id": 7} and len(b.unreached) <= 2
        b.save([], {"id": 2, "observed": heartbeat(n * 1000)})
        lib("A").save([], {"id": 5, "observed": heartbeat(n * 1000)})
    assert sorted(json.dumps(p) for p in lib.entry()["past"].values()) == ['[{"id": 7}, {"id": 2}]']


OWN = [T, "page-7", None, True, [T], {"id": 5}, {"kind": KIND, "page": 7}, {**said(), "page": 7}, {**said(), "tried_ms": float(T)}, {**said(), "result": "page-7"}, said(ranges=[span(1, 0)])]


@pytest.mark.parametrize("own", OWN, ids=str)
def test_what_a_collector_keeps_under_that_name_stays_a_position(lib, own):
    """Only a statement that keeps every rule is taken out. Anything else may be the position, so another value is another position."""
    for where in (lambda x: {"id": 5, "observed": x}, lambda x: {"id": 5, "tables": {"observed": x}}):
        lib.ledger.cursors.clear(), lib.ledger.received.clear()
        lib("A").save([], where(own))
        lib("B").save([], {"id": 7})
        a = lib("A")
        assert lib.asked == [where(own)] == a.unreached
        for other in ({"id": 5}, where("other"), where(heartbeat(9000)), where([own])):
            a.save([], other)
            assert len(a.unreached) == 1
        a.save([], {**where(own), "stuck": {"2": "why"}})
        assert a.unreached == []


def test_a_statement_deeper_in_the_state_is_part_of_the_position(lib):
    """It is told like any other, but only next to `stuck`, `down` and `lost` of the stream it is known not to be the position."""
    lib("A").save([], {"tables": {"visits": {"id": 5, "observed": heartbeat(1000)}}})
    assert len(lib.told()) == 1
    lib("B").save([], {"id": 7})
    a = lib("A")
    a.save([], {"tables": {"visits": {"id": 5, "observed": heartbeat(2000)}}})
    assert len(a.unreached) == 1


def test_a_heartbeat_of_another_writer_is_still_noticed(lib):
    """The position ignores the statement. What decides who writes does not."""
    lib("A").save([], {"id": 5, "observed": heartbeat(1000)})
    one, two = lib("A"), lib("A")
    two.save([], {"id": 5, "observed": heartbeat(2000)})
    with pytest.raises(Pending, match="别的进程"):
        one.save([], {"id": 5, "observed": heartbeat(3000)})
    found = Found("account-1", "A", lambda _: True)
    with pytest.raises(Pending) as asked:
        open_stream(lib.ledger.client("device-b"), SRC, "history", found, DAY)
    two.save([], {"id": 5, "observed": heartbeat(4000)})                                             # the first device still runs: the answer is void
    lib.ledger.confirm(*asked.value.ask)
    with pytest.raises(Pending, match="另一台设备"):
        open_stream(lib.ledger.client("device-b"), SRC, "history", found, DAY)
    assert lib.entry()["observed"] == heartbeat(4000)


# ───────────── who is told what ─────────────

@pytest.fixture()
def ask(monkeypatch):
    """The tool's own checks. Returns the pairs that would be counted. A refused request never gets as far."""
    held = [(OTHER, KIND), (SOURCE, KIND), (SOURCE, "example.mark"), ("mail:me@example.com", "email"), ("secretary", "chat.fact"), ("mac:errand", "errand.said")]
    counted: list = []

    def call(streams=None, targets=None, decisions=None, **window):
        decisions = {(SOURCE, ACCESS, "dev_a"): (ALLOW, None)} if decisions is None else decisions
        rules = Rules(NOW, decisions, {})
        monkeypatch.setattr(authorization, "load", lambda conn: rules)
        # what the scoped views leave: only sources this device may read (tests/test_coverage_ledger.py shows the real ones)
        monkeypatch.setattr(coverage, "known", lambda conn: [p for p in held if rules.refusal(p[0], ACCESS, "dev_a") is None])
        monkeypatch.setattr(coverage, "report", lambda conn, pairs, rules, *window: counted.append((pairs, window)) or pairs)

        def require(target):
            if targets is not None and target not in targets:
                raise Conflict("scope_denied", retryable=False)
        req = archive_tools.Covered.model_validate({**window, **({} if streams is None else {"streams": [dict(source=s, kind=k) for s, k in streams]})})
        return archive_tools._coverage(SimpleNamespace(conn=None, targets=targets, device_id="dev_a", require=require), req)
    call.counted = counted
    return call


ALL = {(ANY, ACCESS, ANY): (ALLOW, None)}


def test_only_the_pairs_of_the_grant(ask):
    assert ask() == [(SOURCE, KIND), (SOURCE, "example.mark")]
    assert ask(decisions=ALL) == [(OTHER, KIND), (SOURCE, KIND), (SOURCE, "example.mark")]         # mail, the assistant's records and errands never
    assert ask(decisions=ALL, targets=[archive_tools.target(SOURCE, KIND)]) == [(SOURCE, KIND)]     # nor that this source has another kind
    assert ask(decisions={}) == [] == ask(targets=[])
    assert ask([(SOURCE, KIND), (SOURCE, KIND)]) == [(SOURCE, KIND)]


@pytest.mark.parametrize("decisions", [{}, {(OTHER, ACCESS, "dev_a"): (REVOKE, None)}, {(OTHER, ACCESS, "dev_a"): (DENY, None)}, {(OTHER, ACCESS, "dev_a"): (ALLOW, NOW)},
                                       {(OTHER, ACCESS, "dev_b"): (ALLOW, None)}])
def test_a_refusal_does_not_show_whether_the_source_exists(ask, decisions):
    """One refused pair refuses the request, and the answer is the one for a source that was never there."""
    decisions = {(SOURCE, ACCESS, "dev_a"): (ALLOW, None), **decisions}
    answers = []
    for streams in ([(OTHER, KIND)], [("mac:never-seen", KIND)], [(SOURCE, KIND), (OTHER, KIND)], [(OTHER, KIND), (SOURCE, KIND)]):
        with pytest.raises(Conflict) as e:
            ask(streams, decisions=decisions)
        answers.append((e.value.result.code, e.value.result.evidence))
    assert answers == [("scope_denied", {})] * 4 and ask.counted == []
    assert ask([(SOURCE, KIND)], decisions=decisions) == [(SOURCE, KIND)]                             # the control


def test_the_tool_passes_the_time_on(ask):
    ask(start="2026-12-02", end="2026-12-04T01:00+01:00"), ask([(SOURCE, KIND)], start=str(T)), ask()
    assert [window for _, window in ask.counted] == [(datetime(2026, 12, 2, tzinfo=timezone.utc), datetime(2026, 12, 4, tzinfo=timezone.utc)), (at(0), None), (None, None)]


@pytest.mark.parametrize("window,code", [
    ({"start": "bad"}, "invalid_time"), ({"end": ""}, "invalid_time"), ({"start": "2026-12-02", "end": "2026-13-01"}, "invalid_time"),
    ({"start": "2026-12-04", "end": "2026-12-02"}, "invalid_interval"), ({"start": "2026-12-02", "end": "2026-12-02T00:00Z"}, "invalid_interval"),
])
def test_a_time_that_makes_no_sense_is_refused(ask, window, code):
    """Whatever is asked about, so the answer does not show which source there is."""
    for streams in (None, [(SOURCE, KIND)], [(OTHER, KIND)], [("mac:never-seen", KIND)]):
        with pytest.raises(Conflict) as e:
            ask(streams, **window)
        assert (e.value.result.code, e.value.result.evidence) == (code, {})
    assert ask.counted == []


def test_being_collected_grants_nothing(ask):
    """`collecting` is told about pairs the caller may read. That a source is collected lets nobody read it, and that it is not closes nothing."""
    collected = {(OTHER, a, HERE): (ALLOW, None) for a in (COLLECT, RETAIN)} | {(ANY, COLLECT, ANY): (ALLOW, None)}
    assert ask(decisions=collected) == []
    with pytest.raises(Conflict, match="scope_denied"):
        ask([(OTHER, KIND)], decisions=collected)
    assert ask(decisions={**collected, (SOURCE, ACCESS, "dev_a"): (ALLOW, None), (SOURCE, COLLECT, HERE): (DENY, None)}) == [(SOURCE, KIND), (SOURCE, "example.mark")]


def test_a_pair_outside_the_grant_is_refused_although_the_device_may_read_it(ask):
    with pytest.raises(Conflict, match="scope_denied"):
        ask([(SOURCE, "example.mark")], targets=[archive_tools.target(SOURCE, KIND)])
    for pair in (("mail:me@example.com", "email"), ("secretary", "chat.fact"), ("mac:errand", "errand.said")):
        with pytest.raises(Conflict, match="scope_denied"):
            ask([pair], decisions=ALL)


def in_ledger(kind) -> bool:
    """Whether the server's own parser takes a record of this kind."""
    line = dict(source=SOURCE, kind=kind, ext_id="a", t_event_ms=T, payload={})
    try:
        ingest.parse_batch(json.dumps(line).encode(), 100_000)
    except ingest.BatchError:
        return False
    return True


@pytest.mark.parametrize("kind", [
    KIND + ":mac", "email:x", "chat.fact:x", ":", KIND + ":", "k" * 101, "", " ", " " + KIND, KIND + " ", "example visit", KIND + "\n", KIND + "\t",
    "Example.visit", "EMAIL", "example/visit", "example.visité", "example.visit\uff11", "*",
], ids=ascii)
def test_what_is_no_kind_names_no_pair(ask, kind):
    """The rule is the one of the ledger, and it is asked before anything else: alone or next to a good pair, whatever may be read, the whole
    request is refused as it came, and nothing is counted."""
    assert not in_ledger(kind)
    good, bad = (SOURCE, KIND), (SOURCE, kind)
    for streams, n in (([bad], 0), ([good, bad], 1), ([bad, good], 0), ([("mac:never-seen", kind)], 0)):
        for access in ({}, {"decisions": ALL}, {"decisions": {}}, {"decisions": ALL, "targets": [archive_tools.target(*bad)]}):
            with pytest.raises(ValidationError) as e:
                ask(streams, **access)
            assert [(x["loc"], x["type"]) for x in e.value.errors()] == [(("streams", n, "kind"), "string_pattern_mismatch")]
    assert ask.counted == [] and ask([good]) == [good]                # the control


def test_a_grant_is_for_one_pair(ask):
    """Its text joins kind and source by a colon. A source may have colons of its own and a kind has none, so no other pair has the same text."""
    short, source = SOURCE.partition(":")[2], "mac:" + SOURCE
    granted = [archive_tools.target(SOURCE, KIND)]
    assert archive_tools.target(short, KIND + ":mac") in granted      # what a kind with a colon would reach
    with pytest.raises(ValidationError):
        ask([(short, KIND + ":mac")], targets=granted, decisions=ALL)
    for pair in ((short, KIND), (source, KIND), (SOURCE, "example.mark")):       # the names it could be taken for: valid, and not granted
        for streams in ([pair], [(SOURCE, KIND), pair]):
            with pytest.raises(Conflict, match="scope_denied"):
                ask(streams, targets=granted, decisions=ALL)
    assert ask.counted == []
    # the controls: every name exactly as it is, also one that was never seen, and the longest kind
    pairs = [(s, k) for s in (short, SOURCE, source, "mac:a:b:", "mac:never-seen") for k in (KIND, "example", "a_b-c.9", "k" * 100)]
    texts = [archive_tools.target(*p) for p in pairs]
    assert len(set(texts)) == len(pairs) and all(in_ledger(k) for _, k in pairs)
    assert ask(pairs, targets=texts, decisions=ALL) == pairs
    assert [ask([p], targets=[t], decisions=ALL) for p, t in zip(pairs, texts)] == [[p] for p in pairs]


def test_the_request_and_the_tool():
    tool, = [t for t in archive_tools.tools(None) if t.name == "sync.coverage"]
    assert (tool.scope, tool.effect, tool.output) == ("read", "read", coverage.Report)
    desc = tool.describe()
    assert set(desc["evidence"]) <= desc["output"]["properties"].keys() and desc["input"]["additionalProperties"] is False
    assert "eras" not in json.dumps([desc["output"], tool.description]).lower()          # nothing in the report says that a record was erased
    assert {"invalid_time", "invalid_interval"} <= desc["errors"].keys()
    for bad in ({"streams": []}, {"streams": [dict(source=SOURCE)]}, {"allowed": True}, {"streams": [dict(source="s", kind="k")] * (coverage.PAIRS + 1)}):
        with pytest.raises(ValueError):
            tool.params.model_validate(bad)
    # the older reader has one fixed list of tools and gains none
    assert "coverage" not in (ROOT / "local_helper" / "mcp_server.py").read_text(encoding="utf-8")


# ───────────── the report ─────────────

TOOL = "sync.coverage"


class Rows:
    """Answers the one question of coverage.report: a row for every pair, and one for the whole report."""

    def __init__(self, *rows):
        self.rows, self.asked = rows, []

    def execute(self, sql, args=()):
        self.asked.append((sql, args))
        return iter(self.rows)


def row(source: str, kind: str, cursor=None, records: int = 0, files: int = 0, size: int = 0, **over) -> dict:
    index = dict(name="search", built=True, indexed_through=7, waiting=1, failed=0)
    return dict(source=source, kind=kind, cursor=cursor, records=records, received=NOW if records else None, latest_event=None, indexes=[index], files=files, bytes=size) | over


def whole(files: int = 0, size: int = 0) -> dict:
    return {**dict.fromkeys(row(SOURCE, KIND)), "files": files, "bytes": size}


def test_the_report_is_put_together_per_pair():
    cursor = {"history": {"observed": said(ranges=[span(-5, 0)])}, "marks": {"observed": said(kind="example.mark", result="no_access", read_ms=None)}}
    pairs = [(SOURCE, KIND), (SOURCE, "example.mark"), ("secretary", "chat.fact")]
    rows = [row(*pairs[0], cursor, 2, 2, 30), row(*pairs[1], cursor), row(*pairs[2], None, 1, 1, 10)]
    rules = Rules(NOW, {(SOURCE, COLLECT, HERE): (ALLOW, None), (SOURCE, RETAIN, HERE): (ALLOW, None)}, {})
    conn = Rows(*rows, whole(2, 30))
    out = coverage.report(conn, pairs, rules)
    first, second, third = out.items
    assert [s.result for s in first.scans] == ["read"] and [s.result for s in second.scans] == ["no_access"] and third.scans == []
    assert (first.collecting, second.collecting, third.collecting) == (True, True, None)
    assert (first.files, first.file_bytes, second.files, out.files, out.file_bytes) == (2, 30, 0, 2, 30)          # the shared file once
    assert first.indexes[0].waiting == 1 and not out.truncated and out.as_of == NOW
    (sql, args), = conn.asked                                      # one question: a batch cannot arrive between two of its numbers
    assert sql.count("%s") == len(args) and all(t in sql for t in ("records r", "record_blobs", "sources s", "projections j"))
    assert sql.count("records r") == sql.count("r.erased_by IS NULL") > 0                                       # an erased record is not in any number
    assert archive_tools.tools(None)[-2].serialize(out)["items"][0]["scans"][0]["observed"]

    withdrawn = Rules(NOW, {(SOURCE, COLLECT, HERE): (REVOKE, None), (SOURCE, RETAIN, HERE): (ALLOW, None)}, {})
    out = coverage.report(Rows(rows[0], whole(2, 30)), pairs[:1], withdrawn)
    assert out.items[0].collecting is False and out.items[0].scans[0].result == "read"                          # what was read stays read
    out = coverage.report(Rows(whole()), [], rules)
    assert (out.items, out.files, out.file_bytes) == ([], 0, 0)


def test_a_part_reaches_the_ranges_the_records_and_the_files_only():
    """The numbers themselves are shown in tests/test_coverage_ledger.py."""
    parts = {}
    for part in ((), (None, None), (at(-6), at(-4)), (at(0), None)):
        conn = Rows(row(SOURCE, KIND, {"history": STATED}, 2, latest_event=at(-1)), whole())
        parts[part] = coverage.report(conn, [(SOURCE, KIND)], Rules(NOW, {}, {}), *part)
        (_, args), = conn.asked
        assert args == ([SOURCE], [KIND], *(part or (None, None)), list(coverage.INDEXES))
        assert parts[part].items[0].scans == [coverage.within(told(STATED), *(part or (None, None)))]
        assert parts[part].items[0].model_dump(exclude={"scans"}) == parts[()].items[0].model_dump(exclude={"scans"})
    assert parts[()] == parts[None, None] != parts[at(0), None]


def test_a_long_report_says_that_it_was_cut():
    pairs = [(SOURCE, f"k{i}") for i in range(coverage.PAIRS + 1)]
    out = coverage.report(Rows(*(row(*p) for p in pairs[:-1]), whole()), pairs, Rules(NOW, {}, {}))
    assert out.truncated and len(out.items) == coverage.PAIRS


# ───────────── until it is handed over ─────────────

class Answer(list):
    fetchall = list.copy

    def fetchone(self):
        return self[0] if self else None


class Quiet:
    """A connection that finds nothing, except the sources it may see and the record of an erasure if there is one. It remembers how often
    the ledger lock was taken."""

    def __init__(self, erased=lambda: False, sources=lambda: ()):
        self.locked, self.erased, self.sources = 0, erased, sources

    def execute(self, sql, args=()):
        self.locked += "pg_advisory_xact_lock_shared" in sql
        if "FROM sources" in sql:
            return Answer({"source_id": x} for x in self.sources() if not args or x in args)
        return Answer([{"?column?": 1}] if ingest.ERASE in args and self.erased() else [])


class Pool:
    def __init__(self, *more):
        self.more = more

    @contextmanager
    def connection(self):
        yield Quiet(*self.more)


@pytest.fixture()
def surfaces(monkeypatch, tmp_path):
    """The API and the tool with their real last steps. Two sources stated something and hold no records, and the approval of SOURCE ends in
    an hour. Once the report is counted, surfaces.ends(rules) says what the decisions and the clock are, and surfaces.then is what else happened.
    The connection of the API sees the sources that surfaces.start lets it see, as the scoped views do."""
    s = SimpleNamespace(start=Rules(NOW, {(SOURCE, ACCESS, "dev_a"): (ALLOW, NOW + timedelta(hours=1)), (OTHER, ACCESS, "dev_a"): (ALLOW, None)}, {}),
                        ends=lambda rules: rules, then=None, pairs=[(OTHER, KIND), (SOURCE, KIND)], now=None, counted=False, loads=[])
    happened = lambda what: s.counted and s.then == what      # noqa: E731

    def load(conn):
        s.loads.append(conn.locked)
        return s.now
    count = coverage.report
    readable = lambda: [x for x in (SOURCE, OTHER) if s.start.refusal(x, ACCESS, "dev_a") is None]      # noqa: E731

    def counted(conn, pairs, *more):
        rows = (row(*p, {"history": {"observed": said(available=7)}}) for p in pairs[:coverage.PAIRS])
        out = count(Rows(*rows, whole()), pairs, *more)
        s.now, s.counted = s.ends(s.now), True
        return out

    def token(conn, raw, *, lock=False):
        s.looks.append((conn.locked, lock))
        return None if happened("revoked") else {"device_id": "dev_a", "scopes": ["read"]}

    def check():
        if happened("revoked"):
            raise Conflict("revoked", retryable=False)
    for where, name, value in [
        (coverage, "report", counted), (coverage, "known", lambda conn: sorted(s.pairs)), (authorization, "load", load),
        (authorization, "as_reader", lambda conn, device_id: load(conn)), (erase, "ledger_top", lambda conn: 1),
        (api, "make_pool", lambda dsn: Pool(lambda: happened("erased"), readable)), (api.auth, "lookup_token", token),
    ]:
        monkeypatch.setattr(where, name, value)
    http = TestClient(api.create_app(Settings(dsn="postgresql://none.invalid/none", blob_dir=str(tmp_path), diary_dir=str(tmp_path)), embedder=None))
    tool, = [t for t in archive_tools.tools(None) if t.name == TOOL]

    def get(*source, **kind):
        got = http.get("/v1/coverage", params={**({"source": source[0]} if source else {}), **kind}, headers={"Authorization": "Bearer synthetic"})
        return got.status_code, got.text

    def by_api(*source, **kind):
        got = get(*source, **kind)
        assert s.looks == [(0, False), (1, True)]                 # who asks: before, and again under the ledger lock, held from then on
        return got

    def by_tool(*source, kind=KIND):
        conn = Quiet(lambda: happened("erased"))
        call = SimpleNamespace(conn=conn, device_id="dev_a", targets=None, context=(), require=lambda t: None, check=check, protect=lambda: None)
        try:
            return 200, tool.execute(call, tool.params.model_validate({"streams": [dict(source=x, kind=kind) for x in source]} if source else {})).model_dump_json()
        except Conflict as e:
            return e.result.code, json.dumps(e.result.evidence)

    def ask(*source, **kind):
        for surface in (by_api, by_tool):
            s.now, s.counted, s.loads, s.looks = s.start, False, [], []
            yield surface(*source, **kind)
            under = [x for x in s.loads if x]                     # the last look at the decisions: one, under one lock, on both
            assert not s.loads[0] and under == ([] if s.then == "revoked" else [1])
    s.ask, s.get = ask, get
    return s


def decided(source: str, party: str, effect: str):
    return lambda rules: Rules(rules.at, {**rules.decisions, (source, ACCESS, party): (effect, None)}, {})


def later(**time):
    return lambda rules: Rules(rules.at + timedelta(**time), rules.decisions, {})


@pytest.mark.parametrize("ends", [later(hours=1), later(days=9), decided(SOURCE, "dev_a", REVOKE), decided(SOURCE, "dev_a", DENY), decided(SOURCE, ANY, DENY), decided(ANY, ANY, DENY)],
                         ids=["runs out", "ran out", "revoked", "denied", "denied to all", "all denied"])
def test_a_permission_that_ended_meanwhile_withholds_the_report(surfaces, ends):
    """Asked for every pair or by name, and although there is only a bookmark. Nothing says which source it was, or what was counted."""
    surfaces.ends = ends
    for source in ((), (SOURCE,)):
        (code, text), refused = surfaces.ask(*source)
        assert code == 403 and json.loads(text).keys() == {"detail"} and refused == ("scope_denied", "{}")
        assert not [x for x in (SOURCE, OTHER, KIND, "scans", "7") if x in text]
    _, refused = surfaces.ask(OTHER, SOURCE)                       # the API takes one name. Here one of two refuses both
    assert refused == ("scope_denied", "{}")


def test_a_permission_that_still_holds_does_not(surfaces):
    """The controls: time that passes, and an end that is about a source nobody asked for."""
    surfaces.ends = later(minutes=59)
    for (code, text), n in ((a, n) for source, n in (((), 2), ((SOURCE,), 1), ((OTHER,), 1)) for a in surfaces.ask(*source)):
        items = json.loads(text)["items"]
        assert code == 200 and len(items) == n and {i["scans"][0]["available"] for i in items} == {7} and {i["records"] for i in items} == {0}
    surfaces.ends = later(days=9)
    assert [(code, [i["source"] for i in json.loads(text)["items"]]) for code, text in surfaces.ask(OTHER)] == [(200, [OTHER])] * 2


@pytest.mark.parametrize("ends", [later(hours=1), decided(SOURCE, "dev_a", REVOKE), decided(SOURCE, ANY, DENY)], ids=["runs out", "revoked", "denied to all"])
@pytest.mark.parametrize("asked", [{"kind": "example.none"}, {}], ids=["no such kind", "nothing stated"])
def test_an_empty_list_tells_that_the_named_source_is_there(surfaces, asked, ends):
    """A name that is hidden or was never there is refused, so 200 without items is a fact about the source, although no pair names it.
    The tool lists every pair it was asked about, as unknown."""
    s = surfaces
    s.pairs = [(x, k) for x, k in s.pairs if asked or x != SOURCE]
    none = dict(items=[], files=0, file_bytes=0, truncated=False)
    given = lambda answer: (answer[0], {k: v for k, v in json.loads(answer[1]).items() if k != "as_of"})      # noqa: E731
    by_api, by_tool = s.ask(SOURCE, **asked)                       # the control: it may still be read
    assert given(by_api) == (200, none) and by_tool[0] == 200 and [i["source"] for i in json.loads(by_tool[1])["items"]] == [SOURCE]
    s.ends = ends
    (code, text), refused = s.ask(SOURCE, **asked)
    assert code == 403 and json.loads(text).keys() == {"detail"} and refused == ("scope_denied", "{}")
    assert not [x for x in (SOURCE, OTHER, "example", "items") if x in text]
    for source in ((OTHER,), ()):                                  # the controls: what does not depend on it, and is as empty
        assert given(next(s.ask(*source, kind="example.none"))) == (200, none)
    s.start = ends(s.start)
    assert s.get(SOURCE, **asked) == s.get("mac:never-seen", **asked) and s.get(SOURCE, **asked)[0] == 422      # the next request


def many(surfaces, n: int) -> None:
    """n pairs of SOURCE, and one of OTHER that is last in the order. Here the approval of OTHER ends in an hour, and that of SOURCE does not."""
    surfaces.pairs = [*((SOURCE, f"example.k{i:03}") for i in range(n)), (OTHER, KIND)]
    surfaces.start = Rules(NOW, {(SOURCE, ACCESS, "dev_a"): (ALLOW, None), (OTHER, ACCESS, "dev_a"): (ALLOW, NOW + timedelta(hours=1))}, {})


def was_cut(surfaces) -> list[bool]:
    """`truncated` of both, each with the same full list and no word about OTHER."""
    out = []
    for code, text in surfaces.ask():
        got = json.loads(text)
        assert code == 200 and [i["source"] for i in got["items"]] == [SOURCE] * coverage.PAIRS and OTHER not in text
        assert got.keys() == set(coverage.Report.model_fields)     # and nothing about what it stands on
        out.append(got["truncated"])
    return out


@pytest.mark.parametrize("ends", [later(hours=1), decided(OTHER, "dev_a", REVOKE), decided(OTHER, ANY, DENY)], ids=["runs out", "revoked", "denied to all"])
def test_that_a_report_was_cut_tells_about_the_pair_that_is_not_in_it(surfaces, ends):
    """100 pairs fit, and `truncated` says that there is one more. Once that one may not be read, neither may the report."""
    many(surfaces, coverage.PAIRS)
    assert was_cut(surfaces) == [True, True]                           # the control: it may
    surfaces.ends = ends
    (code, text), refused = surfaces.ask()
    assert code == 403 and json.loads(text).keys() == {"detail"} and refused == ("scope_denied", "{}")
    surfaces.ends, surfaces.pairs = lambda rules: rules, surfaces.pairs[:-1]
    assert was_cut(surfaces) == [False, False]                         # the next request


def test_a_pair_that_shows_in_nothing_withholds_nothing(surfaces):
    """The control: with 101 pairs before it, the one that ran out is neither listed nor what `truncated` stands on."""
    many(surfaces, coverage.PAIRS + 1)
    surfaces.ends = later(days=9)
    assert was_cut(surfaces) == [True, True]


@pytest.mark.parametrize("then, api_code, tool_code", [("erased", 409, "erased"), ("revoked", 401, "revoked")])
def test_an_erasure_or_a_revoked_device_meanwhile_withholds_the_report(surfaces, then, api_code, tool_code):
    surfaces.then = then
    for source in ((), (SOURCE,), (OTHER,)):
        (code, text), refused = surfaces.ask(*source)
        assert code == api_code and json.loads(text).keys() == {"detail"} and refused == (tool_code, "{}")
        assert not [x for x in (SOURCE, OTHER, KIND, "scans", "7", "synthetic") if x in text]
    surfaces.then = None                                           # the control
    assert [code for code, _ in surfaces.ask()] == [200, 200]


def test_a_name_that_is_refused_tells_of_no_other_source(surfaces):
    """Never there or closed to this device: one fixed answer, whatever else the device may read at that moment, so nothing in it can be out of
    date when it arrives. It repeats no name either, and nothing is counted for it."""
    s = surfaces
    both = s.start.decisions
    without = lambda source, effect, until=None: {**both, (source, ACCESS, "dev_a"): (effect, until)}      # noqa: E731
    s.looks, answers = [], set()
    for decisions, closed in [(both, ()), (without(OTHER, REVOKE), (OTHER,)), (without(OTHER, ALLOW, NOW), (OTHER,)), (without(SOURCE, DENY), (SOURCE,)), ({}, (SOURCE, OTHER))]:
        s.start = Rules(NOW, decisions, {})
        answers |= {s.get(x) for x in ("mac:never-seen", SOURCE + "-2", *closed)}
    (code, text), = answers
    assert code == 422 and json.loads(text).keys() == {"detail"} and not s.counted
    assert not [x for x in (SOURCE, OTHER, "mac:", "example", "never-seen") if x in text]
    s.start = Rules(NOW, both, {})                                 # the control: a name that may be told
    code, text = next(s.ask(SOURCE))
    assert code == 200 and [i["source"] for i in json.loads(text)["items"]] == [SOURCE]


@pytest.mark.parametrize("wrong", ["{}\x00", "\x00{}", "\x00"], ids=["after", "before", "alone"])
def test_a_name_that_cannot_be_stored_is_not_the_name_without_that_sign(surfaces, wrong):
    """What the ledger cannot hold names nothing. It is refused as it came: not told as the source it resembles, not as one that is unknown,
    and before anything is looked up."""
    s = surfaces
    source, kind, answers = wrong.format(SOURCE), wrong.format(KIND), set()
    for name, more in ((source, {}), (source, {"kind": KIND}), (SOURCE, {"kind": kind}), (SOURCE, {"kind": f"{KIND},{kind}"})):
        s.looks, s.loads = [], []
        answers.add(s.get(name, **more))
        assert s.looks == [(0, False)] and not s.loads and not s.counted     # only who asks
    (code, text), = answers
    assert code == 422 and json.loads(text).keys() == {"detail"} and not [x for x in (SOURCE, OTHER, KIND, "\\u0000", "\x00") if x in text]
    tool, = [t for t in archive_tools.tools(None) if t.name == TOOL]
    good = dict(source=SOURCE, kind=KIND)
    named, no_kind = (("streams",), "value_error"), (("streams", 0, "kind"), "string_pattern_mismatch")
    for streams, why in (([{**good, "source": source}], named), ([{**good, "kind": kind}], no_kind), ([good, {**good, "source": source}], named)):
        with pytest.raises(ValidationError) as e:                  # the host tells the path and the type of these, as for every bad argument
            tool.params.model_validate({"streams": streams})
        assert [(x["loc"], x["type"]) for x in e.value.errors()] == [why]
    # the controls: the exact name, one that is unknown, a kind that is unknown, and nothing given
    for code, given in s.ask(SOURCE, kind=KIND):
        assert code == 200 and [(i["source"], i["kind"]) for i in json.loads(given)["items"]] == [(SOURCE, KIND)]
    unknown = s.get("mac:never-seen")
    assert unknown[0] == 422 and unknown[1] != text
    code, none = next(s.ask(SOURCE, kind="example.none"))
    assert code == 200 and json.loads(none)["items"] == []
    assert [s.get("")[0], s.get(SOURCE, kind="")[0], s.get(SOURCE, kind=" , ")[0]] == [422] * 3 and text not in (s.get("")[1], s.get(SOURCE, kind="")[1])


# ───────────── not for a model ─────────────

@pytest.mark.parametrize("scope", [None, [TOOL], [TOOL, "sync.status"]], ids=["whole grant", "only this", "both"])
def test_a_signed_client_does_not_have_the_tool(monkeypatch, scope):
    """What it returns goes to a model, and a report without records names no source to check that for. The same grant has it on this Mac."""
    rule = dict(owner="o", device_id="dev_a", scopes=["read"], revision=3, tools=[TOOL, "sync.status"], targets=None)

    def access(conn, who, name=None, scope=None, *, lock=False):
        if name and name not in rule["tools"]:
            raise Conflict("scope_denied", retryable=False)
        return rule
    monkeypatch.setattr(operations, "access", access)
    host = signed._Host("dev_a", "o", None, None, None, ())
    app = SimpleNamespace(pool=Pool(), s=None, ctx=SimpleNamespace(blobs=None))
    message = SimpleNamespace(permissions={"local_only": False}, user="synthetic", scope=scope and SimpleNamespace(capabilities=scope))
    client = signed.Client(app, SimpleNamespace(current=lambda device: host), host, rule, (1, 2), message, lambda conn: None, lambda conn, to: None)
    assert {t["name"] for t in client.list_tools()} == ({"sync.status"} if scope != [TOOL] else set())
    with pytest.raises(Conflict, match="tool_unavailable"):
        client.describe_tool(TOOL)
    for args in ({}, {"streams": [dict(source=SOURCE, kind=KIND)]}):
        got = client.call(TOOL, args)
        assert (got.state, got.code, got.data, got.evidence) == ("failed", "tool_unavailable", None, {})
    tool, = [t for t in archive_tools.tools(None) if t.name == TOOL]
    with pytest.raises(ValueError, match="cannot replace host tools"):
        signed.Services().bind("dev_a", "synthetic", tools=[tool])

    local = execution.Client(local_tools.LocalData(Pool(), None, None), "o")                                     # the control: what the tool API and MCP use
    assert {t["name"] for t in local.list_tools()} == {TOOL, "sync.status"} and local.describe_tool(TOOL)["name"] == TOOL
