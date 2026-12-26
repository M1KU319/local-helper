"""后台一步一步做的活（筛备忘 memos.py、读办的事 errands.py）：做到哪了记在 job_steps（sql/029）。

  · 做成的一步：写出来的东西和“做成了”在同一个事务里写（did），断在哪儿都不会做两遍。
  · 没做成的一步：记一次（missed），隔 AGAIN 秒再试，这中间先做别的；试满 TRIES 次就不试了，由做它的那一头告诉他。
  · 本地模型连不上不算没做成（Entrance.asking：再问一句最短的也没答），整个活停下，等它好。
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.types.json import Jsonb

from .. import ingest
from ..errors import where
from ..gateway import Erased

TRIES = 3
AGAIN = 300.0
# 这一条（{seq}）有一步刚试过没做成：还没到再试的时候。参数是 AGAIN
RESTING = "SELECT 1 FROM job_steps j WHERE j.record_seq = {seq} AND NOT j.done AND j.tried_at > now() - make_interval(secs => %s)"


def alive(conn: Connection, seq: int) -> None:
    """写以前（拿着收件的锁）：这一版已经彻底删了就不写，抛 Erased。"""
    if not conn.execute("SELECT 1 FROM records WHERE seq=%s AND erased_by IS NULL", (seq,)).fetchone():
        raise Erased(f"记录 {seq}")


def revoked(app, seq: int) -> None:
    """Record a terminal rejection for this record version, without any transcript or model output."""
    with app.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        alive(conn, seq)
        conn.execute("INSERT INTO job_steps(record_seq, step, done, tries, result) VALUES (%s, 'revoked', false, 0, %s)"
                     " ON CONFLICT DO NOTHING", (seq, Jsonb({"error": "revoked"})))


def did(conn: Connection, seq: int, step: str, result: dict) -> None:
    """这一步做成了（在写它写出来的东西的那个事务里）。"""
    conn.execute("INSERT INTO job_steps (record_seq, step, done, tries, result) VALUES (%s, %s, true, 0, %s)"
                 " ON CONFLICT (record_seq, step) DO UPDATE SET done = true, tried_at = now(), result = excluded.result",
                 (seq, step, Jsonb(result)))


def missed(app, seq: int, step: str, e: BaseException) -> dict:
    """这一步没做成：记一次。返回那一行（done、tries、result）。出的错只记哪一种、在哪一行：原文里可能抄着模型的回答，
    这一行留着的时候，回答里提到的别的记录可能已经彻底删了。"""
    with app.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        alive(conn, seq)
        return conn.execute(
            "INSERT INTO job_steps AS j (record_seq, step, done, tries, result) VALUES (%s, %s, false, 1, %s)"
            " ON CONFLICT (record_seq, step) DO UPDATE SET tries = j.tries + 1, tried_at = now(), result = excluded.result"
            " RETURNING done, tries, result", (seq, step, Jsonb({"error": where(e), "why": app.gist(e)}))).fetchone()


def over(row: dict | None) -> bool:
    """这一步不用再做了：做成了，或者试满了。"""
    return row is not None and (row["done"] or row["tries"] >= TRIES)
