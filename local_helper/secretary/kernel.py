"""One ledger transaction for each atomic batch of an authenticated turn.

Only local, reversible tools are exposed. A message id, a device and a target
snapshot come from the entrance. Nothing in a Plan can issue or extend a grant.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime

from psycopg.errors import SerializationFailure

from .. import erase
from . import authority
from .authority import blocked
from ..projections import errand as work
from ..contracts import Conflict, Create, MailQuery, Plan, Query, Quota, Remember, Result, Target, Window
from . import (AUDIT_INFERRED, AUDIT_REMEMBER, CORRECTION, FACT, HABIT, LEARN, MESSAGE, REMINDER, SERVER,
               again, batches, catalog, consent, corrections, decisions, inputs, ledger, memory, period, receipts, reminders, standing, watches, when)
from .catalog import Snapshot
from .reminders import change
from .tools import line


def authenticate(conn, run):
    row = ledger.head(conn, MESSAGE, run.message_id)
    if not row or row["device_id"] != run.device_id or any(
        row["payload"][field] != value for field, value in (
            ("conversation_id", run.conversation), ("turn", run.turn), ("text", run.text), ("tz", run.tz))
    ):
        raise Conflict("unauthorized", retryable=False)
    if ledger.ms(row["t_event"]) != run.t_ms or inputs.stored(row["payload"]) != run.message:
        raise Conflict("unauthorized", retryable=False)
    authority.device(conn, run.device_id)


def authorize(app, conn, run, since, mail_reads=None):
    """Bind each disclosure or commit to the current signed turn and live grants."""
    if erase.wiped(conn, since) or app._gone(conn, run.conversation, run.message_id, run.turn):
        raise Conflict("erased", retryable=False)
    authenticate(conn, run)
    if mail_reads:
        watches.recheck(conn, app.s, run.device_id, mail_reads)


def _consistent_read(app, run, read):
    """Reacquire the entire view if a concurrent device update invalidates its lock.

    Only for reads before delivery. No callbacks, model calls or writes have
    run at this point. Each fresh transaction rechecks the live pairing.
    """
    for _ in range(3):
        run.abort.check()
        try:
            with app.pool.connection() as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                return read(conn)
        except SerializationFailure:
            continue
    raise Conflict("concurrent_update", retryable=False, stage="read")


def snapshot(app, run, history: int, recall: str, previous: Snapshot | None = None, *,
             mode="full", initial_chars=12000) -> Snapshot:
    app.catch_up()

    def read(conn):
        if previous:
            previous.check(run)
        since = previous.since if previous else erase.ledger_top(conn)
        authenticate(conn, run)
        if previous and erase.wiped(conn, since):
            raise Conflict("erased", retryable=False)
        at = datetime.fromtimestamp(run.t_ms / 1000, when.zone(run.tz))
        past, sources = [], set(previous.sources) if previous else set()
        grants = (consent.sendable(conn, []) if history and run.turn > 1 and mode != "full"
                  and not run.message.permissions["local_only"] else None)
        for number in range(max(1, run.turn - history), run.turn):
            row = ledger.question(conn, run.conversation, number)
            if row:
                head = ledger.turn_head(conn, run.conversation, number)
                h = head["payload"] if head else {}
                if grants and not consent.preloadable(h, grants):
                    continue
                past.append({**inputs.stored(row["payload"]).view(row["ext_id"]), "at": row["t_event"].isoformat(),
                             "listed": h.get("listed"), "displayed": h.get("displayed"),
                             "question": (h.get("ask") or {}).get("said") if h.get("status") == "done" else None})
                sources.add((run.conversation, number))
                if h.get("listed") or h.get("displayed") or past[-1]["question"]:
                    sources.update(consent.unpack(h.get("note_from")))
        here = run.conversation, run.turn
        hint = {}
        entries = [e for e in memory.active(conn) if recall == "active" or
                   recall == "habits" and e["kind"] == HABIT or memory.banned(e)]
        if mode == "full":
            rows = again.active(conn)
        else:
            inventory = catalog.count(conn, "reminders", run)
            hint = dict(reminders=inventory["n"], memory=len(entries), history=run.turn - 1)
            # Estimate first, then compare the actual serialized view. Never take an arbitrary prefix.
            small = mode == "adaptive" and inventory["n"] * 120 + inventory["chars"] <= initial_chars
            rows = consent.offer(conn, again.active(conn), since, here) if small else []
            entries = consent.offer(conn, entries, since, here) if mode == "adaptive" else []
        reminders, memories = [catalog.compact(r) for r in rows], [catalog.compact(e) for e in entries]
        if mode != "full":
            def size(data):
                return len(json.dumps(data, ensure_ascii=False))
            if size(past) > initial_chars:
                past = []
                sources = set(previous.sources) if previous else set()
            if size([past, reminders, memories]) > initial_chars:
                rows, entries, reminders, memories = [], [], [], []
        sources |= consent.given(conn, rows + entries, since)
        versions = {x["id"]: x["version"] for x in reminders + memories}
        observed = set(versions) | (previous.observed if previous else set())
        context = dict(**run.message.view(run.message_id, current=True), at=at.isoformat(), zone=run.tz,
                       now=app.now().isoformat(), history=past, reminders=reminders, memory=memories)
        if hint:
            context["catalog"] = hint
        return Snapshot(since, versions, sources, context, observed)

    return _consistent_read(app, run, read)


def query(app, run, snapshot: Snapshot, request: Query | MailQuery):
    """A cursor and the authenticated read cannot be transferred across turns."""
    snapshot.check(run)

    def read(conn):
        authorize(app, conn, run, snapshot.since, snapshot.mail_reads)
        if isinstance(request, MailQuery):
            data, observe = catalog.mail_page(conn, run, snapshot, request, app.s)
            if request.resource == "mail_sources":
                access = {(x["source"], x["device"]): set() for x in data["items"]}
            else:
                access = {(request.source, request.device): {x["seq"] for x in data["items"]}}

            def deliver_mail():
                with app.pool.connection() as current:
                    authorize(app, current, run, snapshot.since, access)
                observe()
                for pair, seqs in access.items():
                    snapshot.mail_reads.setdefault(pair, set()).update(seqs)
            return data, deliver_mail
        data, observe = catalog.page(conn, run, snapshot, request)
        if request.resource == "memory":
            for item in data["items"]:
                if item["kind"] != HABIT or not item["current"]:
                    continue
                entry = memory.head(conn, HABIT, item["id"])
                watch = (entry.get("terms") or {}).get("watch")
                if watch and watch["owner"] == run.device_id:
                    item["condition"] = watches.state(conn, entry, app.now(), app.s)
        return data, observe

    return _consistent_read(app, run, read)


def current(row: dict | None, key: str, version: int, versions: dict):
    if row is None or key not in versions:
        raise Conflict("not_found", target=key)
    if row["seq"] != versions[key]:
        raise Conflict("stale", target=key, submitted=version, observed=versions[key], current=row["seq"])
    if versions[key] != version:
        raise Conflict("invalid_version", target=key, submitted=version, observed=versions[key])
    if row.get("payload", row)["status"] != "active":
        raise Conflict("inactive", target=key)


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


def memorize(before: memory.Before, a: Remember, entries, ids, origin, seen, t, stamp, hush=None, *,
             watch=None, message: inputs.Message | None = None):
    start, end = dates(a)
    if a.kind == "ban" and a.replaces is not None:
        raise Conflict("invalid_ban", retryable=False)
    if (a.replaces is None) != (a.version is None):
        raise Conflict("missing_version")
    kind = FACT if a.kind == "fact" else HABIT
    if a.rule and (kind != HABIT or isinstance(a.rule, (Quota, Window)) != (a.kind == "ban")):
        raise Conflict("invalid_rule")
    if a.section is not None and (kind != FACT or a.section not in memory.SECTIONS):
        raise Conflict("invalid_section", sections=memory.SECTIONS)
    vals = memory.check_values([v.model_dump() for v in a.values], a.line) if a.values is not None else None
    value = period.mark(a.line, start, end)
    line(value)
    old = entries.get(a.replaces)
    if old and old["kind"] != kind:
        raise Conflict("kind_conflict", target=a.replaces)
    twin = next((x for x in entries.values() if x["status"] == "active" and x["kind"] == kind and x["line"] == value), None)
    prior = before(value, but=twin and twin["id"])
    hush = prior.hush or hush
    vals = prior.masked(value, vals)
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
        if not (origin.get("errand") or protected(twin) or twin["origin"]["by"] != "said"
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
    said = None if manual or origin.get("errand") else origin
    record = memory.new(kind, mid, value, (a.section or memory.REST) if kind == FACT else None,
                        vals, owner, said, origin, t, seen=seen, terms=terms, hush=hush, **stamp)
    entry = {**record["payload"], "id": mid, "kind": kind}
    rows = memory.swapped(entries, old, mid, origin, t, period.today(), start) if old else []
    rows += [record, decisions.remembered(entry, old, message_id=origin["message_id"], said_ms=origin["t_ms"],
                                         tz=origin["tz"], unread=False, **stamp)]
    return mid, rows, True


def verify(conn, records, seqs):
    if len(seqs) < len(records):
        raise Conflict("write_rejected", retryable=False)
    for r in records:
        head = ledger.head(conn, r["kind"], r["ext_id"])
        if not head or any(head["payload"].get(k) != v for k, v in r["payload"].items() if k != "seen"):
            raise Conflict("verification_failed", retryable=False)
        if "seen" in r["payload"] and not consent.unpack(r["payload"]["seen"]) <= consent.unpack(head["payload"]["seen"]):
            raise Conflict("verification_failed", retryable=False)


def _check_dependencies(conn, result):
    # Only the host populates this field, from a validated reference and its delivered version.
    for check in result.get("dependencies", ()):
        for key, version in check["versions"].items():
            current = memory.head(conn, HABIT, key)
            if (not current or current["seq"] != version or current["status"] != "active"
                    or consent.closed(conn, [current], ledger.max_seq(conn))):
                raise Conflict("stale", retryable=False, resource="habit", target=key,
                               current=current and current["seq"])


def background(conn, blobs, records, max_bytes, *, message_id=None, memo=None, step=None):
    """Inside Entrance.write's locked transaction, after checking deletion."""
    from . import AUDIT_MEMO, PROACTIVE, memos
    if memo is not None:
        memos.claim(conn, memo, step, records)
    elif step is not None or any(r["kind"] == AUDIT_MEMO or r["kind"] == PROACTIVE and r["payload"].get("reason") == "memo"
                                 for r in records):
        raise Conflict("unauthorized", retryable=False)
    for item in records:
        p = item["payload"]
        if item["kind"] == LEARN and (answered := p.get("answered")):
            authority.device(conn, answered.get("device_id"))
        if item["kind"] == CORRECTION and p.get("status") == "undone":
            authority.device(conn, p["undone"]["device_id"])
            # Restore the changed field. Reversing a cancellation reactivates a reminder.
            operation = {corrections.CANCEL: "remind", corrections.REWORD: "rename",
                         corrections.RETIME: "move", corrections.SKIP: "move"}.get(p["action"])
            if not operation:
                raise Conflict("invalid_change", retryable=False)
            authority.require(conn, operation)
    audits = [r for r in records if r["kind"] == AUDIT_INFERRED]
    if any(ledger.head(conn, AUDIT_INFERRED, r["ext_id"]) for r in audits):
        return []
    if audits and not message_id:
        raise Conflict("unauthorized", retryable=False)
    if audits:
        row = ledger.head(conn, MESSAGE, message_id)
        if not row:
            raise Conflict("unauthorized", retryable=False)
        authority.device(conn, row["device_id"])
        if any(r["kind"] == REMINDER for r in records):
            inputs.stored(row["payload"]).require("followup")
        if any(r["ext_id"] != f"{row['payload']['conversation_id']}/{row['payload']['turn']}" for r in audits):
            raise Conflict("unauthorized", retryable=False)
    effects = [r for r in records if r["kind"] == REMINDER]
    if effects:
        required = set()
        for r in effects:
            key, p = r["ext_id"], r["payload"]
            tool = "followup" if p.get("origin") == "inferred" else "remind"
            creating = not ledger.head(conn, REMINDER, key)
            from_memo = p.get("memo") is not None or p.get("origin") == "heard"
            if (creating and from_memo and memo is None) or (not creating and memo is not None):
                raise Conflict("unauthorized", retryable=False)
            if audits and (not creating or tool != "followup" or
                           (p.get("conversation_id"), p.get("turn")) !=
                           (row["payload"]["conversation_id"], row["payload"]["turn"])):
                raise Conflict("unauthorized", retryable=False)
            if tool == "followup" or creating:
                required.add(tool)
        authority.require(conn, *sorted(required))
        for audit in audits:
            _check_dependencies(conn, audit["payload"])
        if step:
            _check_dependencies(conn, step[1])
    seqs = ledger.append(conn, blobs, SERVER, records, max_bytes)
    if effects or audits or memo is not None:
        verify(conn, records, seqs)
    return seqs


def execute(app, run, snap: Snapshot, plan: Plan, trace: list, stamp: dict, *, failure: Result | None = None,
            rejected: Plan | None = None, chain: batches.Chain | None = None) -> Result:
    """The outcome and all effects commit together. Never call a model under a lock."""
    snap.check(run)
    chain = chain or batches.Chain()
    key = f"{run.conversation}/{run.turn}"
    for action in plan.actions:
        run.message.require(action.tool, action.target if isinstance(action, Target) else getattr(action, "replaces", None),
                            kind=action.kind if isinstance(action, Remember) else None)
    private = {}
    for action in plan.actions:
        if isinstance(action, Remember) and action.line not in private:
            line(action.line)
            if action.watch:
                snap.sources.add(consent.UNCLEAR)  # Mail grants never include permission to transmit.
            private[action.line] = bool(action.watch) or app.private_memory(action.line, run, snap)
    files = app.memory_files()
    with app.reminder_lock, memory.locked(files.pool) as conn:
        writes_memory = any(isinstance(a, Remember) or a.tool == "forget" for a in plan.actions)
        if plan.actions:
            memory.pull(files, conn)
        with memory.writing(conn):
            # A refusal can still be recorded after loss of a mail grant.
            authorize(app, conn, run, snap.since, None if failure else snap.mail_reads)
            prior = chain.previous(conn, key)
            if isinstance(prior, Result):
                return prior
            now, t = app.now(), ledger.now_ms()
            seen = snap.sources | {(run.conversation, run.turn)}
            where = dict(by="chat", conversation_id=run.conversation, turn=run.turn, message_id=run.message_id)
            origin = {**where, "by": "said", "tz": run.tz, "t_ms": run.t_ms}
            records, effects, touched = [], [], set()
            entries = memory.as_now(conn) if writes_memory else {}
            ids = memory.Ids(conn) if writes_memory else None
            before = memory.Before(conn)
            added, changes, saved, repeated = [], [], [], []
            if plan.question is not None and not plan.question.strip():
                raise Conflict("empty_question")
            check_bans(conn, plan.actions)
            destinations = set(chain.destinations)
            edits, conditions = {}, {}
            for a in plan.actions:
                target = a.target if isinstance(a, Target) else getattr(a, "replaces", None)
                if isinstance(a, Remember) or a.tool == "forget":
                    if target is not None:
                        if target in touched:
                            raise Conflict("duplicate_target", target=target)
                        touched.add(target)
                        e = entries.get(target)
                        current(e, target, a.version, snap.versions)
                        watch = (e.get("terms") or {}).get("watch")
                        if watch:
                            if watch["owner"] != run.device_id or (isinstance(a, Remember) and not a.watch):
                                raise Conflict("protected_memory", target=target, retryable=False)
                        elif protected(e) or (a.tool == "forget" and e["origin"]["by"] not in ("said", "learned")):
                            raise Conflict("protected_memory", target=target, retryable=False)
                    if isinstance(a, Remember):
                        dest = (a.kind, a.line, a.starts, a.ends)
                        if dest in destinations:
                            raise Conflict("duplicate_action")
                        destinations.add(dest)
                        spec = None
                        if a.watch:
                            previous = entries.get(target)
                            if a.kind != "habit" or a.rule or previous and not watches.registered(previous):
                                raise Conflict("invalid_watch")
                            spec = watches.register(conn, run, a.watch, now, app.s, old=previous)
                        mid, rows, created = memorize(before, a, entries, ids, origin, seen, t, stamp, private[a.line],
                                                      watch=spec, message=run.message)
                        if created:
                            saved.append(dict(id=mid, replaced=target))
                        else:
                            # An implicit duplicate must not update a target outside the signed scope.
                            if rows:
                                run.message.require("remember", mid, kind=a.kind)
                            repeated.append(mid)
                        effect = memory_effect(a, mid, created)
                        if not rows:
                            effect["unchanged"] = True
                        effects.append(effect)
                        if spec:
                            conditions[mid] = spec
                            effect.update(watch="paused" if spec["paused"] else "registered", unchanged=not rows)
                    else:
                        rows, c = memory.withdrawn(conn, entries, e, origin, where, t, more=seen, again=False)
                        if not c:
                            raise Conflict("protected_memory", target=target, retryable=False)
                        changes.append({"id": c["ext_id"], "line": corrections.said(c["payload"])})
                        effects.append(dict(tool=a.tool, id=target, **({"watch": "removed"} if watch else {})))
                        if watch:
                            conditions[target] = None
                    records.extend(rows)
                elif isinstance(a, Create):
                    dest, p, detail = reminders.create(a, now, where, seen, stamp, t)
                    if dest in destinations:
                        raise Conflict("duplicate_action")
                    destinations.add(dest)
                    rid = p["reminder_id"]
                    records += [ledger.record(REMINDER, rid, p, t), *decisions.of_reminder(
                        p, message_id=run.message_id, said_ms=run.t_ms)]
                    added.append(detail)
                    effects.append(dict(tool=a.tool, id=rid, due_ms=p["due_ms"], created=True))
                else:
                    # Compare every edit with the same committed base. Keep one
                    # field set and one future ledger version per target, but a
                    # distinct correction (and undo) for each actual effect.
                    if target not in edits:
                        edits[target] = (ledger.head(conn, REMINDER, target), {}, [])
                    row, patch, requests = edits[target]
                    current(row, target, a.version, snap.versions)
                    destination = a.model_dump_json()
                    if destination in destinations:
                        raise Conflict("duplicate_action", target=target, retryable=False)
                    destinations.add(destination)
                    p = row["payload"]
                    delta, opts = change(a, p, now)
                    reminders.merge(a, delta, patch, requests)
                    if all(p.get(k) == v for k, v in delta.items()):
                        effects.append(dict(tool=a.tool, id=target, unchanged=True))
                        continue
                    c = corrections.of_reminder(conn, p, delta, where, None, t, **opts)
                    if not c:
                        raise Conflict("invalid_change", target=target)
                    records.append(c)
                    changes.append(dict(id=c["ext_id"], line=corrections.said(c["payload"])))
                    effects.append(dict(tool=a.tool, id=target, correction=c["ext_id"]))
            memories = [x["id"] for x in effects if x["tool"] in ("remember", "forget")]
            if len(set(memories)) != len(memories):
                raise Conflict("duplicate_action")
            for target, (row, patch, _) in edits.items():
                p = row["payload"]
                if any(p.get(k) != v for k, v in patch.items()):
                    changed = {**p, **patch, "seen": consent.pack(consent.unpack(p.get("seen")) | seen)}
                    records.append(ledger.record(REMINDER, target, changed, t))
            if conditions:
                from .dependencies import validate_graph

                for mid, spec in conditions.items():
                    if spec and not (spec["paused"] and mid in entries):
                        for target in spec.get("task_ids", ()):
                            run.message.require("remember", target, kind="habit")
                cancelled = {key for key, (_, patch, _) in edits.items() if patch.get("status") == "cancelled"}
                validate_graph(conn, entries, conditions, snap.versions, cancelled)
            if records:
                verify(conn, records, memory.append(files, conn, records))
            for effect in effects:
                if effect.get("watch"):
                    entry = memory.head(conn, HABIT, effect["id"])
                    state = watches.state(conn, entry, now, app.s)
                    if not state:
                        raise Conflict("verification_failed", retryable=False)
                    effect["condition"] = state
            if failure:
                items, lines = receipts.rejected(rejected, failure, snap.versions)
            else:
                items, lines = receipts.confirmed(plan, effects, added, changes, conditions)
            outcome = {"effects": effects, "lines": lines, "question": plan.question}
            if items:
                outcome.update(items=items, itemized=True)
                if plan.supplement:
                    outcome["supplement"] = True
            if failure:
                outcome["error"] = failure.code
            result = failure or Result("ok", outcome)
            if trace:
                trace[-1]["result"] = asdict(result)
            audits = dict(conversation=run.conversation, turn=run.turn, because="agent", batch=chain.count + 1,
                          error=failure and failure.code, **stamp)
            fixed = dict(**audits, made=changes, found=trace, outcome=outcome, result=asdict(result),
                         observed=sorted(snap.observed),
                         reminder_ids=[e["id"] for e in effects if e["tool"] not in ("remember", "forget")],
                         memory_ids=memories,
                         unclear=[], again=[], local_note=None)
            asked = dict(**audits, made=added, asked_again=[], pending_out=[], unclear=[], quoted=[],
                         seen=consent.pack(seen), local_note=None)
            kept = dict(**audits, made=saved, same=repeated, open=[])
            batches.extend(prior, fixed, asked, kept)
            run.abort.check()
            audits = [ledger.record(k, key, v, t) for k, v in zip(batches.KINDS, (fixed, asked, kept))]
            seqs = ledger.append(conn, files.blobs, SERVER, audits, files.max_bytes)
            if len(seqs) != len(audits):
                raise Conflict("audit_rejected", retryable=False)
        chain.heads, chain.destinations = tuple(seqs), destinations
        chain.outcome, chain.snapshot = fixed["outcome"], snap
        chain.count += 1
        if writes_memory:
            memory.publish(files, conn)
    app.catch_up()
    return Result(failure.code, outcome) if failure else result


def errand(app, row, plan: Plan, stay: bool, trace: list, *, enabled=(), stamp=None):
    """A trusted errand transcript can only add local memories, never change an existing one."""
    from . import errands

    if plan.actions:
        if "remember" not in enabled:
            raise Conflict("tool_unavailable", tools=["remember"], retryable=False)
        if any(not isinstance(a, Remember) or a.replaces is not None or a.watch for a in plan.actions):
            raise Conflict("unauthorized_errand_tool", retryable=False)
        if not errands.typed(row):
            raise Conflict("no_instruction", retryable=False)
    private = {a.line: stay or app.private_memory(a.line, None) for a in plan.actions}
    files, recs, lines, made = app.memory_files(), [], [], []
    with memory.locked(files.pool) as conn:
        if plan.actions:
            memory.pull(files, conn)
        with memory.writing(conn):
            errands.source(conn, row)
            if erase.wiped(conn, row["since"]):
                raise errands.Erased("errand source erased")
            key, t = row["ext_id"], ledger.now_ms()
            old = ledger.head(conn, AUDIT_REMEMBER, key)
            if conn.execute("SELECT 1 FROM errand_seen WHERE record_seq=%s", (row["seq"],)).fetchone():
                # A previously completed step may only need a missing privacy classification.
                if plan.actions or not row["seen"] or old and old["seq"] > row["seq"] and old["payload"].get("stay") is not None:
                    return Result("ok", {"lines": []})
            check_bans(conn, plan.actions)
            stamp = stamp or {}
            origin = dict(by="said", conversation_id=None, turn=None, message_id=None, t_ms=ledger.ms(row["t_event"]),
                          tz=errands.zone_of(row["tz_offset_min"], row["t_event"]), errand={"id": work.id_of(key), "step": key})
            observed, destinations, effects = [], set(), []
            if plan.actions:
                entries, ids, before = memory.as_now(conn), memory.Ids(conn), memory.Before(conn)
            for a in plan.actions:
                dest = (a.kind, a.line, a.starts, a.ends)
                if dest in destinations:
                    raise Conflict("duplicate_action")
                destinations.add(dest)
                mid, rows, created = memorize(before, a, entries, ids, origin, consent.born(origin), t, stamp, private[a.line])
                observed.append(mid)
                effect = memory_effect(a, mid, created)
                effects.append(effect)
                if created:
                    made.append(dict(id=mid, replaced=None))
                    lines.append(f"已在本机记下 {mid}")
                else:
                    effect["unchanged"] = not rows
                    lines.append(f"已有相同记忆 {mid}" + ("，无变化" if not rows else "，已更新保护"))
                recs += rows
            if plan.question:
                lines.append(plan.question)
            outcome = Result("ok", {"lines": lines, "effects": effects, "items": receipts.committed(effects)})
            if trace:
                trace[-1].setdefault("result", asdict(outcome))
            audit = dict(because="errand", stay=stay, made=made, observed=observed, found=trace, **stamp)
            if not trace and old and old["seq"] > row["seq"]:
                audit = {**old["payload"], "stay": stay}
            errands.claim(conn, row["seq"])
            recs.append(ledger.record(AUDIT_REMEMBER, key, audit, t))
            verify(conn, recs, memory.append(files, conn, recs))
        if made:
            memory.publish(files, conn)
    app.catch_up()
    return outcome
