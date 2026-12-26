"""你改了它定的东西（docs/秘书后台.md「它怎么学」）：每改一处写一条更正记录（chat.correction，记在入口名下），挂到那条决定上。

算你改了它定的东西的，只有这几样：
  App 里对提醒：取消；到点以前改时间（到点以后的推后、标完成、跳过下一次是正常用，不算）
  App 里撤销“记下了”
  在两个文件里、在 App「记住的事」那一页改、去掉它记下的条目（来源是你说的、学来的那些；你亲手写的、改过的是你自己的字，不算）。
  去掉了又写回来（App 里点“撤回”）：去掉那一下记一版 status undone，不再算数
  在对话里说的（correct.py）：“刚才那个提醒不用了”“这个别跟进”“改成下午三点”“取快递那条改成寄快递”
  “不是这个意思”。改内容（reword）的只记，不问“以后都这样吗”：一件事写什么，归纳不出以后的做法
  重复的提醒：改了以后每一次的（scope every，before、after 是两条规则）照一次性的改时间算；只挪这一次的（scope once）、
  跳过某一次的（skip）是正常用，记（要能撤销），不算
  办事（./do）时填过的一格，后来照你的话换了一个值（errands.py）。记着是哪个网站的、给谁办的
一条更正记录里有：你做了什么（action）、原来是什么（before）、改成什么（after）、原因（reason，你说了才有）、在哪改的
（where：app / 对话的哪一轮 / file / errand）、挂的决定（decision_id，没有决定的提醒是 null）、算不算“它错了”（counts）。
counts：只有改的是它自己定的（决定的依据是 found、self）、照你的习惯定的（habit），或者撤销、改写了它记下的条目，或者办事时它猜的、推的，才算；你取消自己明说的提醒也记，但不算。
在对话里改的能撤销（“改了”旁边那个按钮，correct.undo）：照 restore 改回去，这条记一版 status undone，不再算数。
跟着它挂的决定、改的那条提醒（那条记忆）删（erase.py）；在对话里说的，也跟着说它的那一轮删；办事的，也跟着照你的话重填的那一步删。
最外层的字段名避开检索收的那些（text、summary、name……，textview.text_of）；applied、restore 里面的检索不收，照提醒的字段名存。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from psycopg import Connection

from ..contracts import Move, Plan, Result, Target
from ..projections import errand as work
from . import CORRECTION, DECISION, REMINDER, SERVER, SOURCE, ledger, when
from .when import day_time

CANCEL, RETIME, SKIP, REWORD, UNDO, EDIT, REMOVE, REFILL = "cancel", "retime", "skip", "reword", "undo", "edit", "remove", "refill"
ONCE, ALWAYS = "once", "every"         # 重复的提醒改时间：只这一次、以后每一次
# 各种改法挂在哪种决定上（decisions.py 的 point）
POINTS = {CANCEL: ("remind", "heard", "followup"), RETIME: ("time",), SKIP: ("time",), REWORD: ("remind", "heard", "followup"),
          UNDO: ("remember",), EDIT: ("remember",), REMOVE: ("remember",)}
MINE = ("found", "self")
HIS = "habit"                          # 照你的习惯定的：你又改了，是那条习惯不对了
WHERE = {"app": "在 App 里", "chat": "在对话里说的", "file": "在文件里", "errand": "办事的时候说的"}
DROPPED = {"file": "在文件里删掉了", "app": "在 App 里去掉了"}      # 记住的一条没了（action remove）的 after


def decision_of(conn: Connection, *, points: tuple[str, ...], reminder_id: str | None = None,
                memory_ids: list[str] | None = None) -> dict | None:
    """挂到哪条决定：这条提醒（这条记忆，memory_ids：它自己和它是从哪几条挪来的）最近的、这几种的那条。"""
    key, vals = ("reminder_id", [reminder_id]) if reminder_id else ("memory_id", memory_ids)
    return conn.execute(
        "SELECT ext_id, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        f" AND payload->>'{key}' = ANY(%s) AND payload->>'point' = ANY(%s) ORDER BY seq DESC LIMIT 1",
        (SOURCE, DECISION, SERVER, vals, list(points))).fetchone()


def record(d: dict | None, action: str, target: dict, before: str, after: str, where: dict, reason: str | None,
           restore: dict, applied: dict, t: int, counts: bool, on: dict, errand: dict | None = None,
           scope: str | None = None) -> dict:
    """一条更正记录（ledger.record，和改动同一批写）。target：{kind, id}；applied：这次改成的几项（撤销时先认它们还在）；
    restore：撤销时改回去的几项。on：指到哪个对话、哪一轮、哪条提醒（备忘）、哪条记忆——有挂的决定就照决定的抄，
    删除（erase.py）按这几项删决定的时候一起删到它。errand：办哪件事、哪一步照你的话重填的。
    scope：改时间，只这一次（once）还是以后每一次（every，重复的才有）；没说的是 null。"""
    cid, p = str(uuid.uuid4()), (d or {}).get("payload") or {}
    link = {k: p.get(k) for k in ("conversation_id", "turn", "memo")} if d else on
    return ledger.record(CORRECTION, cid, {
        "correction_id": cid, "decision_id": d and d["ext_id"], "point": p.get("point"), "basis": p.get("basis"),
        "counts": counts, "action": action, "scope": scope, "target": target, "before": before, "after": after, "reason": reason,
        "where": where, "applied": applied, "restore": restore, "status": "done", "undone": None, "created_ms": t,
        "conversation_id": link.get("conversation_id"), "turn": link.get("turn"), "memo": link.get("memo"),
        "reminder_id": target["id"] if target["kind"] == REMINDER else None, "errand": errand,
        "memory_id": None if target["kind"] in (REMINDER, work.STEP) else target["id"]}, t)


def _day(ms: int, p: dict, now: datetime) -> str:
    return day_time(datetime.fromtimestamp(ms / 1000, when.zone(p["tz"])), now)


ORIGIN = {"asked": "你明说要提醒的", "heard": "我从口述备忘里听出来的", "inferred": "我自己要回头问你的跟进"}
ENDED = timedelta(days=14)      # 响过的、办完的、取消的，这么久以内动过的还列


# 给本机答的清单（reminders）里谁要的：秘书自己写成「秘书」，不写「我」。写「我」，它答的时候当成过是他自己定的。correct.py 给它挑编号的那几行用 ORIGIN
WHOSE = {"asked": "他明说要提醒的", "heard": "他没叫提醒，是秘书自己从他的口述备忘里听出来的", "inferred": "他没叫提醒，是秘书自己要回头问他的跟进"}
STATES = WAITING, UNSAID, RANG, DONE, PUT_AWAY, CANCELLED = (
    "还没到点", "到点了还没说", "到点提醒过", "办完了", "秘书自己收起来的，他没说办完", "取消了")


def ref(r: dict) -> dict:
    """总账的一行 → 用到的资料里的一项（网关的 found）。"""
    return {"kind": r["kind"], "seq": r["seq"], "t": r["t_event"].isoformat()}


def coming(p: dict) -> bool:
    """还没说的。"""
    return p["status"] == "active" and (p["fired_ms"] is None or p["fired_ms"] < p["due_ms"])


def state(p: dict, now: datetime, he: str = "他") -> tuple[str, str]:
    """一条提醒现在怎么样：（状态，后面跟的那一句）。he：给模型看的写「他」，对他说的写「你」。
    它自己收起来的不是「办完了」：他没说过。到点了还压着的不是「还没到点」。重复的响完最后一次的，办没办他没说。"""
    at = lambda ms: _day(ms, p, now)                          # noqa: E731
    rang = p["fired_ms"] and at(p["fired_ms"])
    if coming(p):
        if p["due_ms"] <= ledger.ms(now):
            return UNSAID, f"该在 {at(p['due_ms'])} 说"
        return WAITING, ((f"{p['repeat']['text']}提醒，下一次 " if p.get("repeat") else "定在 ") + at(p["due_ms"])
                         + (f"，上一次提醒是 {rang}" if rang else "" if p.get("repeat") else " 提醒"))
    if p["status"] == "active":
        return RANG, f"{rang}，办没办{he}没说"
    if p.get("done_by") == "repeat_end":
        return RANG, f"最后一次是 {rang}，后面没有了，办没办{he}没说"
    said = f"{rang} 提醒过" if rang else f"本来定在 {at(p['due_ms'])}"
    return (CANCELLED if p["status"] == "cancelled" else PUT_AWAY if p.get("done_by") else DONE), said


def shown(p: dict, now: datetime) -> str:
    """一条提醒写给他看的一行，照记录写（回答后面列的，问他是哪一条的）：交表：12 月 28 日（星期一）15:00"""
    due, rang = _day(p["due_ms"], p, now), p["fired_ms"] and f"{_day(p['fired_ms'], p, now)} 提醒过"
    if coming(p):
        return f"{p['text']}：{p['repeat']['text'] + '，下一次 ' if p.get('repeat') else ''}{due}"
    ended = "取消了" if p["status"] == "cancelled" else "办完了" if not p.get("done_by") else "后面没有了" if p["done_by"] == "repeat_end" else "我自己收起来的，你没说办完"
    return f"{p['text']}：" + (rang if p["status"] == "active" else f"{ended}，{rang or f'本来定在 {due}'}")


def reminders(conn: Connection, now: datetime) -> list[tuple[str, str, dict, str]]:
    """他的提醒清单，给本地模型看：[(编号, 一行, 是哪条记录 {kind, seq, t}, 写给他看的一行（shown）)]。还没说的全部，再加最近响过、办完、取消的，每样按到点的先后。
    状态写在最前面，时间带星期。为什么这样不在这里写：他问了才拿（why.py）。"""
    rows = conn.execute("SELECT c.reminder_id AS id, r.seq, r.kind, r.t_event, r.payload, r.t_captured FROM chat_reminders c JOIN records r ON r.seq = c.record_seq"
                        " WHERE r.erased_by IS NULL ORDER BY c.due_ms").fetchall()
    groups: dict[str, list[tuple[str, str, dict, str]]] = {x: [] for x in STATES}
    for r in rows:
        p = r["payload"]
        now_, said = state(p, now)
        if now_ not in (WAITING, UNSAID) and r["t_captured"] < now - ENDED:
            continue
        groups[now_].append((r["id"], f"{now_}：{p['text']}（{said}；{WHOSE[p['origin']]}）", ref(r), shown(p, now)))
    return [x for g in groups.values() for x in g]


def of_reminder(conn: Connection, p: dict, change: dict, where: dict, reason: str | None, now: int,
                scope: str | None = None, after: str | None = None, alone: bool = False) -> dict | None:
    """改一条提醒（p：改以前的版本）。取消、到点以前改时间、改内容：一条更正记录；别的（推后、标完成、跳过、
    改成和原来一样的）：None。改内容的 applied、restore 只有 text，和改时间的几项不重叠：先后改了两样，撤销一样，另一样还在。
    在对话里说的改时间到点以后也写（“改了”要能撤销），只是不算数。
    重复的提醒在对话里改的时间（change 带 repeat，retime.py 算的）：scope 是只这一次还是以后每一次，没有的是跳过；
    一次性的提醒，他说了就这一次的，scope 也是只这一次。alone：他说了别的都照原来的。这两样都不算数：不是以后都这样。
    after：这一次改到什么时候、跳过了哪几次。before 是原来的规则。applied、restore 是下一次和规则两项。"""
    if p["status"] != "active":
        return None
    at = datetime.fromtimestamp(now / 1000, when.zone(p["tz"]))
    keys = ("text",) if "text" in change else ("due_ms", "repeat") if "repeat" in change else ("status", "due_ms", "fired_ms", "done_ms")
    if change.get("status") == "cancelled":
        action, before, after, early = CANCEL, f"提醒「{p['text']}」（{_day(p['due_ms'], p, at)}）", "取消了", True
    elif "repeat" in change:
        action, before, early = RETIME if scope else SKIP, p["repeat"]["text"], scope == ALWAYS
        after = after or change["repeat"]["text"]
    elif "due_ms" in change and change["due_ms"] != p["due_ms"]:
        early = (p["due_ms"] > now and (p["fired_ms"] or 0) < p["due_ms"]          # 重复的提醒到点以后推后这一次：不算
                 and not (p.get("repeat") and p["fired_ms"] and change["due_ms"] < p["due_ms"]))
        if not early and where["by"] != "chat":
            return None
        action = RETIME
        before, after = (_day(x["due_ms"], p, at) for x in (p, change))
    elif "text" in change and change["text"] != p["text"]:
        action, before, after, early = REWORD, p["text"], change["text"], True
    else:
        return None
    d = decision_of(conn, points=POINTS[action], reminder_id=p["reminder_id"])
    counts = bool(d) and d["payload"]["basis"] in (*MINE, HIS) and early and not alone and scope != ONCE
    return record(d, action, {"kind": REMINDER, "id": p["reminder_id"], "line": p["text"]}, before, after, where, reason,
                  {k: p.get(k) for k in keys}, {k: {**p, **change}.get(k) for k in keys}, now, counts,
                  {"conversation_id": p["conversation_id"], "turn": p.get("turn"), "memo": p.get("memo")}, scope=scope)


def of_memory(conn: Connection, e: dict, action: str, after: str, where: dict, t: int, restore: dict | None = None,
              reason: str | None = None) -> dict | None:
    """撤销、改写、删一条它记下的（e：改以前的那一版，来源是你说的、学来的）；你亲手写的、改过的：None。"""
    if e["origin"]["by"] not in ("said", "learned"):
        return None
    d, said = decision_of(conn, points=POINTS[action], memory_ids=ledger.came_from(conn, e)), e["said_in"] or {}
    return record(d, action, {"kind": e["kind"], "id": e["id"], "line": e["line"]}, e["line"], after, where, reason,
                  restore or {}, {"status": "removed"} if action == UNDO else {}, t, True,
                  {"conversation_id": said.get("conversation_id"), "turn": said.get("turn")})


def of_errand(d: dict, p: dict, link: dict, t: int) -> dict:
    """办事时填过的一格，照你的话换了一个值（d：原来填它的那条决定；p：重填的那一步 errand.step；link：{id, step}）。
    target 里写着是哪个网站的、说的是谁（whose：依据说的是别人才有，errand/gate.py）：同一个网站、同一个人的同一格才算一样的（learn._box）。"""
    old = d["payload"]
    return record(d, REFILL, {"kind": work.STEP, "id": old["errand"]["step"], "line": work.name(p), "site": p["site"], "whose": p.get("whose")}, old["detail"]["value"], p["value"],
                  {"by": "errand", "said": p["cites"][0]["line"]}, None, {}, {}, t, old["basis"] in MINE or not old["detail"]["exact"], {}, link)


# ───────────── 读 ─────────────

def heads(conn: Connection, where: str = "", args: tuple = ()) -> list[dict]:
    """更正记录的当前版本（撤销过的是 undone 那一版）。"""
    return conn.execute(
        "SELECT DISTINCT ON (r.ext_id) r.seq, r.ext_id, r.t_event, r.payload FROM records r WHERE r.source_id = %s"
        f" AND r.kind = %s AND r.device_id = %s AND r.erased_by IS NULL{where}"
        " ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC", (SOURCE, CORRECTION, SERVER, *args)).fetchall()


def head(conn: Connection, cid: str) -> dict | None:
    rows = heads(conn, " AND r.ext_id = %s", (cid,))
    return rows[0] if rows else None


def dropping(conn: Connection, mid: str) -> list[dict]:
    """去掉、撤销记住的这一条的、还算数的更正（写回来的时候标成 undone，memory.rewritten）。"""
    return [r for r in heads(conn, " AND r.payload->>'memory_id' = %s AND r.payload->>'action' = ANY(%s)", (mid, [REMOVE, UNDO]))
            if r["payload"]["status"] == "done"]


def _timing(p: dict) -> str:
    """改时间改了什么：从 A 改到 B；重复的：从「每天 08:00」改成「每天 09:00」；这一次改到 B（跳过哪一次），以后还是每天 08:00。"""
    if p.get("scope") == ALWAYS:
        return f"从「{p['before']}」改成「{p['after']}」"
    if p["action"] == SKIP or p.get("scope") == ONCE and "repeat" in p["applied"]:
        return f"{'跳过' if p['action'] == SKIP else '这一次改到 '}{p['after']}，以后还是{p['before']}"
    return f"从 {p['before']} 改到 {p['after']}" + ("（只这一次）" if p.get("scope") == ONCE else "")


def what(p: dict) -> str:
    """改了什么，一句（不带原因、在哪改的）。"""
    return {CANCEL: "取消了这条提醒", RETIME: ("" if p.get("scope") == ONCE else "时间") + _timing(p), SKIP: _timing(p),
            REWORD: f"内容从「{p['before']}」改成「{p['after']}」", UNDO: "撤销了这一条",
            EDIT: f"{WHERE[p['where']['by']]}把「{p['before']}」改成「{p['after']}」", REMOVE: p["after"] + ("这一行" if p["where"]["by"] == "file" else "这一条"),
            REFILL: f"从「{p['before']}」改成「{p['after']}」"}[p["action"]]


def phrase(p: dict) -> str:
    """“它替你定的”那一页，决定下面那一句：你改了：取消了这条提醒（原因：那天不在家），在 App 里。"""
    a = p["action"]
    out = "你改了：" + what(p) + (f"（原因：{p['reason']}）" if p["reason"] else "")
    if a not in (EDIT, REMOVE):
        out += "，" + WHERE[p["where"]["by"]] + (f"「{p['where']['said']}」" if a == REFILL else "")
    return out + ("（后来又撤销了）" if p["status"] == "undone" else "")


def operation(a) -> str:
    """Describe a validated action without echoing free text as a trusted receipt."""
    if isinstance(a, Move):
        label = "单次改期" if a.scope == "once" else "系列改期"
        try:
            return f"{label}到 {datetime.fromisoformat(a.schedule.at):%Y-%m-%d %H:%M}"
        except ValueError:
            return label
    return {"rename": "改名", "skip": "跳过本次", "cancel": "取消提醒", "remind": "创建提醒",
            "remember": "记录记忆", "forget": "移除记忆"}[a.tool]


def unapplied(plan: Plan | None, failure: Result) -> list[str]:
    """Whole-batch rollback. Report each proposed edit in its original order."""
    if not plan or sum(isinstance(a, Target) and a.tool != "forget" for a in plan.actions) < 2:
        return []
    reason = {
        "conflicting_edits": "对同一提醒的修改有冲突，无法同时满足，也没有指定优先顺序",
        "duplicate_action": "同一批中有重复操作，无法确定是否需要重复执行",
        "stale": "提醒已在别处修改，当前版本与计划不一致",
        "invalid_version": "计划使用的版本与当前提醒不一致",
        "inactive": "目标提醒已不在使用",
        "not_found": "找不到指定的提醒",
        "forbidden": "其中一项受禁令限制，整批保持原样",
        "tool_unavailable": "这次需要的操作没有全部启用",
        "invalid_series": "系列改期需要重复提醒和新的重复规则",
        "occurrence_exists": "目标时间已有这条提醒的另一次安排",
    }.get(failure.code, "这批操作未能通过校验，所有修改均未提交")
    return [f"{operation(a)}未执行。{reason}。" for a in plan.actions]


def said(p: dict) -> str:
    """对话里那一轮下面“改了：……”那一句。"""
    t = p["target"]
    return {CANCEL: f"取消了{p['before']}", SKIP: f"提醒「{t['line']}」{_timing(p)}",
            RETIME: f"提醒「{t['line']}」" + (_timing(p) if p.get("scope") else f"改到 {p['after']}"),
            REWORD: f"提醒「{p['before']}」改成「{p['after']}」", UNDO: f"撤销了记下的「{p['before']}」"}[p["action"]]


def obj(r: dict) -> dict:
    """App 看到的一条（同步里的 correction 条目，只有在对话里改的；PATCH /v1/corrections/{id} 的回答，哪里改的都行，接口 3.11）。"""
    p, w = r["payload"], r["payload"]["where"]
    return {"id": r["ext_id"], "action": p["action"], "line": said(p), "status": p["status"], "reason": p["reason"],
            "conversation_id": w.get("conversation_id"), "turn": w.get("turn"), "created_ms": p["created_ms"],
            "changed_ms": ledger.ms(r["t_event"])}


def brief(r: dict) -> dict:
    """决定记录下面带的一条（GET /v1/decisions）。"""
    p = r["payload"]
    return {"id": r["ext_id"], "action": p["action"], "line": phrase(p), "reason": p["reason"], "where": p["where"]["by"],
            "counts": p["counts"], "status": p["status"], "created_ms": p["created_ms"]}


def attach(conn: Connection, decisions: list[dict]) -> None:
    """给每条决定（decision_obj）带上挂在它上面的更正（新的在后）。"""
    ids = [d["id"] for d in decisions]
    by: dict[str, list] = {}
    for r in sorted(heads(conn, " AND r.payload->>'decision_id' = ANY(%s)", (ids,)), key=lambda r: r["payload"]["created_ms"]):
        by.setdefault(r["payload"]["decision_id"], []).append(brief(r))
    for d in decisions:
        d["corrections"] = by.get(d["id"], [])


def counted(conn: Connection, start: datetime, end: datetime) -> list[dict]:
    """这段时间里改了它自己定的、它记下的（没撤销的）。照你的习惯定的不是它自己定的，不在里面。"""
    return [r for r in heads(conn, " AND (r.payload->>'counts')::boolean") if r["payload"]["status"] == "done" and r["payload"]["basis"] != HIS
            and ledger.ms(start) <= r["payload"]["created_ms"] < ledger.ms(end)]
