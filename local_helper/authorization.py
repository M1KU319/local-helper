"""What each source may be used for, and where its data may go (docs/authorization.md).

Five activities are decided separately, and none of them implies another:

  collect   accept data from the source                          party: this-machine
  retain    keep it: the ledger, the sealed batch, the files     party: this-machine
  analyze   give it to a model, embeddings included              party: the destination the model runs at
  access    return it to a caller                                party: the caller's device_id, or * for every device
  disclose  let it leave this machine                            party: the destination it goes to

A destination is this-machine, lan:<name> or external:<host>. It is where the data really ends up, not the address it is sent to first:
a public host is always external, and an address on this machine or the local network counts for nothing until the user has declared what
is behind it. A model on another machine needs analyze and disclose for that destination.

Without a decision the answer is no. A decision names a source or *, and a party or *. Any decision in force that says deny wins.
Otherwise the most specific one governs, so a revoked or expired approval for one source is not replaced by a general one.

Decisions are read from the database at each check, never cached. Only the user's own command records them (cli.py). A recovery rehearsal
refuses everything in its scratch database (close_all), and can record nothing else.
Nothing here knows about models or agents: callers pass the address they are about to use.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256

import httpx
from psycopg import Connection, pq
from psycopg.errors import CheckViolation

COLLECT, RETAIN, ANALYZE, ACCESS, DISCLOSE = ACTIVITIES = ("collect", "retain", "analyze", "access", "disclose")
ALLOW, DENY, REVOKE = EFFECTS = ("allow", "deny", "revoke")
HERE, ANY, UNDECLARED = "this-machine", "*", "undeclared:"
NAMES = f"a source is a source_id or {ANY}, a destination is {HERE}, lan:<name> or external:<host>"      # checked by the tables, sql/036
_LOCAL_NAMES = (".local", ".lan", ".internal", ".home.arpa")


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


# ───────────── Destinations ─────────────

def endpoint(url: str) -> str:
    """host:port of an address, read by the same parser that sends the request."""
    u = httpx.URL(url)
    if u.scheme not in ("http", "https") or not u.host:
        raise ValueError("a destination needs an http or https address")
    host = u.host.rstrip(".").lower()
    return f"{f'[{host}]' if ':' in host else host}:{u.port or (443 if u.scheme == 'https' else 80)}"


def _reach(host: str) -> str:
    """loopback, private or public, from the address alone. A name is never looked up: what it resolves to can change."""
    if host == "localhost" or host.endswith(".localhost"):
        return "loopback"
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return "private" if "." not in host or host.endswith(_LOCAL_NAMES) else "public"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return "loopback" if ip.is_loopback or ip.is_unspecified else "public" if ip.is_global else "private"


def _host(at: str) -> str:
    return at.rpartition(":")[0]


# ───────────── Decisions ─────────────

@dataclass(frozen=True)
class Rules:
    """The decisions in force at one moment."""

    at: datetime
    decisions: Mapping[tuple[str, str, str], tuple[str, datetime | None]]      # (source, activity, party) -> (effect, expires)
    endpoints: Mapping[str, str]                                               # host:port -> destination

    def destination(self, url: str | None) -> str:
        """Where data sent to url ends up. None is a model inside this process. An undeclared local address matches no approval."""
        if url is None:
            return HERE
        at = endpoint(url)
        return f"external:{_host(at).strip('[]')}" if _reach(_host(at)) == "public" else self.endpoints.get(at, UNDECLARED + at)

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

    def gives(self, source: str, destination: str, device_id: str | None = None) -> bool:
        """Whether the model at destination may see this source, and the device it answers may too. device_id None: nobody asked, a background task."""
        return self.analyzing(source, destination) is None and (device_id is None or self.refusal(source, ACCESS, device_id) is None)

    def analyzed(self, source: str) -> bool:
        """Whether any model may work on this source now. What models wrote about it is only returned while one may."""
        return any(self.analyzing(source, party) is None for party in {p for _, a, p in self.decisions if a == ANALYZE and p != ANY})

    def require(self, sources: Iterable[str], destination: str) -> None:
        """Every one of these sources may be given to the model at destination now, or NotAuthorized."""
        if refusals := [r for s in sorted(set(sources)) if (r := self.analyzing(s, destination))]:
            raise NotAuthorized(refusals)

    def _analysis(self, destination: str) -> list[tuple[str, bool]]:
        """Every source named in a decision, and * for the rest: may it be analyzed at destination?"""
        named = {ANY} | {s for s, a, _ in self.decisions if a in (ANALYZE, DISCLOSE)}
        return [(s, self.analyzing(s, destination) is None) for s in sorted(named)]

    def used(self, destination: str) -> bool:
        """Whether any source at all may be analyzed at destination. If none may, a model there is not contacted."""
        return any(may for _, may in self._analysis(destination))

    def policy(self, destination: str) -> str:
        """A digest of what may be analyzed at destination: the same digest means the same answer for every source, the unnamed ones included."""
        return sha256(repr(self._analysis(destination)).encode()).hexdigest()[:12]


def load(conn: Connection) -> Rules:
    """The decisions as they stand now, on the database's clock."""
    decisions = {(r["source"], r["activity"], r["party"]): (r["effect"], r["expires"]) for r in conn.execute(
        "SELECT DISTINCT ON (source, activity, party) source, activity, party, effect, expires FROM permissions ORDER BY source, activity, party, seq DESC")}
    endpoints = {r["endpoint"]: r["destination"] for r in conn.execute(
        "SELECT DISTINCT ON (endpoint) endpoint, destination FROM destinations ORDER BY endpoint, seq DESC")}
    return Rules(conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"], decisions, endpoints)


# ───────────── Recording (the user's command only, except close_all) ─────────────

def decide(conn: Connection, source: str, activity: str, party: str, effect: str, expires: datetime | None = None) -> None:
    """Record one decision. Taken under the ledger lock: once a refusal is recorded, no batch checked before it can still be stored."""
    from .ingest import LEDGER_LOCK

    if activity not in ACTIVITIES or effect not in EFFECTS:
        raise ValueError(f"the activity is one of {', '.join(ACTIVITIES)}, the decision one of {', '.join(EFFECTS)}")
    if activity in (COLLECT, RETAIN) and party != HERE:
        raise ValueError(f"{activity} is always decided for {HERE}")
    if activity in (ANALYZE, DISCLOSE) and party == ANY and effect == ALLOW:
        raise ValueError(f"an approval to {activity} needs one destination: {HERE}, lan:<name> or external:<host>. Only deny and revoke may use {ANY}")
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


def close_all(conn: Connection) -> None:
    """Refuse every activity for every source and every party. For the scratch database of a recovery rehearsal (rehearsal.py), nothing else.
    It takes no choice from its caller, so it can approve, withdraw or declare nothing. The decisions that are there stay, overruled."""
    for activity in ACTIVITIES:
        decide(conn, ANY, activity, HERE if activity in (COLLECT, RETAIN) else ANY, DENY)


def declare(conn: Connection, url: str, destination: str) -> str:
    """Record where an address on this machine or the local network delivers. Returns the address as host:port."""
    at = endpoint(url)
    reach = _reach(_host(at))
    if reach == "public":
        raise ValueError(f"{at} is a public address: it is always external:{_host(at)}")
    if reach == "private" and destination == HERE:
        raise ValueError(f"{at} is another machine: declare it as lan:<name>, or as external:<host> if it passes data on")
    try:
        with conn.transaction():
            conn.execute("INSERT INTO destinations (endpoint, destination) VALUES (%s, %s)", (at, destination))
    except CheckViolation as e:
        raise ValueError(f"not a destination: {destination!r}. {NAMES}") from e
    return at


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


def _known(conn: Connection) -> list[str]:
    return [r["source_id"] for r in conn.execute("SELECT source_id FROM public.sources ORDER BY source_id")]


def analyzable(conn: Connection, url: str | None) -> list[str]:
    """The sources in the archive that may be given to the model at url."""
    rules = load(conn)
    at = rules.destination(url)
    return [s for s in _known(conn) if rules.analyzing(s, at) is None]


def require(conn: Connection, sources: Iterable[str], url: str | None) -> None:
    """Raise NotAuthorized unless all of these sources may be given to the model at url now. Called right before each request."""
    rules = load(conn)
    rules.require(sources, rules.destination(url))


def outgoing(conn: Connection, sources: Iterable[str], url: str | None) -> None:
    """Raise NotAuthorized unless data from all of these sources may go to the service at url now. None: nobody has said where it goes."""
    rules = load(conn)
    at = rules.destination(url) if url else UNDECLARED + "unknown"
    if refusals := [r for s in sorted(set(sources)) if (r := rules.leaving(s, at))]:
        raise NotAuthorized(refusals)


def as_reader(conn: Connection, device_id: str) -> Rules:
    """The rest of this transaction reads what this device may read."""
    rules = load(conn)
    may = [s for s in _known(conn) if rules.refusal(s, ACCESS, device_id) is None]
    enter(conn, may, filter(rules.analyzed, may))
    return rules


def as_model(conn: Connection, url: str | None, device_id: str | None = None) -> Rules:
    """The rest of this transaction reads what may be given to the model at url. device_id: and what this device may read, when it asked."""
    rules = load(conn)
    at = rules.destination(url)
    may = [s for s in _known(conn) if rules.gives(s, at, device_id)]
    enter(conn, may, may)
    return rules
