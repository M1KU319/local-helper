"""投影器：把日志（records）按顺序喂给各个专用存储。

每个投影器记着自己的版本号、指纹和读到日志的哪个位置（cursor_seq）。
  · 平时：只处理新增的记录；写目标存储和推进位置在同一个事务里，不重不漏。
  · 版本号变了、指纹变了（比如换了向量模型），或执行 `local-helper replay 名字`：清空自己的存储，从日志开头重放。
  · 新增一种存储：写一个新的投影器并登记进 REGISTRY，它会自动从头补齐。
  · 各投影器轮着来，一次一批：一个落后很多、出了错，别的照常（run_all）。
  · 外部服务暂时用不了（比如向量模型的机器关了）、文件库读不了（盘没挂上）、数据库自己出了毛病（断线、死锁、磁盘满），或者整批出错：它的位置不动，
    原因记在 projections.last_error，稍后重试，不记在哪一条上（not_the_records）。
  · 有一条投不出来：记进 projection_errors，往下走；它以前的版本投影出来的清掉（_failed）。
  · 总账以外的输入变了（比如新写好一条看图描述、一条总结）：往 projection_touches 里写“某个投影器重算某个 10 分钟”
    （touch），那个投影器下一轮和新记录一起处理。
  · 慢的后台活（比如调看图模型）：投影器给一个 worker，常驻运行时单开一个线程跑，不挡别的投影器；
    它自己的状态存在 projections.state，重启后接着用。
  · 删除记录（ledger.erase，erase.py）：它清空的每条记录，各投影器把以前投影出来的东西清掉、按现在的当前版本重投（_forget）；
    清不掉就停在这条上报错（last_error），不跳过。删掉的版本不算当前版本。

投影的对象永远是一条记录的“当前版本”（采集时间最新的那版）；投影器可以只认某些版本（keep），不认的不算。
边收边投影和从空的重放，结果要一样（tests/test_projection_replay.py 拿随机的一串记录对）：所以投影出来的东西只由总账现在的样子定，
不由记录来的先后、分批定；几条记录抢同一个位置的，由编号定谁占。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable

import httpx
import psycopg
from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..blobstore import BlobStore, blob_key
from ..client import storable
from ..errors import where
from ..ingest import ERASE
from ..model_types import ModelUnavailable

if TYPE_CHECKING:
    from ..embedder import Embedder
    from ..vision import Vision

log = logging.getLogger("local_helper.projections")


_BLOB = "sha256, role, name, mime"       # 一条记录引用的文件，取的时候也按它排：几个里挑头一个时，每次挑的是同一个


class RetryLater(Exception):
    """暂时性失败（比如外部接口不通）：这一批整体回滚，位置不动，稍后重试。"""


def not_the_records(e: Exception) -> None:
    """投一条记录时出的错：不怪这条的，往上抛，这一批回滚、过后再试，一条都不记。
    RetryLater（文件库读不了也是，Ctx.get_blob）；数据库自己的毛病（OperationalError：断线、死锁、磁盘满、内存不够、被取消）。
    54 开头的除外（ProgramLimitExceeded：一条的字太长，建不成索引）：是这一条的事，再试也一样。"""
    if isinstance(e, RetryLater):
        raise e
    if isinstance(e, psycopg.OperationalError) and not (e.sqlstate or "").startswith("54"):
        raise RetryLater(f"数据库出错：{where(e)}") from e


def why(e: BaseException) -> str:
    """为什么停下，写进 last_error、state.error 和日志：模型用不了（ModelUnavailable，话里不抄模型答的）、RetryLater 是我们自己写的话，照写；别的只写 where。"""
    if isinstance(e, ModelUnavailable):
        return error_text(f"{type(e).__name__}：{e}")
    return error_text(str(e)) if isinstance(e, RetryLater) and str(e) else where(e)


def error_text(s: str) -> str:
    """记进库里的出错原因。异常的文字里可能有数据库存不了的字（空字符、半个字）。"""
    return storable(s)[:2000]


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
    sends_out: bool = False         # 有没有东西会发出这台 Mac（Settings.sends_out）。没有：后台不找名字（name_scan.py）
    screenpipe: httpx.Client | None = None    # Screenpipe 的本机接口：删除的后台活叫它把那边还没删的删掉（erase.drop_ranges）

    def get_blob(self, sha256: str) -> bytes:
        """文件库里就少这一个：照抛 FileNotFoundError，是那条记录的事。别的（盘没挂上、没有权限、读出错）不怪它：RetryLater。"""
        try:
            return self.blobs.get_bytes(blob_key(sha256))
        except FileNotFoundError:
            raise
        except OSError as e:
            raise RetryLater(f"文件库一时读不了：{where(e)}") from e

    def has_blob(self, sha256: str) -> bool:
        try:
            return self.blobs.has(blob_key(sha256))
        except OSError as e:
            raise RetryLater(f"文件库一时读不了：{where(e)}") from e


class Projector:
    name: str = ""
    version: int = 1
    tables: tuple[str, ...] = ()
    batch_size: int = 500        # 一个事务处理多少条日志
    own_errors: bool = True      # projection_errors 里它名下的只有投影时记的。看图描述、总结的由后台活按段记，投影时不动它们

    def enabled(self, ctx: Ctx) -> bool:
        return True

    def fingerprint(self, ctx: Ctx) -> str:
        """版本号以外、一变就得清空重放的配置（比如向量模型和维度）。可以联网；暂时失败就抛 RetryLater。"""
        return ""

    def policy(self, conn: Connection, ctx: Ctx) -> str:
        """接在 fingerprint 后面的一段：照用户此刻的授权（authorization.py）能做哪些来源。一变就清空重放。conn 空着，用完还空着。
        先调它、再调 fingerprint：要联网的投影器看过授权才去问。"""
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

    def lacking(self) -> dict:
        """这一批照现在的样子做下来，还差哪些要问外部服务才有的东西（向量）；拿走就清掉。有差的，这一批整个不算（run_projector）。"""
        return {}

    def fetch(self, conn: Connection, ctx: Ctx, lacking: dict) -> None:
        """在事务外面把差的问来，留着给重做的那一遍用。服务暂时用不了就抛 RetryLater。授权这时变了：停下，照新的从头来。"""
        raise NotImplementedError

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

    def waits(self, ctx: Ctx) -> str | None:
        """后台活照现在的配置先不做：为什么，写进 /v1/status。照常做的是 None。"""
        return None

    def erased(self) -> None:
        """这一批里有删除记录，清过以后调一次（向量投影器借它把没人用的向量缓存清掉）。"""


def _apply(ctx: Ctx, cur: Cursor, p: Projector, rec: dict, multi: bool) -> None:
    """只有一个版本的直接投。有几个版本的，只要有一版是它要的，就先清掉这条以前投影出来的，再看现在的当前版本要不要：
    新的一版可能没有数值了、删了、换了种形状，光看新的一版要不要，以前的就留在那里冒充现在的。"""
    if not multi:
        if not rec["gone"] and p.wants(rec) and p.keep(cur, rec):
            p.project(ctx, cur, rec)
        return
    versions = _versions(cur, rec)
    if any(p.wants(v) for v in versions):
        _refresh(ctx, cur, p, rec, versions)


def _versions(cur: Cursor, rec: dict) -> list[dict]:
    """这条记录的所有版本，采集时间最新的在前。"""
    return cur.execute("SELECT * FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                       " ORDER BY t_captured DESC, seq DESC", (rec["source_id"], rec["kind"], rec["ext_id"])).fetchall()


def _refresh(ctx: Ctx, cur: Cursor, p: Projector, rec: dict, versions: list[dict]) -> None:
    """这条记录（所有版本）以前投影出来的清掉，再投它现在的当前版本：没删的（erase.py）版本里采集时间最新的那版。
    做成了，以前投不出来记下的错也清掉。"""
    versions = [v for v in versions if p.keep(cur, v)]
    head = next((v for v in versions if v["erased_by"] is None), None)
    p.clear(cur, head or rec, [v["seq"] for v in versions])
    _clear_errors(cur, p, versions)
    if head and not head["gone"] and p.wants(head):
        head["blobs"] = cur.execute(f"SELECT {_BLOB} FROM record_blobs WHERE record_seq = %s ORDER BY {_BLOB}", (head["seq"],)).fetchall()
        p.project(ctx, cur, head)


def _clear_errors(cur: Cursor, p: Projector, versions: list[dict]) -> None:
    if p.own_errors:
        cur.execute("DELETE FROM projection_errors WHERE name = %s AND record_seq = ANY(%s)", (p.name, [v["seq"] for v in versions]))


def _back(ctx: Ctx, cur: Cursor, p: Projector) -> list[dict]:
    """以前少了一个文件、投不出来的记录（错里写着文件的位置，get_blob），那个文件又有了（补传了）：这一批里重投。"""
    seqs = [r["record_seq"] for r in cur.execute(
        "SELECT record_seq, substring(error from '[0-9a-f]{64}') AS sha256 FROM projection_errors WHERE name = %s"
        " AND error ~ '^FileNotFoundError.*[0-9a-f]{64}'", (p.name,)).fetchall() if ctx.has_blob(r["sha256"])]
    return cur.execute("SELECT * FROM records WHERE seq = ANY(%s) ORDER BY seq", (seqs,)).fetchall() if seqs else []


def _failed(ctx: Ctx, cur: Cursor, p: Projector, rec: dict, e: Exception) -> None:
    """这条投不出来：记在它的当前版本上。以前的版本投影出来的清掉，不留着冒充现在的（从头重放也是没有）。"""
    versions = [v for v in _versions(cur, rec) if p.keep(cur, v)]
    head = next((v for v in versions if v["erased_by"] is None), rec)
    if len(versions) > 1:
        try:
            with cur.connection.transaction():
                p.clear(cur, head, [v["seq"] for v in versions])
                p.flush(cur, ctx)
        except Exception as err:  # noqa: BLE001  清的时候要重算的那一片也算不出来：留着，错已经记下
            p.discard()
            not_the_records(err)
        _clear_errors(cur, p, versions)
    note_error(cur, p.name, head["seq"], f"{type(e).__name__}: {e}")


def note_error(cur: Cursor, name: str, seq: int, error: str) -> None:
    """name 这个投影器投不出 seq 这条记录，原因记下来。"""
    cur.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES (%s, %s, %s)"
                " ON CONFLICT (name, record_seq) DO UPDATE SET error = EXCLUDED.error, at = now()", (name, seq, error_text(error)))


def _forget(ctx: Ctx, cur: Cursor, p: Projector, erase: dict) -> None:
    """一条删除记录：它清空的每条记录，以前投影出来的（所有版本）清掉，再按现在的当前版本重投（窗外没删的版本还在的话）。
    不看 wants：内容清空了，按内容判断要不要的投影器（时间序列）认不出来了；clear 按完整的身份删自己投影出来的。
    同一句话去重后进检索的消息，留在检索里的那条被删了：换成没删的那几条（erase.py 删的时候挑好的，记在 erase_lists）。"""
    for r in cur.execute("SELECT DISTINCT ON (source_id, kind, ext_id) * FROM records WHERE erased_by = %s"
                         " ORDER BY source_id, kind, ext_id, seq", (erase["seq"],)).fetchall():
        _refresh(ctx, cur, p, r, _versions(cur, r))
    for rec in cur.execute("SELECT r.* FROM erase_lists l JOIN records r ON r.seq = ANY(l.reindex) WHERE l.erase_seq = %s ORDER BY r.seq",
                           (erase["seq"],)).fetchall():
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
    """处理一批记录，返回这次推进了多少条。

    问外部服务（算向量）不在事务里：事务开着就锁着 projections 里它那一行，删除（erase._quiet）要等它，收件和别的后台活又等着删除。
    所以这一批差向量的话整个回滚，在事务外面问来，再从头做一遍：这之间删了的、变了的，照新的样子，还差就再问。"""
    limit = limit or p.batch_size
    while True:
        may = p.policy(conn, ctx)
        fp = p.fingerprint(ctx) + may  # 可能要问一下外部服务，所以放在事务外面
        if p.policy(conn, ctx) != may:  # 问的时候授权变了：照新的从头来
            continue
        _reset_if_changed(conn, ctx, p, fp)
        n, lacking = _batch(conn, ctx, p, fp, limit)
        if not lacking:
            return n
        p.fetch(conn, ctx, lacking)


def _batch(conn: Connection, ctx: Ctx, p: Projector, fp: str, limit: int) -> tuple[int, dict]:
    """一个事务做一批：（推进了多少条，还差的）。有差的就整个回滚。"""
    p.discard()             # 上一批失败时攒着没写的不带过来：这之间可能删过东西（erase.py）
    p.lacking()
    lacking: dict = {}
    with conn.transaction():
        cur = conn.cursor()
        row = cur.execute(
            "SELECT version, fingerprint, cursor_seq FROM projections WHERE name = %s FOR UPDATE", (p.name,)
        ).fetchone()
        if row["version"] != p.version or row["fingerprint"] != fp:
            return 0, {}  # 两步之间别的进程改了它；下一轮再来
        cursor_seq = row["cursor_seq"]

        touches = cur.execute("DELETE FROM projection_touches WHERE name = %s RETURNING source_id, bucket",
                              (p.name,)).fetchall()
        recs = cur.execute(
            "SELECT * FROM records WHERE seq > %s ORDER BY seq LIMIT %s", (cursor_seq, limit)
        ).fetchall()
        back = _back(ctx, cur, p)
        if not (recs or touches or back):
            return 0, {}
        seqs = [r["seq"] for r in recs]

        by_seq: dict[int, list] = {}
        for b in cur.execute(
            f"SELECT record_seq, {_BLOB} FROM record_blobs WHERE record_seq = ANY(%s) ORDER BY {_BLOB}",
            (seqs,),
        ):
            by_seq.setdefault(b["record_seq"], []).append(b)
        for r in recs:
            r["blobs"] = by_seq.get(r["seq"], [])

        # 有别的版本的记录要走“先清再投当前版本”的路；只有一个版本的直接投。
        multi = {r["seq"] for r in cur.execute(
            "SELECT r.seq FROM records r WHERE r.seq = ANY(%s) AND EXISTS ("
            " SELECT 1 FROM records o WHERE o.source_id = r.source_id AND o.kind = r.kind"
            " AND o.ext_id = r.ext_id AND o.seq <> r.seq)", (seqs,))} | {r["seq"] for r in back}

        failed: dict[str, int] = {}      # 出错的地方 → 这一批里几条
        try:
            with conn.transaction():
                for t in touches:
                    p.touch(t["source_id"], t["bucket"])
                for r in back + recs:
                    _handle(ctx, cur, p, r, r["seq"] in multi)
                p.flush(cur, ctx)
        except Exception as e:
            # 整批失败：改成一条一条来，出错的那条记进 projection_errors，其余照常。
            # 要重算的 10 分钟先单独做；它出错就整轮报错，touches 回滚，下一轮再来。
            p.discard()
            not_the_records(e)
            if touches:
                with conn.transaction():
                    for t in touches:
                        p.touch(t["source_id"], t["bucket"])
                    p.flush(cur, ctx)
            for r in back + recs:
                try:
                    with conn.transaction():
                        _handle(ctx, cur, p, r, r["seq"] in multi)
                        p.flush(cur, ctx)
                except Exception as e:  # noqa: BLE001
                    p.discard()
                    not_the_records(e)
                    if r["kind"] == ERASE:     # 删掉的内容不能留在投影里：停在这条删除记录上，直到清掉
                        raise RetryLater(f"清不掉删除记录 {r['seq']}：{where(e)}") from e
                    failed[where(e)] = failed.get(where(e), 0) + 1
                    _failed(ctx, cur, p, r, e)
        if lacking := p.lacking():
            raise psycopg.Rollback
        for at, n in failed.items():
            log.error("投影器 %s：%d 条投不出来，记进 projection_errors：%s", p.name, n, at)
        if recs:
            cur.execute("UPDATE projections SET cursor_seq = %s, updated_at = now() WHERE name = %s",
                        (seqs[-1], p.name))
        return len(recs), {}
    return 0, lacking


def _note_error(pool: ConnectionPool, p: Projector, error: str | None) -> None:
    """把卡住的原因记下来（/v1/status 里能看到）；恢复了就清掉。"""
    with pool.connection() as conn, conn.transaction():
        if error:
            conn.execute(
                "INSERT INTO projections (name, version, last_error, last_error_at) VALUES (%s, %s, %s, now())"
                " ON CONFLICT (name) DO UPDATE SET last_error = EXCLUDED.last_error, last_error_at = now()",
                (p.name, p.version, error))
        else:
            conn.execute("UPDATE projections SET last_error = NULL, last_error_at = NULL"
                         " WHERE name = %s AND last_error IS NOT NULL", (p.name,))


def run_all(pool: ConnectionPool, ctx: Ctx, projectors: Iterable[Projector] | None = None,
            limit: int | None = None, backoff: dict | None = None) -> dict[str, int]:
    """把所有启用的投影器追到日志末尾。返回每个投影器这次处理的条数。

    一轮里每个投影器各做一批，轮着来，直到谁都没有做满一批：一个落后很多（重放、补齐），别的照样跟得上新来的记录。
    一个出了错（不管什么错）：原因记进 last_error，只停它自己。
    backoff：常驻运行时传一个字典进来。出错的隔 5 秒、10 秒……最多 5 分钟再试，不让日志刷屏，也不一直敲一台关着的机器；
    到了时候，别的还没追完也试。不传（一次跑完的命令、入口、测试）：出错的这次不再试，别的都追完以后，不是暂时的错照样抛出来。
    """
    from .registry import REGISTRY

    projectors = list(projectors or REGISTRY)
    done: dict[str, int] = {}
    stopped: set[str] = set()
    fine: set[str] = set()
    first: Exception | None = None
    more = True
    while more:
        more = False
        for p in projectors:
            if p.name in stopped or (backoff is not None and p.name in backoff and backoff[p.name].due > time.monotonic()):
                continue
            n_max = limit or p.batch_size
            try:
                if not p.enabled(ctx):
                    continue
                done.setdefault(p.name, 0)
                with pool.connection() as conn:
                    n = run_projector(conn, ctx, p, n_max)
                    p.committed(conn, ctx)
            except Exception as e:  # noqa: BLE001
                fine.discard(p.name)
                _note_error(pool, p, why(e))
                if backoff is None:
                    stopped.add(p.name)
                    first = first or (None if isinstance(e, RetryLater) else e)
                _stop(p, e, backoff)
                continue
            if p.name not in fine:
                fine.add(p.name)
                _note_error(pool, p, None)
                if backoff is not None:
                    backoff.pop(p.name, None)
            done[p.name] += n
            more = more or n >= n_max
    if first:
        raise first
    return done


@dataclass
class Backoff:
    due: float       # 什么时候再试（time.monotonic）
    wait: float
    error: str       # 上次为什么停下


def _stop(p: Projector, e: Exception, backoff: dict | None) -> None:
    """定下隔多久再试，写日志。不是暂时的错，同一个只写一次。"""
    was, wait = (backoff or {}).get(p.name), 0.0
    if backoff is not None:
        wait = min(max(was.wait * 2 if was else 0.0, 5.0), 300.0)
        backoff[p.name] = Backoff(time.monotonic() + wait, wait, why(e))
    after = f"，{wait:.0f} 秒后再试" if wait else ""
    if isinstance(e, RetryLater):
        log.warning("投影器 %s 暂时停下%s：%s", p.name, after, why(e))
    elif was is None or was.error != why(e):
        log.error("投影器 %s 出错停下%s：%s", p.name, after, why(e))


def touch(cur: Connection | Cursor, names: Iterable[str], source_id: str, bucket: datetime) -> None:
    """让这些投影器下一轮把这个来源从 bucket 起的 10 分钟重算一遍。已经记着的那一行也要锁住（DO UPDATE）：正要拿走它的投影器
    等这个事务提交，再照改完的样子算；不锁的话，它拿走这一行、照旧的样子算完，这里改的就再也没有人算。名字按固定的次序写，不会互相等死。"""
    for name in sorted(names):
        cur.execute("INSERT INTO projection_touches (name, source_id, bucket) VALUES (%s, %s, %s)"
                    " ON CONFLICT (name, source_id, bucket) DO UPDATE SET bucket = EXCLUDED.bucket", (name, source_id, bucket))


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
    """后台活的线程：一直调 step()。出错记进 state.error，隔 5 秒、10 秒……最多 5 分钟再试；同一个错只写一次日志。
    错记不进去（比如数据库断了）也接着试：这个线程停了，没有别的东西再把它拉起来。"""
    wait_err, said, noted = 0.0, None, True          # noted：state 里可能还留着错（上次运行留下的也算），做成一次就清掉
    while True:
        try:
            wait = step()
            if noted:
                _note_work(pool, p, None)
            wait_err, said, noted = 0.0, None, False
        except Exception as e:  # noqa: BLE001
            wait_err = min(max(wait_err * 2, 5.0), 300.0)
            wait, noted = wait_err, True
            if why(e) != said:
                said = why(e)
                log.error("投影器 %s 的后台活出错，%.0f 秒后再试：%s", p.name, wait, said)
            try:
                _note_work(pool, p, said)
            except Exception as err:  # noqa: BLE001
                log.error("投影器 %s 的后台活出的错记不进库：%s", p.name, where(err))
        time.sleep(wait)


def _note_work(pool: ConnectionPool, p: Projector, error: str | None) -> None:
    with pool.connection() as conn:
        state = load_state(conn, p.name)
        if error or state.get("error"):
            save_state(conn, p, {**state, "error": error, "error_at": datetime.now().astimezone().isoformat() if error else None})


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
    said = None
    while True:
        try:
            run_all(pool, ctx, backoff=backoff)
            said = None
        except Exception as e:  # noqa: BLE001  单个投影器的错 run_all 自己记；走到这里的是连记都记不进去（数据库断了）
            if why(e) != said:
                said = why(e)
                log.error("投影器这一轮出错：%s", said)
            time.sleep(poll_seconds)
        for _ in listen.notifies(timeout=poll_seconds, stop_after=1):
            pass
