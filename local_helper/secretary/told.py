"""一轮有了结果（答完了、没答完；他点了发的那一次重答好了、没重答成），告诉他一次（docs/秘书接口.md 第 4.1 节，说的是 server._tell）。
说给哪台设备、说什么、告诉过没有，都照总账认：告诉过一次记一笔 audit.told，入口什么时候停了，起来以后照它接着说。"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg import Connection

from . import AUDIT_TOLD, LEARN, PUSH_SENT, SERVER, SOURCE, again, consent, decisions, ledger

UNANSWERED = "你刚说的那句没答完，要办的可能也没办。打开看看，再说一遍。"      # 没答完：推送的、Mac 上弹出来的那一句
MADE = "这一轮没答完，要办的已经办了"                                      # 没答完，提醒建了、改动做了（again.told）：不叫他再说一遍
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
    """没答完的一轮，说哪一句。"""
    return MADE if again.said(conn, conv, turn) else UNANSWERED


def result(conn: Connection, conv: str, turn: int) -> Result | None:
    """这一轮的结果，还没告诉过他的。还没有结果、他自己点了停止、彻底删了、告诉过了：None。
    他点过发的，结果是重答的那一次：云端答了的是回答；没重答成的写在卡片上，卡片也要取到。点了不发的，还是原来那一次。"""
    h = ledger.turn_head(conn, conv, turn)
    q = ledger.question(conn, conv, turn)
    if h is None or q is None or (p := h["payload"])["status"] not in ("done", "failed") or p.get("error_code") == "cancelled":
        return None
    at, device, seq = ledger.ms(q["t_event"]), q["device_id"], h["seq"]
    answer = ledger.answer_obj(h)["text"] if p["status"] == "done" else None
    line = failed(conn, conv, turn)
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
