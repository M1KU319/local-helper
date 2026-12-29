"""What the collectors read, what is missing, and what is held: the one place that answers this for every reader.

A collector states what it read in its own bookmark entry, under `observed`, next to `stuck`, `down` and `lost`, or by the name
of the stream if several share one entry (docs/collector-contract.md section 6). Nothing here is inferred from the times of records
or of deliveries: what no collector stated is None, and None is unknown, never empty and never complete.

The caller scopes the transaction first (authorization.as_reader) and passes the pairs it may tell. Every number counts those
pairs only, so none of them shows that something else exists. Stream names, positions, item ids and reasons are never returned.

A report may be about a part of the event time, start included, end excluded. Then the ranges and gaps are cut to it, and an item
counts, with its files, only if its current version lies in it. Everything else describes the whole stream, whatever the part is.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from typing import Any, Literal

from psycopg import Connection
from pydantic import TypeAdapter, ValidationError

from . import authorization, ingest
from .contracts import Contract
from .observed import Kind, Observed, Result, stated

PAIRS = 100                                  # source and kind pairs in one report
INDEXES = ("events_calendar", "search")      # the ones that find a record by its words or its time. Vectors never prove absence

_KIND = TypeAdapter(Kind)


# ───────────── What a reader gets ─────────────

class Range(Contract):
    start: datetime
    end: datetime


class Missing(Range):
    state: Literal["pending", "lost"]
    count: int | None


class Scan(Contract):
    """What one stream stated. result None: it stated something that cannot be read, so nothing is known about it."""
    result: Result | None = None
    tried_at: datetime | None = None
    read_at: datetime | None = None
    observed: list[Range] | None = None      # without the gaps
    gaps: list[Missing] | None = None
    reach: datetime | None = None
    available: int | None = None
    fidelity: Literal["full", "partial"] | None = None
    stopped: bool                            # `down`
    stuck_items: int                         # `stuck`
    lost_items: int | None                   # `lost`. 0: the entry states none. A number is what the collector stated, not a proof. None: unknown how many


class Index(Contract):
    name: str
    built: bool
    indexed_through: int | None              # the newest of these records it has seen
    waiting: int
    failed: int


class Coverage(Contract):
    source: str
    kind: str
    collecting: bool | None                  # whether the user lets it in now. None: written on this Mac, not collected
    scans: list[Scan]                        # empty: no collector stated anything
    records: int                             # current items that are held, in the part that was asked for
    received: datetime | None
    latest_event: datetime | None
    indexes: list[Index]
    files: int                               # what those items use, older versions included
    file_bytes: int


class Report(Contract):
    as_of: datetime
    items: list[Coverage]
    files: int                               # a file that several items use counts once
    file_bytes: int
    truncated: bool


# ───────────── The bookmark ─────────────

def entries(cursor: Any) -> Iterator[dict]:
    """One entry per stream that holds `observed`, at any depth like `stuck`. A stream or a mailbox may itself be called `observed` or `past`:
    what holds an `observed` of its own is such an entry, not a statement. Only in an entry of collectors/streams.py, known by its three
    marks, `past` holds the libraries that were left, and what was read there says nothing about the present one. Such an entry is one stream."""
    if isinstance(cursor, dict):
        said = cursor.get("observed")
        ours = all(isinstance(cursor.get(k), str) for k in ("device", "account", "library"))
        if not ours and _by_stream(said):
            yield from (_apart(cursor, name) for name in said)
        elif isinstance(said, dict) and not isinstance(said.get("observed"), dict):
            yield cursor
        for key, value in cursor.items():
            if not (ours and key == "past"):
                yield from entries(value)


def _by_stream(said: Any) -> bool:
    """`observed` of an entry that several streams share: {stream: statement}. Without one valid statement it is something of the collector's own."""
    return (isinstance(said, dict) and all(k != "observed" and isinstance(x, dict) and "observed" not in x for k, x in said.items())
            and any(stated(x) for x in said.values()))


def _apart(cursor: dict, name: str) -> dict:
    """One stream of a shared entry, as the entry it would have alone. `late` and `lost` go by stream, too. A `lost` that does not may be about any of them."""
    late, lost = cursor.get("late"), cursor.get("lost")
    late = late.get(name) if isinstance(late, dict) else None
    if isinstance(lost, dict):
        lost = lost.get(name, None if all(isinstance(x, dict) for x in lost.values()) else {"unknown": True})
    return {**(late if isinstance(late, dict) else {}), "lost": lost, "observed": cursor["observed"][name]}


def scans(cursor: Any) -> list[tuple[str, Scan]]:
    """(kind, what was stated) for every entry that names its kind. One that names none belongs to nobody and is not told."""
    out = []
    for entry in entries(cursor):
        said = entry["observed"]
        try:
            kind = _KIND.validate_python(said.get("kind"), strict=True)
        except ValidationError:
            continue
        stuck, lost = entry.get("stuck"), entry.get("lost")
        # n is a total only if nothing beside it doubts it: `unknown` absent or false, `unproven` absent or 0.
        # Otherwise it may count a whole episode as one, or ids that were no items
        n, unproven = (lost.get("n"), lost.get("unproven", 0)) if isinstance(lost, dict) and lost.get("unknown", False) is False else (None, None)
        beside = dict(stopped=bool(entry.get("down")), stuck_items=len(stuck) if isinstance(stuck, dict) else 0,
                      lost_items=0 if lost in (None, {}) else n if type(n) is type(unproven) is int and unproven == 0 < n else None)
        out.append((kind, Scan(**(_told(o) if (o := stated(said)) else {}), **beside)))
    return out


def _told(o: Observed) -> dict:
    at = lambda ms: None if ms is None else ingest.ms_to_dt(ms)      # noqa: E731
    gaps = None if o.gaps is None else sorted(o.gaps, key=lambda g: (g.from_ms, g.to_ms, g.state))
    read = None if o.ranges is None else less(union((r.from_ms, r.to_ms) for r in o.ranges), union((g.from_ms, g.to_ms) for g in gaps or ()))
    return dict(result=o.result, tried_at=at(o.tried_ms), read_at=at(o.read_ms), reach=at(o.reach_ms), available=o.available, fidelity=o.fidelity,
                observed=None if read is None else [Range(start=at(a), end=at(b)) for a, b in read],
                gaps=None if gaps is None else [Missing(start=at(g.from_ms), end=at(g.to_ms), state=g.state, count=g.n) for g in gaps])


def union(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """In order, with those that overlap or touch joined: reading a time twice covers it once."""
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = out[-1][0], max(end, out[-1][1])
        else:
            out.append((start, end))
    return out


def less(spans: list[tuple[int, int]], holes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """spans without holes. A time that is stated as read and as missing is missing."""
    for a, b in holes:
        spans = [(start, end) for x, y in spans for start, end in ((x, min(y, a)), (max(x, b), y)) if start < end]
    return spans


def within(scan: Scan, start: datetime | None, end: datetime | None) -> Scan:
    """What it states about this part of the time. Unknown stays unknown. How many are missing in a part of a gap, nobody stated."""
    def cut(spans):
        for s in spans:
            a, b = max(s.start, start or s.start), min(s.end, end or s.end)
            if a < b:
                yield s, a.astimezone(timezone.utc), b.astimezone(timezone.utc)
    return scan.model_copy(update=dict(
        observed=None if scan.observed is None else [Range(start=a, end=b) for _, a, b in cut(scan.observed)],
        gaps=None if scan.gaps is None else [Missing(start=a, end=b, state=g.state, count=g.count if (a, b) == (g.start, g.end) else None)
                                             for g, a, b in cut(scan.gaps)]))


# ───────────── The report ─────────────

def known(conn: Connection) -> list[tuple[str, str]]:
    """Every (source, kind) this transaction may see: held, or stated by a collector that has found nothing yet."""
    pairs = {(r["source_id"], r["kind"]) for r in conn.execute("SELECT DISTINCT source_id, kind FROM records WHERE erased_by IS NULL")}
    for r in conn.execute("SELECT source_id, cursor FROM sources WHERE cursor IS NOT NULL"):
        pairs |= {(r["source_id"], kind) for kind, _ in scans(r["cursor"])}
    return sorted(pairs)


_PAIRS = "unnest(%s::text[], %s::text[]) p(source, kind)"
_THEIRS = "r.source_id = p.source AND r.kind = p.kind AND r.erased_by IS NULL"
# The items whose current version lies in the part that was asked for. It is chosen first: an older one there does not count again. NULL is no bound.
_ITEMS = ("(SELECT v.ext_id, v.gone FROM (SELECT DISTINCT ON (r.ext_id) r.ext_id, r.gone, r.t_event FROM records r"
          f" WHERE {_THEIRS} ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC) v WHERE v.t_event <@ tstzrange(%s::timestamptz, %s::timestamptz))")


def report(conn: Connection, pairs: list[tuple[str, str]], rules: authorization.Rules,
           start: datetime | None = None, end: datetime | None = None) -> Report:
    """The first PAIRS of these. The caller has checked each one, or took them from known(), and start is before end."""
    truncated, pairs = len(pairs) > PAIRS, pairs[:PAIRS]
    these = [s for s, _ in pairs], [k for _, k in pairs]
    # The bookmark and the records in one statement: a range stated later would claim records this one has not counted.
    held = {(r["source"], r["kind"]): r for r in conn.execute(
        "SELECT p.source, p.kind, s.cursor, h.records, t.received, t.latest_event"
        f" FROM {_PAIRS} LEFT JOIN sources s ON s.source_id = p.source"
        f" CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE NOT i.gone) AS records FROM {_ITEMS} i) h"
        " CROSS JOIN LATERAL (SELECT max(r.t_received) AS received, max(r.t_event) AS latest_event FROM records r"
        f" WHERE {_THEIRS} AND NOT r.gone) t", (*these, start, end))}
    # The indexes afterwards: a record that arrives in between counts as waiting, not as indexed.
    indexes: dict[tuple[str, str], list[Index]] = {}
    for r in conn.execute(
            "SELECT p.source, p.kind, n.name, j.name IS NOT NULL AS built, w.indexed_through, w.waiting,"
            f" (SELECT count(*) FROM projection_errors e JOIN records r ON r.seq = e.record_seq WHERE e.name = n.name AND {_THEIRS}) AS failed"
            f" FROM {_PAIRS} CROSS JOIN unnest(%s::text[]) n(name) LEFT JOIN projections j ON j.name = n.name"
            " CROSS JOIN LATERAL (SELECT max(r.seq) FILTER (WHERE r.seq <= j.cursor_seq) AS indexed_through,"
            f" count(*) FILTER (WHERE r.seq > coalesce(j.cursor_seq, 0)) AS waiting FROM records r WHERE {_THEIRS}) w ORDER BY n.name",
            (*these, list(INDEXES))):
        indexes.setdefault((r["source"], r["kind"]), []).append(Index(**{k: r[k] for k in Index.model_fields}))
    files = {(r["source"], r["kind"]): (r["files"], r["bytes"]) for r in conn.execute(
        f"WITH f AS (SELECT DISTINCT p.source, p.kind, b.sha256, b.byte_size FROM {_PAIRS} CROSS JOIN LATERAL {_ITEMS} i"
        f" JOIN records r ON {_THEIRS} AND r.ext_id = i.ext_id"
        " JOIN record_blobs x ON x.record_seq = r.seq JOIN blobs b ON b.sha256 = x.sha256)"
        " SELECT source, kind, count(*) AS files, sum(byte_size)::bigint AS bytes FROM f GROUP BY source, kind"
        " UNION ALL SELECT NULL, NULL, count(*), coalesce(sum(byte_size), 0)::bigint FROM (SELECT DISTINCT sha256, byte_size FROM f) once",
        (*these, start, end))}

    def item(source: str, kind: str) -> Coverage:
        r, (count, size) = held[source, kind], files.get((source, kind), (0, 0))
        return Coverage(source=source, kind=kind, collecting=None if ingest.local_only(source, kind) else not rules.storing([source]),
                        scans=[within(scan, start, end) for k, scan in scans(r["cursor"]) if k == kind], records=r["records"], received=r["received"],
                        latest_event=r["latest_event"], indexes=indexes[source, kind], files=count, file_bytes=size)
    count, size = files[None, None]
    return Report(as_of=rules.at, items=[item(*p) for p in pairs], files=count, file_bytes=size, truncated=truncated)
