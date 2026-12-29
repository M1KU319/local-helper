"""What keeping the archive costs, and what a shorter retention would leave out: a preview that changes nothing (docs/retention.md).

  local-helper retention --device dev_example [--source S] [--kind K] [--from T] [--to T] [--keep-since T]

It tells what one device may read (authorization.as_reader) and nothing about the rest, not even that there is a rest. What is held and which
file counts once is decided in coverage.py alone: this module adds what a file takes on disk, who refers to it, and what else is stored.
Whatever depends on something the device may not read is unknown for everybody, or an upper bound for everybody. It never says which it was.

Nothing is removed, planned or recommended here. Erasing is erase.py, on the user's own command.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Literal

from psycopg import Connection
from psycopg_pool import ConnectionPool

from . import authorization, coverage, erase, ingest
from .blobstore import BlobStore, NotAFile, blob_key
from .config import Settings
from .contracts import Contract

Pair = tuple[str, str]                                   # source, kind
GroupName = Literal["screen", "tool", "other"]
FREQUENT: frozenset[GroupName] = frozenset({"screen", "tool"})
TOOL = ("errand.step", "errand.page")                    # one per action of ./do, and the page it saw
# The item is the file with the role `original`, and its entry only describes it: docs/protocol.md section 4 gives these a file without a condition
FILE_ONLY = ("email", "photo", "screen.video", "screenshot", "voice.memo")
UNREADABLE = ("not_enabled", "no_access", "failed")
# The derived tables with a scoped view and a source (sql/036). What models wrote is only visible while a model may analyze the source.
DERIVED = ("events", "name_texts", "screen_frame_video", "screen_segments", "search_docs", "ts_points")
BY_MODEL = ("chunks", "screen_descriptions", "screen_summaries", "voice_transcripts")

NOTES = [      # the same words in every preview: none of them says that something was left out of this one
    "Nothing was changed. Every original stays unless the user erases it.",
    "A file counts once in each number, whatever uses it. Pairs and groups can share files, so their numbers do not add up.",
    "A file is looked up by its name, type and length, and not read. One whose content changed at the same length counts as there. A backup checks the content.",
    "stored is what the file system allocated. Blocks it shares with copies or snapshots are not recognized.",
    "A sealed batch is one compressed file and can hold lines of several sources, so its size is not told. lines is their text before compression.",
    "derived is about the whole sources, whatever kind or time was asked for. Indexes, free space and the cache of vectors are not in it.",
    "What a scenario leaves out is an upper bound. A file stays while anything uses it, also something this device may not read.",
    "again is what the collectors stated about the streams of this source and this kind, not about other kinds or the whole source. Whether the source still has one item, version or file is unknown, so no number says what could be fetched again.",
]
CHANGED = "a permission or a record changed during the preview, so nothing is told: run it again"


# ───────────── What is told ─────────────

class Size(Contract):
    bytes: int | None                        # None only if unknown
    basis: Literal["measured", "estimated", "unknown"]


class Files(Contract):
    files: int
    recorded_bytes: int                      # their length, as the ledger has it
    stored: Size                             # allocated for those that are there
    sparse: int                              # of these, with less allocated than their length
    lacking: int                             # not there, no regular file of the store, or of another length. Not in stored


class Originals(Contract):
    """Current items by what is held of their current version. Says nothing about whether the source can give it again, or about the content of a file.
    The original is the entry, for FILE_ONLY the file. An entry that never named that file has no original either."""
    present: int = 0                         # the original, and every file the entry names
    partial: int = 0                         # the original, but not all of these files, or its image was erased
    derived_only: int = 0                    # no original. Text of this item that this device may read is in the index
    missing: int = 0                         # no original, and no such text


class Again(Contract):
    """How far back the source goes for this kind, from the collectors' statements only (docs/collector-contract.md section 6). They are about streams
    and times: here the streams that state this source and this kind. None is about one item, version or file, so nothing is concluded for these."""
    state: Literal["stated", "not_now", "unknown"]
    since: datetime | None                   # stated: the oldest event time that each of these streams says it reaches
    stated_at: datetime | None               # when the oldest of these statements was made
    fidelity: Literal["full", "partial"] | None
    # True: one of them states a lost gap in this part of the time, or a number of lost items. None: at most a loss of which no number holds, not even 1
    # (coverage.Scan.lost_items). False: none is stated, which proves nothing
    loss_stated: bool | None


class Usage(Contract):
    source: str
    kind: str
    group: GroupName
    references: int                          # links from records to files, older versions included
    referenced_bytes: int                    # a file counts again with every link
    batches: int                             # sealed batches that brought these versions
    lines: Size
    originals: Originals
    again: Again


class Group(Files):
    name: Literal["screen", "tool", "other", "all"]
    records: int
    references: int
    referenced_bytes: int
    lines: Size


class Batches(Contract):
    batches: int
    lines: Size
    stored: Size


class Derived(Contract):
    name: str
    rows: int | None                         # None: not all of these sources may be analyzed, so what models wrote is not told
    content: Size


class Scenario(Contract):
    name: Literal["keep_everything", "screen_and_tool_since", "everything_since"]
    since: datetime | None
    older_records: int                       # current items before it, of the groups it is about. Without those deleted at the source
    left_out: Files                          # files that only items before it use, in any version, as far as this device may read


class Preview(Contract):
    coverage: coverage.Report                # the same report as GET /v1/coverage
    usage: list[Usage]
    groups: list[Group]
    batches: Batches
    derived: list[Derived]
    scenarios: list[Scenario]
    notes: list[str]


# ───────────── The questions ─────────────

# Each one asks about p, i and f of coverage.SELECTED, so the same items and files count as in the coverage report.
# elsewhere: a record that this transaction sees and that was not asked for uses the file, too
_USES = coverage.SELECTED + (
    " SELECT f.source, f.kind, f.sha256, f.byte_size, count(*) FILTER (WHERE i.source = f.source AND i.kind = f.kind) AS refs,"
    " bool_or(i.source IS NULL) AS elsewhere FROM f JOIN record_blobs x ON x.sha256 = f.sha256"
    " JOIN records r ON r.seq = x.record_seq AND r.erased_by IS NULL"
    " LEFT JOIN i ON i.source = r.source_id AND i.kind = r.kind AND i.ext_id = r.ext_id"
    " GROUP BY f.source, f.kind, f.sha256, f.byte_size")
# The row without a source is all of them: one batch can bring several pairs
_LINES = coverage.SELECTED + (
    " SELECT p.source, p.kind, count(DISTINCT r.batch_sha256) AS batches, coalesce(sum(octet_length(r.payload::text)), 0)::bigint AS bytes"
    f" FROM i p JOIN records r ON {coverage.THEIRS} AND r.ext_id = p.ext_id GROUP BY GROUPING SETS ((p.source, p.kind), ())")
# original: that file is named and there. lacks: a file that is named is not there, or the image was erased
_ORIGINALS = coverage.SELECTED + (
    " SELECT s.source, s.kind, s.state, count(*) AS n FROM (SELECT p.source, p.kind, CASE"
    " WHEN c.original OR NOT p.kind = ANY(%s::text[]) THEN CASE WHEN c.lacks THEN 'partial' ELSE 'present' END"
    " WHEN EXISTS (SELECT 1 FROM search_docs d WHERE d.record_seq = v.seq) THEN 'derived_only' ELSE 'missing' END AS state"
    f" FROM i p CROSS JOIN LATERAL (SELECT r.seq, r.image_erased_by FROM records r WHERE {coverage.THEIRS} AND r.ext_id = p.ext_id"
    " ORDER BY r.t_captured DESC, r.seq DESC LIMIT 1) v"
    " CROSS JOIN LATERAL (SELECT v.image_erased_by IS NOT NULL OR coalesce(bool_or(x.sha256 = ANY(%s::text[])), false) AS lacks,"
    " coalesce(bool_or(x.role = 'original' AND NOT x.sha256 = ANY(%s::text[])), false) AS original FROM record_blobs x WHERE x.record_seq = v.seq) c"
    " WHERE NOT p.gone) s GROUP BY s.source, s.kind, s.state")
_ROWS = " UNION ALL ".join(f"SELECT '{t}' AS name, count(*) AS rows, coalesce(sum(pg_column_size(x)), 0)::bigint AS bytes FROM {t} x WHERE x.source_id = ANY(%s::text[])"
                           for t in (*DERIVED, *BY_MODEL))


def group(kind: str) -> GroupName:
    return "screen" if kind.startswith("screen.") else "tool" if kind in TOOL else "other"


def again(item: coverage.Coverage) -> Again:
    """From the streams of this pair alone (coverage.report). One that does not say how far back leaves it unknown: which stream an item came from is not known."""
    scans = item.scans
    grades = {s.fidelity for s in scans}
    lost = any(s.lost_items or any(g.state == "lost" for g in s.gaps or ()) for s in scans)
    known = dict(stated_at=min((s.tried_at for s in scans if s.tried_at), default=None),
                 fidelity="partial" if "partial" in grades else "full" if grades == {"full"} else None,
                 loss_stated=lost or (None if any(s.lost_items is None for s in scans) else False))
    if item.collecting is False or any(s.stopped or s.result in UNREADABLE for s in scans):
        return Again(state="not_now", since=None, **known)
    if scans and all(s.result and s.reach for s in scans):
        return Again(state="stated", since=max(s.reach for s in scans), **known)
    return Again(state="unknown", since=None, **known)


class _Disk:
    """Each file looked at once. A store that cannot be read raises: its files are not missing."""

    def __init__(self, store: BlobStore, sizes: dict[str, int]):
        self.sizes = sizes
        self.held = {}
        for sha, size in sizes.items():
            with suppress(NotAFile):         # what is in its place is not the file
                if (st := store.stat(blob_key(sha))) is not None and st.st_size == size:
                    self.held[sha] = st

    def of(self, shas: Iterable[str]) -> dict:
        shas = set(shas)
        held = [(st.st_blocks * 512, st.st_size) for sha in shas if (st := self.held.get(sha))]      # st_blocks is in units of 512 bytes, whatever the file system
        return dict(files=len(shas), recorded_bytes=sum(self.sizes[sha] for sha in shas), stored=Size(bytes=sum(a for a, _ in held), basis="measured"),
                    sparse=sum(a < size for a, size in held), lacking=len(shas) - len(held))


def _uses(conn: Connection, pairs: Sequence[Pair], start: datetime | None, end: datetime | None) -> list[dict]:
    return conn.execute(_USES, (*_named(pairs), start, end)).fetchall()


def _named(pairs: Sequence[Pair]) -> tuple[list[str], list[str]]:
    return [s for s, _ in pairs], [k for _, k in pairs]


def _pair(row: dict) -> Pair:
    return row["source"], row["kind"]


def _guess(n: int) -> Size:
    return Size(bytes=n, basis="estimated")


UNKNOWN = Size(bytes=None, basis="unknown")


# ───────────── The preview ─────────────

def preview(conn: Connection, store: BlobStore, pairs: list[Pair], rules: authorization.Rules, start: datetime | None = None,
            end: datetime | None = None, named: str | None = None, keep: Iterable[datetime] = ()) -> Preview:
    """conn is scoped, and stays at one moment (run): the numbers come from several questions. pairs, start, end, named: as for coverage.report."""
    told = coverage.report(conn, pairs, rules, start, end, named)
    pairs = [(c.source, c.kind) for c in told.items]
    selected = *_named(pairs), start, end
    uses = _uses(conn, pairs, start, end)
    disk = _Disk(store, {u["sha256"]: u["byte_size"] for u in uses})
    lines = {_pair(r): r for r in conn.execute(_LINES, selected)}
    lacking = sorted(disk.sizes.keys() - disk.held.keys())
    originals: dict[Pair, dict[str, int]] = {}
    for r in conn.execute(_ORIGINALS, (*selected, list(FILE_ONLY), lacking, lacking)):
        originals.setdefault(_pair(r), {})[r["state"]] = r["n"]
    refs, referenced = Counter(), Counter()
    for u in uses:
        refs[_pair(u)] += u["refs"]
        referenced[_pair(u)] += u["refs"] * u["byte_size"]
    records, size = {(c.source, c.kind): c.records for c in told.items}, lambda p: lines[p]["bytes"] if p in lines else 0
    usage = [Usage(source=c.source, kind=c.kind, group=group(c.kind), references=refs[p], referenced_bytes=referenced[p],
                   batches=lines[p]["batches"] if p in lines else 0, lines=_guess(size(p)), originals=Originals(**originals.get(p, {})), again=again(c))
             for c, p in zip(told.items, pairs, strict=True)]

    def grouped(name: str) -> Group:
        mine = {p for p in pairs if name in ("all", group(p[1]))}
        return Group(name=name, records=sum(records[p] for p in mine), references=sum(refs[p] for p in mine), referenced_bytes=sum(referenced[p] for p in mine),
                     lines=_guess(sum(map(size, mine))), **disk.of(u["sha256"] for u in uses if _pair(u) in mine))

    sources = sorted({s for s, _ in pairs})
    analyzed = all(map(rules.analyzed, sources))
    rows = conn.execute(_ROWS, [sources] * len((*DERIVED, *BY_MODEL))).fetchall()
    return Preview(coverage=told, usage=usage, groups=[grouped(n) for n in ("screen", "tool", "other", "all")],
                   batches=Batches(batches=lines[None, None]["batches"], lines=_guess(lines[None, None]["bytes"]), stored=UNKNOWN),
                   derived=[Derived(name=r["name"], rows=r["rows"], content=_guess(r["bytes"])) if analyzed or r["name"] in DERIVED
                            else Derived(name=r["name"], rows=None, content=UNKNOWN) for r in rows],
                   scenarios=[Scenario(name="keep_everything", since=None, older_records=0, left_out=Files(**disk.of(()))),
                              *(s for t in sorted(set(keep)) for s in _since(conn, disk, pairs, uses, rules, start, end, t))], notes=NOTES)


def _since(conn: Connection, disk: _Disk, pairs: list[Pair], uses: list[dict], rules: authorization.Rules,
           start: datetime | None, end: datetime | None, since: datetime) -> Iterable[Scenario]:
    """If only what happened from then on were kept: of the screen and the tools, and of everything that was asked for."""
    cut = max(since, start or since)
    cut = min(cut, end or cut)
    older = {(c.source, c.kind): c.records for c in coverage.report(conn, pairs, rules, start, cut).items}
    newer = _uses(conn, pairs, cut, end)
    for name, groups in (("screen_and_tool_since", FREQUENT), ("everything_since", {*FREQUENT, "other"})):
        mine = {p for p in pairs if group(p[1]) in groups}
        stays = {u["sha256"] for u in uses if u["elsewhere"] or _pair(u) not in mine} | {u["sha256"] for u in newer if _pair(u) in mine}
        yield Scenario(name=name, since=since, older_records=sum(older[p] for p in mine), left_out=Files(**disk.of(disk.sizes.keys() - stays)))


def _standing(rules: authorization.Rules, device_id: str, readable: list[str], collected: list[str]) -> tuple[list, list]:
    """What the decisions come to at that time, as far as a preview rests on them. An approval that runs out changes this without a new decision.
    readable: every source the transaction saw. One that was not asked for can keep a file, or be part of a summary that was counted (sql/036).
    collected: the sources that the preview says are collected or not, and may give something again or not."""
    return ([(rules.refusal(s, authorization.ACCESS, device_id) is None, rules.analyzed(s)) for s in readable], [not rules.storing([s]) for s in collected])


def _device(conn: Connection, device_id: str, *, lock: bool = False) -> None:
    """lock: it cannot be revoked until this transaction ends. A revocation that is under way is waited for first."""
    if not conn.execute("SELECT 1 FROM devices WHERE device_id = %s AND revoked_at IS NULL" + (" FOR SHARE" if lock else ""), (device_id,)).fetchone():
        raise ValueError("there is no such device, or it was revoked")


def run(pool: ConnectionPool, store: BlobStore, device_id: str, source: str | None = None, kinds: list[str] | None = None,
        start: datetime | None = None, end: datetime | None = None, keep: Iterable[datetime] = ()) -> Preview:
    """What this device may be told now. ValueError: why not, without a word about what was found."""
    with pool.connection() as conn:
        # One moment for all questions, and PostgreSQL refuses every write. A permission that ends meanwhile is not seen here, so it is asked for below
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _device(conn, device_id)
        since = erase.ledger_top(conn)
        before = authorization.as_reader(conn, device_id)
        readable = [r["source_id"] for r in conn.execute("SELECT source_id FROM sources")]
        if source is not None and source not in readable:
            raise ValueError("there is no such source, or this device may not read it")
        pairs = [(s, k) for s, k in coverage.known(conn) if (source is None or s == source) and (not kinds or k in kinds)]
        out = preview(conn, store, pairs, before, start, end, source, keep)
    # The final decision. What it rests on stays as it is until this transaction ends: decisions and erasures are recorded under the ledger lock,
    # a revocation changes the row of the device. The clock is read after both, so an approval that ran out while this waited is seen
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
        _device(conn, device_id, lock=True)
        rules = authorization.load(conn)
        rests_on = device_id, readable, [c.source for c in out.coverage.items if c.collecting is not None]
        if _standing(rules, *rests_on) != _standing(before, *rests_on) or coverage.withheld(conn, out.coverage, rules, device_id, since):
            raise ValueError(CHANGED)
    return out


def cli(args, s: Settings, pool: ConnectionPool) -> str:
    """local-helper retention … (cli.py parsed the arguments). The preview as JSON."""
    start, end = (None if t is None else erase.local_time(t) for t in (args.t_from, args.t_to))
    if start and end and end <= start:
        raise ValueError("--to has to be after --from")
    try:
        return run(pool, BlobStore(s.blob_dir, create=False), args.device, args.source, args.kind, start, end, map(erase.local_time, args.keep_since)).model_dump_json(indent=2)
    except OSError as e:
        raise ValueError(f"the file store is not there or could not be read (LOCAL_HELPER_BLOB_DIR, {type(e).__name__}): nothing was measured") from None
