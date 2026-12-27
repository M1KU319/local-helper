"""Prepare reminder records and edits. The kernel authorizes and commits them."""
from datetime import datetime
import uuid

from ..contracts import Conflict, Create, Move, Rename, Target
from . import consent, ledger, retime, when
from .tools import line, schedule


def create(action: Create, now, where, seen, stamp, t):
    line(action.text)
    timing = schedule(action.schedule, now)
    due, spec = ledger.ms(timing.due), action.schedule
    repeat = timing.repeat or {}
    identity = (action.text, due, spec.zone, repeat.get("rule"), repeat.get("until_ms"))
    rid = str(uuid.uuid4())
    payload = dict(reminder_id=rid, conversation_id=where["conversation_id"], turn=where["turn"], text=action.text,
                   due_ms=due, tz=spec.zone, status="active", fired_ms=None, created_ms=t, origin="asked",
                   when=spec.first_at or spec.at, how=timing.how, repeat=timing.repeat, seen=consent.pack(seen), **stamp)
    audit = dict(reminder_id=rid, what=action.text, due=timing.due.isoformat(), repeat=repeat.get("text"))
    return identity, payload, audit


def change(a: Target, p: dict, now: datetime) -> tuple[dict, dict]:
    """Keep the exact occurrence/scope. A nonexistent occurrence cannot become a series edit."""
    now = now.astimezone(when.zone(p["tz"]))
    if isinstance(a, Rename):
        line(a.text)
        return {"text": a.text}, {}
    if a.tool == "cancel":
        return {"status": "cancelled"}, {}
    if a.tool == "skip":
        if not p.get("repeat"):
            raise Conflict("not_recurring", target=a.target)
        delta = retime.skip_next(p, now)
        if delta.get("status") == "done":
            raise Conflict("last_occurrence", target=a.target)
        return delta, {"after": when.day_time(datetime.fromtimestamp(p["due_ms"]/1000, now.tzinfo), now)}
    if not isinstance(a, Move):
        raise Conflict("wrong_tool", target=a.target)
    timing = schedule(a.schedule, now)
    due = ledger.ms(timing.due)
    if a.schedule.zone != p["tz"]:
        raise Conflict("zone_mismatch", target=a.target, current=p["tz"], requested=a.schedule.zone)
    if a.scope == "every":
        if not p.get("repeat") or not timing.repeat:
            raise Conflict("invalid_series", target=a.target)
        first = timing.due.astimezone(now.tzinfo)
        return {"due_ms": due, "repeat": timing.repeat}, {
            "scope": "every", "after": f"{timing.repeat['text']}，首次 {first:%Y-%m-%d %H:%M}"}
    if timing.repeat:
        raise Conflict("invalid_once", target=a.target)
    if not p.get("repeat"):
        return {"due_ms": due, "fired_ms": None}, {"scope": "once"}
    s = retime.Series(p, now)
    if timing.due.microsecond or timing.due.fold:
        raise Conflict("invalid_recurrence_start", at=a.schedule.at)
    moved = timing.due.replace(tzinfo=None)
    if moved != s.cur and s.between(moved, moved):
        raise Conflict("occurrence_exists", target=a.target, at=a.schedule.at)
    s.drop(s.cur)
    s.add(moved)
    return s.saved(), {"scope": "once", "after": when.day_time(timing.due.astimezone(now.tzinfo), now)}


def merge(action, delta, patch, requests):
    """A lifecycle edit invalidates the active precondition of every other edit."""
    overlap = patch.keys() & delta.keys()
    if requests and (overlap or "status" in patch or "status" in delta):
        raise Conflict("conflicting_edits", target=action.target, fields=sorted(overlap or {"status"}),
                       scopes=[getattr(x, "scope", None) for x in [*requests, action]])
    requests.append(action)
    patch.update(delta)


def add(batch, action):
    from . import REMINDER, decisions

    dest, payload, detail = create(action, batch.now, batch.where, batch.seen, batch.stamp, batch.t)
    batch.unique(dest)
    rid = payload["reminder_id"]
    batch.records.append(ledger.record(REMINDER, rid, payload, batch.t))
    if batch.message is not None:
        batch.records.extend(decisions.of_reminder(
            payload, message_id=batch.where["message_id"], said_ms=batch.origin["t_ms"]))
    batch.added.append(detail)
    batch.effects.append(dict(tool=action.tool, id=rid, due_ms=payload["due_ms"], created=True))


def edit(batch, action):
    from . import REMINDER, corrections

    # All edits of one object start from the same delivered version and commit as one new version.
    target = action.target
    if target not in batch.edits:
        batch.edits[target] = (ledger.head(batch.conn, REMINDER, target), {}, [])
    row, patch, requests = batch.edits[target]
    batch.observed(row, target, action.version)
    batch.unique(action.model_dump_json(), target=target, retryable=False)
    payload = row["payload"]
    delta, opts = change(action, payload, batch.now)
    merge(action, delta, patch, requests)
    if all(payload.get(k) == v for k, v in delta.items()):
        batch.effects.append(dict(tool=action.tool, id=target, unchanged=True))
        return
    c = corrections.of_reminder(batch.conn, payload, delta, batch.where, None, batch.t, **opts)
    if not c:
        raise Conflict("invalid_change", target=target)
    batch.records.append(c)
    batch.corrections.append(dict(id=c["ext_id"], line=corrections.said(c["payload"])))
    batch.effects.append(dict(tool=action.tool, id=target, correction=c["ext_id"]))
