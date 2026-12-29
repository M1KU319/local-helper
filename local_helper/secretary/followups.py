"""Local follow-up planning and checks at delivery. Quiet hours and quotas remain scheduler constraints."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from .. import agent, erase
from ..contracts import HISTORY, Conflict, FollowupChoice, FollowupQuery, Followups, Memo, MemoChoice, Result, Schedule
from ..gateway import HISTORY_CHARS, Erased, Stale, error_text
from ..inference import BadAnswer, ContextLimit, ModelUnavailable, schema
from . import (AUDIT_FOLLOWUP, AUDIT_INFERRED, MESSAGE, PROACTIVE, REMINDER, SOURCE, TRUSTED_SQL, again, authority, catalog, consent, decisions, inputs, ledger, memory,
               kernel, receipts, rules, tools, when)
from .when import day_time

if TYPE_CHECKING:
    from .heartbeat import Limits

CANCELLED = 20       # 最多列多少条你取消了的跟进
CANCELLED_DAYS = 30  # 多少天里取消的
LATER = 20           # 到点时最多看后来的多少条消息
FOLLOWUP_VERSION = "followup-8"


FOLLOWUP_SCHEMA = schema(done={"type": "boolean"}, message={"type": "string"}, alert={"type": "string"})
FOLLOWUP_SCHEMA_H = schema(done={"type": "boolean"}, message={"type": "string"}, alert={"type": "string"},
                           habit=memory.HABIT_PROP)


def fitted(texts: list[str]) -> list[str]:
    """几条消息放进提示词，一共最多 HISTORY_CHARS 字（一条最长 2 万字，几条长的就超过模型的上下文）：短的整条留；长的各留一样多，留头留尾，写着中间少了多少。"""
    left, cap = HISTORY_CHARS, 0
    for i, n in enumerate(sorted(map(len, texts))):
        cap = left // (len(texts) - i)
        if n > cap:
            break
        left -= n
    half = cap // 2
    return [t if len(t) <= cap else f"{t[:half]}（中间 {len(t) - 2 * half} 字没列）{t[-half:]}" for t in texts]


def version(base: str, hs: list[dict]) -> str:
    return base + (f"+{memory.HABITS_VERSION}" if hs else "")


def cancelled(conn, now: datetime) -> list[dict]:
    """你最近 30 天取消了的跟进（origin inferred，当前版本是 cancelled），后取消的在前：说的是什么（text），是总账里的哪一行。"""
    since = now - timedelta(days=CANCELLED_DAYS)
    return conn.execute(
        "SELECT r.seq, r.kind, r.ext_id, r.t_event, r.payload->>'text' AS text FROM records r WHERE r.source_id = %s AND r.kind = %s"     # App 改的记在手机名下
        " AND r.erased_by IS NULL AND r.payload->>'origin' = 'inferred' AND r.payload->>'status' = 'cancelled'"
        " AND r.t_event >= %s AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
        " AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        " ORDER BY r.t_event DESC LIMIT %s", (SOURCE, REMINDER, since, CANCELLED)).fetchall()


def check_due(ans: dict) -> dict:
    done, msg, alert = ans.get("done"), ans.get("message"), ans.get("alert")
    if not (isinstance(done, bool) and isinstance(msg, str) and isinstance(alert, str) and (done or msg.strip())):
        raise BadAnswer("跟进的回答不对", json.dumps(ans, ensure_ascii=False))
    return {"done": done, "message": msg.strip(), "alert": alert.strip()[:60]}


def _local(ms: int, tz) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz)


def active(conn) -> list[dict]:
    """提供尚未响铃的提醒。是否同一件事由 Agent 根据来源及时间判断。"""
    rows = [dict(r, text=p["text"], due_ms=p["due_ms"]) for r in again.active(conn)
            if again.coming(p := r["payload"])]
    return sorted(rows, key=lambda r: r["due_ms"])


def plan_background(app, assistant, context, since, trace, observed, *, source_check, validate, followup_at=None):
    """Share the read boundary between follow-up planning and the earlier memo extraction step."""
    infer = followup_at is not None

    def checked(read):
        def load(conn):
            source_check(conn)
            if erase.wiped(conn, since):
                raise Stale("跟进依据有删除")
            return read(conn)
        return kernel.consistent_read(app, load)

    def inventory(conn):
        habits = memory.governing(conn)
        listing = consent.offer(conn, active(conn), since) if infer else []
        stopped = consent.offer(conn, cancelled(conn, followup_at), since) if infer else []
        return kernel.blocked(habits), listing, stopped, consent.offer(conn, habits, since)

    forbidden, listing, stopped, permitted = checked(inventory)
    candidates = {"memory": {e["id"]: e["seq"] for e in permitted}}
    if infer:
        candidates["reminders"] = {r["ext_id"]: r["seq"] for r in listing}
    policy = assistant.policy
    if policy.context_mode == "catalog":
        listing, permitted = [], []
    reminders = [dict(id=r["ext_id"], text=r["text"], due_ms=r["due_ms"]) for r in listing]
    preferences = [dict(id=e["id"], line=memory.told(e)) if infer else e["line"] for e in permitted]
    if policy.context_mode == "adaptive" and len(json.dumps([reminders, preferences], ensure_ascii=False)) > policy.initial_chars:
        listing, permitted, reminders, preferences = [], [], [], []
    context["habits"] = preferences
    if infer:
        context.update(active=reminders, cancelled=[dict(id=r["ext_id"], text=r["text"], at=r["t_event"].isoformat())
                                                    for r in stopped])
    if policy.context_mode != "full":
        context["catalog"] = {resource: len(rows) for resource, rows in candidates.items()}
    offered = {}
    snapshot = catalog.Snapshot(since, {}, set(), context, set())

    def eligible(conn, resource):
        rows, key = (memory.governing(conn), "id") if resource == "memory" else (active(conn), "ext_id")
        current = [r for r in rows if candidates[resource].get(r[key]) == r["seq"]]
        return {r[key]: r for r in consent.offer(conn, current, since)}

    initial_ids = {"memory": {e["id"] for e in permitted}, "reminders": {r["ext_id"] for r in listing}}
    first = True

    def recheck(conn):
        # Previously delivered data can reappear in retry feedback.
        for resource, versions in candidates.items():
            exposed = initial_ids[resource] | (snapshot.versions.keys() & versions.keys())
            if exposed and not exposed <= eligible(conn, resource).keys():
                raise Conflict("stale", retryable=False)
        if stopped and consent.closed(conn, stopped, since):
            raise Conflict("stale", retryable=False)
        if first:
            return consent.given(conn, listing + stopped + permitted, since)

    def admit():
        nonlocal first
        sources = checked(recheck)
        # Only update observation state after the read transaction has succeeded.
        if first:
            first = False
            snapshot.sources.update(sources)
            offered.update(memory.offered(permitted))
            observed.extend([r["ext_id"] for r in listing + stopped] + list(offered))
            snapshot.observed.update(observed)

    def query(request: FollowupQuery):
        # This background task may read only the shareable pending versions it started with.
        def fetch(conn):
            available = eligible(conn, request.resource)
            ids = set(available)
            if request.ids is not None:
                ids.intersection_update(request.ids)
            scope = request.model_copy(update={"ids": sorted(ids)})
            return available, catalog.page(conn, None, snapshot, scope)

        available, (page, deliver) = checked(fetch)
        selected = {x["id"]: available[x["id"]] for x in page["items"]}
        if any(selected[x["id"]]["seq"] != x["version"] for x in page["items"]):
            raise Conflict("stale", retryable=False)
        selected_habits = selected if request.resource == "memory" else {}
        fields = ("id", "version", "created_ms", "modified_ms")
        if request.resource == "memory":
            page["items"] = [dict({k: x[k] for k in fields}, line=memory.told(selected[x["id"]])) for x in page["items"]]
        else:
            page["items"] = [{k: x[k] for k in (*fields, "text", "due_ms")} for x in page["items"]]
        if "missing" in page:
            if request.ids is None:
                del page["missing"]
            else:
                page["missing"] = sorted(set(request.ids) - {x["id"] for x in page["items"]})

        def observe():
            if not checked(lambda conn: selected.keys() <= eligible(conn, request.resource).keys()):
                raise Conflict("stale", retryable=False)
            offered.update(selected_habits)
            observed.extend(key for key in selected if key not in snapshot.observed)
            deliver()
        return page, observe

    name, contract = ("infer", Followups) if infer else ("memo", Memo)
    if assistant.policy.read_steps:
        contract = FollowupChoice if infer else MemoChoice
    outcome = agent.structured(assistant, name, context, contract, lambda plan: validate(plan, forbidden, offered),
                            trace, before_dispatch=admit, query=query if assistant.policy.read_steps else None)
    if outcome.code in {"revoked", "stale", "context_limit", "concurrent_update"}:
        raise Conflict(outcome.code, retryable=False, **outcome.evidence)
    if outcome.code != "validated":
        raise BadAnswer(outcome.code)
    return snapshot.sources


def propose(app, assistant, segments, zone, history, since, trace, observed, *, source_check, names=None, message: inputs.Message | None = None):
    """One local judgement across the signed turn or memo segments, including cancellations."""
    now = app.now()
    text = "\n".join(s["text"] for s in segments)
    context = dict(segments=segments, history=history, zone=zone.key, now=now.astimezone(zone).isoformat())
    if names is not None:
        context["names"] = names
    ready = []

    def validate(plan, forbidden, offered):
        if plan.followups:
            if message:
                message.require("followup")
            elif not text.strip():
                raise Conflict("no_instruction", retryable=False)
        if plan.followups and "followup" in forbidden:
            raise Conflict("forbidden", policy=forbidden["followup"], retryable=False)
        batch = []
        targets = set()
        for item in plan.followups:
            if not 0 <= item.segment < len(segments):
                raise Conflict("invalid_segment", segment=item.segment)
            tools.line(item.what)
            spec = Schedule(at=item.when, zone=zone.key, repeat=None, until=None)
            w = tools.schedule(spec, now)
            key = item.segment, item.what, ledger.ms(w.due)
            if key in targets:
                raise Conflict("duplicate_action", segment=item.segment)
            targets.add(key)
            if item.habit is not None and item.habit not in offered:
                raise Conflict("invalid_habit_reference", target=item.habit)
            batch.append((item, w, offered.get(item.habit)))
        ready.extend(batch)
        return Result("validated", {"count": len(batch)})

    shown = plan_background(app, assistant, context, since, trace, observed,
                            source_check=source_check, validate=validate, followup_at=now)
    return ready, shown


def dependencies(items):
    """Bind the cited ids to versions delivered by the host. Other context is provenance only."""
    versions = {habit["id"]: habit["seq"] for _, _, habit in items if habit is not None}
    return [{"versions": versions}] if versions else []


def skip_changed(out, exc):
    """The original transaction, including any memo claim, was rolled back."""
    if exc.result.code != "stale" or exc.result.evidence.get("resource") != "habit":
        raise exc
    check, = out["dependencies"]
    check.update(skipped="stale", **exc.result.evidence)
    out.update(skipped="stale", made=[])
    for k in ("items", "effects", "lines"):
        if k in out:
            out[k] = []


def infer(app, conversation: str, turn: int, text: str, tz: str, t_ms: int, message_id: str | None = None) -> None:
    assistant = app.assistant
    t0, zone = time.monotonic(), when.zone(tz)
    trace, recs, made, observed = [], [], [], []
    key = f"{conversation}/{turn}"
    stamp = dict(model=assistant.name, prompt=f"infer-{assistant.policy.version}")
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        if ledger.head(conn, AUDIT_INFERRED, key):
            return
        source = ledger.question(conn, conversation, turn)
        if not source:
            raise Erased(key)
        if (source["ext_id"], source["payload"]["text"], source["payload"]["tz"], ledger.ms(source["t_event"])) != (
                message_id, text, tz, t_ms):
            raise Conflict("unauthorized", retryable=False)
        answer = ledger.turn_head(conn, conversation, turn)
        enabled = assistant.policy.auto_followup and (not answer or answer["payload"].get("auto_followup", True))
        before = conn.execute(
            f"SELECT r.ext_id, r.payload, (r.payload->>'turn')::int AS turn FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL"
            f" AND r.payload->>'conversation_id' = %s AND (r.payload->>'turn')::int < %s AND {TRUSTED_SQL}"
            " ORDER BY (r.payload->>'turn')::int DESC LIMIT %s", (SOURCE, MESSAGE, conversation, turn, min(assistant.policy.history, HISTORY))).fetchall() if enabled else []
    if not enabled:
        # Persist the choice in the same completion marker the restart path consults.
        skipped = dict(conversation=conversation, turn=turn, found=[], observed=[], made=[], items=[], effects=[],
                       usage={}, error=None, took_ms=0, skipped="profile", **stamp)
        app.write([ledger.record(AUDIT_INFERRED, key, skipped, ledger.now_ms())], since=since,
                  conv=conversation, message_id=message_id)
        return
    failure = skipped = None
    items = []
    try:
        message = inputs.stored(source["payload"])
        current = message.view(message_id, current=True)
        current.update(id=0, at=_local(t_ms, zone).isoformat(), text=current.pop("user"))
        history = []
        for r in reversed(before):
            prior = inputs.stored(r["payload"])
            history.append(prior.view(r["ext_id"]) if prior.references else prior.user)

        def source_check(conn):
            live = ledger.question(conn, conversation, turn)
            if not live or live["seq"] != source["seq"]:
                raise Erased(key)
            authority.device(conn, live["device_id"])

        items, sources = propose(app, assistant, [current], zone, history, since, trace, observed,
                                 source_check=source_check, message=message)
        sources.update((conversation, r["turn"]) for r in before)
        for item, w, habit in items:
            rid, t = str(uuid.uuid4()), ledger.now_ms()
            p = dict(reminder_id=rid, conversation_id=conversation, text=item.what, due_ms=ledger.ms(w.due),
                     tz=tz, status="active", fired_ms=None, turn=turn, created_ms=t, origin="inferred",
                     when=item.when, how=w.how, repeat=None, seen=consent.pack(sources | {(conversation, turn)}), **stamp)
            recs += [ledger.record(REMINDER, rid, p, t), *decisions.of_reminder(p, message_id=message_id, said_ms=t_ms, habit=habit)]
            made.append(dict(reminder_id=rid, what=item.what, due=w.due.isoformat()))
    except Conflict as exc:
        if exc.result.code == "stale":
            # The source changed. Finalize once with no effects. Do not retry
            # this snapshot or present a model error for an undelivered prompt.
            skipped = exc.result.code
        elif exc.result.code == "context_limit":
            failure = exc
        else:
            raise
    except (BadAnswer, ContextLimit) as exc:
        failure = exc
    effects = [dict(tool="followup", id=x["reminder_id"], created=True) for x in made]
    rec = dict(conversation=conversation, turn=turn, found=trace, observed=observed, made=made, usage=trace[-1]["usage"],
               effects=effects, items=receipts.committed(effects),
               error=str(failure) if failure else None, took_ms=round((time.monotonic()-t0)*1000), **stamp)
    if skipped:
        rec["skipped"] = skipped
    rec["dependencies"] = dependencies(items)
    audit = ledger.record(AUDIT_INFERRED, key, rec, ledger.now_ms())
    try:
        app.write([*recs, audit], since=since, conv=conversation, message_id=message_id)
    except Conflict as exc:
        skip_changed(rec, exc)
        app.write([audit], since=since, conv=conversation, message_id=message_id)
    if failure:
        raise failure


def due(app, now: datetime) -> list[str]:
    """到点、还没处理的推断跟进，先到的在前。"""
    app.catch_up()
    with app.pool.connection() as conn:
        return [r["reminder_id"] for r in conn.execute(
            "SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred' AND status = 'active' AND fired_ms IS NULL"
            " AND due_ms <= %s ORDER BY due_ms", (int(now.timestamp() * 1000),))]


def hold(app, rid: str, now: datetime, daily: int, way: rules.Way) -> None:
    """到点的跟进今天说满了（心跳不处理它）：写一条决定记录（held），一条跟进只写一次。way：条数照的哪条习惯。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        h = ledger.head(conn, REMINDER, rid)
        if h is None or decisions.has_held(conn, rid):
            return
    p = h["payload"]
    try:
        app.write([decisions.held(p, "quota", now, daily, way)], since=since, conv=p["conversation_id"], reminder_id=rid)
    except Erased:                                    # 这一刻有记录被彻底删了：下一次心跳再写
        pass


def handle(app, rid: str, now: datetime, limits: Callable[[date], Limits]) -> str:
    """处理一条到点的跟进：已经办了就悄悄标完成，否则发一条。返回 done / sent / skipped（期间被改了、被彻底删了）。
    问模型的那一会儿里你改了它（换了内容、改了时间、取消了）、有记录被彻底删了：什么都不写，下一次心跳照新的来。
    limits：哪一天只在几点到几点说（heartbeat.limits）。到点以后第一次心跳不在那天的时段里、这时在：消息是等到时段开始才发的，另写一条决定记录。"""
    assistant, t0 = app.assistant, time.monotonic()
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        h = ledger.head(conn, REMINDER, rid)
        if h is None or "followup" in kernel.blocked(memory.habits(conn)):
            return "skipped"
        p = h["payload"]
        if p["status"] != "active" or p["fired_ms"] is not None or p["due_ms"] > now.timestamp() * 1000:
            return "skipped"
        conv, zone, made = p["conversation_id"], when.zone(p["tz"]), datetime.fromtimestamp(p["created_ms"] / 1000, timezone.utc)
        if p.get("memo"):                             # 从口述备忘筛出来的：原话是备忘里说那件事的几段
            from .memos import excerpt
            origin, said = excerpt(conn, p["memo"])
            assistant = app.using(p["memo"]["source_id"])
            said_at = f"{day_time(said.astimezone(zone))} 在口述备忘里"
        else:
            q = ledger.question(conn, conv, p["turn"])
            said = q["t_event"] if q else made
            origin, said_at = (q["payload"]["text"], f"{day_time(said.astimezone(zone))} ") if q else (None, "")
        # 只给模型看的那几条习惯（程序照办的不给，受限来源不自动加入）
        hs = consent.offer(conn, memory.for_model(memory.habits(conn)), since)
        # 他的话：说了那件事以后说的都算，早于建这条的也算（断网攒着的几句一起到、备忘转得晚）。秘书主动发的：建了这条以后的才算。
        # “记下了什么”（reason memo）不算：它说的是“到时候来问你”，不是问过了；没答完的那一轮
        # 建了什么（made）也不是；后台出了什么毛病（job_failed）和他的事无关
        later = conn.execute(
            f"SELECT r.seq, r.kind, r.ext_id, r.t_event, r.payload->>'text' AS t FROM records r WHERE r.source_id = %s AND r.kind = ANY(%s)"
            f" AND r.erased_by IS NULL AND r.payload->>'conversation_id' = %s AND {TRUSTED_SQL}"
            f" AND r.t_event > CASE WHEN r.kind = %s THEN %s ELSE %s END"
            " AND coalesce(r.payload->>'reason', '') NOT IN ('memo', 'made', 'job_failed') ORDER BY r.seq DESC LIMIT %s",
            (SOURCE, [MESSAGE, PROACTIVE], conv, MESSAGE, said, made, LATER)
        ).fetchall()
        # 写出来的那一句出自哪里：这条跟进（说它的那一轮、那条备忘在它的出处里）、后来的消息、习惯
        seen = consent.drawn(conn, [consent.ref(r) for r in [h, *later]], since) | consent.recalled(hs, since)
    lines = [f"[{r['t_event'].astimezone(zone):%m-%d %H:%M}] {'他' if r['kind'] == MESSAGE else '你（主动发的）'}：{t}"
             for r, t in zip(later[::-1], fitted([r["t"] for r in later[::-1]]))]
    read = [(r["kind"], r["ext_id"]) for r in later]       # 记在决定里：看了哪几条
    rec = {"reminder_id": rid, "observed": [rid, *(e["id"] for e in hs)], "conversation": conv, "later": len(lines), "decision": None, "message_id": None,
           "model": assistant.name, "prompt": version(FOLLOWUP_VERSION, hs), "usage": None, "took_ms": None, "error": None}
    try:
        ans, rec["usage"] = assistant.read("followup:habits" if hs else "followup", dict(
            said_at=said_at, origin=origin or "（找不到原话）", due=day_time(_local(p["due_ms"], zone)),
            what=p["text"], now=day_time(now.astimezone(zone)), later="\n".join(lines) or "（没有）",
            habits=memory.block(hs)), FOLLOWUP_SCHEMA_H if hs else FOLLOWUP_SCHEMA)
        app.model_ok()
        rec["raw"] = ans
        rec["model"], out = rec["usage"]["model"], check_due(ans)
        habit = memory.pick(ans.get("habit"), memory.offered(hs))
    except Exception as e:
        rec.update(error=error_text(e), took_ms=round((time.monotonic() - t0) * 1000))
        try:             # 出错原因里可能抄着模型复述的读过的话：这期间有记录被彻底删了，留底不写；出的错照样报
            app.write([ledger.record(AUDIT_FOLLOWUP, f"{rid}/{ledger.now_ms()}", rec, ledger.now_ms())], since=since, conv=conv,
                      reminder_id=rid)
        except Erased:
            pass
        raise
    t = int(now.timestamp() * 1000)
    try:                  # 问模型的这一会儿它自己、别的记录被彻底删了：什么都不写（Entrance.write）
        with app.reminder_lock:
            with app.pool.connection() as conn:
                cur = ledger.head(conn, REMINDER, rid)
            if cur is not None and cur["seq"] != h["seq"]:       # 这一会儿你改了它：不写，只留底
                rec["decision"] = "changed"
            elif out["done"]:
                rec["decision"] = "done"
                app.write([ledger.record(REMINDER, rid, {**p, "status": "done", "done_by": "followup"}, t),
                           decisions.follow(decisions.closed(p, read, rec["model"], rec["prompt"], t), habit)],
                          since=since, conv=conv, reminder_id=rid)
            else:
                rec["decision"] = "sent"
                mid = str(uuid.uuid4())
                slot = decisions.hold_slot(_local(p["due_ms"], now.tzinfo))
                then = limits(slot.date())
                waited = not rules.within(then.window, slot.hour) and rules.within(limits(now.date()).window, now.hour)
                held = [decisions.held(p, "window", now, then.window, rules.barring(then.window_way, slot.hour), message_id=mid)] if waited else []
                rec["message_id"] = app.say(conv, "followup", out["message"], out["alert"] or out["message"], since=since, seen=seen, reminder_id=rid,
                                            message_id=mid,
                                            also=[ledger.record(REMINDER, rid, {**p, "fired_ms": t}, t), *held])
        rec["took_ms"] = round((time.monotonic() - t0) * 1000)
        app.write([ledger.record(AUDIT_FOLLOWUP, f"{rid}/{ledger.now_ms()}", rec, ledger.now_ms())], since=since, conv=conv,
                  reminder_id=rid)
    except Erased:
        if rec["took_ms"] is None:                    # 有值：结论已经写进去了，只是这份留底没写
            return "skipped"
    return "skipped" if rec["decision"] == "changed" else rec["decision"]
