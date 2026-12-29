"""Bounded, local-only views over the existing ledger, search projections, calendar and blob store."""
from __future__ import annotations

from base64 import b64encode
from datetime import datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, FiniteFloat, field_validator

from . import authorization, coverage, erase, ingest, operations, query
from .blobstore import blob_key
from .client import storable
from .contracts import Conflict, Contract
from .observed import Kind
from .tool_schema import Tool
from .projections import errand
from .time_values import TIME_ERRORS, zone

Key = Annotated[str, Field(min_length=1, max_length=512)]
Row = TypeVar("Row")


class Source(Contract):
    source: Key
    kind: Key


class Stream(Source):
    watermark: int
    received: datetime | None
    latest_event: datetime | None


class Paging(Contract):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, description="Reuse next with the same filters and credential.")


class Window(Source, Paging):
    """ISO-8601, inclusive start and exclusive end. No offset means UTC."""
    start: str | None = None
    end: str | None = None


class Timeline(Window):
    newest_first: bool = True


class FullText(Contract):
    text: str = Field(min_length=1, max_length=4096)
    expand: bool = Field(default=False, description="Use the installed synonym index.")


class Near(Contract):
    """An already computed query vector. See sync.status for space and dimensions."""
    space: Key
    vector: list[FiniteFloat] = Field(min_length=1, max_length=16000)


class Search(Window):
    query: FullText | Near


class Calendar(Window):
    """Intervals overlapping the window. zone determines the local date for all-day events."""
    kind: Literal["calendar.event"] = "calendar.event"
    identifier: Key | None = None
    zone: str = "UTC"


class Reference(Source):
    seq: int = Field(gt=0, description="Exact live version from records.list, records.search or calendar.events.")


class Chunk(Reference):
    sha256: str = Field(min_length=64, max_length=64, description="Digest from this version's blobs.")
    offset: int = Field(default=0, ge=0)
    size: int = Field(default=65536, gt=0, le=262144)


class Items(Contract, Generic[Row]):
    items: list[Row]
    next: str | None


class Page(Items[Row], Generic[Row]):
    stream: Stream
    indexed_through: int | None


class Record(Reference):
    ext_id: str
    t_event: datetime
    t_event_end: datetime | None
    tz_offset_min: int | None
    t_captured: datetime
    t_received: datetime
    payload: dict


class Attachment(Contract):
    sha256: str
    role: str
    name: str | None
    mime: str | None
    byte_size: int


class Detail(Record):
    blobs: list[Attachment]


class Hit(Reference):
    ext_id: str
    title: str | None
    t_event: datetime
    snippet: str
    score: float
    matched: list[str]
    start_day: str | None = None
    end_day: str | None = None


class Event(Contract):
    event_id: int
    type: str
    t_start: datetime | None
    t_end: datetime | None
    title: str | None
    identifiers: list[str]
    data: dict
    source: str
    record_seq: int
    extractor: str
    extractor_version: int


class Bytes(Reference):
    sha256: str
    total: int
    offset: int
    base64: str
    next_offset: int | None


class Index(Contract):
    name: str
    cursor_seq: int
    updated_at: datetime | None
    failed: int


class Sync(Contract):
    stream: Stream
    indexes: list[Index]
    space: str | None
    dimensions: int | None


class Pair(Source):
    """A source and a kind by their exact names."""
    kind: Kind          # as the ledger takes it, so without a colon: the target() of a pair is that of no other


class Covered(Contract):
    """Name the pairs, or leave streams out for every pair this grant may see.
    start and end are event times: ISO-8601, inclusive start and exclusive end. No offset means UTC."""
    streams: list[Pair] | None = Field(default=None, min_length=1, max_length=coverage.PAIRS)
    start: str | None = None
    end: str | None = None

    @field_validator("streams")
    @classmethod
    def as_named(cls, streams):
        """A name the ledger cannot hold is nobody's. It is refused as it is, never cleaned into another one."""
        names = [s.source for s in streams or ()]
        if storable(names) != names:
            raise ValueError("a source cannot be stored")
        return streams


class Step(Contract):
    step: str
    done: bool
    tries: int
    tried_at: datetime


class Job(Reference):
    steps: list[Step]


def target(source, kind):
    return f"records:{kind}:{source}"


def _allowed(source, kind):
    # These have their own provenance, redaction or account boundaries.
    return (not ingest.local_only(source, kind) and source != errand.SOURCE and kind != "email"
            and not kind.startswith("errand."))


def _permitted(call, source, kind):
    """The answer is the same whether or not there is such a source."""
    if not _allowed(source, kind):
        raise Conflict("scope_denied", retryable=False)
    call.require(target(source, kind))
    if authorization.load(call.conn).refusal(source, authorization.ACCESS, call.device_id):
        raise Conflict("scope_denied", retryable=False)


def _stream(call, req):
    _permitted(call, req.source, req.kind)
    row = call.conn.execute(
        "SELECT max(greatest(seq,erased_by,image_erased_by)) AS watermark,"
        " max(t_received) FILTER (WHERE NOT gone) AS received, max(t_event) FILTER (WHERE NOT gone) AS latest_event"
        " FROM records WHERE source_id=%s AND kind=%s", (req.source, req.kind)).fetchone()
    if row["watermark"] is None:
        raise Conflict("unknown_source")
    return Stream(source=req.source, kind=req.kind, **row)


def _offset(call, req, stamp):
    prior = operations.page_position(call, req)
    if prior and prior[0] != stamp:
        raise Conflict("stale_cursor")
    return prior[1] if prior else 0


def _deliver(call, req, stamp, start, rows):
    cursor = None
    if len(rows) > req.limit:
        cursor = operations.save_page(call, req, stamp, start + req.limit)
    return dict(items=rows[:req.limit], next=cursor)


def _sources(call, req):
    rows = call.conn.execute(
        "SELECT source_id AS source, kind, max(greatest(seq,erased_by,image_erased_by)) AS watermark,"
        " max(t_received) FILTER (WHERE NOT gone) AS received, max(t_event) FILTER (WHERE NOT gone) AS latest_event"
        " FROM records GROUP BY source_id,kind HAVING bool_or(NOT gone) ORDER BY source_id,kind")
    visible = [r for r in rows if _allowed(r["source"], r["kind"]) and
               (call.targets is None or target(r["source"], r["kind"]) in call.targets)]
    stamp = int(operations.digest([(r["source"], r["kind"], r["watermark"]) for r in visible])[:15], 16)
    start = _offset(call, req, stamp)
    return Items[Stream](**_deliver(call, req, stamp, start, visible[start:]))


def _sync(call, req):
    stream = _stream(call, req)
    rows = call.conn.execute(
        "SELECT p.name,p.cursor_seq,p.updated_at,count(e.record_seq) FILTER (WHERE r.seq IS NOT NULL) AS failed"
        " FROM projections p LEFT JOIN projection_errors e ON e.name=p.name"
        " LEFT JOIN records r ON r.seq=e.record_seq AND r.source_id=%s AND r.kind=%s AND NOT r.gone"
        " WHERE p.name=ANY(%s) GROUP BY p.name ORDER BY p.name",
        (req.source, req.kind, ["search", "vectors", "events_calendar"])).fetchall()
    vector = call.conn.execute("SELECT split_part(fingerprint,'|',1) AS space FROM projections WHERE name='vectors'").fetchone()
    return Sync(stream=stream, indexes=rows, space=vector and vector["space"] or None,
                dimensions=query._chunks_dim(call.conn) if vector else None)


def _interval(req):
    try:
        start, end = query.parse_time(req.start), query.parse_time(req.end)
    except (ValueError, OverflowError, OSError):
        raise Conflict("invalid_time") from None
    if start and end and end <= start:
        raise Conflict("invalid_interval")
    return start, end


def _coverage(call, req):
    start, end = _interval(req)
    if req.streams is None:
        pairs = [(s, k) for s, k in coverage.known(call.conn)
                 if _allowed(s, k) and (call.targets is None or target(s, k) in call.targets)]
    else:
        pairs = list(dict.fromkeys((s.source, s.kind) for s in req.streams))
        for pair in pairs:
            _permitted(call, *pair)
    return coverage.report(call.conn, pairs, authorization.load(call.conn), start, end)


def _search(conn, request, **filters):
    if isinstance(request, FullText):
        if not request.text.strip():
            raise Conflict("empty_query")
        return query.search(conn, None, request.text, expand=request.expand, mode="keyword", **filters)["results"]
    if not any(request.vector) or any(abs(value) > 3.4e38 for value in request.vector):
        raise Conflict("invalid_vector")
    found = query.search(conn, None, "", expand=False, mode="vector",
                         vector_input=(request.space, request.vector), **filters)
    if found["vector"]["status"] != "ok":
        raise Conflict("vector_unavailable", status=found["vector"]["status"])
    return found["results"]


def _page(call, req):
    start, end = _interval(req)
    conn, stream = call.conn, _stream(call, req)
    index, result = None, Record
    if isinstance(req, Search):
        index, result = ("vectors" if isinstance(req.query, Near) else "search"), Hit
    elif isinstance(req, Calendar):
        index, result = "events_calendar", Event
    projected = conn.execute("SELECT cursor_seq FROM projections WHERE name=%s", (index,)).fetchone() if index else None
    cursor = projected["cursor_seq"] if projected else None
    stamp = int(operations.digest([stream.watermark, min(cursor or 0, stream.watermark)])[:15], 16)
    offset = _offset(call, req, stamp)
    filters = dict(source=req.source, t_from=start, t_to=end)
    if isinstance(req, Calendar):
        rows = query.list_events(conn, **filters, limit=req.limit + 1, offset=offset, type_="calendar",
                                 identifier=req.identifier, tz=zone(req.zone))
    elif isinstance(req, Search):
        rows = _search(conn, req.query, **filters, kinds=[req.kind], limit=offset + req.limit + 1)[offset:]
    else:
        rows = query.list_records(conn, **filters, limit=req.limit + 1, offset=offset, kinds=[req.kind],
                                  newest_first=req.newest_first)
    if index and rows:
        seqs = {r.get("record_seq", r.get("seq")) for r in rows}
        current = conn.execute(
            "SELECT seq FROM records r WHERE seq=ANY(%s) AND source_id=%s AND kind=%s AND NOT gone"
            " AND NOT EXISTS (SELECT FROM records n WHERE n.source_id=r.source_id AND n.kind=r.kind"
            " AND n.ext_id=r.ext_id AND n.erased_by IS NULL AND (n.t_captured,n.seq)>(r.t_captured,r.seq))",
            (list(seqs), req.source, req.kind)).fetchall()
        if {r["seq"] for r in current} != seqs:
            raise Conflict("stale_index", indexed_through=cursor)
    return Page[result](stream=stream, indexed_through=cursor, **_deliver(call, req, stamp, offset, rows))


def _record(call, req):
    _stream(call, req)
    if not call.conn.execute("SELECT 1 FROM records WHERE source_id=%s AND kind=%s AND seq=%s AND NOT gone",
                             (req.source, req.kind, req.seq)).fetchone():
        raise Conflict("not_found")
    row = query.get_record(call.conn, req.seq)
    if not row or row["gone"] or not row["is_current"]:
        raise Conflict("stale")
    return Detail(**{k: row[k] for k in Detail.model_fields})


def _jobs(call, req):
    _record(call, req)
    steps = call.conn.execute("SELECT step,done,tries,tried_at FROM job_steps WHERE record_seq=%s ORDER BY step",
                              (req.seq,)).fetchall()
    return Job(**req.model_dump(), steps=steps)


def _file(call, req, store):
    record = _record(call, req)
    match = next((b for b in record.blobs if b.sha256 == req.sha256), None)
    if not match:
        raise Conflict("not_found")
    if req.offset > match.byte_size:
        raise Conflict("invalid_offset", total=match.byte_size)
    try:
        data = store.read_range(blob_key(match.sha256), req.offset, req.size)
    except OSError:
        raise Conflict("file_unavailable") from None
    if len(data) != min(req.size, match.byte_size - req.offset):
        raise Conflict("file_unavailable")
    end = req.offset + len(data)
    return Bytes(source=req.source, kind=req.kind, seq=req.seq, sha256=req.sha256, total=match.byte_size,
                 offset=req.offset, base64=b64encode(data).decode(), next_offset=end if end < match.byte_size else None)


def _lock(call):
    call.conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))


def _local(read):
    def protected(call, req):
        since = erase.ledger_top(call.conn)
        before = authorization.as_reader(call.conn, call.device_id)
        value = read(call, req)
        _lock(call)
        call.check()
        # Permissions change under the ledger lock. One changed during this read may have withdrawn what it is about to return.
        rules = authorization.load(call.conn)
        if rules.decisions != before.decisions:
            raise Conflict("scope_denied", retryable=False)
        if isinstance(value, coverage.Report):
            ended = coverage.withheld(call.conn, value, rules, call.device_id, since)
        else:
            ended = "erased" if erase.wiped(call.conn, since) else None
        if ended:
            raise Conflict(ended, retryable=False)
        # A tombstone or image erasure during filesystem I/O can invalidate the file
        # without erasing the record. Check the exact live version and attachment link.
        if isinstance(req, Chunk):
            if not any(b.sha256 == value.sha256 and b.byte_size == value.total for b in _record(call, req).blobs):
                raise Conflict("stale")
        elif erase.ledger_top(call.conn) != since:
            if isinstance(req, Reference):
                _record(call, req)
            elif isinstance(value, (Page, Sync)) and _stream(call, req) != value.stream:
                raise Conflict("stale")
        call.protect()
        if call.context:
            call.delivered(observed(value))
        return value
    return protected


def observed(value) -> set[int]:
    """Only records in the returned page or exact-version result, never a stream watermark."""
    if isinstance(value, Page):
        return {item.record_seq if isinstance(item, Event) else item.seq for item in value.items}
    if isinstance(value, Reference):
        return {value.seq}
    return set()


def tools(blobs):
    scope = {"unknown_source": "Select a source and kind from records.sources.", "erased": "Request a fresh view."}
    stale = {**scope, "not_found": "Read the current record and attachment list.", "stale": "Request the new version."}
    page = {"invalid_cursor": "Use next with unchanged scope and selection.", "stale_cursor": "Restart this selection."}
    interval = {"invalid_time": "Use ISO-8601 timestamps.", "invalid_interval": "end must follow start."}
    window = {**scope, **page, **interval, "stale_index": "The index is behind the ledger. Inspect sync.status and retry after projection."}
    return [
        Tool("records.sources", "List authorized source/kind pairs. Separate adapters serve mail and secretary data.",
             Paging, Items[Stream], _local(_sources), resource="records", errors=page, evidence=("items",)),
        Tool("records.list", "Current record versions in the explicit interval, in event time order.",
             Timeline, Page[Record], _local(_page), resource="records", errors=window, evidence=("items", "stream")),
        Tool("records.search", "Full-text or supplied-vector search. Use records.read for complete records.",
             Search, Page[Hit], _local(_page), resource="records", evidence=("items", "indexed_through", "stream"),
             errors={**window, "empty_query": "Specify nonblank text.", "invalid_vector": "Supply a nonzero vector.",
                     "vector_unavailable": "Use the indexed space and dimensions from sync.status."}),
        Tool("records.read", "Read one exact current version and its file references.",
             Reference, Detail, _local(_record), resource="records", errors=stale, evidence=("seq", "blobs")),
        Tool("files.read", "Read a bounded byte range attached to the specified current record. Continue at next_offset.",
             Chunk, Bytes, _local(lambda c, a: _file(c, a, blobs)), resource="files", evidence=("seq", "sha256", "offset"),
             errors={**stale, "file_unavailable": "Restore the local blob store.", "invalid_offset": "Check byte_size."}),
        Tool("calendar.events", "Read overlapping local calendar events, including all-day events. No calendar write access.",
             Calendar, Page[Event], _local(_page), resource="calendar", errors={**window, **TIME_ERRORS},
             evidence=("items", "indexed_through", "stream")),
        Tool("sync.status", "Source freshness and projection checkpoints. A missing index has not been built.",
             Source, Sync, _local(_sync), resource="sync", errors=scope, evidence=("stream", "indexes")),
        Tool("sync.coverage", "What the collectors read, what is missing and what is held, per source and kind. Null and an empty"
             " scans list mean unknown. A time is covered only if every scan lists it in observed. A lost_items number is what the collector stated, not proof."
             " start and end cut observed and gaps, and select the items that records, files and file_bytes count. All else is not about that time.",
             Covered, coverage.Report, _local(_coverage), resource="sync", errors=interval, evidence=("items", "as_of")),
        Tool("jobs.status", "Inspect recorded steps of a current ledger version. Empty means no retained step, not completion.",
             Reference, Job, _local(_jobs), resource="jobs", errors=stale, evidence=("seq", "steps")),
    ]
