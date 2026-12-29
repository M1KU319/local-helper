"""What a collector states about its reading, and which pairs a caller is told about, without a database. All data is invented.

Real: the statement and its rules, the ranges, the decisions (authorization.Rules), the tool's own checks, the grant, collectors/streams.py.
Faked: the rows, and storage in memory (test_stream_identity.Ledger).
The numbers, the scoped views, the API and the tool host are shown in tests/test_coverage_ledger.py against a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_coverage.py"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_stream_identity import DAY, Ledger

from collectors.streams import Found, Pending, Stream, open_stream
from local_helper import archive_tools, authorization, coverage, ingest, observed, query
from local_helper.authorization import ACCESS, ALLOW, ANY, COLLECT, DENY, HERE, RETAIN, REVOKE, Rules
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

class Rows:
    """Answers the three questions of coverage.report in order."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def execute(self, sql, args=()):
        self.asked.append((sql, args))
        return iter(self.answers.pop(0))


def test_the_report_is_put_together_per_pair():
    cursor = {"history": {"observed": said(ranges=[span(-5, 0)])}, "marks": {"observed": said(kind="example.mark", result="no_access", read_ms=None)}}
    pairs = [(SOURCE, KIND), (SOURCE, "example.mark"), ("secretary", "chat.fact")]
    held = [dict(source=s, kind=k, cursor=c, records=n, received=NOW if n else None, latest_event=None) for (s, k), c, n in zip(pairs, (cursor, cursor, None), (2, 0, 1))]
    index = [dict(source=s, kind=k, name="search", built=True, indexed_through=7, waiting=1, failed=0) for s, k in pairs]
    files = [dict(source=SOURCE, kind=KIND, files=2, bytes=30), dict(source="secretary", kind="chat.fact", files=1, bytes=10), dict(source=None, kind=None, files=2, bytes=30)]
    rules = Rules(NOW, {(SOURCE, COLLECT, HERE): (ALLOW, None), (SOURCE, RETAIN, HERE): (ALLOW, None)}, {})
    conn = Rows(held, index, files)
    out = coverage.report(conn, pairs, rules)
    first, second, third = out.items
    assert [s.result for s in first.scans] == ["read"] and [s.result for s in second.scans] == ["no_access"] and third.scans == []
    assert (first.collecting, second.collecting, third.collecting) == (True, True, None)
    assert (first.files, first.file_bytes, second.files, out.files, out.file_bytes) == (2, 30, 0, 2, 30)          # the shared file once
    assert first.indexes[0].waiting == 1 and not out.truncated and out.as_of == NOW
    assert [sql.count("%s") for sql, _ in conn.asked] == [len(args) for _, args in conn.asked]
    assert all(sql.count("records r") == sql.count("r.erased_by IS NULL") > 0 for sql, _ in conn.asked)          # an erased record is not in any number
    assert archive_tools.tools(None)[-2].serialize(out)["items"][0]["scans"][0]["observed"]

    withdrawn = Rules(NOW, {(SOURCE, COLLECT, HERE): (REVOKE, None), (SOURCE, RETAIN, HERE): (ALLOW, None)}, {})
    out = coverage.report(Rows(held[:1], index[:1], files[-1:]), pairs[:1], withdrawn)
    assert out.items[0].collecting is False and out.items[0].scans[0].result == "read"                          # what was read stays read


def test_a_part_reaches_the_ranges_the_records_and_the_files_only():
    """The numbers themselves are shown in tests/test_coverage_ledger.py."""
    held = [dict(source=SOURCE, kind=KIND, cursor={"history": STATED}, records=2, received=NOW, latest_event=at(-1))]
    index = [dict(source=SOURCE, kind=KIND, name="search", built=True, indexed_through=7, waiting=1, failed=0)]
    files = [dict(source=None, kind=None, files=0, bytes=0)]
    parts = {}
    for part in ((), (None, None), (at(-6), at(-4)), (at(0), None)):
        conn = Rows(held, index, files)
        parts[part] = coverage.report(conn, [(SOURCE, KIND)], Rules(NOW, {}, {}), *part)
        records, indexes, sizes = (args for _, args in conn.asked)
        assert records[2:] == sizes[2:] == (part or (None, None)) and indexes[2:] == (list(coverage.INDEXES),)
        assert [sql.count("%s") for sql, _ in conn.asked] == [len(args) for _, args in conn.asked]
        assert parts[part].items[0].scans == [coverage.within(told(STATED), *(part or (None, None)))]
        assert parts[part].items[0].model_dump(exclude={"scans"}) == parts[()].items[0].model_dump(exclude={"scans"})
    assert parts[()] == parts[None, None] != parts[at(0), None]


def test_a_long_report_says_that_it_was_cut():
    pairs = [(SOURCE, f"k{i}") for i in range(coverage.PAIRS + 1)]
    kept = pairs[:-1]
    out = coverage.report(Rows([dict(source=s, kind=k, cursor=None, records=0, received=None, latest_event=None) for s, k in kept],
                               [dict(source=s, kind=k, name="search", built=False, indexed_through=None, waiting=0, failed=0) for s, k in kept],
                               [dict(source=None, kind=None, files=0, bytes=0)]), pairs, Rules(NOW, {}, {}))
    assert out.truncated and len(out.items) == coverage.PAIRS
