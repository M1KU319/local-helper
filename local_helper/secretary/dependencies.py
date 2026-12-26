"""Dependencies point at stable IDs. Only trusted ledger transitions satisfy them."""
from datetime import timedelta
from graphlib import CycleError, TopologicalSorter

from ..contracts import Conflict
from . import (AUDIT_CHECK, HABIT, PROACTIVE, REMINDER, SERVER, SOURCE, TRUSTED_SQL, authority, consent,
               ledger, memory, standing, when)


def task(entry):
    terms = (entry or {}).get("terms") or {}
    watch = terms.get("watch")
    if isinstance(watch, dict) and terms.get("kind") == standing.kind_of_watch(watch):
        return watch


def validate_graph(conn, entries, changes, versions, cancelled):
    """Overlay the whole batch, including cancellations. Never interpret an ID as text."""
    tasks = {mid: task(e) for mid, e in entries.items() if e["status"] == "active" and task(e)}
    tasks.update(changes)
    for mid, spec in changes.items():
        if not spec or "task_ids" not in spec or spec["paused"] and mid in entries:
            continue
        for target in spec["task_ids"]:
            if target not in versions:
                raise Conflict("invalid_dependency", target=target)
            row = entries.get(target) if target in tasks else ledger.head(conn, REMINDER, target)
            if not row:
                raise Conflict("invalid_dependency", target=target)
            if row["seq"] != versions[target]:
                raise Conflict("stale", target=target, observed=versions[target], current=row["seq"])
            if target in tasks:
                dependency = tasks[target]
                if not dependency:
                    raise Conflict("dependency_cancelled", target=target)
                if dependency["owner"] != spec["owner"]:
                    raise Conflict("unauthorized_watch", retryable=False)
            elif target in cancelled or row["payload"]["status"] == "cancelled":
                raise Conflict("dependency_cancelled", target=target)
    try:
        TopologicalSorter({mid: w.get("task_ids", []) for mid, w in tasks.items() if w}).prepare()
    except CycleError:
        raise Conflict("dependency_cycle") from None


def check(spec, now):
    if len(set(spec.task_ids)) != len(spec.task_ids) or any(not key.strip() for key in spec.task_ids):
        raise Conflict("invalid_dependency")
    try:
        now.astimezone(when.zone(spec.zone)) + timedelta(days=spec.delay_days)
    except (OverflowError, ValueError):
        raise Conflict("invalid_dependency") from None


def _reminder(conn, rid, since):
    row = ledger.head(conn, REMINDER, rid)
    if not row or row["payload"]["status"] == "cancelled":
        raise Conflict("dependency_cancelled", target=rid)
    p = row["payload"]
    if p.get("repeat"):
        # One-shot watch: take the first actual completion after registration. A fire
        # or an unrelated edit copies done_ms. A later completion cannot reset a delay.
        row = conn.execute(
            "SELECT seq,kind,t_event,device_id FROM ("
            " SELECT seq,kind,t_event,device_id,payload->>'done_ms' AS done,"
            " lag(payload->>'done_ms') OVER (ORDER BY seq) AS previous FROM records r"
            " WHERE source_id=%s AND kind=%s AND ext_id=%s AND erased_by IS NULL"
            f" AND {TRUSTED_SQL}) history WHERE seq>%s AND device_id<>%s"
            " AND done IS NOT NULL AND done IS DISTINCT FROM previous ORDER BY seq LIMIT 1",
            (SOURCE, REMINDER, rid, since, SERVER)).fetchone()
    elif p["status"] != "done" or p.get("done_by"):
        return None
    if not row or row["device_id"] == SERVER:
        return None
    authority.device(conn, row["device_id"])
    return row


def _completion(conn, target, watch, live):
    """Legacy auto-closures and model statements cannot supply a completion event."""
    entry = memory.head(conn, HABIT, target)
    if not entry:
        return _reminder(conn, target, watch["since"])
    parent = task(entry)
    if not parent or parent["owner"] != watch["owner"] or entry["status"] != "active":
        raise Conflict("dependency_cancelled", target=target)
    live(entry)
    return conn.execute(
        "SELECT n.seq,n.kind,n.t_event FROM records a JOIN records n ON n.ext_id=a.payload->>'message_id'"
        " AND n.source_id=a.source_id AND n.device_id=a.device_id AND n.kind=%s AND n.erased_by IS NULL"
        " WHERE a.source_id=%s AND a.device_id=%s AND a.kind=%s AND a.erased_by IS NULL"
        " AND a.payload->>'watch'=%s AND a.payload->>'phase'='notified' AND n.payload->>'watch'=%s"
        " ORDER BY n.seq LIMIT 1", (PROACTIVE, SOURCE, SERVER, AUDIT_CHECK, parent["id"], parent["id"])).fetchone()


def evidence(conn, watch, live):
    """Return the trusted completion references and the earliest permitted reminder time."""
    all_of = watch["match"] == "all"
    events, unavailable = [], []
    for key in watch["task_ids"]:
        try:
            row = _completion(conn, key, watch, live)
        except Conflict as exc:
            if all_of:
                raise
            unavailable.append(exc)
            continue
        if row:
            events.append(row)
    if len(unavailable) == len(watch["task_ids"]):
        raise unavailable[0]
    if not events or all_of and len(events) != len(watch["task_ids"]):
        return [], None
    events.sort(key=lambda r: (r["t_event"], r["seq"]))
    if not all_of:
        events = events[:1]
    at = events[-1]["t_event"].astimezone(when.zone(watch["zone"]))
    try:
        due = at + timedelta(days=watch["delay_days"]) if watch["delay_days"] else at
        return [consent.ref(r) for r in events], ledger.ms(due)
    except (ValueError, OverflowError):
        raise Conflict("invalid_dependency", retryable=False) from None
