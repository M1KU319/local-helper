"""没有入口的测试、评测里，备忘、办的事当成入口认过了、他没说过别往外说（audit.memo、audit.remember 的 stay，secretary/consent.py 的 _quiet 读它）。
有入口的走真的那条路（memos.screen、errands.read）。话全是编的。"""

from __future__ import annotations

from local_helper.projections import errand
from local_helper.secretary import AUDIT_MEMO, AUDIT_REMEMBER, SERVER, ledger


def _append(env, conn, kind: str, ext: str, p: dict) -> None:
    ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(kind, ext, {**p, "stay": False}, ledger.now_ms())], 1 << 20)


def memos(env) -> None:
    """转好了字的每一条备忘。"""
    with env.pool.connection() as conn, conn.transaction():
        for r in conn.execute("SELECT record_seq AS seq, source_id, ext_id, audio_sha256 FROM voice_transcripts ORDER BY 1").fetchall():
            _append(env, conn, AUDIT_MEMO, f"{r['source_id']}|{r['ext_id']}|{r['seq']}",
                    {"memo": {"source_id": r["source_id"], "ext_id": r["ext_id"], "seq": r["seq"]}, "audio": r["audio_sha256"]})


def errands(env) -> None:
    """办事时说的每一句。"""
    with env.pool.connection() as conn, conn.transaction():
        for r in conn.execute("SELECT DISTINCT ext_id FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL", (errand.SOURCE, errand.SAID)).fetchall():
            _append(env, conn, AUDIT_REMEMBER, r["ext_id"], {})
