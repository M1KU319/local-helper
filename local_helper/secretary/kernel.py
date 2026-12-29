"""One ledger transaction for each atomic batch of an authenticated turn.

Only local, reversible tools are exposed. A message id, a device and a target
snapshot come from the entrance. Nothing in a local batch can issue or extend a grant.
"""
from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import asdict
from datetime import datetime

from psycopg.errors import SerializationFailure

from .. import erase
from . import authority
from .authority import blocked
from ..projections import errand as work
from ..contracts import Conflict, MailQuery, MailSources, MailThreads, LocalBatch, Query, Remember, Result, Target
from . import (AUDIT_INFERRED, AUDIT_REMEMBER, CORRECTION, FACT, HABIT, LEARN, MESSAGE, REMINDER, SERVER,
               again, batches, catalog, changes, consent, corrections, inputs, ledger, memory, memory_actions, receipts, watches, when)
from .catalog import Snapshot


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


def consistent_read(app, read, *, abort=None):
    """Reacquire the entire view if a concurrent device update invalidates its lock.

    The read callback can run repeatedly. Each attempt checks its live source
    and returns data only. Delivery, inference and writes stay outside.
    """
    for _ in range(3):
        if abort is not None:
            abort.check()
        try:
            with app.pool.connection() as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                return read(conn)
        except SerializationFailure:
            continue
    raise Conflict("concurrent_update", retryable=False, stage="read")


def snapshot(app, run, history: int, recall: str, previous: Snapshot | None = None, *,
             mode="full", initial_chars=12000, answered: Collection[int] = ()) -> Snapshot:
    """answered: the earlier turns whose answers may still be given to the model (Gateway._open_rounds). Of the others it sees only what the user said."""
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
                             "question": (h.get("ask") or {}).get("said") if number in answered else None})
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

    return consistent_read(app, read, abort=run.abort)


def query(app, run, snapshot: Snapshot, request: Query | MailSources | MailThreads):
    """A cursor and the authenticated read cannot be transferred across turns."""
    snapshot.check(run)

    def read(conn):
        authorize(app, conn, run, snapshot.since, snapshot.mail_reads)
        if isinstance(request, MailQuery):
            data, observe = catalog.mail_page(conn, run, snapshot, request, app.s, app.assistant.url)
            if isinstance(request, MailSources):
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

    return consistent_read(app, read, abort=run.abort)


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
        changes.verify(conn, records, seqs)
    return seqs


def execute(app, run, snap: Snapshot, plan: LocalBatch, trace: list, stamp: dict, *, failure: Result | None = None,
            rejected: LocalBatch | None = None, chain: batches.Chain | None = None,
            private: dict[str, bool] | None = None, question: str | None = None) -> Result:
    """The outcome and all effects commit together. Never call a model under a lock."""
    snap.check(run)
    chain = chain or batches.Chain()
    key = f"{run.conversation}/{run.turn}"
    for action in plan.actions:
        run.message.require(action.tool, action.target if isinstance(action, Target) else getattr(action, "replaces", None),
                            kind=action.kind if isinstance(action, Remember) else None)
        if isinstance(action, Remember) and action.watch:
            snap.sources.add(consent.UNCLEAR)  # Mail grants never include permission to transmit.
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
            if question is not None and not question.strip():
                raise Conflict("empty_question")
            batch = changes.Batch(conn, run.device_id, app.s, now, t, where, origin, seen, snap.versions,
                                  run.message.require, stamp, private or {}, run.message, set(chain.destinations))
            batch.apply(plan.actions, files)
            effects, changes_made = batch.effects, batch.corrections
            memories, added = batch.memories, batch.added
            if failure:
                items, lines = receipts.rejected(rejected, failure, snap.versions)
            else:
                items, lines = receipts.confirmed(plan, effects, added, changes_made, batch.conditions)
            outcome = {"effects": effects, "lines": lines, "question": question}
            if items:
                outcome.update(items=items, itemized=True)
            if failure:
                outcome["error"] = failure.code
            result = failure or Result("ok", outcome)
            if trace and "result" not in trace[-1]:
                trace[-1]["result"] = asdict(result)
            audits = dict(conversation=run.conversation, turn=run.turn, because="agent", batch=chain.count + 1,
                          error=failure and failure.code, **stamp)
            fixed = dict(**audits, made=changes_made, found=trace, outcome=outcome, result=asdict(result),
                         observed=sorted(snap.observed),
                         reminder_ids=[e["id"] for e in effects if e["tool"] not in ("remember", "forget")],
                         memory_ids=memories,
                         unclear=[], again=[], local_note=None)
            asked = dict(**audits, made=added, asked_again=[], pending_out=[], unclear=[], quoted=[],
                         seen=consent.pack(seen), local_note=None)
            kept = dict(**audits, made=batch.saved, same=batch.repeated, open=[])
            batches.extend(prior, fixed, asked, kept)
            run.abort.check()
            audits = [ledger.record(k, key, v, t) for k, v in zip(batches.KINDS, (fixed, asked, kept))]
            seqs = ledger.append(conn, files.blobs, SERVER, audits, files.max_bytes)
            if len(seqs) != len(audits):
                raise Conflict("audit_rejected", retryable=False)
        chain.heads, chain.destinations = tuple(seqs), batch.destinations
        chain.outcome, chain.snapshot = fixed["outcome"], snap
        chain.count += 1
        if writes_memory:
            memory.publish(files, conn)
    app.catch_up()
    return Result(failure.code, outcome) if failure else result


def errand(app, row, plan: LocalBatch, stay: bool, trace: list, *, enabled=(), stamp=None, private=None):
    """A trusted errand transcript can only add local memories, never change an existing one."""
    from . import errands

    if plan.actions:
        if "remember" not in enabled:
            raise Conflict("tool_unavailable", tools=["remember"], retryable=False)
        if any(not isinstance(a, Remember) or a.replaces is not None or a.watch for a in plan.actions):
            raise Conflict("unauthorized_errand_tool", retryable=False)
        if not errands.typed(row):
            raise Conflict("no_instruction", retryable=False)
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
            memory_actions.check_bans(conn, plan.actions)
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
                mid, rows, created = memory_actions.memorize(before, a, entries, ids, origin, consent.born(origin), t, stamp,
                                                            stay or (private or {}).get(a.line, True))
                observed.append(mid)
                effect = memory_actions.memory_effect(a, mid, created)
                effects.append(effect)
                if created:
                    made.append(dict(id=mid, replaced=None))
                    lines.append(f"已在本机记下 {mid}")
                else:
                    effect["unchanged"] = not rows
                    lines.append(f"已有相同记忆 {mid}" + ("，无变化" if not rows else "，已更新保护"))
                recs += rows
            outcome = Result("ok", {"lines": lines, "effects": effects, "items": receipts.committed(effects)})
            if trace:
                trace[-1].setdefault("result", asdict(outcome))
            audit = dict(because="errand", stay=stay, made=made, observed=observed, found=trace, **stamp)
            if not trace and old and old["seq"] > row["seq"]:
                audit = {**old["payload"], "stay": stay}
            errands.claim(conn, row["seq"])
            recs.append(ledger.record(AUDIT_REMEMBER, key, audit, t))
            changes.verify(conn, recs, memory.append(files, conn, recs))
        if made:
            memory.publish(files, conn)
    app.catch_up()
    return outcome
