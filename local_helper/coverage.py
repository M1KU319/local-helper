"""What is held of each source and kind, what the records themselves say was observed or missed, and who delivered them.

Version 5.5 takes in the pairs of capture.PAIRS only. Everything else is an older source: read and erased, never taken in again (`excluded`).
A report tells what was recorded. How much there was, nobody stated: it gives no share of anything, and a time that is neither in `observed`
nor in `gaps` is unknown, not empty. Nothing is inferred from the times of deliveries, from the content, or from another pair. What one device
recorded says nothing about another one: ranges and gaps name their device, and those of two devices are never joined.

An older collector could state what it read in its own bookmark entry, under `observed`, next to `stuck`, `down` and `lost`, or by the name
of the stream if several share one entry (docs/collector-contract.md). That is still read (`scans`). What it did not state is None,
and None is unknown, never empty and never complete.

The caller scopes the transaction first (authorization.as_reader), passes the pairs it may tell, also those of capture.PAIRS that never
delivered anything, and asks withheld() right before it hands the report over, with the ledger lock held. The caller's own credential must
hold until that transaction ends (auth.lookup_token with lock). A report is about the pairs it was given: it adds none, and every number
counts those only, so none of them shows that something else exists. Stream names, positions, item ids and content are never returned.

A report may be about a part of the event time, start included, end excluded. Then ranges and gaps are cut to it, also those that began
before it, and an item counts, with its files, only if its current version begins in it: so an item counts in one part, not in two.
Everything else describes the whole stream, whatever the part is.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from typing import Any, Literal

from psycopg import Connection
from pydantic import PrivateAttr, TypeAdapter, ValidationError

from . import authorization, capture, ingest
from .contracts import Contract
from .observed import Kind, Observed, Result, stated

PAIRS = 100                                  # source and kind pairs in one report
SPANS = 100                                  # ranges or gaps from records, for one pair: the newest. Ask about a shorter time for the others
# Why nothing was observed (capture.REASONS). inactive: the collector ran, and the device was idle or locked. failed: nothing could be observed,
# so what happened then is unknown
CAUSES = {"idle": "inactive", "locked": "inactive", "offline": "failed", "restart": "failed", "unavailable": "failed", "clock": "failed"}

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


class Recorded(Range):
    """What the records of one device say."""
    device: str


class Gap(Recorded):
    """A gap that a collector recorded (activity.gap). Both None: it gave no reason that is known here."""
    reason: Literal["idle", "locked", "offline", "restart", "unavailable", "clock"] | None
    cause: Literal["inactive", "failed"] | None


class Coverage(Contract):
    source: str
    kind: str
    # Of the whole stream, the first that applies. excluded: not one of capture.PAIRS, so nothing new is taken in, whatever is allowed.
    # not_allowed: the user does not let it in now. unknown: allowed, and nothing is held or stated. Whether it ever started is not known.
    # stated: nothing is held, but a collector stated what it read. recorded: something is held, which does not say that it is all there was.
    # What was deleted at its source is still held, with its files, until it is erased here. It is in no other field but `state` and the files
    state: Literal["excluded", "not_allowed", "unknown", "stated", "recorded"]
    collecting: bool | None                  # whether the user lets it in now. None: written on this Mac, not collected
    records: int                             # current items that are held and begin in the part that was asked for
    observed: list[Recorded]                 # when current items say something lasted, joined where those of one device touch. Without an end, or with none after
    # the beginning: only in `records`. So a gap of no length is counted there, and is not in `gaps`
    gaps: list[Gap]                          # the same for activity.gap, by reason. A time that is in both was recorded as both
    left_out: int                            # older ranges or gaps in this part that did not fit (SPANS)
    devices: list[str]                       # who delivered the current items. These four are about them only, in whatever part they begin
    # The newest capture time of their current versions, by the clock of the device. The same content read again later makes no version: that is
    # only noted in record_seen, and does not move this
    captured: datetime | None
    received: datetime | None
    latest_event: datetime | None
    scans: list[Scan]                        # empty: no collector stated anything
    files: int                               # what those items use, older versions included
    file_bytes: int


class Report(Contract):
    as_of: datetime
    items: list[Coverage]
    files: int                               # a file that several items use counts once
    file_bytes: int
    truncated: bool
    # Every source that a fact in it is about: of the items, of the pair that shows it was cut, and the one that was asked for by name,
    # which even an empty report says is there. withheld() asks about these. Never returned
    _sources: frozenset[str] = PrivateAttr()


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


# Which items and which files count, for this report and for the retention preview (retention.py): the pairs (p), the current version of every
# item of theirs (held), the items that begin in the part that was asked for (i), and each file once per pair (f). A question about them comes
# after it. Its arguments: the sources, the kinds, start, end. NULL is no bound. THEIRS: a record r that is of the pair p
THEIRS = "r.source_id = p.source AND r.kind = p.kind AND r.erased_by IS NULL"
SELECTED = (
    "WITH p(source, kind) AS (SELECT * FROM unnest(%s::text[], %s::text[])),"
    " part(span) AS (VALUES (tstzrange(%s::timestamptz, %s::timestamptz))),"
    # The current version is chosen before the time is looked at: an older one there does not count again.
    # lasted: from its beginning to its end, cut to the part. Empty outside of it, NULL without an end after the beginning
    " held AS MATERIALIZED (SELECT p.source, p.kind, v.ext_id, v.gone, v.t_event, v.reason, v.device_id, v.t_captured, v.t_received,"
    " CASE WHEN v.t_event_end > v.t_event THEN tstzrange(v.t_event, v.t_event_end) * part.span END AS lasted"
    " FROM part CROSS JOIN p CROSS JOIN LATERAL (SELECT DISTINCT ON (r.ext_id) r.ext_id, r.gone, r.t_event, r.t_event_end,"
    " r.device_id, r.t_captured, r.t_received,"
    f" CASE WHEN r.kind = '{capture.GAP}' THEN r.payload->>'reason' END AS reason"
    # A pre-upgrade copy may have been added after retirement. The file still counts toward storage.
    f" FROM records r WHERE {THEIRS} ORDER BY r.ext_id,"
    " (r.source_id = 'iphone:voice' AND r.kind = 'voice.memo' AND r.gone) DESC, r.t_captured DESC, r.seq DESC) v),"
    " i AS (SELECT held.source, held.kind, held.ext_id, held.gone FROM held CROSS JOIN part WHERE held.t_event <@ part.span),"
    f" f AS (SELECT DISTINCT p.source, p.kind, b.sha256, b.byte_size FROM i p JOIN records r ON {THEIRS} AND r.ext_id = p.ext_id"
    " JOIN record_blobs x ON x.record_seq = r.seq JOIN blobs b ON b.sha256 = x.sha256)")
# One statement, so one moment: a batch, with its bookmark and its files, is in every number of a report or in none. It does not hold the
# transaction to that moment, so a permission that is withdrawn afterwards is still seen. The row without a source is the whole report.
# kept: any version with content is held, also an older one of an item that was deleted at its source
_COUNTED = SELECTED + (
    " SELECT p.source, p.kind, s.cursor, coalesce(h.records, 0) AS records, d.spans, coalesce(d.n, 0) AS all_spans,"
    f" EXISTS (SELECT 1 FROM records r WHERE {THEIRS} AND NOT r.gone) AS kept,"
    " t.devices, t.captured, t.received, t.latest_event, coalesce(u.files, 0) AS files, coalesce(u.bytes, 0) AS bytes"
    " FROM p LEFT JOIN sources s ON s.source_id = p.source"
    " LEFT JOIN (SELECT source, kind, count(*) AS records FROM i WHERE NOT gone GROUP BY source, kind) h ON h.source = p.source AND h.kind = p.kind"
    " LEFT JOIN (SELECT source, kind, count(*) AS n,"
    " json_agg(json_build_array(lower(span), upper(span), reason, device_id) ORDER BY span, reason, device_id) FILTER (WHERE newest <= %s::int) AS spans"
    " FROM (SELECT source, kind, reason, device_id, span, row_number() OVER (PARTITION BY source, kind ORDER BY span DESC, reason, device_id) AS newest"
    " FROM (SELECT source, kind, reason, device_id, unnest(range_agg(lasted)) AS span FROM held WHERE NOT gone AND NOT isempty(lasted)"
    " GROUP BY source, kind, reason, device_id) joined) numbered GROUP BY source, kind) d ON d.source = p.source AND d.kind = p.kind"
    " LEFT JOIN (SELECT source, kind, count(*) AS files, sum(byte_size)::bigint AS bytes FROM f GROUP BY source, kind) u"
    " ON u.source = p.source AND u.kind = p.kind"
    " LEFT JOIN (SELECT source, kind, array_agg(DISTINCT device_id ORDER BY device_id) AS devices, max(t_captured) AS captured,"
    " max(t_received) AS received, max(t_event) AS latest_event FROM held WHERE NOT gone GROUP BY source, kind) t ON t.source = p.source AND t.kind = p.kind"
    " UNION ALL SELECT NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, count(*), coalesce(sum(byte_size), 0)::bigint"
    " FROM (SELECT DISTINCT sha256, byte_size FROM f) once")


def report(conn: Connection, pairs: list[tuple[str, str]], rules: authorization.Rules,
           start: datetime | None = None, end: datetime | None = None, named: str | None = None) -> Report:
    """The first PAIRS of these. The caller has checked each one, or took them from known(), and start is before end.
    named: the source that was asked for, if the caller refuses one that is not there and so tells by this report that it is."""
    pairs = list(dict.fromkeys(pairs))
    about, pairs = pairs[:PAIRS + 1], pairs[:PAIRS]
    counted = {(r["source"], r["kind"]): r for r in conn.execute(
        _COUNTED, ([s for s, _ in pairs], [k for _, k in pairs], start, end, SPANS))}
    whole = counted[None, None]
    told = Report(as_of=rules.at, items=[_item(counted[p], rules, start, end) for p in pairs], files=whole["files"], file_bytes=whole["bytes"],
                  truncated=len(about) > PAIRS)
    told._sources = frozenset({named, *(s for s, _ in about)} - {None})
    return told


def _item(r: dict, rules: authorization.Rules, start: datetime | None, end: datetime | None) -> Coverage:
    """One pair, from its row of _COUNTED."""
    source, kind = r["source"], r["kind"]
    collecting = None if ingest.local_only(source, kind) else not rules.storing([source])
    by_collector = [within(scan, start, end) for k, scan in scans(r["cursor"]) if k == kind]
    spans = [(*(datetime.fromisoformat(x).astimezone(timezone.utc) for x in (a, b)), why, who) for a, b, why, who in r.get("spans") or ()]
    gap = kind == capture.GAP
    return Coverage(
        source=source, kind=kind, collecting=collecting, scans=by_collector, records=r["records"],
        state="excluded" if (source, kind) not in capture.PAIRS else "not_allowed" if not collecting
        else "recorded" if r.get("kept") else "stated" if by_collector else "unknown",
        observed=[] if gap else [Recorded(start=a, end=b, device=who) for a, b, _, who in spans],
        gaps=[Gap(start=a, end=b, device=who, reason=why if why in CAUSES else None, cause=CAUSES.get(why)) for a, b, why, who in spans] if gap else [],
        left_out=(r.get("all_spans") or 0) - len(spans), devices=r.get("devices") or [], captured=r.get("captured"), received=r["received"],
        latest_event=r["latest_event"], files=r["files"], file_bytes=r["bytes"])


def withheld(conn: Connection, told: Report, rules: authorization.Rules, device_id: str, since: int) -> Literal["scope_denied", "erased"] | None:
    """Why nothing of a finished report may be handed to this device any more, or None if it may.

    The caller holds the ledger lock and loaded the rules under it: decisions and erasures are recorded under that lock, so none comes between
    this answer and the end of the transaction. An approval that ran out left no decision, so each source is asked about at the time it is now.
    since: erase.ledger_top() before anything was read. Every erasure leaves its own record, also one that took only the files of a record,
    so any such record after it counts."""
    if any(rules.refusal(s, authorization.ACCESS, device_id) for s in told._sources):
        return "scope_denied"
    if conn.execute("SELECT 1 FROM public.records WHERE kind = %s AND seq > %s LIMIT 1", (ingest.ERASE, since)).fetchone():
        return "erased"
    return None
