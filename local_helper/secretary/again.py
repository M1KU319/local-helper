"""Deduplicate exact scheduled effects and report interrupted turns."""

from __future__ import annotations

from datetime import datetime

from psycopg import Connection

from . import PROACTIVE, REMINDER, SERVER, SOURCE, TRUSTED_SQL, consent, corrections, when
from .when import day_time


def changes(conn: Connection, conversation: str, turns: list[int]) -> list[dict]:
    """那几轮里照他的话做了的改动（更正记录，撤销了的不算），先做的在前。"""
    rows = corrections.heads(conn, " AND r.payload->'where'->>'conversation_id' = %s AND (r.payload->'where'->>'turn')::int = ANY(%s)",
                             (conversation, turns)) if turns else []
    return [r["payload"] for r in sorted(rows, key=lambda r: r["seq"]) if r["payload"]["status"] == "done"]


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


def active(conn: Connection) -> list[dict]:
    """Only the latest trusted version can be active, regardless of projection lag."""
    return conn.execute(
        "SELECT * FROM (SELECT DISTINCT ON (r.ext_id) r.seq, r.ext_id, r.kind, r.t_event, r.payload"
        " FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL"
        f" AND {TRUSTED_SQL} ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC) latest"
        " WHERE payload->>'status' = 'active' ORDER BY seq", (SOURCE, REMINDER)).fetchall()


def same_reminder(conn: Connection, text: str, due_ms: int, repeat: dict | None, tz: str) -> dict | None:
    """已经有一条一样的在等着响：同样的事、同样的时刻、同样的重复。跟进不算（那是问他办了没有，不是提醒他去办）。"""
    for row in active(conn):
        p = row["payload"]
        if (p["origin"] in ("asked", "heard") and coming(p) and p["due_ms"] == due_ms and p["text"] == text
                and p["tz"] == tz and _rule(p.get("repeat")) == _rule(repeat)):
            return p
    return None


def _rule(r: dict | None) -> tuple:
    return (r["rule"], r["until_ms"]) if r else ()


def line(p: dict, now: datetime) -> str:
    """一条提醒，一句：每天 08:00，吃药。下一次：12 月 10 日（星期四）08:00 / 12 月 10 日（星期四）15:00，开会"""
    due = day_time(datetime.fromtimestamp(p["due_ms"] / 1000, when.zone(p["tz"])), now)
    return f"{p['repeat']['text']}，{p['text']}。下一次：{due}" if p.get("repeat") else f"{due}，{p['text']}"


def said(conn: Connection, conversation: str, turn: int) -> str | None:
    """没答完的这一轮做了什么，已经说过了（server.unanswered）：那一条的摘要（told.made）。没说过：None。"""
    r = conn.execute(
        "SELECT payload->>'summary' AS line FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'conversation_id' = %s AND payload->>'reason' = 'made' AND (payload->>'turn')::int = %s LIMIT 1",
        (SOURCE, PROACTIVE, SERVER, conversation, turn)).fetchone()
    return r and r["line"]


def told(conn: Connection, conversation: str, turn: int, since: int) -> tuple[list[str], set[consent.Source]]:
    """没答完的这一轮已经做了什么：一样一句，和它们出自哪里（建的提醒、改的那几条自己的出处）；什么都没做、已经说过了：空的。
    建了的提醒已经响过、他已经取消了的不说。since：读它们以前总账写到哪一行。"""
    new, changed = [p for p in built(conn, conversation, [turn]) if coming(p)], changes(conn, conversation, [turn])
    done = [f"建了提醒「{p['text']}」（{line(p, datetime.now().astimezone()).removesuffix('，' + p['text'])}）" for p in new] + [corrections.said(p) for p in changed]
    if not done or said(conn, conversation, turn):
        return [], set()
    seen = {(conversation, turn)}.union(*consent.reminded_in(conn, [p["reminder_id"] for p in new]).values(), *(consent.corrected(conn, p, since) for p in changed))
    return done, seen
