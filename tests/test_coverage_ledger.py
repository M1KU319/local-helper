"""The coverage a reader gets, against the real service, the scoped views, the tool host and a test database (LOCAL_HELPER_TEST_DSN).

What a statement means and which pairs a tool may count are covered without a database in tests/test_coverage.py. All data is invented."""

from __future__ import annotations

import json
import threading
from hashlib import sha256

import anyio
import pytest
from test_collector_contract import H, collector, decide, rec
from test_coverage import KIND, OTHER, SOURCE, T, at, hours, said, span
from test_stage5_local import checked, scoped

from local_helper import archive_tools, coverage, erase
from local_helper.authorization import ACCESS, ALLOW, COLLECT, DENY, HERE, RETAIN, REVOKE
from local_helper.client import UploadError
from local_helper.erase import Scope

TOOL = "sync.coverage"
UNKNOWN = {"scans": [], "records": 0, "received": None, "latest_event": None, "files": 0, "file_bytes": 0}


def visit(ext_id: str, hour: int = -1, source: str = SOURCE, **over) -> dict:
    return rec(source, KIND, ext_id, T + hour * H, **over)


def state(env, source: str = SOURCE, records=(), blobs=None, *, stream: str = "history", **over) -> None:
    env.w.upload(list(records), blobs, cursors={source: {stream: {"id": 1, "observed": said(**over)}}})


def by_api(env, **asked) -> dict:
    return {k: v for k, v in env.r.get("/v1/coverage", **asked).items() if k != "as_of"}


def by_tool(c, *pairs, **window) -> dict:
    data = checked(c, TOOL, {**window, **({"streams": [dict(source=s, kind=k) for s, k in pairs]} if pairs else {})})
    return {k: v for k, v in data.items() if k != "as_of"}


def part(env, c, start: float | None, end: float | None, *pair) -> dict:
    """What both surfaces say about these hours after T. None is no bound. pair: only this source and kind, on both."""
    a, b = (None if h is None else at(h).isoformat() for h in (start, end))
    got = by_tool(c, *([pair] if pair else []), start=a, end=b)
    assert got == by_api(env, **{"from": a, "to": b}, **dict(zip(("source", "kind"), pair)))
    return got


def one(env, source: str = SOURCE, kind: str = KIND) -> dict:
    item, = by_api(env, source=source, kind=kind)["items"]
    return item


def search(item: dict) -> dict:
    return next(i for i in item["indexes"] if i["name"] == "search")


def reader(env) -> str:
    return env.scalar("SELECT device_id FROM tokens WHERE token_sha256 = %s", sha256(env.r.headers["Authorization"].removeprefix("Bearer ").encode()).hexdigest())


def status(env, headers: dict | None, **asked) -> int:
    return env.http.get("/v1/coverage", params=asked, headers=headers or {}).status_code


# ───────────── what is said about one source ─────────────

def test_empty_unknown_and_never_seen_are_told_apart(env):
    c, _ = scoped(env, [TOOL])
    state(env, ranges=[span(-9, 0)], gaps=[])                                       # read, nothing there
    env.w.upload([visit("a", source="mac:example-older")], cursors={"mac:example-older": {"history": {"id": 1, "scan_ms": T}}})
    empty, older = one(env), one(env, "mac:example-older")
    assert empty["records"] == 0 and empty["received"] is None and [s["result"] for s in empty["scans"]] == ["read"] and empty["scans"][0]["gaps"] == []
    assert older["records"] == 1 and older["received"] and older["scans"] == []     # records and a fresh bookmark prove no range
    assert status(env, env.r.headers, source="mac:never-seen") == 422
    never, = by_tool(c, ("mac:never-seen", KIND))["items"]
    assert {k: never[k] for k in UNKNOWN} == UNKNOWN
    assert by_api(env, source=SOURCE, kind="example.other")["items"] == []
    assert by_tool(c) == by_api(env) and [i["source"] for i in by_tool(c)["items"]] == [SOURCE, "mac:example-older"]


@pytest.mark.parametrize("result", ["not_enabled", "no_access", "failed", "partial"])
def test_a_source_that_cannot_be_read_is_not_empty(env, result):
    state(env, records=[visit("a")], ranges=[span(-9, 0)])
    state(env, result=result, tried_ms=T + H, ranges=[span(-9, 0)])
    scan, = one(env)["scans"]
    assert scan["result"] == result and scan["read_at"] < scan["tried_at"] and len(scan["observed"]) == 1 and one(env)["records"] == 1


def test_overlapping_scans_a_backfill_and_what_is_still_open(env):
    a, b = visit("a", -1), visit("b", -30)
    state(env, records=[a], ranges=[span(-5, 0)], gaps=[span(-40, -20, state="pending", n=1), span(-60, -50, state="lost")])
    state(env, records=[a], tried_ms=T + H, read_ms=T + H, ranges=[span(-5, 0), span(-2, 1)], gaps=[span(-40, -20, state="pending", n=1), span(-60, -50, state="lost")])
    item = one(env)
    scan = coverage.Scan.model_validate_json(json.dumps(item["scans"][0]))
    assert item["records"] == 1 and hours(scan.observed) == [(-5, 1)] and [g.state for g in scan.gaps] == ["lost", "pending"]      # the latest is good, the old gaps stay
    state(env, records=[a, b], tried_ms=T + 2 * H, read_ms=T + 2 * H, ranges=[span(-5, 2), span(-40, -5)], gaps=[span(-60, -50, state="lost")])
    item = one(env)
    scan = coverage.Scan.model_validate_json(json.dumps(item["scans"][0]))
    assert item["records"] == 2 and hours(scan.observed) == [(-40, 2)] and [(g.state, g.count) for g in scan.gaps] == [("lost", None)]


def test_a_refused_batch_states_nothing(env):
    state(env, ranges=[span(-5, 0)])
    before = one(env)
    with pytest.raises(UploadError):
        state(env, records=[visit("a", t_event_ms="bad")], tried_ms=T + H, read_ms=T + H, ranges=[span(-90, 0)])
    assert one(env) == before


def test_an_index_that_is_behind_is_told(env):
    state(env, records=[visit("a")])
    assert (search(one(env))["built"], search(one(env))["waiting"]) == (False, 1)
    env.project()
    first = env.scalar("SELECT seq FROM records WHERE source_id = %s", SOURCE)
    env.w.upload([visit("x", source=OTHER)])                      # another source arrives: this one is still up to date
    assert search(one(env)) == {"name": "search", "built": True, "indexed_through": first, "waiting": 0, "failed": 0}
    env.w.upload([visit("b", -2)])
    assert (search(one(env))["indexed_through"], search(one(env))["waiting"]) == (first, 1)
    with env.pool.connection() as conn:                                             # a rebuild starts again at the first record
        conn.execute("UPDATE projections SET cursor_seq = 0 WHERE name = 'search'")
        conn.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES ('search', %s, 'private words')", (first,))
    late = one(env)
    assert (search(late)["indexed_through"], search(late)["waiting"], search(late)["failed"]) == (None, 2, 1) and "private" not in repr(late)


def test_only_current_items_that_are_held_count(env):
    env.w.upload([visit("a", -1), visit("a", -1, t_captured_ms=T + 1, payload={"text": "two"}), visit("b", -2), visit("c", -30)])
    assert one(env)["records"] == 3
    env.w.upload([visit("b", -2, t_captured_ms=T + 1, gone=True, payload={})])
    assert one(env)["records"] == 2
    erase.execute(env.pool, env.ctx.blobs, Scope(at(-31), at(-29), source=SOURCE), by="test", screenpipe=None)
    left = one(env)
    assert left["records"] == 1 and "erased" not in repr(left) and search(left)["waiting"] == 4      # versions of a and b. The erased one is not counted anywhere


# ───────────── files ─────────────

def attached(ext_id: str, source: str, *shas: str, hour: int = -1, **over) -> dict:
    return visit(ext_id, hour, source=source, blobs=[{"sha256": s, "role": "attachment"} for s in shas], **over)


def test_a_shared_file_counts_once_in_the_report(env):
    raw, own = b"synthetic shared file", b"synthetic own file"
    a, b = (sha256(x).hexdigest() for x in (raw, own))
    env.w.upload([attached("a", SOURCE, a, b), attached("again", SOURCE, a)], {a: (raw, "text/plain"), b: (own, "text/plain")})
    env.w.upload([attached("a", OTHER, a)], {a: (raw, "text/plain")})
    whole = by_api(env)
    sizes = {i["source"]: (i["files"], i["file_bytes"]) for i in whole["items"]}
    assert sizes == {SOURCE: (2, len(raw) + len(own)), OTHER: (1, len(raw))}
    assert (whole["files"], whole["file_bytes"]) == (2, len(raw) + len(own))
    alone = by_api(env, source=OTHER)
    assert (alone["files"], alone["file_bytes"]) == (1, len(raw))


# ───────────── a part of the time ─────────────

def told(item: dict) -> tuple:
    """(read, gaps, records) of an item with one stream."""
    scan, = (coverage.Scan.model_validate_json(json.dumps(s)) for s in item["scans"])
    return hours(scan.observed), [(*h, g.state, g.count) for h, g in zip(hours(scan.gaps), scan.gaps, strict=True)], item["records"]


def always(report: dict) -> list:
    """What is not about the time that was asked for."""
    return [({k: v for k, v in i.items() if k not in ("scans", "records", "files", "file_bytes")},
             [{k: v for k, v in s.items() if k not in ("observed", "gaps")} for s in i["scans"]]) for i in report["items"]]


def test_what_was_covered_in_a_part_of_the_time(env):
    """Three visits, a lost gap of three, and an older source that states nothing: it is unknown in every part, whatever it holds there."""
    c, _ = scoped(env, [TOOL])
    older = "mac:example-older"
    env.w.upload([visit("a", -10), visit("b", -9), visit("c", -1)], cursors={SOURCE: {"history": {
        "id": 1, "lost": {"n": 3, "last": 4, "why": "private", "day": "2026-12-09"}, "observed": said(ranges=[span(-12, 0)], gaps=[span(-5, -3, state="lost", n=3)])}}})
    env.w.upload([visit("a", -9, source=older)], cursors={older: {"history": {"id": 1}}})
    env.project()
    whole = by_api(env)
    assert whole == by_tool(c) == part(env, c, None, None) == part(env, c, -99, 99)
    for start, end, read, gaps, records, unstated in [
        (-12, -8, [(-12, -8)], [], 2, 1),
        (-10, -9, [(-10, -9)], [], 1, 0),                         # the start is included, the end is not
        (-5, -3, [], [(-5, -3, "lost", 3)], 0, 0),
        (-6, -4, [(-6, -5)], [(-5, -4, "lost", None)], 0, 0),     # nobody stated how many of the three are here
        (-1, 0, [(-1, 0)], [], 1, 0),
        (0, 1, [], [], 0, 0),
        (None, -4, [(-12, -5)], [(-5, -4, "lost", None)], 2, 1),
        (-4, None, [(-3, 0)], [(-4, -3, "lost", None)], 1, 0),
    ]:
        got = part(env, c, start, end)
        stated, silent = got["items"]
        assert told(stated) == (read, gaps, records) and (silent["scans"], silent["records"]) == ([], unstated)
        assert always(got) == always(whole) and stated["scans"][0]["lost_items"] == 3 and stated["latest_event"] == whole["items"][0]["latest_event"]
        assert by_tool(c, (SOURCE, KIND), start=None if start is None else at(start).isoformat(), end=None if end is None else at(end).isoformat())["items"] == [stated]


def test_a_time_that_makes_no_sense_is_refused_on_both(env):
    """The answer is the same for a source the caller may read, one it may not, and one that was never there."""
    c, tools = scoped(env, [TOOL])
    for s in (SOURCE, OTHER):
        state(env, s, [visit("a", source=s)], ranges=[span(-9, 0)])
    for who in (reader(env), tools):
        decide(env, OTHER, ACCESS, who, REVOKE)
    late, early = at(-3).isoformat(), at(-5).isoformat()
    for start, end, code in [("bad", None, "invalid_time"), (None, "", "invalid_time"), (early, "2026-13-01", "invalid_time"),
                             (late, early, "invalid_interval"), (early, early, "invalid_interval")]:
        asked = {k: v for k, v in (("from", start), ("to", end)) if v is not None}
        answers = [env.http.get("/v1/coverage", params={**asked, "source": s}, headers=env.r.headers) for s in (SOURCE, OTHER, "mac:never-seen")]
        assert {(a.status_code, a.text) for a in answers} == {(422, answers[0].text)}
        for s in (SOURCE, OTHER, "mac:never-seen"):
            got = c.call(TOOL, {"streams": [dict(source=s, kind=KIND)], "start": start, "end": end})
            assert (got.state, got.code, got.data, got.evidence) == ("failed", code, None, {})
    assert status(env, None, **{"from": "bad"}) == 401 and part(env, c, -5, -3)["items"][0]["records"] == 0      # the control


def test_an_item_counts_only_where_its_current_version_is(env):
    """`a` was moved, `b` was deleted at the source, `c` stayed. A file counts once in a part, however many items and versions use it."""
    c, _ = scoped(env, [TOOL])
    old, new, gone = (b"synthetic old file", b"synthetic new file!", b"synthetic file of a deleted item")
    x, y, z = (sha256(raw).hexdigest() for raw in (old, new, gone))
    blobs = {x: (old, "text/plain"), y: (new, "text/plain"), z: (gone, "text/plain")}
    env.w.upload([attached("a", SOURCE, x, hour=-10), attached("b", SOURCE, z, hour=-9), attached("c", SOURCE, x, hour=-11)], {k: blobs[k] for k in (x, z)})

    def counts(start, end) -> tuple:
        item, = part(env, c, start, end, SOURCE, KIND)["items"]
        return item["records"], item["files"], item["file_bytes"]
    assert counts(-12, -8) == (3, 2, len(old) + len(gone)) and counts(-2, 0) == (0, 0, 0)
    env.w.upload([attached("a", SOURCE, y, hour=-1), visit("b", -9, t_captured_ms=T, gone=True, payload={})], {y: blobs[y]})
    assert counts(-10, -9) == (0, 0, 0)                                              # only the old version of `a` is there, and it does not count again
    assert counts(-12, -8) == (1, 2, len(old) + len(gone))                           # `c`. The file of `b` is still held
    assert counts(-2, 0) == (1, 2, len(old) + len(new))                              # `a`, with the file of its older version
    assert counts(None, None) == (2, 3, len(old) + len(new) + len(gone)) == counts(-12, 0)
    # What the user erased counts nowhere. The version that is left is the current one then, as for every other reader.
    erase.execute(env.pool, env.ctx.blobs, Scope(at(-2), at(0), source=SOURCE), by="test", screenpipe=None)
    assert counts(-2, 0) == (0, 0, 0) and counts(-10, -9) == (1, 1, len(old)) and "eras" not in repr(part(env, c, -2, 0, SOURCE, KIND))
    assert [r["ext_id"] for r in env.r.get("/v1/records", source=SOURCE, **{"from": at(-10).isoformat(), "to": at(-9).isoformat()})["records"]] == ["a"]
    # The record of the erasure is local-only. The API lists it to who may read every source. The tool neither lists it nor takes its name.
    (local, *rest), listed = by_api(env)["items"], by_tool(c)["items"]
    assert (local["source"], local["kind"], local["collecting"], local["records"]) == (erase.SOURCE, erase.ERASE, None, 1)
    assert rest == listed and [(i["source"], i["kind"]) for i in listed] == [(SOURCE, KIND)]
    assert c.call(TOOL, {"streams": [dict(source=erase.SOURCE, kind=erase.ERASE)]}).code == "scope_denied"
    erase.execute(env.pool, env.ctx.blobs, Scope(at(-10), at(-9), source=SOURCE), by="test", screenpipe=None)
    assert counts(-10, -9) == (0, 0, 0) and counts(-12, -8) == (1, 2, len(old) + len(gone))


def test_a_part_of_the_time_shows_nothing_of_another_source(env):
    """Another source holds the same file and more records in the same hours. Its coverage is told only to who may read it.
    The reader and the collector are one device here: once the source is closed to it, it cannot deliver a bookmark for it either."""
    c, tools = scoped(env, [TOOL])
    raw = b"synthetic shared file"
    sha, size = sha256(raw).hexdigest(), len(raw)
    parts = [(-12, -8), (-5, -3), (None, -4), (0, None)]

    def seen() -> list[dict]:
        return [part(env, c, *p) for p in parts]

    def numbers(reports: list[dict]) -> list[tuple]:
        return [([(i["source"], i["records"], i["files"]) for i in r["items"]], r["files"], r["file_bytes"]) for r in reports]

    def deliver(n: int) -> None:
        state(env, OTHER, [attached(f"h{i}", OTHER, sha, hour=-10) for i in range(n)], blobs={sha: (raw, "text/plain")},
              ranges=[span(-90, 0)], gaps=[span(-5, -3, state="lost", n=3)])
    state(env, records=[attached("a", SOURCE, sha, hour=-10)], blobs={sha: (raw, "text/plain")}, ranges=[span(-12, 0)])
    alone = seen()
    held, none = ([(SOURCE, 1, 1)], 1, size), ([(SOURCE, 0, 0)], 0, 0)
    assert numbers(alone) == [held, none, held, none]
    deliver(4)
    both = seen()
    held, none = ([(SOURCE, 1, 1), (OTHER, 4, 1)], 1, size), ([(SOURCE, 0, 0), (OTHER, 0, 0)], 0, 0)
    assert numbers(both) == [held, none, held, none]                                 # the control: one file, whoever uses it

    for who in (reader(env), tools):
        for s in (OTHER, "mac:never-seen"):                                          # one decision, about records that are there and about nothing
            decide(env, s, ACCESS, who, REVOKE)
    assert seen() == alone
    windows = [{k: at(h).isoformat() for k, h in zip(("start", "end"), p) if h is not None} for p in parts]
    answers = [c.call(TOOL, {**w, "streams": [dict(source=s, kind=KIND) for s in pairs]})
               for w in windows for pairs in ((OTHER,), ("mac:never-seen",), (SOURCE, OTHER))]
    assert [(r.state, r.code, r.data, r.evidence) for r in answers] == [("failed", "scope_denied", None, {})] * 12
    with pytest.raises(UploadError) as e:
        deliver(5)
    assert (e.value.status, e.value.body) == (403, {"error": "not_authorized", "denied": [
        {"source": OTHER, "activity": ACCESS, "party": reader(env), "reason": "revoked"}]})
    assert seen() == alone

    for who in (reader(env), tools):
        decide(env, OTHER, ACCESS, who, ALLOW)
    assert seen() == both and env.scalar("SELECT count(*) FROM blobs") == 1          # nothing of the refused batch was kept


# ───────────── who is told ─────────────

@pytest.mark.unapproved
def test_nothing_shows_that_another_source_exists(env):
    """The same report before and after a source the caller may not read arrives, with the same file, more records and its own statement."""
    for s in (SOURCE, OTHER):
        for activity in (COLLECT, RETAIN):
            decide(env, s, activity, HERE, ALLOW)
    c, tools = scoped(env, [TOOL])
    raw = b"synthetic shared file"
    sha = sha256(raw).hexdigest()
    state(env, records=[attached("a", SOURCE, sha)], blobs={sha: (raw, "text/plain")}, ranges=[span(-9, 0)])
    env.project()
    assert by_api(env) == by_tool(c) == {"items": [], "files": 0, "file_bytes": 0, "truncated": False}       # nobody decided yet
    for who in (reader(env), tools):
        decide(env, SOURCE, ACCESS, who, ALLOW)
    before = by_api(env)
    assert before == by_tool(c) and before["items"][0]["records"] == before["files"] == 1
    state(env, OTHER, [attached(f"h{i}", OTHER, sha) for i in range(4)], blobs={sha: (raw, "text/plain")}, ranges=[span(-90, 0)], available=4)
    assert by_api(env) == by_tool(c) == by_tool(c, (SOURCE, KIND)) == before                                   # also while the index is behind
    env.project()
    assert by_api(env) == by_tool(c) == before
    refused = lambda s: env.http.get("/v1/coverage", params={"source": s}, headers=env.r.headers)      # noqa: E731
    hidden, never = refused(OTHER), refused("mac:never-seen")
    assert (hidden.status_code, hidden.text.replace(OTHER, "mac:never-seen")) == (never.status_code, never.text) and hidden.status_code == 422
    answers = [c.call(TOOL, {"streams": [dict(source=s, kind=KIND) for s in pairs]}) for pairs in ((OTHER,), ("mac:never-seen",), (SOURCE, OTHER))]
    assert {(r.state, r.code, r.data, repr(r.evidence)) for r in answers} == {("failed", "scope_denied", None, "{}")}


@pytest.mark.parametrize("effect", [DENY, REVOKE])
def test_a_withdrawn_permission_applies_to_the_next_request(env, effect):
    c, tools = scoped(env, [TOOL])
    for s in (SOURCE, OTHER):
        state(env, s, [visit("a", source=s)], ranges=[span(-9, 0)])
    assert len(by_api(env)["items"]) == len(by_tool(c)["items"]) == 2
    decide(env, OTHER, ACCESS, tools, effect)
    assert [i["source"] for i in by_tool(c)["items"]] == [SOURCE] and len(by_api(env)["items"]) == 2           # one device is not another
    assert c.call(TOOL, {"streams": [dict(source=OTHER, kind=KIND)]}).code == "scope_denied"
    assert by_tool(c, (SOURCE, KIND))["items"][0]["records"] == 1                                              # the control
    decide(env, SOURCE, COLLECT, HERE, effect)
    item, = by_tool(c)["items"]
    assert item["collecting"] is False and item["scans"][0]["result"] == "read"


def test_a_permission_withdrawn_during_the_read_withholds_the_report(env, monkeypatch):
    c, tools = scoped(env, [TOOL])
    state(env, records=[visit("a")])
    counted = coverage.report

    def slow(*args):
        out = counted(*args)
        t = threading.Thread(target=decide, args=(env, SOURCE, ACCESS, tools, REVOKE))
        t.start(), t.join()
        return out
    monkeypatch.setattr(coverage, "report", slow)
    got = c.call(TOOL, {})
    assert (got.state, got.code, got.data) == ("failed", "scope_denied", None)


def test_the_grant_names_the_tool_and_the_pairs(env):
    env.w.upload([visit("a"), rec(SOURCE, "example.mark", "m", T)], cursors={SOURCE: {
        "history": {"observed": said()}, "marks": {"stuck": {"1": "x"}, "observed": said(kind="example.mark")}}})
    others = [t.name for t in archive_tools.tools(env.ctx.blobs) if t.name != TOOL]
    c, _ = scoped(env, others)
    assert TOOL not in {t["name"] for t in c.list_tools()} and c.call(TOOL, {}).code == "scope_denied"         # an older grant gains nothing
    c, _ = scoped(env, [TOOL], targets=[archive_tools.target(SOURCE, KIND)])
    item, = by_tool(c)["items"]
    assert item["kind"] == KIND and len(item["scans"]) == 1 and "example.mark" not in repr(item) and item["scans"][0]["stuck_items"] == 0
    assert c.call(TOOL, {"streams": [dict(source=SOURCE, kind="example.mark")]}).code == "scope_denied"
    assert (status(env, None), status(env, {"Authorization": "Bearer lh_none"}), status(env, env.w.headers), status(env, c.headers)) == (401, 401, 403, 403)
    assert status(env, env.r.headers) == 200


def test_streams_that_share_an_entry_are_told_by_the_grant(env):
    """One entry states two kinds. A grant for one learns nothing of the other, and nothing at all once the source is withdrawn."""
    env.w.upload([visit("a")], cursors={SOURCE: {"visit_id": 1, "mark_id": 2, "observed": {"visit_id": said(), "mark_id": said(kind="example.mark", available=9)},
                                                 "late": {"mark_id": {"stuck": {"3": "private"}}}, "lost": {"mark_id": {"n": 4}}}})
    c, tools = scoped(env, [TOOL], targets=[archive_tools.target(SOURCE, KIND)])
    assert [(i["kind"], len(i["scans"])) for i in by_api(env)["items"]] == [("example.mark", 1), (KIND, 1)]
    item, = by_tool(c)["items"]
    assert (item["kind"], [(s["stuck_items"], s["lost_items"], s["available"]) for s in item["scans"]]) == (KIND, [(0, 0, None)])
    assert not [x for x in ("mark", "visit_id", "private") if x in repr(item)]
    assert c.call(TOOL, {"streams": [dict(source=SOURCE, kind="example.mark")]}).code == "scope_denied"
    decide(env, SOURCE, ACCESS, tools, REVOKE)
    assert by_tool(c)["items"] == []


def test_through_mcp_with_an_explicit_grant(env):
    from local_helper.mcp_tools import LocalTools

    state(env, records=[visit("a")], ranges=[span(-9, 0)])
    granted, bare = LocalTools(scoped(env, [TOOL])[0]), LocalTools(scoped(env, ["sync.status"])[0])
    tool, = [t for t in anyio.run(granted.list_tools) if t.name == TOOL]
    assert tool.annotations.read_only_hint and TOOL not in {t.name for t in anyio.run(bare.list_tools)}
    got = anyio.run(granted.call_tool, TOOL, {"args": {}})
    item, = got.structured_content["data"]["items"]
    assert got.structured_content["state"] == "confirmed" and (item["source"], item["records"]) == (SOURCE, 1)
    assert anyio.run(bare.call_tool, TOOL, {"args": {}}).is_error


def test_the_collector_cannot_read_it_back(env):
    """A write token learns no coverage. It keeps being told its own bookmark, `observed` included."""
    state(env, ranges=[span(-9, 0)])
    assert status(env, env.w.headers) == 403
    assert env.w.exchange([SOURCE])["sources"][SOURCE]["cursor"]["history"]["observed"]["ranges"] == [span(-9, 0)]
    decide(env, SOURCE, ACCESS, collector(env), DENY)
    assert env.w.exchange([SOURCE])["sources"][SOURCE] is None
