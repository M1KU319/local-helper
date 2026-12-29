"""办的事（./do，docs/秘书后台.md「办的事」）：关卡（errand/gate.py）当场记进总账，这里从总账里读（和口述备忘一个路子，memos.py）。

  · 走到头的每一步（做成了、他没点头、点了头没做成）：填的一格写一条决定（decisions.filled），停下来问他的写一条（decisions.stopped），
    没问就做了的交、发、删、同意、传、登录、跑命令（projections/errand.alone）写一条（decisions.acted）。
    认不出是哪一类的点击（下一步、展开）不写，读的时候合成一行（decisions._errands）；没做成、又没停下来问过的不写。
  · 难题问 Gemini 的一次有了下文（答了、没问到、没让发、他没点头）：写一条（decisions.consulted），带发出去的全文和回答。
  · 同一格以前填过别的值，这次照他后来说的话换了：再写一条更正，挂到原来那条决定上（corrections.of_errand）。
  · 他说的每一句：只从亲手输入的内容新增本机记忆（kernel.errand）。贴进来的一大段不算他说的；它干活时插进来的一句，和别的一样算。
    2026-12-24 以前的记录里插进来的标着 loose（那时认不出是不是他亲手打的），那几句不从里面记。记下了什么，写一行进这一次的 noted.txt（data/errand/<编号>/），状态行和这一轮末尾显示它。
  · 他说的每一句（贴进来的、插进来的都在内），认他有没有说别往外说（consent.heard）：说到发不发云端的，开着的授权都停下来，也写一行；认的结果
    记进这一句的留底（audit.remember 的 stay），这件事和从它来的东西发不发照它算（consent.py「出处」）。标着 loose 的一句、处理过了留底里却没有
    这一项的（试满了没摘成的），只认这一样。
处理过的是哪一版记在 errand_seen，和写出来的同一个事务；这一版已经彻底删了就不写。
没做成的过几分钟再读，先读别的；试了 3 次还不行就记成处理过了，在“秘书”对话里说是什么时候的哪一处（steps.py）。
"""

from __future__ import annotations

from pathlib import Path

from psycopg import Connection

from .. import authorization, erase, sensitive
from .. import agent
from ..contracts import Conflict, LocalBatch, Remember
from ..gateway import Erased
from ..projections import errand as work
from ..inference import ModelUnavailable
from . import AUDIT_REMEMBER, DECISION, INBOX, SERVER, SOURCE, consent, corrections, decisions, inputs, ledger, kernel, memory, receipts, steps, when
from .memos import zone_of

# 还没处理的，先后照总账；先写填的和问的（不用模型），再摘他说的话
WAITING = ("SELECT * FROM (SELECT DISTINCT ON (kind, ext_id) seq, kind, ext_id, t_event, tz_offset_min, payload, device_id, gone,"
           " EXISTS (SELECT 1 FROM errand_seen s WHERE s.record_seq = records.seq) AS seen FROM records"
           " WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL ORDER BY kind, ext_id, t_captured DESC, seq DESC) r"
           " WHERE NOT gone AND EXISTS (SELECT 1 FROM devices d WHERE d.device_id=r.device_id AND d.revoked_at IS NULL)"
           " AND (NOT seen OR kind = %s AND (SELECT payload->'stay' FROM records a WHERE a.source_id = %s AND a.kind = %s AND a.device_id = %s"
           "  AND a.ext_id = r.ext_id AND a.seq > r.seq AND a.erased_by IS NULL ORDER BY a.seq DESC LIMIT 1) IS NULL)"
           f" AND NOT EXISTS ({steps.RESTING.format(seq='r.seq')})"
           " AND (kind = %s"
           " OR kind = %s AND payload->>'state' IN ('done', 'refused', 'denied', 'failed')"
           " OR payload->>'do' = 'fill' AND payload->>'state' = 'done'"
           " OR payload->>'why' IS NOT NULL AND payload->>'state' IN ('done', 'refused', 'failed')"
           " OR payload->>'state' = 'done' AND (payload->>'kind' IS NOT NULL OR payload->>'do' = ANY(%s) OR payload->>'insisted' IS NOT NULL))"
           " ORDER BY kind = %s, seq LIMIT 1")


def next_waiting(app) -> dict | None:
    """下一条没处理的，带上读它以前总账的最大编号（since，写的时候用）。seen：处理过了，只差认他说没说别往外说。
    他说的话要问本地模型：办的事没获准给它的，那几句先等着，不用模型的照样处理。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        ask = work.SOURCE in authorization.analyzable(conn, app.assistant.url)
        r = conn.execute(WAITING, (work.SOURCE, [*([work.SAID] if ask else []), work.STEP, work.CONSULT], work.SAID, SOURCE, AUDIT_REMEMBER, SERVER,
                                   steps.AGAIN, work.SAID, work.CONSULT, [*work.USUAL], work.SAID)).fetchone()
    return r and {**r, "since": since}


def claim(conn: Connection, seq: int) -> None:
    """记下这一版处理过了（拿着收件的锁，和写出来的同一个事务）；它已经彻底删了：抛 Erased。"""
    steps.alive(conn, seq)
    conn.execute("INSERT INTO errand_seen (record_seq) VALUES (%s) ON CONFLICT DO NOTHING", (seq,))          # 只补认的那一句已经在里面
    conn.execute("DELETE FROM job_steps WHERE record_seq = %s", (seq,))


def read(app, r: dict) -> None:
    """读一条。本地模型连不上：抛 ModelUnavailable。这一版、别的记录这时彻底删了：抛 gateway.Erased（Stale），什么都没写，
    它还在的话循环会再来。"""
    if r["seen"]:
        return Told(app, r).judge()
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
                      ("自己做的一处" if work.alone(p) else "填的一格" if p["do"] == "fill" and p["state"] == "done" else "停下来问你的一处", "“它替你定的”里没有这一处"))
        app.say(INBOX, "job_failed", f"{at} 办事时{what}，我试了 {steps.TRIES} 次都没能读（{row['result']['why']}）：{then}。",
                f"办事时{what}没能读", since=None, seen=set(), extra={"problem": f"errand:{r['seq']}"}, errand=r["seq"])   # 说的只有它自己的时刻：它删了 claim 会拦


def handle(app, r: dict) -> None:
    if r["kind"] == work.SAID:
        told = Told(app, r)
        return told.judge() if r["payload"].get("loose") else told._run()
    p, t = r["payload"], ledger.ms(r["t_event"])
    link = {"id": work.id_of(r["ext_id"]), "step": r["ext_id"]}
    if r["kind"] == work.CONSULT:
        app.write([decisions.consulted(p, link, r["seq"], t)], since=r["since"], errand=r["seq"])
        return
    if p["do"] != "fill" or p["state"] != "done":
        app.write([(decisions.acted(p, link, r["seq"], t, r["tz_offset_min"]) if work.alone(p) else decisions.stopped(p, link, r["seq"], t))], since=r["since"], errand=r["seq"])
        return
    with app.pool.connection() as conn:
        old = conn.execute(
            "SELECT ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
            " AND payload->'errand'->>'id' = %s AND payload->'detail'->>'cell' = %s ORDER BY seq DESC LIMIT 1",
            (SOURCE, DECISION, SERVER, link["id"], p["cell"])).fetchone()
    recs = [(decisions.acted if work.alone(p) else decisions.filled)(p, link, r["seq"], t, r["tz_offset_min"])]
    if (old and p["basis"] == "said" and old["payload"]["detail"]["value"] != p["value"]
            and p["cites"][0]["t_ms"] > ledger.ms(old["t_event"])):
        recs.append(corrections.of_errand(old, p, link, t))
    app.write(recs, since=r["since"], errand=r["seq"])


def noted(app, r: dict, lines: list[str]) -> None:
    eid = work.id_of(r["ext_id"])
    if not erase.ERRAND_ID.fullmatch(eid):
        return
    folder = Path(app.s.errand_dir) / eid
    if lines and folder.exists():                            # 办完了的没有了
        with (folder / "noted.txt").open("a") as f:
            f.writelines(f"{x}\n" for x in lines)


def source(conn: Connection, row: dict) -> None:
    """认最新一版原话及提供它的设备。写入事务中再认一次，持有设备锁直到提交。"""
    current = conn.execute(
        "SELECT r.seq, r.payload, r.t_event, r.tz_offset_min, r.device_id, d.revoked_at, r.gone"
        " FROM records r JOIN devices d ON d.device_id = r.device_id"
        " WHERE r.source_id = %s AND r.kind = %s AND r.ext_id = %s AND r.erased_by IS NULL"
        " ORDER BY r.t_captured DESC, r.seq DESC LIMIT 1 FOR SHARE OF d",
        (work.SOURCE, work.SAID, row["ext_id"])).fetchone()
    if not current or current["gone"] or current["seq"] != row["seq"]:
        raise Erased("errand source changed")
    if current["revoked_at"] is not None:
        raise Conflict("revoked", retryable=False)
    if row["kind"] != work.SAID or any(current[k] != row[k] for k in ("device_id", "t_event", "tz_offset_min", "payload")):
        raise Conflict("unauthorized", retryable=False)


def typed(row: dict) -> str:
    """只有协议里的 typed 可用于记忆。粘贴块只归本机，不进入权限决定。"""
    p, eid = row["payload"], work.id_of(row["ext_id"])
    if (p.get("loose") or not erase.ERRAND_ID.fullmatch(eid) or p.get("errand", eid) != eid
            or not isinstance(p.get("typed"), str) or not isinstance(p.get("said"), str)):
        return ""
    parts = work.PASTE.split(p["typed"])
    # gate.pasted 只替换占位符。原话必须包含其余片段且顺序一致。
    said = p["said"]
    if len(parts) == 1:
        if said != parts[0]:
            return ""
    else:
        if not said.startswith(parts[0]) or not said.endswith(parts[-1]):
            return ""
        start, end = len(parts[0]), len(said) - len(parts[-1])
        if start > end:
            return ""
        for fragment in parts[1:-1]:
            index = said.find(fragment, start, end)
            if index < 0:
                return ""
            start = index + len(fragment)
    return inputs.read("\n".join(parts)).user.strip()


class Told:
    """原话的隐私判断独立于是否允许新增记忆。"""

    def __init__(self, app, r: dict):
        self.app, self.r = app, r

    def _run(self) -> None:
        stay = self._stays()
        text = typed(self.r)
        if not text:
            return self.judge(stay)
        assistant = self.app.using(work.SOURCE)
        if "remember" not in assistant.policy.tools:
            return self.judge(stay)
        trace = []

        def store(plan: LocalBatch):
            private = {}
            for action in plan.actions:
                if isinstance(action, Remember) and not action.replaces and not action.watch and action.line not in private:
                    private[action.line] = stay or self.app.private_memory(action.line, None, sources=(work.SOURCE,))
            return kernel.errand(self.app, self.r, plan, stay, trace, enabled=assistant.policy.tools, private=private,
                                 stamp=dict(model=assistant.name, prompt=f"errand-{assistant.policy.version}"))

        result = agent.structured(assistant, "errand", {"user": text}, LocalBatch, store, trace)
        if result.code != "ok":
            store(LocalBatch(actions=[]))
        notice = memory.ban_notice(result.code, result.evidence.get("effects", []))
        lines = result.evidence.get("lines") if result.code == "ok" else [receipts.REASONS.get(result.code, "本批记录未执行。")]
        noted(self.app, self.r, [notice] if notice else lines)

    def _stays(self) -> bool:
        with self.app.pool.connection() as conn:
            source(conn, self.r)
        instruction = typed(self.r)
        if not instruction:
            return True
        stay = consent.heard(self.app, [(instruction, ledger.ms(self.r["t_event"]))],
                             {"by": "errand", "id": work.id_of(self.r["ext_id"])},
                             lambda stopped: noted(self.app, self.r, [sensitive.paused(stopped)]),
                             verify=lambda conn: source(conn, self.r), sources=(work.SOURCE,))
        # The record also contains untrusted material. It cannot change any
        # permission, and the whole source remains unavailable for disclosure.
        return stay or instruction != self.r["payload"]["said"].strip()

    def judge(self, stay=None) -> None:
        kernel.errand(self.app, self.r, LocalBatch(actions=[]), self._stays() if stay is None else stay, [])
