"""Local, signed read port. Page data and write eligibility never come from a caller."""
from __future__ import annotations

from dataclasses import dataclass, field
import uuid

from .. import authorization
from ..contracts import Conflict, MailQuery, MailSources, Query
from . import FACT, HABIT, MESSAGE, REMINDER, SERVER, SOURCE, TRUSTED_SQL, consent, inputs, ledger, memory


@dataclass
class Snapshot:
    since: int
    versions: dict[str, int]
    sources: set
    context: dict
    observed: set[str]
    cursors: dict[str, tuple[dict, int, int]] = field(default_factory=dict)
    # The latest delivered working page for each resource. Earlier reads still
    # protect provenance and can be selected explicitly by their observed IDs.
    pages: dict[str, set[str]] = field(default_factory=dict)
    # Ephemeral host evidence, never exposed to an Agent or accepted from it.
    mail_reads: dict[tuple[str, str], set[int]] = field(default_factory=dict)

    def selection(self, requested, mode):
        if requested is not None:
            unknown = set(requested) - self.versions.keys()
            if unknown:
                raise Conflict("not_found", missing=sorted(unknown))
            return set(requested)
        if mode == "full" and not self.pages:
            return None
        return set().union(*(self.pages[k] if k in self.pages else {x["id"] for x in self.context[k]}
                             for k in ("memory", "reminders")))

    def check(self, run):
        if self.context["source"] != run.message_id:
            raise Conflict("unauthorized", retryable=False)


def compact(row: dict) -> dict:
    if "line" in row:
        terms = row.get("terms") or {}
        return dict(id=row["id"], version=row["seq"], line=row["line"], kind=row["kind"],
                    ban=memory.policy(row), rule=terms.get("preference") or row.get("rule"),
                    enforcement=memory.enforcement(row), deny=terms.get("deny"))
    return dict(id=row["ext_id"], version=row["seq"], **{k: row["payload"].get(k)
                for k in ("text", "tz", "repeat", "due_ms", "fired_ms", "origin")})


def _rows(resource, run, ids=None):
    # Only constant fragments. All caller-selected bounds, IDs and search strings are parameters.
    where, params = ["r.source_id = %s", "r.erased_by IS NULL"], [SOURCE]
    if resource == "memory":
        where += ["r.kind = ANY(%s)", "r.device_id = %s"]
        params += [[FACT, HABIT], SERVER]
    else:
        where += ["r.kind = %s", TRUSTED_SQL]
        params.append(REMINDER if resource == "reminders" else MESSAGE)
        if resource == "history":
            where += ["r.payload->>'conversation_id' = %s", "(r.payload->>'turn')::int < %s"]
            params += [run.conversation, run.turn]
    if ids is not None:
        where.append("r.ext_id = ANY(%s)")
        params.append(ids)
    return "FROM records r WHERE " + " AND ".join(where), params


def count(conn, resource, run):
    source, params = _rows(resource, run)
    # No transcript or record payload crosses the host boundary to estimate size.
    return conn.execute(
        "SELECT count(*) AS n, coalesce(sum(length(payload->>'text')),0) AS chars FROM ("
        "SELECT DISTINCT ON (r.ext_id) r.payload " + source +
        " ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC) latest"
        " WHERE coalesce(payload->>'status','active') = 'active'", params).fetchone()


def _match(req: Query, item: dict):
    active = item["status"] == "active"
    if req.status != "all" and active != (req.status == "active"):
        return False
    time = item[req.order + "_ms"]
    if req.after_ms is not None and time < req.after_ms or req.before_ms is not None and time >= req.before_ms:
        return False
    # Literal match is the requested database filter, never a test of the user's wording.
    return req.contains is None or req.contains in item["line"]


def _material(row, resource):
    p = row["payload"]
    changed = ledger.ms(row["t_event"])
    base = dict(created_ms=p.get("created_ms", changed), modified_ms=changed, current=row["is_head"])
    if resource == "history":
        return dict(**base, **inputs.stored(p).view(row["ext_id"]), id=row["ext_id"], version=row["seq"],
                    turn=p["turn"], status="active")
    if resource == "memory":
        entry = ledger.memory_entry(row)
        return dict(**base, **compact(entry), status=entry["status"], origin=entry["origin"].get("by"))
    return dict(**base, **compact(row), status=p["status"], source=dict(
                conversation=p.get("conversation_id"), turn=p.get("turn"), memo=p.get("memo")))


def _select(conn, req: Query, source, params, offset):
    """Use creation sequence as a tie break even if a later edit changed the head."""
    if req.order == "due" and req.resource != "reminders":
        raise Conflict("invalid_order", resource=req.resource, order=req.order)
    if req.after_ms is not None and req.before_ms is not None and req.after_ms >= req.before_ms:
        raise Conflict("invalid_interval", after=req.after_ms, before=req.before_ms)
    if req.contains and "\x00" in req.contains:
        raise Conflict("invalid_query")
    query = (
        "WITH ranked AS (SELECT r.seq,r.kind,r.ext_id,r.t_event,r.payload,"
        " min(r.seq) OVER (PARTITION BY r.ext_id) AS born,"
        " row_number() OVER (PARTITION BY r.ext_id ORDER BY r.t_captured DESC,r.seq DESC)=1 AS is_head,"
        " (extract(epoch FROM r.t_event)*1000)::bigint AS modified_ms " + source + ")"
        " SELECT * FROM ranked WHERE " + ("true" if req.versions else "is_head"))
    order = {"created": "coalesce((payload->>'created_ms')::bigint, modified_ms)",
             "modified": "modified_ms", "due": "(payload->>'due_ms')::bigint"}[req.order]
    direction = " ASC" if req.direction == "asc" else " DESC"
    if req.resource != "memory":
        if req.status != "all":
            query += " AND (coalesce(payload->>'status','active')='active') = %s"
            params.append(req.status == "active")
        if req.contains is not None:
            query += " AND strpos(payload->>'text',%s)>0"
            params.append(req.contains)
        for bound, op in [(req.after_ms, ">="), (req.before_ms, "<")]:
            if bound is not None:
                query += " AND " + order + op + "%s"
                params.append(bound)
    keys = [order, "born", "seq"] if req.order == "created" else [order, "seq"]
    query += " ORDER BY " + ", ".join(k + direction for k in keys)
    if req.resource != "memory":
        query += " LIMIT %s OFFSET %s"
        params.extend((req.limit + 1, offset))
    # Legacy memory has date markers. Use the same effective status as the signed memory API.
    pairs = []
    for row in conn.execute(query, params):
        item = _material(row, req.resource)
        if req.resource == "memory":
            if not _match(req, item):
                continue
            if offset:
                offset -= 1
                continue
        pairs.append((row, item))
        if len(pairs) > req.limit:
            break
    return pairs


def page(conn, run, snapshot: Snapshot, req: Query):
    """The callback observes only a delivered page. Rejected over-budget pages grant nothing."""
    if req.ids and any("\x00" in x for x in req.ids):
        raise Conflict("invalid_query")
    where, params = _rows(req.resource, run, req.ids)
    stamp = conn.execute("SELECT coalesce(max(seq),0) AS n " + where, params).fetchone()["n"]
    selection = req.model_dump(exclude={"limit", "cursor"})
    offset = 0
    if req.cursor is not None:
        old = snapshot.cursors.get(req.cursor)
        if not old or old[0] != selection:
            raise Conflict("invalid_cursor")
        if old[1] != stamp:
            raise Conflict("stale_cursor", start_again=True)
        offset = old[2]
    pairs = _select(conn, req, where, params, offset)
    more = len(pairs) > req.limit
    next_id = str(uuid.uuid4()) if more else None
    pairs = pairs[:req.limit]
    items = [item for _, item in pairs]
    if req.resource == "history":
        seen = {(run.conversation, item["turn"]) for item in items}
    else:
        rows = [ledger.memory_entry(r) if req.resource == "memory" else r for r, _ in pairs]
        seen = consent.given(conn, rows, snapshot.since)
        if req.resource == "reminders" and req.versions:
            for r in rows:
                seen |= consent.unpack(r["payload"].get("seen"))
    body = dict(resource=req.resource, items=items, next=next_id)
    if req.ids is not None and not more and not offset:
        body["missing"] = sorted(set(req.ids) - {x["id"] for x in items})

    def observe():
        if next_id:
            snapshot.cursors[next_id] = (selection, stamp, offset + len(items))
        snapshot.sources.update(seen)
        snapshot.observed.update(x["id"] for x in items)
        if req.resource != "history" and not req.versions:
            snapshot.pages[req.resource] = {x["id"] for x in items if x["current"]}
            snapshot.versions.update((x["id"], x["version"]) for x in items if x["current"])

    return body, observe


def mail_page(conn, run, snapshot: Snapshot, req: MailQuery, settings, url):
    """url: the address of the model that reads this page. It sees only the sources that may be given to it."""
    from . import watches

    rules = authorization.load(conn)
    at = rules.destination(url)
    selection = req.model_dump(exclude={"limit", "cursor"})
    after = stamp = 0
    if req.cursor is not None:
        old = snapshot.cursors.get(req.cursor)
        if not old or old[0] != selection:
            raise Conflict("invalid_cursor")
        after = old[2]
    if isinstance(req, MailSources):
        sources = [s for s in watches.sources(conn, run, settings) if rules.gives(s["source"], at)]
        # Offsets apply only to this exact ordered inventory. Cursors are private to one snapshot.
        stamp = hash(tuple((s["source"], s["device"]) for s in sources))
        if req.cursor is not None and old[1] != stamp:
            raise Conflict("stale_cursor", start_again=True)
        end = after + req.limit
        items, marker = sources[after:end], end if end < len(sources) else None
        seen = set()
    elif not rules.gives(req.source, at):
        raise Conflict("mail_unauthorized", retryable=False)
    else:
        result = watches.threads(conn, run, settings, source=req.source, device=req.device,
                                 after=after, limit=req.limit)
        items, marker = result["threads"], result["next"]
        seen = consent.drawn(conn, items, snapshot.since)
    cursor = str(uuid.uuid4()) if marker else None

    def observe():
        if cursor:
            snapshot.cursors[cursor] = (selection, stamp, marker)
        if items:
            snapshot.sources.update({consent.UNCLEAR, *seen})

    return dict(resource=req.resource, items=items, next=cursor), observe
