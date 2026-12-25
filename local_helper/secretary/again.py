"""同一件事不做两遍（docs/秘书后台.md「主动」）。

  · 上一轮没答完（没答出来、被停下、入口重启断了），他把原话又发了一遍（before）：那一轮里建了的提醒、做了的改动不再做一遍，备注里写
    「刚才已经改了」「已经有了」。这样的轮次可以连着好几个。
  · 同样的事、同样的时刻、同样的重复，已经有一条在等着响（same_reminder）：不再建。
  · 没答完的那一轮已经做了什么（told）：在那个对话里说一句，不然他看到的只有「没答出来」。
"""

from __future__ import annotations

import re
from datetime import datetime

from psycopg import Connection

from . import PROACTIVE, REMINDER, SERVER, SOURCE, consent, corrections, ledger, phrase, when
from .when import day_time


def _flat(s: str) -> str:
    return re.sub(r"\s+", "", s)


def before(conn: Connection, conversation: str, turn: int, text: str, said: datetime, now: datetime) -> list[int]:
    """紧挨着这一轮的前面几轮里，原话一样、没答完的那几轮（新的在前）。同样的几个字，说的已经不是同一天、同一次的不算重发：
    隔了一天又说「明天」；那一轮只改了一次的，那一次已经过去了（over）。said：他说这一句的时刻，now：现在。"""
    def days(at: datetime) -> list:
        return [w.v for w in phrase.words(phrase.norm(text), at.date()) if w.kind in "DSNM"]
    out = []
    for n in range(turn - 1, 0, -1):
        q, h = ledger.question(conn, conversation, n), ledger.turn_head(conn, conversation, n)
        if q is None or _flat(q["payload"]["text"]) != _flat(text) or h is not None and h["payload"]["status"] == "done":
            break
        if days(q["t_event"].astimezone(said.tzinfo)) != days(said) or any(over(c, ledger.ms(now)) for c in changes(conn, conversation, [n])):
            break
        out.append(n)
    return out


def changes(conn: Connection, conversation: str, turns: list[int]) -> list[dict]:
    """那几轮里照他的话做了的改动（更正记录，撤销了的不算），先做的在前。"""
    rows = corrections.heads(conn, " AND r.payload->'where'->>'conversation_id' = %s AND (r.payload->'where'->>'turn')::int = ANY(%s)",
                             (conversation, turns)) if turns else []
    return [r["payload"] for r in sorted(rows, key=lambda r: r["seq"]) if r["payload"]["status"] == "done"]


def over(c: dict, now: int) -> bool:
    """这处改动（更正记录）动的那一次已经过去了：只挪了这一次、改了一次性的，看改到的时刻；跳过的，看跳过的那一次。"""
    at = c["restore"] if c["action"] == corrections.SKIP else c["applied"] if c["action"] == corrections.RETIME and c["scope"] != corrections.ALWAYS else {}
    return bool(at.get("due_ms")) and at["due_ms"] <= now


def built(conn: Connection, conversation: str, turns: list[int]) -> list[dict]:
    """那几轮里照他的话建的提醒，现在的样子，先建的在前。"""
    rows = conn.execute(
        "SELECT DISTINCT ON (r.ext_id) r.seq, r.payload FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL"
        " AND r.payload->>'conversation_id' = %s AND r.payload->>'origin' = 'asked' AND (r.payload->>'turn')::int = ANY(%s)"
        " ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC", (SOURCE, REMINDER, conversation, turns)).fetchall() if turns else []
    return sorted((r["payload"] for r in rows), key=lambda p: p["created_ms"])


def coming(p: dict) -> bool:
    """还等着响：在等、现在这个时刻还没响过。"""
    return p["status"] == "active" and (p["fired_ms"] is None or p["fired_ms"] < p["due_ms"])


def same_reminder(conn: Connection, text: str, due_ms: int, repeat: dict | None) -> dict | None:
    """已经有一条一样的在等着响：同样的事、同样的时刻、同样的重复。跟进不算（那是问他办了没有，不是提醒他去办）。"""
    rows = conn.execute("SELECT reminder_id FROM chat_reminders WHERE origin IN ('asked', 'heard') AND status = 'active' AND due_ms = %s"
                        " AND (fired_ms IS NULL OR fired_ms < due_ms) ORDER BY record_seq", (due_ms,)).fetchall()
    for r in rows:
        h = ledger.head(conn, REMINDER, r["reminder_id"])
        p = h and h["payload"]
        if p and when.flat(p["text"]) == when.flat(text) and _rule(p.get("repeat")) == _rule(repeat):
            return p
    return None


def _rule(r: dict | None) -> tuple:
    """重复的说法一样不一样：写没写年份（跨了年）不算。"""
    return (re.sub("[0-9]{4} 年 ", "", r["text"]), r["until_ms"]) if r else ()


def line(p: dict, now: datetime) -> str:
    """一条提醒，一句：每天 08:00，吃药。下一次：12 月 10 日（星期四）08:00 / 12 月 10 日（星期四）15:00，开会"""
    due = day_time(datetime.fromtimestamp(p["due_ms"] / 1000, when.zone(p["tz"])), now)
    return f"{p['repeat']['text']}，{p['text']}。下一次：{due}" if p.get("repeat") else f"{due}，{p['text']}"


def said(conn: Connection, conversation: str, turn: int) -> bool:
    """没答完的这一轮做了什么，已经说过了（server.unanswered）。"""
    return bool(conn.execute(
        "SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'conversation_id' = %s AND payload->>'reason' = 'made' AND (payload->>'turn')::int = %s LIMIT 1",
        (SOURCE, PROACTIVE, SERVER, conversation, turn)).fetchone())


def told(conn: Connection, conversation: str, turn: int, since: int) -> tuple[str | None, set[consent.Source]]:
    """没答完的这一轮已经做了什么：说给他听的一句，和它出自哪里（建的提醒、改的那几条自己的出处）；什么都没做、已经说过了：None。
    建了的提醒已经响过、他已经取消了的不说。since：读它们以前总账写到哪一行。"""
    new, changed = [p for p in built(conn, conversation, [turn]) if coming(p)], changes(conn, conversation, [turn])
    done = [f"建了提醒「{p['text']}」（{line(p, datetime.now().astimezone()).removesuffix('，' + p['text'])}）" for p in new] + [corrections.said(p) for p in changed]
    if not done or said(conn, conversation, turn):
        return None, set()
    seen = {(conversation, turn)}.union(*consent.reminded_in(conn, [p["reminder_id"] for p in new]).values(), *(consent.corrected(conn, p, since) for p in changed))
    return "这一轮没答完，不过你要的这" + ("件" if len(done) == 1 else f"{len(done)} 件") + "已经办了，不用再说一遍：" + "；".join(done) + "。", seen
