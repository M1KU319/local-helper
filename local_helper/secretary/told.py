"""一轮有了结果（答完了、没答完；他点了发的那一次重答好了、没重答成），告诉他一次（docs/秘书接口.md 第 4.1 节，说的是 server._tell）。
说给哪台设备、说什么、告诉过没有，都照总账认：告诉过一次记一笔 audit.told，入口什么时候停了，起来以后照它接着说。"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg import Connection

from . import (AUDIT_ASKED, AUDIT_CORRECT, AUDIT_REMEMBER, AUDIT_TOLD, LEARN, PUSH_SENT, SERVER, SOURCE, again, consent, correct, decisions,
               ledger, receipts, retime)

UNANSWERED = "你刚说的那句没答完，要办的可能也没办。打开看看，再说一遍。"      # 没答完：推送的、Mac 上弹出来的那一句
STEPS = {AUDIT_ASKED: "提醒", AUDIT_CORRECT: "改", AUDIT_REMEMBER: "记住"}      # 一轮里他要办的分这三步认，每一步看完了写一条留底
START = "start"             # 头一笔 audit.told：从这时起记


@dataclass(frozen=True)
class Result:
    """一轮现在的结果。at_ms：他问的、点了发的那一刻，认是哪一个结果（擦掉几个字、另写了一版的还是它）。device_id：问的、点的那台设备，
    它同步到了 seq 就是取到了。
    answer：答的话，没答完、没重答成的是 None，说 line。got：这个结果已经推送到了哪几台。"""
    at_ms: int
    device_id: str
    seq: int
    answer: str | None
    line: str
    got: list[str]


def failed(conn: Connection, conv: str, turn: int) -> str:
    """没答完的一轮，说哪一句：办了一些的（made），办了几件、是不是都办了；什么都没办，叫他再说一遍。"""
    if line := again.said(conn, conv, turn):
        return line
    audit = again.outcome(conn, conv, turn)
    return _report(audit[0])[1] if audit else UNANSWERED


def _report(outcome):
    """Use verified effects and the original reminder receipts. No plans, memory text or questions."""
    if not outcome:
        return None, "这一轮没答完，操作结果暂时无法核实。请先核对记录。"
    lines, done = [], 0
    for item, effect in receipts.pairs(outcome):
        op, status = item.get("tool"), item.get("status")
        label = receipts.TOOLS.get(op, "操作")
        if status in ("executed", "unchanged"):
            label += " " + effect["id"]
            if extra := outcome["descriptions"].get(effect.get("correction") or effect["id"]):
                label += " " + extra
            done += int(status == "executed")
        elif item.get("id") in outcome["observed"]:
            label += " " + item["id"]
        state = receipts.STATUS.get(status, "结果未知")
        lines.append(f"{label} 未执行（{state}）" if status == "needs_input" else f"{label} {state}")
    if outcome.get("question") and not any(i.get("status") == "needs_input" for i in outcome.get("items", [])):
        lines.append("还有事项待补充")
    if not lines and outcome.get("error"):
        lines.append("操作未执行")
    if not lines:
        return None, UNANSWERED
    summary = (f"这一轮没答完，要办的 {done} 件已经办了" if done == len(lines)
               else "这一轮没答完，请查看各项操作结果。")
    intro = f"{done} 件已经办了，不用再说一遍。" if done else ""
    return "这一轮没答完。" + intro + "\n" + "\n".join(lines), summary


def detail(conn: Connection, conv: str, turn: int) -> str | None:
    audit = again.outcome(conn, conv, turn)
    if not audit:
        return None
    text, summary = _report(audit[0])
    return text if audit[0] else summary


def made(conn: Connection, conv: str, turn: int, since: int) -> tuple[str, str, set[consent.Source]] | None:
    """没答完的这一轮办了什么、还有什么没办：对话里的一段，推送的、Mac 上弹的一句（写死的，没有他的字），这一段出自哪里。
    什么都没办、已经说过了：None。since 见 again.told。"""
    if audit := again.outcome(conn, conv, turn):
        text, summary = _report(audit[0])
        if text and not again.said(conn, conv, turn):
            return text, summary, audit[1]
        return None
    done, seen = again.told(conn, conv, turn, since)
    if not done:
        return None
    rest, n = left(conn, conv, turn), f"{len(done)} 件"
    return (f"这一轮没答完。{n}已经办了，不用再说一遍：{'；'.join(done)}。" + (f"还没办的：{'；'.join(rest)}。" if rest else ""),
            f"这一轮没答完，办了 {n}，别的可能没办。打开看看" if rest else f"这一轮没答完，要办的 {n}已经办了", seen)


def left(conn: Connection, conv: str, turn: int) -> list[str]:
    """没答完的这一轮里还没办的，一样一句，不抄他的话（那句就在上面）。照三步的留底认：没建的提醒、没动的改动；哪一步出了错、断在半路没写留底，
    里面有没有要办的不知道，也算。空的：该看的都看完了，都办了。"""
    h = ledger.turn_head(conn, conv, turn)
    ran = h and h["payload"].get("remind_check")            # 哪几步要看（server.work）。没有：断在那以前，不知道
    ran = ran and {AUDIT_ASKED: ran["ran"], AUDIT_CORRECT: ran.get("correct"), AUDIT_REMEMBER: ran.get("remember")}

    def note(kind: str, n: int = turn) -> dict | None:
        x = ledger.head(conn, kind, f"{conv}/{n}")
        return x and x["payload"]
    notes = {k: note(k) for k in STEPS}
    unseen = {k for k, p in notes.items() if (p["error"] if p else ran is None or ran[k])}
    asked, fixed = notes[AUDIT_ASKED], notes[AUDIT_CORRECT]
    if fixed and fixed["found"] is None and (fixed["made"] or fixed["again"]):     # 以前改过几处，这一次没再认（correct._already）：照认完的那一轮的
        fixed = next((p for n in fixed["again"] if (p := note(AUDIT_CORRECT, n)) and p["made"] and p["local_note"]), None)
        unseen |= set() if fixed else {AUDIT_CORRECT}
    new = len(asked["pending_out"]) if asked else 0
    still = sum(x["why"] not in (correct.AS_IS, retime.SAME) for x in fixed["unclear"]) if fixed else 0
    return [*([f"有 {new} 条提醒没建，要的话再说一下哪天几点"] if new else []), *([f"有 {still} 处要改的没动，要你再说一遍怎么改"] if still else []),
            *([f"没看完这句话里有没有要{'、要'.join(x for k, x in STEPS.items() if k in unseen)}的，有就再说一遍"] if unseen else [])]


def result(conn: Connection, conv: str, turn: int) -> Result | None:
    """这一轮的结果，还没告诉过他的。还没有结果、他自己点了停止、彻底删了、告诉过了：None。
    他点过发的，结果是重答的那一次：云端答了的是回答；没重答成的写在卡片上，卡片也要取到。点了不发的，还是原来那一次。"""
    h = ledger.turn_head(conn, conv, turn)
    q = ledger.question(conn, conv, turn)
    if h is None or q is None or (p := h["payload"])["status"] not in ("done", "failed") or p.get("error_code") == "cancelled":
        return None
    at, device, seq = ledger.ms(q["t_event"]), q["device_id"], h["seq"]
    answer = ledger.answer_obj(h)["text"] if p["status"] == "done" else None
    line = failed(conn, conv, turn) if answer is None else ""
    click = conn.execute(
        "SELECT ext_id, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL AND payload->>'point' = %s"
        " AND payload->>'conversation_id' = %s AND (payload->>'turn')::int = %s AND payload->>'status' = ANY(%s) ORDER BY seq DESC LIMIT 1",
        (SOURCE, LEARN, SERVER, decisions.CLOUD, conv, turn, list(consent.ANSWERS))).fetchone()
    if click and click["payload"]["status"] != consent.NEVER:
        at, device = click["payload"]["answered"]["t_ms"], click["payload"]["answered"]["device_id"]
        seq, line = max(seq, ledger.head(conn, LEARN, click["ext_id"])["seq"]), consent.NOT_RESENT
        answer = answer if p["answered_by"] == "cloud" else None
    if conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND erased_by IS NULL"
                    " AND (payload->>'at_ms')::bigint >= %s LIMIT 1", (SOURCE, AUDIT_TOLD, f"{conv}/{turn}", at)).fetchone():
        return None
    got = conn.execute("SELECT DISTINCT payload->>'device_id' AS d FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL"
                       " AND payload->>'message_id' = %s AND payload->>'status' = '200' AND t_captured >= to_timestamp(%s / 1000.0)",
                       (SOURCE, PUSH_SENT, f"{conv}/{turn}", at)).fetchall()
    return Result(at, device, seq, answer, line, [r["d"] for r in got])


def mark(conv: str, turn: int, at_ms: int, heard: bool | None) -> dict:
    """告诉过了，要记的一笔。heard：那台设备自己取到了，还是推送了（没有手机的，没有推）；None 是有这本账以前的。"""
    return ledger.record(AUDIT_TOLD, f"{conv}/{turn}", {"conversation_id": conv, "turn": turn, "at_ms": at_ms, "heard": heard}, ledger.now_ms())


def begin(conn: Connection) -> list[dict]:
    """入口启动时，补写中断以前：头一次用这本账要记的。以前有了结果的每一轮没记过说没说，都算说过了。用过了：空的。"""
    if conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s LIMIT 1", (SOURCE, AUDIT_TOLD, START)).fetchone():
        return []
    t = ledger.now_ms()
    return [ledger.record(AUDIT_TOLD, START, {"at_ms": t}, t), *(mark(r["conversation_id"], r["turn"], t, None) for r in conn.execute(
        "SELECT conversation_id, turn FROM chat_turns WHERE status IN ('done', 'failed') ORDER BY record_seq"))]


def untold(conn: Connection) -> list[tuple[str, int]]:
    """入口启动时，补写了中断、点过发的都有了结果以后：有了结果、还没告诉他的每一轮，先问的在前。"""
    rows = conn.execute(
        "SELECT t.conversation_id AS c, t.turn AS n FROM chat_turns t WHERE t.status IN ('done', 'failed') AND (NOT EXISTS (SELECT 1 FROM records m"
        "   WHERE m.source_id = %(app)s AND m.kind = %(told)s AND m.ext_id = concat(t.conversation_id, '/', t.turn) AND m.erased_by IS NULL)"
        "  OR (t.conversation_id, t.turn) IN (SELECT q.payload->>'conversation_id', (q.payload->>'turn')::int FROM records q WHERE q.source_id = %(app)s"
        "   AND q.kind = %(learn)s AND q.device_id = %(server)s AND q.erased_by IS NULL AND q.payload->>'point' = %(point)s AND q.payload->>'status' = ANY(%(sent)s)))"
        " ORDER BY t.record_seq",
        {"app": SOURCE, "told": AUDIT_TOLD, "learn": LEARN, "server": SERVER, "point": decisions.CLOUD, "sent": [consent.ONCE, consent.ALWAYS]}).fetchall()
    return [(r["c"], r["n"]) for r in rows if result(conn, r["c"], r["n"]) is not None]
