"""办的事（./do，docs/秘书后台.md「办的事」）：关卡（errand/gate.py）当场记进总账，这里从总账里读（和口述备忘一个路子，memos.py）。

  · 走到头的每一步（填上了、他没点头、点了头没做成）：填的一格写一条决定（decisions.filled），停下来问他的写一条（decisions.stopped）。
    做成了的打开、点击，没停下来问过的不写。
  · 难题问 Gemini 的一次有了下文（答了、没问到、没让发、他没点头）：写一条（decisions.consulted），带发出去的全文和回答。
  · 同一格以前填过别的值，这次照他后来说的话换了：再写一条更正，挂到原来那条决定上（corrections.of_errand）。
  · 他说的每一句：照对话里的规矩摘要记住的事（remember.py）。贴进来的一大段不算他说的；它干活时插进来的一句（loose，不知道是不是他
    亲手打的）不从里面记。记下了什么，写一行进这一次的 noted.txt（data/errand/<编号>/），状态行和这一轮末尾显示它。
    说到发不发云端的，那几类授权停下来（consent.heard），也写一行；插进来的一句也算，它只能关、不能开。
处理过的是哪一版记在 errand_seen，和写出来的同一个事务；这一版已经彻底删了就不写。
没做成的过几分钟再读，先读别的；试了 3 次还不行就记成处理过了，在“秘书”对话里说是什么时候的哪一处（steps.py）。
"""

from __future__ import annotations

from pathlib import Path

from psycopg import Connection

from .. import erase, ingest
from ..gateway import Erased
from ..projections import errand as work
from ..vision import ModelUnavailable
from . import DECISION, INBOX, SERVER, SOURCE, consent, corrections, decisions, ledger, memory, remember, steps, when
from .memos import zone_of

# 还没处理的，先后照总账；先写填的和问的（不用模型），再摘他说的话
WAITING = ("SELECT * FROM (SELECT DISTINCT ON (kind, ext_id) seq, kind, ext_id, t_event, tz_offset_min, payload FROM records"
           " WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL ORDER BY kind, ext_id, t_captured DESC, seq DESC) r"
           f" WHERE NOT EXISTS (SELECT 1 FROM errand_seen s WHERE s.record_seq = r.seq) AND NOT EXISTS ({steps.RESTING.format(seq='r.seq')})"
           " AND (kind = %s"
           " OR kind = %s AND payload->>'state' IN ('done', 'refused', 'denied', 'failed')"
           " OR payload->>'do' = 'fill' AND payload->>'state' = 'done'"
           " OR payload->>'why' IS NOT NULL AND payload->>'state' IN ('done', 'refused', 'failed'))"
           " ORDER BY kind = %s, seq LIMIT 1")


def next_waiting(app) -> dict | None:
    """下一条没处理的，带上读它以前总账的最大编号（since，写的时候用）。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        r = conn.execute(WAITING, (work.SOURCE, [work.SAID, work.STEP, work.CONSULT], steps.AGAIN, work.SAID, work.CONSULT,
                                   work.SAID)).fetchone()
    return r and {**r, "since": since}


def claim(conn: Connection, seq: int) -> None:
    """记下这一版处理过了（拿着收件的锁，和写出来的同一个事务）；它已经彻底删了：抛 Erased。"""
    steps.alive(conn, seq)
    conn.execute("INSERT INTO errand_seen (record_seq) VALUES (%s)", (seq,))
    conn.execute("DELETE FROM job_steps WHERE record_seq = %s", (seq,))


def read(app, r: dict) -> None:
    """读一条。本地模型连不上：抛 ModelUnavailable。这一版、别的记录这时彻底删了：抛 gateway.Erased（Stale），什么都没写，
    它还在的话循环会再来。"""
    try:
        app.asking(lambda: handle(app, r))
    except (Erased, ModelUnavailable):
        raise
    except Exception as e:  # noqa: BLE001 —— 这一条没做成：记一次，试满了告诉他
        row = app.step_failed("办事的记录", r["seq"], "read", e)
        if not steps.over(row):
            return
        p, at = r["payload"], when.day_time(r["t_event"].astimezone(when.zone(zone_of(r["tz_offset_min"], r["t_event"]))))
        what, then = (("你说的一句", "里面有要我记住的事的话，在对话里再跟我说一遍") if r["kind"] == work.SAID else
                      ("问 Gemini 的一次", "“它替你定的”里没有这一处") if r["kind"] == work.CONSULT else
                      ("填的一格" if p["do"] == "fill" and p["state"] == "done" else "停下来问你的一处", "“它替你定的”里没有这一处"))
        app.say(INBOX, "job_failed", f"{at} 办事时{what}，我试了 {steps.TRIES} 次都没能读（{row['result']['why']}）：{then}。",
                f"办事时{what}没能读", since=None, extra={"problem": f"errand:{r['seq']}"}, errand=r["seq"])   # 说的只有它自己的时刻：它删了 claim 会拦


def handle(app, r: dict) -> None:
    if r["kind"] == work.SAID:
        p = r["payload"]
        text = work.PASTE.sub("", p["said"] if p.get("loose") else p["typed"])
        for stopped in consent.heard(app, [(text, ledger.ms(r["t_event"]))], {"by": "errand", "id": work.id_of(r["ext_id"])}):
            noted(app, r, [consent.told(stopped)])
        if not p.get("loose"):
            Told(app, r, text)._run()
            return
        with app.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            claim(conn, r["seq"])
        return
    p, t = r["payload"], ledger.ms(r["t_event"])
    link = {"id": work.id_of(r["ext_id"]), "step": r["ext_id"]}
    if r["kind"] == work.CONSULT:
        app.write([decisions.consulted(p, link, r["seq"], t)], since=r["since"], errand=r["seq"])
        return
    if p["do"] != "fill" or p["state"] != "done":
        app.write([decisions.stopped(p, link, r["seq"], t)], since=r["since"], errand=r["seq"])
        return
    with app.pool.connection() as conn:
        old = conn.execute(
            "SELECT ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
            " AND payload->'errand'->>'id' = %s AND payload->>'point' = %s AND payload->'detail'->>'cell' = %s ORDER BY seq DESC LIMIT 1",
            (SOURCE, DECISION, SERVER, link["id"], decisions.FILL, p["cell"])).fetchone()
    recs = [decisions.filled(p, link, r["seq"], t, r["tz_offset_min"])]
    if (old and p["basis"] == "said" and old["payload"]["detail"]["value"] != p["value"]
            and p["cites"][0]["t_ms"] > ledger.ms(old["t_event"])):
        recs.append(corrections.of_errand(old, p, link, t))
    app.write(recs, since=r["since"], errand=r["seq"])


def noted(app, r: dict, lines: list[str]) -> None:
    folder = Path(app.s.errand_dir) / work.id_of(r["ext_id"])
    if lines and folder.exists():                            # 办完了的没有了
        with (folder / "noted.txt").open("a") as f:
            f.writelines(f"{x}\n" for x in lines)


class Told(remember.Hear):
    """办事时他说的一句：和对话里的一样摘，记在这件事名下。没摘成：什么都不写，过会儿再来（read）。"""
    later = True

    def __init__(self, app, r: dict, text: str):
        super().__init__(app, None, None, text, zone_of(r["tz_offset_min"], r["t_event"]), ledger.ms(r["t_event"]))
        self.because, self.r = "errand", r

    @property
    def audit(self) -> str:
        return self.r["ext_id"]

    def said(self) -> dict:
        return {"conversation_id": None, "turn": None, "message_id": None,
                "errand": {"id": work.id_of(self.r["ext_id"]), "step": self.r["ext_id"]}}

    def claim(self, conn: Connection) -> None:
        claim(conn, self.r["seq"])

    def _run(self) -> None:
        super()._run()
        noted(self.app, self.r, [f"{e['line']}（{memory.LABEL[e['kind']]}）" for e in self.made])
