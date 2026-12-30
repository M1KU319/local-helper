"""What a coverage report says, without a database. All data is invented.

Real: the pairs that are taken in (capture.py), the statements of older collectors and their rules, the decisions (authorization.Rules), the last
check. Faked: the rows that the one question to the database returns. The question itself, the scoped views and the numbers are shown in
tests/test_coverage_ledger.py against a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_coverage.py"""

from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import get_args

import pytest

from local_helper import capture, coverage, ingest, observed
from local_helper.authorization import ACCESS, ALLOW, ANY, COLLECT, DENY, HERE, RETAIN, REVOKE, Rules

ROOT = Path(__file__).parents[1]
T, H = 1796810400000, 3_600_000
KIND, SOURCE, OTHER = "example.visit", "mac:example-browser", "mac:example-hidden"      # of an older collector
DAY = "2026-12-09"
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

def test_a_whole_statement():
    cursor = {"history": {"id": 57, "stuck": {"42": "no usable time"}, "observed": said(
        ranges=[span(-120, -72), span(-24, 0)], gaps=[span(-96, -95, state="lost"), span(-72, -24, state="pending")],
        reach_ms=T - 120 * H, available=120, fidelity="partial")}}
    (kind, scan), = coverage.scans(cursor)
    assert (kind, scan.result, scan.available, scan.fidelity, scan.stuck_items, scan.lost_items, scan.stopped) == (KIND, "read", 120, "partial", 1, 0, False)
    assert hours(scan.observed) == [(-120, -96), (-95, -72), (-24, 0)]                    # the lost hour is cut out of the older range
    assert [(g.state, g.count) for g in scan.gaps] == [("lost", None), ("pending", None)]
    assert scan.read_at == scan.tried_at == ingest.ms_to_dt(T) and scan.reach == ingest.ms_to_dt(T - 120 * H)
    shown = scan.model_dump_json()
    assert not [x for x in ("history", "57", "42", "no usable time") if x in shown]         # no stream, position, item or reason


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
    far = (datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=14))), datetime(9999, 12, 31, 23, 59, tzinfo=timezone(-timedelta(hours=14))))      # outside what UTC can name here
    assert coverage.within(told(STATED), *far) == told(STATED) and coverage.within(told(STATED), far[1], None).observed == []


# ───────────── several streams in one entry ─────────────

FRAME, LAYOUT = said(kind="screen.frame", available=1), said(kind="screen.layout", result="partial", read_ms=None, available=2)


def grouped(names=("frame_id", "display_layout_id"), **beside) -> dict:
    """Positions, `observed`, `late` and `lost`, each by the name of the stream."""
    return {**dict.fromkeys(names, 20), "library": "2026-12-01", "observed": dict(zip(names, (FRAME, LAYOUT))), **beside}


def beside(cursor) -> dict:
    return {kind: (s.result, s.stopped, s.stuck_items, s.lost_items) for kind, s in coverage.scans(cursor)}


def test_streams_that_share_one_entry():
    """Each gets its own scan with its own problems."""
    cursor = grouped(late={"display_layout_id": {"ahead": 30, "stuck": {"15": "private"}, "down": {"day": DAY, "why": "private"}}, "whole": {"down": {"why": "private"}}},
                     lost={"frame_id": {"n": 2, "unknown": True}})
    assert beside(cursor) == {"screen.frame": ("read", False, 0, None), "screen.layout": ("partial", True, 1, 0)} and len(coverage.scans(cursor)) == 2
    assert not [x for x in ("private", "frame_id", "layout_id", "15") if x in repr([s for _, s in coverage.scans(cursor)])]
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


# ───────────── the report ─────────────

INTERVAL, GAP = ("mac:activity", capture.INTERVAL), ("mac:activity", capture.GAP)
NOTE, MEMO, VISIT = ("mac:manual", capture.NOTE), ("iphone:voice", capture.VOICE), ("iphone:location", capture.VISIT)
ALL = {(ANY, a, p): (ALLOW, None) for a, p in ((COLLECT, HERE), (RETAIN, HERE), (ACCESS, ANY))}
OPEN = Rules(NOW, ALL)


class Rows:
    """Answers the one question of coverage.report: a row for every pair, and one for the whole report."""

    def __init__(self, *rows, files: int = 0, size: int = 0):
        self.rows, self.asked = [*rows, {"source": None, "kind": None, "files": files, "bytes": size}], []

    def execute(self, sql, args=()):
        self.asked.append((sql, args))
        return iter(self.rows)


def row(pair: tuple[str, str], *spans: tuple, records: int = 0, **over) -> dict:
    """spans: (hour, hour), then the reason and the device if they matter, as PostgreSQL writes them in JSON, in whatever time zone the connection has."""
    east, some = timezone(timedelta(hours=8)), bool(records or spans)
    return dict(source=pair[0], kind=pair[1], cursor=None, records=records, all_spans=len(spans), kept=some, devices=["dev_w"] if some else None,
                spans=[[at(a).astimezone(east).isoformat(), at(b).isoformat(), *more, *(None, "dev_w")[len(more):]] for a, b, *more in spans] or None,
                captured=at(1) if some else None, received=at(2) if some else None, latest_event=at(0) if some else None, files=0, bytes=0) | over


def one(r: dict, rules: Rules = OPEN) -> coverage.Coverage:
    item, = coverage.report(Rows(r), [(r["source"], r["kind"])], rules).items
    return item


def without(source: str, activity: str, effect: str = REVOKE, until: datetime | None = None, party: str = HERE) -> Rules:
    return Rules(NOW, {**ALL, (source, activity, party): (effect, until)})


def test_every_pair_is_told_before_anything_arrived():
    """The caller passes the pairs that may be read. None has a source in the archive yet, and that is unknown, not empty."""
    pairs = sorted(capture.PAIRS)
    out = coverage.report(Rows(*map(row, pairs)), pairs, OPEN)
    assert [(i.source, i.kind) for i in out.items] == pairs and len(pairs) == 10 and not out.truncated
    for i in out.items:
        assert (i.state, i.collecting, i.records, i.observed, i.gaps, i.scans, i.devices, i.received) == ("unknown", True, 0, [], [], [], [], None)


@pytest.mark.parametrize("pair,rules,over,state,collecting", [
    (NOTE, OPEN, {}, "unknown", True),
    (NOTE, OPEN, {"records": 1}, "recorded", True),
    (NOTE, OPEN, {"cursor": {"a": {"observed": said(kind=NOTE[1])}}}, "stated", True),               # read, and nothing was there
    (NOTE, OPEN, {"cursor": {"a": {"observed": said(kind="example.other")}}}, "unknown", True),      # about another kind
    (NOTE, Rules(NOW, {}), {}, "not_allowed", False),                                            # nobody decided
    (NOTE, without(NOTE[0], COLLECT), {"records": 3}, "not_allowed", False),                         # what is held stays, and is told
    (NOTE, without(NOTE[0], RETAIN, DENY), {}, "not_allowed", False),
    (NOTE, without(NOTE[0], COLLECT, ALLOW, NOW), {}, "not_allowed", False),                         # it ran out
    ((SOURCE, KIND), OPEN, {"records": 3}, "excluded", True),                                        # an older source, although it is still allowed
    (("mac:activity", capture.NOTE), OPEN, {}, "excluded", True),                                    # each of the two is known, the pair is not
    (("iphone:location", "location.point"), OPEN, {"records": 9}, "excluded", True),
    (("local-helper", ingest.ERASE), OPEN, {"records": 1}, "excluded", None),                        # written here, not collected
])
def test_why_there_is_nothing_new_or_nothing_at_all(pair, rules, over, state, collecting):
    item = one(row(pair, **over), rules)
    assert (item.state, item.collecting, item.records) == (state, collecting, over.get("records", 0))


def test_activity_and_gaps_are_told_apart():
    """After a restart the recording goes on. The hour before it is a failed one, not idle, and the hour that nobody recorded is in neither."""
    rows = row(INTERVAL, (-9, -6), (-4, -2), records=7), row(GAP, (-6, -5, "restart"), (-2, -1, "locked"), records=2)
    active, gaps = coverage.report(Rows(*rows), [INTERVAL, GAP], OPEN).items
    assert hours(active.observed) == [(-9, -6), (-4, -2)] and active.gaps == [] and active.state == gaps.state == "recorded"
    assert [(*h, g.reason, g.cause) for h, g in zip(hours(gaps.gaps), gaps.gaps, strict=True)] == [(-6, -5, "restart", "failed"), (-2, -1, "locked", "inactive")]
    assert gaps.observed == [] and active.scans == gaps.scans == []                                  # nobody stated how much there was
    assert (active.devices, active.captured, active.received) == (["dev_w"], at(1), at(2))
    assert {r.start.utcoffset() for r in (*active.observed, *gaps.gaps)} == {timedelta(0)}


def test_ranges_and_gaps_name_the_device_that_recorded_them():
    """The same or an adjoining time of another device is told as its own. What an older collector stated is told beside it, without a device."""
    stated_too = {"history": {"observed": said(kind=INTERVAL[1], ranges=[span(-9, 0)])}}
    seen = one(row(INTERVAL, (-9, -6, None, "dev_a"), (-8, -4, None, "dev_b"), (-4, -3, None, "dev_a"), cursor=stated_too))
    assert [(*h, r.device) for h, r in zip(hours(seen.observed), seen.observed, strict=True)] == [(-9, -6, "dev_a"), (-8, -4, "dev_b"), (-4, -3, "dev_a")]
    (scan,), gaps = seen.scans, one(row(GAP, (-3, -2, "idle", "dev_a"), (-2, -1, "idle", "dev_b"))).gaps
    assert hours(scan.observed) == [(-9, 0)] and all(type(r) is coverage.Range for r in scan.observed)
    assert [(*h, g.reason, g.device) for h, g in zip(hours(gaps), gaps, strict=True)] == [(-3, -2, "idle", "dev_a"), (-2, -1, "idle", "dev_b")]


def test_what_was_deleted_at_its_source_is_held_and_nothing_else_of_it_is_told():
    """No current item is left, so there is no device and no time. The file is still here."""
    item = one(row(MEMO, kept=True, files=1, bytes=10))
    assert (item.state, item.records, item.files, item.file_bytes) == ("recorded", 0, 1, 10)
    assert (item.observed, item.devices, item.captured, item.received, item.latest_event) == ([], [], None, None, None)
    assert one(row(MEMO)).state == "unknown"                      # nothing with content is held, or it was erased


def test_every_reason_has_a_cause():
    assert coverage.CAUSES.keys() == capture.REASONS == {*get_args(get_args(coverage.Gap.model_fields["reason"].annotation)[0])}
    assert {r for r, c in coverage.CAUSES.items() if c == "inactive"} == {"idle", "locked"}
    for reason, cause in coverage.CAUSES.items():
        gap, = one(row(GAP, (-2, -1, reason))).gaps
        assert (gap.reason, gap.cause) == (reason, cause)


@pytest.mark.parametrize("reason", [None, "", "asleep", "IDLE"])
def test_a_reason_that_is_not_known_is_not_guessed(reason):
    item = one(row(GAP, (-2, -1, reason)))
    assert item.observed == [] and [(g.reason, g.cause) for g in item.gaps] == [(None, None)] and hours(item.gaps) == [(-2, -1)]


@pytest.mark.parametrize("pair", [NOTE, MEMO, VISIT, INTERVAL])
def test_a_record_without_an_end_covers_no_time(pair):
    """A note, a memo or a visit that has not ended is one item. How long it lasted is not made up."""
    item = one(row(pair, records=2))
    assert (item.state, item.records, item.observed, item.gaps, item.left_out) == ("recorded", 2, [], [], 0)


def test_ranges_that_do_not_fit_are_counted():
    item = one(row(INTERVAL, (-3, -2), (-1, 0), records=9, all_spans=coverage.SPANS + 2))
    assert len(item.observed) == 2 and item.left_out == coverage.SPANS


def test_the_report_is_about_the_pairs_it_was_given():
    """Once each. None is added, and what the bookmark says about another kind is not told."""
    cursor = {"history": {"observed": said(ranges=[span(-5, 0)])}, "marks": {"observed": said(kind="example.mark", result="no_access", read_ms=None)}}
    pairs = [(SOURCE, KIND), MEMO, (SOURCE, KIND)]
    conn = Rows(row(pairs[0], records=2, cursor=cursor, files=2, bytes=30), row(MEMO, records=1, files=1, bytes=10), files=2, size=30)
    out = coverage.report(conn, pairs, OPEN)
    old, memo = out.items
    assert (old.kind, [s.result for s in old.scans], memo.kind, memo.scans) == (KIND, ["read"], MEMO[1], [])
    assert (old.files, old.file_bytes, memo.files, memo.file_bytes) == (2, 30, 1, 10) and (out.files, out.file_bytes) == (2, 30)      # the shared file once
    assert "example.mark" not in out.model_dump_json() and out.as_of == NOW
    (_, args), = conn.asked                                        # one question: a batch cannot arrive between two of its numbers
    assert args == ([SOURCE, MEMO[0]], [KIND, MEMO[1]], None, None, coverage.SPANS)
    nothing = coverage.report(Rows(), [], OPEN)
    assert (nothing.items, nothing.files, nothing.file_bytes, nothing.truncated) == ([], 0, 0, False)


def test_a_part_reaches_the_question_and_the_statements():
    whole = one(row((SOURCE, KIND), records=2, cursor={"history": STATED}))
    for part in ((None, None), (at(-6), at(-4)), (at(0), None)):
        conn = Rows(row((SOURCE, KIND), records=2, cursor={"history": STATED}))
        item, = coverage.report(conn, [(SOURCE, KIND)], OPEN, *part).items
        assert conn.asked[0][1][2:4] == part and item.scans == [coverage.within(told(STATED), *part)]
        assert item.model_dump(exclude={"scans"}) == whole.model_dump(exclude={"scans"})


def test_a_long_report_says_that_it_was_cut():
    pairs = [(SOURCE, f"k{i}") for i in range(coverage.PAIRS + 1)]
    out = coverage.report(Rows(*map(row, pairs[:-1])), pairs, OPEN)
    assert out.truncated and len(out.items) == coverage.PAIRS
    again = coverage.report(Rows(*map(row, pairs[:-1])), [*pairs[:-1], *pairs[:-1]], OPEN)
    assert not again.truncated and len(again.items) == coverage.PAIRS                                # the same pair twice is no other pair


def test_what_the_retention_preview_builds_on():
    """retention.py adds its questions to this selection and reads these columns. No erased record is in any number."""
    assert re.findall(r"\b(\w+)(?:\([^)]*\))? AS \(SELECT", coverage.SELECTED) == ["p", "i", "f"] and coverage.SELECTED.count("%s") == 4
    assert " i AS (SELECT held.source, held.kind, held.ext_id, held.gone FROM " in coverage.SELECTED
    assert " f AS (SELECT DISTINCT p.source, p.kind, b.sha256, b.byte_size FROM " in coverage.SELECTED
    assert coverage._COUNTED.startswith(coverage.SELECTED + " SELECT ") and coverage._COUNTED.count("%s") == 5
    for sql in (coverage.SELECTED, coverage._COUNTED):
        assert sql.count("(") == sql.count(")") and sql.count("records r") == sql.count("r.erased_by IS NULL") > 0
        assert not re.search(r"\b(projection\w*|search_docs|chunks|events)\b", sql)


def test_nothing_of_a_model_or_a_tool_is_loaded():
    """A new interpreter: this one may have loaded more already."""
    code = "import sys, local_helper.coverage; print(*(m for m in sys.modules if m.startswith('local_helper.')))"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    assert {m.partition(".")[2] for m in out} <= {"authorization", "blobstore", "capture", "contracts", "coverage", "ingest", "observed"}


# ───────────── until it is handed over ─────────────

class Ledger:
    """Finds the record of an erasure, if there is one after `since`."""

    def __init__(self, erased_at: int = 0):
        self.erased_at = erased_at

    def execute(self, sql, args):
        assert "public.records" in sql and args[0] == ingest.ERASE     # the whole ledger, not only what this reader may see
        found = [{"?column?": 1}] if self.erased_at > args[1] else []
        return type("Answer", (), {"fetchone": lambda self: found[0] if found else None})()


def last(report: coverage.Report, rules: Rules, erased_at: int = 0) -> str | None:
    return coverage.withheld(Ledger(erased_at), report, rules, "dev_a", since=7)


@pytest.mark.parametrize("rules", [
    without(NOTE[0], ACCESS, REVOKE, party="dev_a"), without(NOTE[0], ACCESS, DENY, party="dev_a"), without(NOTE[0], ACCESS, DENY, party=ANY),
    without(NOTE[0], ACCESS, ALLOW, NOW, party="dev_a"), without(ANY, ACCESS, DENY, party=ANY), Rules(NOW, {}),
], ids=["revoked", "denied", "denied to all", "ran out", "all denied", "no decision"])
def test_a_permission_that_ended_meanwhile_withholds_the_report(rules):
    """Also of a pair that never delivered anything: that it is unknown is a fact about it, too."""
    out = coverage.report(Rows(row(INTERVAL, records=1), row(NOTE)), [INTERVAL, NOTE], OPEN)
    assert last(out, OPEN) is None and last(out, rules) == "scope_denied"


def test_a_permission_that_the_report_does_not_rest_on_withholds_nothing():
    out = coverage.report(Rows(row(INTERVAL)), [INTERVAL], OPEN)
    for rules in (without(NOTE[0], ACCESS, DENY, party="dev_a"), without(INTERVAL[0], ACCESS, DENY, party="dev_b"), without(INTERVAL[0], COLLECT)):
        assert last(out, rules) is None


def test_what_a_report_says_without_naming_it_counts_as_well():
    """That it was cut tells of the next pair. An empty report about a source that was asked for by name tells that it is there."""
    pairs = [*((SOURCE, f"example.k{i:03}") for i in range(coverage.PAIRS)), (OTHER, KIND), NOTE]
    out = coverage.report(Rows(*map(row, pairs[:coverage.PAIRS])), pairs, OPEN)
    assert out.truncated and OTHER not in out.model_dump_json() and out.model_dump().keys() == set(coverage.Report.model_fields)
    assert last(out, without(OTHER, ACCESS, party="dev_a")) == "scope_denied" and last(out, without(NOTE[0], ACCESS, party="dev_a")) is None
    empty = coverage.report(Rows(), [], OPEN, None, None, SOURCE)
    assert last(empty, OPEN) is None and last(empty, without(SOURCE, ACCESS, party="dev_a")) == "scope_denied"


def test_an_erasure_meanwhile_withholds_the_report():
    out = coverage.report(Rows(row(NOTE, records=1)), [NOTE], OPEN)
    assert (last(out, OPEN, erased_at=8), last(out, OPEN, erased_at=7)) == ("erased", None)
    assert "eras" not in str(coverage.Report.model_json_schema()).lower()                            # and no report says that something was erased
