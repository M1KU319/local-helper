"""投影器：把日志（records）按顺序喂给各个专用存储。

每个投影器记着自己的版本号、指纹和读到日志的哪个位置（cursor_seq）。
  · 平时：只处理新增的记录；写目标存储和推进位置在同一个事务里，不重不漏。
  · 版本号变了、指纹变了（比如换了向量模型），或执行 `local-helper replay 名字`：清空自己的存储，从日志开头重放。
  · 新增一种存储：写一个新的投影器并登记进 REGISTRY，它会自动从头补齐。
  · 外部服务暂时用不了（比如向量模型的机器关了）：位置不动，原因记在 projections.last_error，稍后重试。
  · 总账以外的输入变了（比如新写好一条看图描述、一条总结）：往 projection_touches 里写“某个投影器重算某个 10 分钟”
    （touch），那个投影器下一轮和新记录一起处理。
  · 慢的后台活（比如调看图模型）：投影器给一个 worker，常驻运行时单开一个线程跑，不挡别的投影器；
    它自己的状态存在 projections.state，重启后接着用。
  · 删除记录（ledger.erase，erase.py）：它清空的每条记录，各投影器把以前投影出来的东西清掉、按现在的当前版本重投（_forget）；
    清不掉就停在这条上报错（last_error），不跳过。删掉的版本不算当前版本。

投影的对象永远是一条记录的“当前版本”（采集时间最新的那版）；投影器可以只认某些版本（keep），不认的不算。
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

import psycopg
from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..blobstore import BlobStore, blob_key
from ..embedder import Embedder
from ..ingest import ERASE
from ..vision import Vision

log = logging.getLogger("local_helper.projections")


def where(e: BaseException) -> str:
    """日志、投影器的状态里写的出错：只有类型和最后几层的文件、行号，不带异常的内容。里面可能有模型的回答、数据库报出来的那一行、真名，
    挂不到哪一条记录上，彻底删除（erase.py）清不到。"""
    frames = traceback.extract_tb(e.__traceback__)[-3:]
    return f"{type(e).__name__}（{' ← '.join(f'{Path(f.filename).name}:{f.lineno}' for f in reversed(frames))}）"


class RetryLater(Exception):
    """暂时性失败（比如外部接口不通）：这一批整体回滚，位置不动，稍后重试。"""


@dataclass
class Ctx:
    blobs: BlobStore
    embedder: Embedder | None = None
    vision: Vision | None = None
    diary: Path | None = None       # 每天的总结写成文件放在这里（docs/总结），见 projections/summary.py
    erase_rules: Path | None = None  # 只删图的规则（docs/删除规则.md），后台每天照着做一次，见 erase.py
    errands: Path | None = None     # 办的事每一次的文件夹放在这里（data/errand），删掉的由 erase.py 的后台活接着删
    models: Path | None = None      # 语音转文字的模型目录（data/models），只有 voice_transcripts 的后台活用，见 projections/voice.py
    dictionary: Path | None = None  # 词典（docs/词典.md）：voice_transcripts 的后台活认备忘里听着像名字的地方，见 homophones.py

    def get_blob(self, sha256: str) -> bytes:
        return self.blobs.get_bytes(blob_key(sha256))


class Projector:
    name: str = ""
    version: int = 1
    tables: tuple[str, ...] = ()
    batch_size: int = 500        # 一个事务处理多少条日志

    def enabled(self, ctx: Ctx) -> bool:
        return True

    def fingerprint(self, ctx: Ctx) -> str:
        """版本号以外、一变就得清空重放的配置（比如向量模型和维度）。可以联网；暂时失败就抛 RetryLater。"""
        return ""

    def wants(self, rec: dict) -> bool:
        return True

    def keep(self, cur: Cursor, rec: dict) -> bool:
        """认不认这一版（比如只认某些设备写的）。不认的完全不理：不清表，挑当前版本时也不算它。"""
        return True

    def reset(self, cur: Cursor, ctx: Ctx) -> None:
        for t in self.tables:
            cur.execute(f"TRUNCATE {t}")  # 表名来自代码里的常量

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        """删掉这条记录（所有版本）以前投影出来的东西。"""
        raise NotImplementedError

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        """把当前版本写进目标存储。"""
        raise NotImplementedError

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        """把攒着的行写出去（批量写入的投影器用）。"""

    def discard(self) -> None:
        """丢掉攒着但还没写的行。"""

    def committed(self, conn: Connection, ctx: Ctx) -> None:
        """一批提交以后调（conn 空着）：数据库以外的东西在这里写（日记文件），不在事务里写。"""

    def touch(self, source_id: str, bucket: datetime) -> None:
        """把这个来源从 bucket 起的 10 分钟记下来，flush 时重算（projection_touches 来的）。"""
        raise NotImplementedError

    def worker(self, pool: ConnectionPool, ctx: Ctx) -> Callable[[], float] | None:
        """后台活：常驻运行时单开一个线程反复调它，它返回过几秒再调。没有后台活是 None。"""
        return None

    def progress(self, conn: Connection) -> dict | None:
        """/v1/status 里另外显示的进度（有后台活的投影器用）。"""
        return None

    def erased(self) -> None:
        """这一批里有删除记录，清过以后调一次（向量投影器借它把没人用的向量缓存清掉）。"""


def _apply(ctx: Ctx, cur: Cursor, p: Projector, rec: dict, multi: bool) -> None:
    if not p.wants(rec) or not p.keep(cur, rec):
        return
    if not multi:
        if not rec["gone"]:
            p.project(ctx, cur, rec)
        return
    _refresh(ctx, cur, p, rec)


def _refresh(ctx: Ctx, cur: Cursor, p: Projector, rec: dict) -> None:
    """这条记录（所有版本）以前投影出来的清掉，再投它现在的当前版本：没删的（erase.py）版本里采集时间最新的那版。"""
    versions = [v for v in cur.execute(
        "SELECT * FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
        " ORDER BY t_captured DESC, seq DESC",
        (rec["source_id"], rec["kind"], rec["ext_id"]),
    ).fetchall() if p.keep(cur, v)]
    head = next((v for v in versions if v["erased_by"] is None), None)
    p.clear(cur, head or rec, [v["seq"] for v in versions])
    if head and not head["gone"] and p.wants(head):
        head["blobs"] = cur.execute(
            "SELECT sha256, role, name, mime FROM record_blobs WHERE record_seq = %s", (head["seq"],)
        ).fetchall()
        p.project(ctx, cur, head)


def _forget(ctx: Ctx, cur: Cursor, p: Projector, erase: dict) -> None:
    """一条删除记录：它清空的每条记录，以前投影出来的（所有版本）清掉，再按现在的当前版本重投（窗外没删的版本还在的话）。
    不看 wants：内容清空了，按内容判断要不要的投影器（时间序列）认不出来了；clear 按完整的身份删自己投影出来的。
    reindex：同一句话去重后进检索的消息，留在检索里的那条被删了：换成没删的那几条（erase.py 删的时候挑好的）。"""
    for r in cur.execute("SELECT DISTINCT ON (source_id, kind, ext_id) * FROM records WHERE erased_by = %s"
                         " ORDER BY source_id, kind, ext_id, seq", (erase["seq"],)).fetchall():
        _refresh(ctx, cur, p, r)
    for seq in erase["payload"].get("reindex", []):
        rec = cur.execute("SELECT * FROM records WHERE seq = %s", (seq,)).fetchone()
        _apply(ctx, cur, p, rec, True)
    p.erased()


def _handle(ctx: Ctx, cur: Cursor, p: Projector, rec: dict, multi: bool) -> None:
    if rec["kind"] == ERASE:
        _forget(ctx, cur, p, rec)
    else:
        _apply(ctx, cur, p, rec, multi)


def _reset_if_changed(conn: Connection, ctx: Ctx, p: Projector, fp: str) -> None:
    """版本号或指纹变了就清空。单独一个事务、马上提交：
    改表结构要锁表，不能和后面的慢活（比如调用向量模型）拖在同一个事务里。"""
    with conn.transaction():
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO projections (name, version) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
            (p.name, p.version),
        )
        row = cur.execute(
            "SELECT version, fingerprint FROM projections WHERE name = %s FOR UPDATE", (p.name,)
        ).fetchone()
        if row["version"] == p.version and row["fingerprint"] == fp:
            return
        why = (f"版本 {row['version']} → {p.version}" if row["version"] != p.version
               else f"配置 {row['fingerprint'] or '（无）'} → {fp}")
        log.info("投影器 %s：%s，清空并从头重放", p.name, why)
        p.discard()
        p.reset(cur, ctx)
        cur.execute("DELETE FROM projection_errors WHERE name = %s", (p.name,))
        cur.execute("DELETE FROM projection_touches WHERE name = %s", (p.name,))   # 从头重放，全都会重算
        cur.execute("UPDATE projections SET version = %s, fingerprint = %s, cursor_seq = 0 WHERE name = %s",
                    (p.version, fp, p.name))


def run_projector(conn: Connection, ctx: Ctx, p: Projector, limit: int | None = None) -> int:
    """处理一批记录，返回这次推进了多少条。"""
    p.discard()             # 上一批失败时攒着没写的不带过来：这之间可能删过东西（erase.py）
    limit = limit or p.batch_size
    fp = p.fingerprint(ctx)  # 可能要问一下外部服务，所以放在事务外面
    _reset_if_changed(conn, ctx, p, fp)

    with conn.transaction():
        cur = conn.cursor()
        row = cur.execute(
            "SELECT version, fingerprint, cursor_seq FROM projections WHERE name = %s FOR UPDATE", (p.name,)
        ).fetchone()
        if row["version"] != p.version or row["fingerprint"] != fp:
            return 0  # 两步之间别的进程改了它；下一轮再来
        cursor_seq = row["cursor_seq"]

        touches = cur.execute("DELETE FROM projection_touches WHERE name = %s RETURNING source_id, bucket",
                              (p.name,)).fetchall()
        recs = cur.execute(
            "SELECT * FROM records WHERE seq > %s ORDER BY seq LIMIT %s", (cursor_seq, limit)
        ).fetchall()
        if not recs and not touches:
            return 0
        seqs = [r["seq"] for r in recs]

        by_seq: dict[int, list] = {}
        for b in cur.execute(
            "SELECT record_seq, sha256, role, name, mime FROM record_blobs WHERE record_seq = ANY(%s)",
            (seqs,),
        ):
            by_seq.setdefault(b["record_seq"], []).append(b)
        for r in recs:
            r["blobs"] = by_seq.get(r["seq"], [])

        # 有别的版本的记录要走“先清再投当前版本”的路；只有一个版本的直接投。
        multi = {r["seq"] for r in cur.execute(
            "SELECT r.seq FROM records r WHERE r.seq = ANY(%s) AND EXISTS ("
            " SELECT 1 FROM records o WHERE o.source_id = r.source_id AND o.kind = r.kind"
            " AND o.ext_id = r.ext_id AND o.seq <> r.seq)", (seqs,))}

        try:
            with conn.transaction():
                for t in touches:
                    p.touch(t["source_id"], t["bucket"])
                for r in recs:
                    _handle(ctx, cur, p, r, r["seq"] in multi)
                p.flush(cur, ctx)
        except RetryLater:
            p.discard()
            raise
        except Exception:
            # 整批失败：改成一条一条来，出错的那条记进 projection_errors，其余照常。
            # 要重算的 10 分钟先单独做；它出错就整轮报错，touches 回滚，下一轮再来。
            p.discard()
            if touches:
                with conn.transaction():
                    for t in touches:
                        p.touch(t["source_id"], t["bucket"])
                    p.flush(cur, ctx)
            for r in recs:
                try:
                    with conn.transaction():
                        _handle(ctx, cur, p, r, r["seq"] in multi)
                        p.flush(cur, ctx)
                except RetryLater:
                    p.discard()
                    raise
                except Exception as e:  # noqa: BLE001
                    p.discard()
                    if r["kind"] == ERASE:     # 删掉的内容不能留在投影里：停在这条删除记录上，直到清掉
                        raise RetryLater(f"清不掉删除记录 {r['seq']}：{where(e)}") from e
                    log.error("投影器 %s 处理记录 %s 失败：%s", p.name, r["seq"], where(e))
                    cur.execute(
                        "INSERT INTO projection_errors (name, record_seq, error) VALUES (%s, %s, %s)"
                        " ON CONFLICT (name, record_seq) DO UPDATE SET error = EXCLUDED.error, at = now()",
                        (p.name, r["seq"], f"{type(e).__name__}: {e}"[:2000]),
                    )
        if recs:
            cur.execute("UPDATE projections SET cursor_seq = %s, updated_at = now() WHERE name = %s",
                        (seqs[-1], p.name))
        return len(recs)


def _note_error(pool: ConnectionPool, p: Projector, error: str | None) -> None:
    """把卡住的原因记下来（/v1/status 里能看到）；恢复了就清掉。"""
    with pool.connection() as conn, conn.transaction():
        if error:
            conn.execute(
                "INSERT INTO projections (name, version, last_error, last_error_at) VALUES (%s, %s, %s, now())"
                " ON CONFLICT (name) DO UPDATE SET last_error = EXCLUDED.last_error, last_error_at = now()",
                (p.name, p.version, error[:2000]))
        else:
            conn.execute("UPDATE projections SET last_error = NULL, last_error_at = NULL"
                         " WHERE name = %s AND last_error IS NOT NULL", (p.name,))


def run_all(pool: ConnectionPool, ctx: Ctx, projectors: Iterable[Projector] | None = None,
            limit: int | None = None, backoff: dict | None = None) -> dict[str, int]:
    """把所有启用的投影器追到日志末尾。返回每个投影器这次处理的条数。

    backoff：常驻运行时传一个字典进来。某个投影器暂时失败后，隔 5 秒、10 秒……最多 5 分钟再试，
    不让日志刷屏，也不一直敲一台关着的机器。
    """
    from .registry import REGISTRY

    done: dict[str, int] = {}
    for p in projectors or REGISTRY:
        if not p.enabled(ctx):
            continue
        if backoff is not None and backoff.get(p.name, (0.0, 0.0))[0] > time.monotonic():
            continue
        n_max = limit or p.batch_size
        total, error = 0, None
        while True:
            try:
                with pool.connection() as conn:
                    n = run_projector(conn, ctx, p, n_max)
                    p.committed(conn, ctx)
            except RetryLater as e:
                error = str(e) or type(e).__name__
                break
            total += n
            if n < n_max:
                break
        _note_error(pool, p, error)
        if error is None:
            if backoff is not None:
                backoff.pop(p.name, None)
        else:
            wait = 0.0
            if backoff is not None:
                wait = min(max(backoff.get(p.name, (0.0, 0.0))[1] * 2, 5.0), 300.0)
                backoff[p.name] = (time.monotonic() + wait, wait)
            log.warning("投影器 %s 暂时停下%s：%s", p.name,
                        f"，{wait:.0f} 秒后再试" if wait else "", error)
        done[p.name] = total
    return done


def touch(cur: Connection | Cursor, names: Iterable[str], source_id: str, bucket: datetime) -> None:
    """让这些投影器下一轮把这个来源从 bucket 起的 10 分钟重算一遍。"""
    for name in names:
        cur.execute("INSERT INTO projection_touches (name, source_id, bucket) VALUES (%s, %s, %s)"
                    " ON CONFLICT DO NOTHING", (name, source_id, bucket))


def request_replay(conn: Connection, name: str) -> None:
    """让某个投影器下次运行时清空并从头重放。"""
    with conn.transaction():
        conn.execute("UPDATE projections SET version = -1 WHERE name = %s", (name,))


def load_state(conn: Connection, name: str) -> dict:
    row = conn.execute("SELECT state FROM projections WHERE name = %s", (name,)).fetchone()
    return dict(row["state"] or {}) if row else {}


def save_state(conn: Connection, p: Projector, state: dict) -> None:
    with conn.transaction():
        conn.execute("INSERT INTO projections (name, version, state) VALUES (%s, %s, %s)"
                     " ON CONFLICT (name) DO UPDATE SET state = EXCLUDED.state", (p.name, p.version, Jsonb(state)))


def _work(pool: ConnectionPool, p: Projector, step: Callable[[], float]) -> None:
    """后台活的线程：一直调 step()。出错记进 state.error，隔 5 秒、10 秒……最多 5 分钟再试。"""
    wait_err = 0.0
    while True:
        try:
            wait = step()
            if wait_err:
                with pool.connection() as conn:
                    save_state(conn, p, {**load_state(conn, p.name), "error": None, "error_at": None})
            wait_err = 0.0
        except Exception as e:  # noqa: BLE001
            wait_err = min(max(wait_err * 2, 5.0), 300.0)
            wait = wait_err
            log.error("投影器 %s 的后台活出错，%.0f 秒后再试：%s", p.name, wait, where(e))
            with pool.connection() as conn:
                save_state(conn, p, {**load_state(conn, p.name), "error": where(e),
                                     "error_at": datetime.now().astimezone().isoformat()})
        time.sleep(wait)


def watch(pool: ConnectionPool, ctx: Ctx, dsn: str, poll_seconds: float = 5.0) -> None:
    """常驻运行：有新记录就处理（靠数据库通知），另外每隔几秒兜底检查一次。有后台活的投影器各开一个线程。"""
    from .registry import REGISTRY

    listen = psycopg.connect(dsn, autocommit=True)
    listen.execute("LISTEN local_helper_records")
    log.info("投影器开始常驻运行")
    for p in REGISTRY:
        step = p.worker(pool, ctx) if p.enabled(ctx) else None
        if step:
            threading.Thread(target=_work, args=(pool, p, step), name=p.name, daemon=True).start()
            log.info("投影器 %s 的后台活开始运行", p.name)
    backoff: dict = {}
    while True:
        try:
            run_all(pool, ctx, backoff=backoff)
        except Exception as e:  # noqa: BLE001
            log.error("投影器这一轮出错：%s", where(e))
            time.sleep(poll_seconds)
        for _ in listen.notifies(timeout=poll_seconds, stop_after=1):
            pass
