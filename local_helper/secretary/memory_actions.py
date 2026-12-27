"""Memory mutations shared by signed turns, explicit tool calls and verified errand transcripts."""
from __future__ import annotations

from datetime import date

from ..contracts import Conflict, Quota, Remember, Window
from . import FACT, HABIT, authority, corrections, decisions, inputs, memory, period, standing, watches
from .tools import line


def protected(e):
    return (memory.banned(e) or e.get("hush") is not False or e["kind"] == HABIT and e["origin"]["by"] not in ("said", "learned")
            or (e.get("rule") or {}).get("kind") in ("hours", "daily"))


def dates(a):
    line(a.line)
    try:
        start, end = (date.fromisoformat(x) if x is not None else None for x in (a.starts, a.ends))
    except ValueError:
        raise Conflict("invalid_date") from None
    if end and end <= max(start or date.min, period.today()) or period.unmarked(a.line) != a.line:
        raise Conflict("invalid_period")
    return start, end


def check_bans(conn, actions):
    authority.require(conn, *(a.tool for a in actions))
    today = period.today()
    for a in actions:
        if not isinstance(a, Remember):
            continue
        if (a.replaces is None) != (a.version is None):
            raise Conflict("missing_version")
        if a.kind != "ban":
            if a.deny or a.enforcement is not None:
                raise Conflict("invalid_ban")
            continue
        if isinstance(a.rule, Window) and a.rule.start == a.rule.end:
            raise Conflict("invalid_rule")
        scoped = bool(a.deny) or isinstance(a.rule, (Quota, Window))
        if a.enforcement == "recorded" and not scoped and len(actions) == 1:
            continue
        if not scoped or a.enforcement == "clarify":
            raise Conflict("ban_scope_required", retryable=False)
        if a.enforcement == "recorded":
            raise Conflict("conflicting_ban", retryable=False)
        if (dates(a)[0] or today) <= today:
            for other in actions:
                if other is not a and other.tool in (a.deny or ()):
                    raise Conflict("forbidden", tool=other.tool, policy="current", retryable=False)


def memory_effect(action: Remember, key: str, created: bool) -> dict:
    effect = dict(tool=action.tool, id=key, created=created)
    if created and action.replaces:
        effect["replaced"] = True
    if action.kind == "ban":
        effect["enforcement"] = action.enforcement or "enforced"
    return effect


def verify_masks(requested, stored):
    """Do not claim a write if an earlier privacy review prevents storing a supplied mask."""
    for i, mask in enumerate(requested or ()):
        if stored is None:
            raise Conflict("mask_review_required", field=["values", i], retryable=False)
        if not any(all(entry.get(k) == v for k, v in mask.items() if v is not None) for entry in stored):
            raise Conflict("conflicting_mask", field=["values", i])


def memorize(before: memory.Before, a: Remember, entries, ids, origin, seen, t, stamp, hush=None, *,
             watch=None, message: inputs.Message | None = None, require=None):
    start, end = dates(a)
    if a.kind == "ban" and a.replaces is not None:
        raise Conflict("invalid_ban", retryable=False)
    kind = FACT if a.kind == "fact" else HABIT
    if a.rule and (kind != HABIT or isinstance(a.rule, (Quota, Window)) != (a.kind == "ban")):
        raise Conflict("invalid_rule")
    if a.section is not None and (kind != FACT or a.section not in memory.SECTIONS):
        raise Conflict("invalid_section", sections=memory.SECTIONS)
    requested = memory.submitted_values(a.values, a.line)
    value = period.mark(a.line, start, end)
    line(value)
    old = entries.get(a.replaces)
    if old and old["kind"] != kind:
        raise Conflict("kind_conflict", target=a.replaces)
    twin = next((x for x in entries.values() if x["status"] == "active" and x["kind"] == kind and x["line"] == value), None)
    if twin and require:
        require("remember", twin["id"], kind=a.kind)
    prior = before(value, but=twin and twin["id"])
    hush = prior.hush or hush
    vals = prior.masked(value, requested)
    verify_masks(requested, vals)
    seen = seen | prior.seen
    if watch is not None:
        if a.kind != "habit" or a.rule is not None or not a.watch or (twin is not None and twin != old):
            raise Conflict("invalid_watch")
        if old is not None:
            if watch["paused"] and value != old["line"]:
                raise Conflict("invalid_watch")
            changes = dict(line=value, terms={"kind": standing.kind_of_watch(watch), "watch": watch}, hush=True, values=vals)
            rows = [] if all(old.get(k) == v for k, v in changes.items()) else [memory.version(old, changes, origin, t, seen)]
            return old["id"], rows, False
        hush = True
    if twin:
        terms = twin.get("terms") or {}
        if terms.get("watch"):
            raise Conflict("duplicate_destination", target=twin["id"])
        if old and old != twin:
            raise Conflict("duplicate_destination", target=twin["id"])
        if a.section is not None and twin["section"] != a.section:
            raise Conflict("conflicting_section", target=twin["id"])
        if a.rule and (terms.get("preference") or twin.get("rule")) != a.rule.model_dump():
            raise Conflict("conflicting_preference", target=twin["id"])
        if a.kind == "ban" and (not memory.banned(twin) or set(a.deny or ()) != authority.scope(twin)
                                or (a.enforcement or "enforced") != memory.enforcement(twin)):
            raise Conflict("conflicting_ban", target=twin["id"], retryable=False)
        # A repeated decision alone establishes no new ownership. Keep every privacy source.
        changes = memory.tighten(twin, hush, vals)
        verify_masks(requested, changes.get("values", twin.get("values")))
        if not (origin.get("operation") or origin.get("errand") or protected(twin) or twin["origin"]["by"] != "said"
                or twin["origin"].get("errand")):
            changes["said_in"] = origin
            prior_conversation = twin["origin"].get("conversation_id")
            if (message is not None and prior_conversation and origin["conversation_id"] != prior_conversation
                    and message.is_copy(value)):
                changes["origin"] = origin
        rows = [memory.version(twin, changes, origin, t, seen)] if changes else []
        return twin["id"], rows, False
    mid = ids(kind)
    terms = None
    if watch is not None:
        terms = {"kind": standing.kind_of_watch(watch), "watch": watch}
    elif a.kind == "ban":
        terms = {"kind": standing.BAN, "enforcement": a.enforcement or "enforced", "on": None, "but": None}
    elif a.kind == "habit":
        terms = {"kind": standing.DO, "on": None, "but": None}
    if a.deny:
        terms["deny"] = a.deny
    if a.rule:
        terms = {**(terms or {}), "preference": a.rule.model_dump()}
    # A new task keeps its own identity and audit trail. Repeating a manual
    # entry does not turn the original owner into an Agent.
    manual = watch is None and prior.origin and prior.origin["by"] in ("written", "edited")
    owner = prior.origin if manual else origin
    said = None if manual or origin.get("errand") or origin.get("operation") else origin
    record = memory.new(kind, mid, value, (a.section or memory.REST) if kind == FACT else None,
                        vals, owner, said, origin, t, seen=seen, terms=terms, hush=hush, **stamp)
    entry = {**record["payload"], "id": mid, "kind": kind}
    rows = memory.swapped(entries, old, mid, origin, t, period.today(), start) if old else []
    rows.append(record)
    if not origin.get("operation"):
        rows.append(decisions.remembered(entry, old, message_id=origin["message_id"], said_ms=origin["t_ms"],
                                         tz=origin["tz"], unread=False, **stamp))
    return mid, rows, True


def _target(batch, action, key):
    if key in batch.touched:
        raise Conflict("duplicate_target", target=key)
    batch.touched.add(key)
    entry = batch.entries.get(key)
    batch.observed(entry, key, action.version)
    watch = (entry.get("terms") or {}).get("watch")
    if watch:
        restricted = watch["owner"] != batch.device_id or isinstance(action, Remember) and not action.watch
    else:
        restricted = protected(entry) or (action.tool == "forget" and entry["origin"]["by"] not in ("said", "learned"))
    if restricted:
        raise Conflict("protected_memory", target=key, retryable=False)
    return entry, watch


def save(batch, action):
    target = action.replaces
    previous = _target(batch, action, target)[0] if target is not None else None
    batch.unique((action.kind, action.line, action.starts, action.ends))
    spec = None
    if action.watch:
        if action.kind != "habit" or action.rule or previous and not watches.registered(previous):
            raise Conflict("invalid_watch")
        spec = watches.register(batch.conn, batch, action.watch, batch.now, batch.settings, old=previous)
    mid, rows, created = memorize(batch.before, action, batch.entries, batch.ids, batch.origin, batch.seen,
                                  batch.t, batch.stamp, bool(spec) or batch.private.get(action.line, True), watch=spec,
                                  message=batch.message,
                                  require=batch.require)
    if created:
        batch.saved.append(dict(id=mid, replaced=target))
    else:
        batch.repeated.append(mid)
    effect = memory_effect(action, mid, created)
    if not rows:
        effect["unchanged"] = True
    if spec:
        batch.conditions[mid] = spec
        effect.update(watch="paused" if spec["paused"] else "registered", unchanged=not rows)
    batch.effects.append(effect)
    batch.records.extend(rows)


def forget(batch, action):
    target = action.target
    entry, watch = _target(batch, action, target)
    rows, c = memory.withdrawn(batch.conn, batch.entries, entry, batch.origin, batch.where, batch.t,
                               more=batch.seen, again=False)
    if not c:
        raise Conflict("protected_memory", target=target, retryable=False)
    batch.corrections.append({"id": c["ext_id"], "line": corrections.said(c["payload"])})
    batch.effects.append(dict(tool=action.tool, id=target, **({"watch": "removed"} if watch else {})))
    if watch:
        batch.conditions[target] = None
    batch.records.extend(rows)
