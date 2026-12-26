"""Restore a recorded correction only if its effects are still current."""
from datetime import datetime
from .. import erase
from ..gateway import Stale
from . import CORRECTION, REMINDER, SOURCE, authority, corrections, ledger, memory, period, retime, when

AS_IS = "原来就是这样"


class Changed(Exception):
    pass


def undo(app, cid: str, device_id: str) -> dict:
    """照更正记录里的 restore 改回去，这条记一版 undone（不再算数）。已经撤销过：原样返回。
    彻底删了：memory.Gone；没有：memory.NotFound；那条提醒（记下的事）后来又改过：Changed；读到写之间有记录被彻底删了：Stale。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        h = corrections.head(conn, cid)
        if h is None:
            gone = conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s LIMIT 1",
                                (SOURCE, CORRECTION, cid)).fetchone()
            raise (memory.Gone if gone else memory.NotFound)(cid)
    p = h["payload"]
    if p["status"] == "undone":
        return corrections.obj(h)
    target, t = p["target"], ledger.now_ms()
    undone = {**p, "status": "undone", "undone": {"device_id": device_id, "t_ms": t}}
    if target["kind"] == REMINDER:
        with app.reminder_lock:
            with app.pool.connection() as conn:
                r = ledger.head(conn, REMINDER, target["id"])
            if r is None:
                raise memory.Gone(cid)
            cur, back = r["payload"], p["restore"]
            if "repeat" in p["applied"]:
                back = retime.back(cur, p["applied"], back, datetime.fromtimestamp(t / 1000, when.zone(cur["tz"])))
            elif any(cur.get(k) != v for k, v in p["applied"].items()):
                back = None
            if back is None:
                raise Changed(cid)
            app.write([ledger.record(REMINDER, target["id"], {**cur, **back}, t),
                       ledger.record(CORRECTION, cid, undone, t)], since=since, reminder_id=target["id"])
    else:
        files, kind = app.memory_files(), target["kind"]
        cause = {"by": "restore", "correction_id": cid, "device_id": device_id}
        with memory.locked(files.pool) as conn:
            memory.pull(files, conn)
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (memory.LEDGER_LOCK,))
                authority.device(conn, device_id)
                if erase.wiped(conn, since):
                    raise Stale(cid)
                e = memory.head(conn, kind, target["id"])
                if e is None:
                    raise memory.Gone(cid)
                if (e["status"], e["removed_by"]) != ("removed", "undo"):
                    raise Changed(cid)
                if not memory.banned(e):
                    authority.require(conn, "remember")
                recs, now = [memory.version(e, {"status": "active", "removed_by": None}, cause, t)], memory.as_now(conn, (kind,))
                starts = period.spans(e["line"])[0] if period.coming(e["line"]) else None
                for oid in p["restore"].get("reactivated", []):
                    if (o := now.get(oid)) is not None and o["status"] == "active" and o["replaced_by"] != e["id"]:
                        recs += memory.put(now, memory.swapped(now, o, e["id"], cause, t, period.today(), starts))
                memory.append(files, conn, [*recs, ledger.record(CORRECTION, cid, undone, t)])
            memory.publish(files, conn)
    with app.pool.connection() as conn:
        return corrections.obj(corrections.head(conn, cid))

