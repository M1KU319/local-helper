"""Three live activities: collect, retain and access. Each needs its own grant.
Historical analysis/disclosure decisions are only consulted to protect older data and may be denied or revoked.
Explicit denial always wins. A narrower withdrawal or expiry never falls back to a wider grant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime

from psycopg import Connection, pq
from psycopg.errors import CheckViolation

COLLECT, RETAIN, ANALYZE, ACCESS, DISCLOSE = ACTIVITIES = ("collect", "retain", "analyze", "access", "disclose")
ALLOW, DENY, REVOKE = EFFECTS = ("allow", "deny", "revoke")
HERE, ANY, UNDECLARED = "this-machine", "*", "undeclared:"
NAMES = f"a source is a source_id or {ANY}, a destination is {HERE}, lan:<name> or external:<host>"      # checked by the tables, sql/036


@dataclass(frozen=True)
class Refusal:
    """One reason a request was refused. reason: not_authorized, denied, expired, revoked or undeclared_destination."""

    source: str
    activity: str
    party: str
    reason: str


class NotAuthorized(Exception):
    """The user's decisions do not allow this. Nothing was stored, returned or sent."""

    def __init__(self, refusals: Iterable[Refusal]):
        self.refusals = list(refusals)
        super().__init__("not authorized: " + ", ".join(f"{r.source} {r.activity} {r.party} ({r.reason})" for r in self.refusals))

    def body(self) -> dict:
        return {"error": "not_authorized", "denied": [asdict(r) for r in self.refusals]}


@dataclass(frozen=True)
class Rules:
    """The decisions in force at one moment."""

    at: datetime
    decisions: Mapping[tuple[str, str, str], tuple[str, datetime | None]]      # (source, activity, party) -> (effect, expires)

    def refusal(self, source: str, activity: str, party: str) -> Refusal | None:
        """Why this is not allowed, or None if it is."""
        found = [d for key in ((source, party), (source, ANY), (ANY, party), (ANY, ANY)) if (d := self.decisions.get((key[0], activity, key[1])))]
        if any(effect == DENY for effect, _ in found):
            reason = "denied"
        elif party.startswith(UNDECLARED):
            reason = "undeclared_destination"
        elif not found:
            reason = "not_authorized"
        elif found[0][0] == REVOKE:
            reason = "revoked"
        elif found[0][1] is not None and found[0][1] <= self.at:
            reason = "expired"
        else:
            return None
        return Refusal(source, activity, party, reason)

    def storing(self, sources: Iterable[str]) -> list[Refusal]:
        """Why data from these sources may not be taken in. This archive has nowhere to put data it may not keep, so both are needed."""
        return [r for s in sorted(set(sources)) for a in (COLLECT, RETAIN) if (r := self.refusal(s, a, HERE))]

    def closed(self, sources: Iterable[str], device_id: str) -> list[Refusal]:
        """Which of these sources the user closed to this device: it may neither be told their bookmark nor replace it, even if it may deliver.
        A collector needs no approval for access, so having no decision closes nothing. Neither does a decision for every source and every device
        that was withdrawn or ran out: it names neither, and withdrawing it is also how a general refusal is lifted (docs/authorization.md)."""
        def named(source: str) -> bool:
            return any((s, ACCESS, p) in self.decisions for s, p in ((source, device_id), (source, ANY), (ANY, device_id)))
        return [r for s in sorted(set(sources)) if (r := self.refusal(s, ACCESS, device_id)) and (r.reason == "denied" or named(s))]

    def leaving(self, source: str, destination: str) -> Refusal | None:
        """Why data from this source may not go to destination. On this machine it has not left."""
        return None if destination == HERE else self.refusal(source, DISCLOSE, destination)

    def analyzing(self, source: str, destination: str) -> Refusal | None:
        return self.refusal(source, ANALYZE, destination) or self.leaving(source, destination)


    def analyzed(self, source: str) -> bool:
        """Whether legacy derived counts can be shown under previously recorded decisions."""
        return any(self.analyzing(source, party) is None for party in {p for _, a, p in self.decisions if a == ANALYZE and p != ANY})


def load(conn: Connection) -> Rules:
    """The decisions as they stand now, on the database's clock."""
    decisions = {(r["source"], r["activity"], r["party"]): (r["effect"], r["expires"]) for r in conn.execute(
        "SELECT DISTINCT ON (source, activity, party) source, activity, party, effect, expires FROM permissions ORDER BY source, activity, party, seq DESC")}
    return Rules(conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"], decisions)


# ───────────── Owner decisions and offline recovery restrictions ─────────────

def decide(conn: Connection, source: str, activity: str, party: str, effect: str, expires: datetime | None = None) -> None:
    """Record one decision. Taken under the ledger lock: once a refusal is recorded, no batch checked before it can still be stored."""
    from .ingest import LEDGER_LOCK

    if activity not in ACTIVITIES or effect not in EFFECTS:
        raise ValueError(f"the activity is one of {', '.join(ACTIVITIES)}, the decision one of {', '.join(EFFECTS)}")
    if activity in (COLLECT, RETAIN) and party != HERE:
        raise ValueError(f"{activity} is always decided for {HERE}")
    if effect == ALLOW and activity in (ANALYZE, DISCLOSE):
        raise ValueError("历史分析与外发授权只能拒绝或撤销")
    if activity == DISCLOSE and party == HERE:
        raise ValueError(f"data on {HERE} has not been disclosed: name another destination")
    if expires is not None and (effect != ALLOW or expires.tzinfo is None):
        raise ValueError("only an approval expires, and its time needs a time zone")
    try:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            if activity == ACCESS and party != ANY and not conn.execute("SELECT 1 FROM devices WHERE device_id = %s", (party,)).fetchone():
                raise ValueError(f"no device {party!r}")
            conn.execute("INSERT INTO permissions (source, activity, party, effect, expires) VALUES (%s, %s, %s, %s, %s)",
                         (source, activity, party, effect, expires))
            conn.execute("NOTIFY local_helper_records")
    except CheckViolation as e:
        raise ValueError(f"not a source or not a destination: {source!r}, {party!r}. {NAMES}") from e


def withdraw_inferred_grants(conn: Connection) -> None:
    """只在隔离恢复 035、刚建好授权表的事务里用。036 为原地升级推算的权限不能当成恢复授权。"""
    conn.execute("INSERT INTO permissions (source, activity, party, effect)"
                 " SELECT source, activity, party, 'revoke' FROM permissions WHERE effect = 'allow' ORDER BY seq")


def close_all(conn: Connection) -> None:
    """Refuse every activity for every source and every party. For the scratch database of a recovery rehearsal (rehearsal.py), nothing else.
    It takes no choice from its caller, so it can approve, withdraw or declare nothing. The decisions that are there stay, overruled."""
    for activity in ACTIVITIES:
        decide(conn, ANY, activity, HERE if activity in (COLLECT, RETAIN) else ANY, DENY)


# ───────────── Scoped reads ─────────────

SCOPED = ("blobs", "chat_conversations", "chat_reminders", "chat_turns", "chunks", "events", "name_lines", "name_texts", "projection_errors", "record_blobs",
          "records", "screen_descriptions", "screen_frame_video", "screen_segments", "screen_summaries", "search_docs", "sources", "ts_points",
          "voice_transcripts")      # the views in public_visible

def enter(conn: Connection, sources: Iterable[str], analyzed: Iterable[str]) -> None:
    """From here to the end of the current transaction, queries see only these sources (sql/036: the views in public_visible).
    analyzed: the ones among them whose model output may be seen too."""
    if conn.autocommit and conn.info.transaction_status == pq.TransactionStatus.IDLE:
        raise RuntimeError("a scoped read needs a transaction: outside one the limits would end with this statement")
    # A name without its view would mean the table itself, without limits.
    if missing := [r["v"] for r in conn.execute("SELECT v FROM unnest(%s::text[]) v WHERE to_regclass('public_visible.' || v) IS NULL", (list(SCOPED),))]:
        raise RuntimeError(f"public_visible lacks {', '.join(missing)}: the database was not restored completely (docs/authorization.md)")
    sources = set(sources)
    conn.execute("SELECT set_config('local_helper.sources', %s::text[]::text, true), set_config('local_helper.analyzed', %s::text[]::text, true),"
                 " set_config('search_path', 'public_visible, public, ' || current_setting('search_path'), true)",
                 (sorted(sources), sorted(sources & set(analyzed))))


def known(conn: Connection) -> list[str]:
    return [r["source_id"] for r in conn.execute("SELECT source_id FROM public.sources ORDER BY source_id")]


def as_reader(conn: Connection, device_id: str) -> Rules:
    """The rest of this transaction reads what this device may read."""
    rules = load(conn)
    from .capture import PAIRS
    # A granted source may receive its first observation during a scoped transaction.
    sources = set(known(conn)) | {s for s, _ in PAIRS}
    may = [s for s in sources if rules.refusal(s, ACCESS, device_id) is None]
    enter(conn, may, filter(rules.analyzed, may))
    return rules
