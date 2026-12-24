"""备忘、办的事里他说没说过别往外说，认完记在留底里的样子（audit.memo、audit.remember 的 stay，secretary/consent.py 的 _quiet 读它）；
从备忘里筛出来的提醒写着出处（seen）。话全是编的。"""

from __future__ import annotations

from local_helper.projections import errand
from local_helper.secretary import AUDIT_MEMO, AUDIT_REMEMBER, REMINDER, SERVER, SOURCE, VOICE_MEMO, consent, ledger


def _append(env, conn, kind: str, ext: str, more: dict) -> None:
    old = conn.execute("SELECT payload FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND erased_by IS NULL"
                       " ORDER BY t_captured DESC, seq DESC LIMIT 1", (SOURCE, kind, ext)).fetchone()
    ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(kind, ext, {**(old["payload"] if old else {}), **more}, ledger.now_ms())], 1 << 20)


def memos(env, stay: bool = False) -> None:
    """总账里的每一条备忘，每一版都认过了；从它们筛出来的提醒写上出处。"""
    with env.pool.connection() as conn, conn.transaction():
        for r in conn.execute("SELECT seq, source_id, ext_id FROM records WHERE kind = %s AND erased_by IS NULL ORDER BY seq", (VOICE_MEMO,)).fetchall():
            _append(env, conn, AUDIT_MEMO, f"{r['source_id']}|{r['ext_id']}|{r['seq']}",
                    {"memo": {"source_id": r["source_id"], "ext_id": r["ext_id"], "seq": r["seq"]}, "stay": stay})
        for r in conn.execute("SELECT DISTINCT ON (ext_id) ext_id, payload->'memo' AS memo FROM records WHERE kind = %s AND erased_by IS NULL"
                              " ORDER BY ext_id, t_captured DESC, seq DESC", (REMINDER,)).fetchall():
            if r["memo"]:
                _append(env, conn, REMINDER, r["ext_id"], {"seen": consent.pack({consent.Memo(r["memo"]["source_id"], r["memo"]["ext_id"])})})


def errands(env, stay: bool = False) -> None:
    """办事时说的每一句都认过了。"""
    with env.pool.connection() as conn, conn.transaction():
        for r in conn.execute("SELECT DISTINCT ext_id FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL", (errand.SOURCE, errand.SAID)).fetchall():
            _append(env, conn, AUDIT_REMEMBER, r["ext_id"], {"stay": stay})
