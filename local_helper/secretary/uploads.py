"""手机经入口传文件（docs/秘书接口.md 第 3.7 节）：分块传，断了接着传。

一个文件一块一块地 PUT，每块最多 CHUNK 字节（base64 放在信封里，一次请求连加密层在外层 1 MiB 以内）。
收下的接在临时文件后面（文件库的 tmp/upload-<设备>-<指纹>），收了多少记在 uploads 表（sql/014）。
临时文件不在了或比记下的短（入口重启、上次收完那一步半路失败）：收了多少按临时文件的实际长度算。
最后一块到了：重算指纹，对上了进文件库（blobstore.keep，和 8090 的 PUT /v1/blobs/… 同一段代码），对不上整个作废。
这时临时文件先换个名字（_whole），登记提交以后才删；没登记成的归 erase._clean_tmp，手机从头再传。
传完的记在 uploaded 表（sql/016）：哪台设备、什么时候传完的。引用它的记录到了就不再管它。
每一块都说它是哪个来源的（source）。那个来源没被允许采集、保留（authorization.py）：这一块不写，已经收下的一半也删掉。
一台设备只能接着传自己传到一半的（主键里有设备）。
gc：KEEP 没有新的一块的传到一半的删掉；吊销了的设备，传到一半的、传完还没有记录引用的马上删掉。
传完一天还没有记录引用的，不管是谁传的，常驻的投影器删（erase.sweep_unused）。同一个文件有记录在用就不删。
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import timedelta
from pathlib import Path

from psycopg_pool import ConnectionPool

from .. import authorization, erase
from ..blobstore import BlobStore, HashMismatch, keep, present
from ..ingest import LEDGER_LOCK

log = logging.getLogger("local_helper.secretary")

PART = "upload-"                   # 传到一半的临时文件（tmp/ 里）名字的开头
CHUNK = 512 * 1024                 # 一块最多这么多字节（解开 base64 以后）
MAX_FILE = 256 * 1024 * 1024       # 一个文件最多这么大：64 kbps 的 AAC 约 8 小时
KEEP = timedelta(days=1)           # 传到一半这么久没有新的一块：删掉
MAX_HELD = 1000                    # 一次最多问这么多个指纹


class Refused(Exception):
    """这一块不收：状态码、错误代号、说明，另带的字段（docs/秘书接口.md 第 3.5、3.7 节）。"""

    def __init__(self, status: int, error: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.error, self.detail, self.extra = status, error, detail, extra


def part_path(store: BlobStore, device_id: str, sha256: str) -> Path:
    return Path(store.tmp_dir()) / f"{PART}{device_id}-{sha256}"


def _whole(store: BlobStore, device_id: str, sha256: str) -> Path:
    """收全了、正在进文件库的那一个。不以 PART 开头：没登记成的归 erase._clean_tmp。"""
    return Path(store.tmp_dir()) / f"whole-{device_id}-{sha256}"


def _on_disk(path: Path) -> int:
    """临时文件的实际长度；不在是 0。"""
    return path.stat().st_size if path.exists() else 0


def _received(conn, store: BlobStore, device_id: str, sha256: str, received: int) -> int:
    """记下的收到多少，和临时文件对一下：临时文件不在了或比记下的短，退回到它的实际长度（记下来）。"""
    have = _on_disk(part_path(store, device_id, sha256))
    if have >= received:
        return received
    conn.execute("UPDATE uploads SET received = %s WHERE device_id = %s AND sha256 = %s", (have, device_id, sha256))
    log.warning("分块上传：%s 的临时文件只有 %d 字节，记下的是 %d：退回到 %d", sha256[:12], have, received, have)
    return have


def held(conn, store: BlobStore, device_id: str, shas: list[str]) -> dict:
    """这些文件：文件库里已经有的（held），没有的（missing），没有的里面这台设备传到一半的收了多少（partial）。"""
    have = present(conn, store, shas)
    partial = {}
    with conn.transaction():
        for r in conn.execute("SELECT sha256, received FROM uploads WHERE device_id = %s AND sha256 = ANY(%s)"
                              " AND received > 0 FOR UPDATE", (device_id, [s for s in shas if s not in have])).fetchall():
            if n := _received(conn, store, device_id, r["sha256"], r["received"]):
                partial[r["sha256"]] = n
    return {"held": sorted(have), "missing": sorted(set(shas) - have.keys()), "partial": partial}


def _forbidden(refusals: list[authorization.Refusal]) -> Refused:
    e = authorization.NotAuthorized(refusals)
    return Refused(403, "not_authorized", "你没有允许采集、保留这个来源：什么都没存", denied=e.body()["denied"])


def chunk(pool: ConnectionPool, store: BlobStore, device_id: str, sha256: str, offset: int, size: int,
          mime: str | None, data: bytes, source: str) -> tuple[int, dict]:
    """收一块，返回（状态码，回答）。不收的抛 Refused。在一个事务里、锁着这一行做：同一个文件同时来两块，一块一块来。
    不收的情形在事务提交以后才抛：退回的“收到多少”、作废的那一行要留下来。"""
    path = part_path(store, device_id, sha256)
    refused = None
    with pool.connection() as conn:
        with conn.transaction():
            if denied := authorization.load(conn).storing([source]):
                conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s", (device_id, sha256))
                path.unlink(missing_ok=True)
        if denied:
            raise _forbidden(denied)
        with conn.transaction():
            if present(conn, store, [sha256]):        # 已经有了（以前传过，或者别的设备刚传完）：不用再传
                if conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s",
                                (device_id, sha256)).rowcount:
                    path.unlink(missing_ok=True)
                return 200, {"status": "exists"}
            conn.execute("INSERT INTO uploads (device_id, sha256, size, mime) VALUES (%s, %s, %s, %s)"
                         " ON CONFLICT DO NOTHING", (device_id, sha256, size, mime))
            row = conn.execute("SELECT size, mime, received FROM uploads WHERE device_id = %s AND sha256 = %s"
                               " FOR UPDATE", (device_id, sha256)).fetchone()
            received = _received(conn, store, device_id, sha256, row["received"])
            if (row["size"], row["mime"]) != (size, mime):
                refused = Refused(400, "bad_request",
                                  f"size、mime 和这个文件第一块说的不一样（{row['size']}、{row['mime']}）")
            elif offset != received:
                refused = Refused(409, "offset_mismatch", f"这个文件收到第 {received} 字节，从那里接着传",
                                  received=received)
            else:
                refused = _write(conn, store, path, device_id, sha256, offset, size, mime, data, source)
        if refused is not None:
            raise refused
    if offset + len(data) < size:
        return 200, {"status": "partial", "received": offset + len(data), "size": size}
    _whole(store, device_id, sha256).unlink(missing_ok=True)
    log.info("分块上传：收全了一个文件 %s，%d 字节", sha256[:12], size)
    return 201, {"status": "stored", "size": size}


def _write(conn, store: BlobStore, path: Path, device_id: str, sha256: str, offset: int, size: int, mime: str | None,
           data: bytes, source: str) -> Refused | None:
    """接上这一块；是最后一块就核对指纹、进文件库、记进 uploaded。指纹对不上、来源这时不再获准：这一行和临时文件删掉，返回 Refused。"""
    with open(path, "r+b" if offset else "wb") as f:
        f.truncate(offset)                            # 上次写进去了、没来得及记下的那一截不算
        f.seek(offset)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    received = offset + len(data)
    if received < size:
        conn.execute("UPDATE uploads SET received = %s, updated_at = now() WHERE device_id = %s AND sha256 = %s",
                     (received, device_id, sha256))
        return None
    conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s", (device_id, sha256))
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            digest.update(b)
    path.rename(whole := _whole(store, device_id, sha256))
    try:
        keep(conn, store, sha256, str(whole), size, mime, digest.hexdigest(), source)
    except authorization.NotAuthorized as e:
        whole.unlink()
        return _forbidden(e.refusals)
    except HashMismatch as e:
        whole.unlink()
        log.warning("分块上传：%s 传完了指纹对不上，作废", sha256[:12])
        return Refused(422, "hash_mismatch", "传完的文件算出来的指纹和说的不一样：整个作废，从头再传",
                       expected=e.expected, actual=e.actual)
    conn.execute("INSERT INTO uploaded (sha256, device_id) VALUES (%s, %s)"
                 " ON CONFLICT (sha256) DO UPDATE SET device_id = EXCLUDED.device_id, stored_at = now()",
                 (sha256, device_id))
    return None


def referenced(conn) -> None:
    """有记录在用的、文件已经删掉了的（登记没了）：不再管它们。"""
    conn.execute("DELETE FROM uploaded u WHERE EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = u.sha256)"
                 " OR NOT EXISTS (SELECT 1 FROM blobs b WHERE b.sha256 = u.sha256)")


def gc(pool: ConnectionPool, store: BlobStore) -> tuple[int, int]:
    """清两样，返回（传到一半的删了几个，传完没人用的删了几个）：
      · 传到一半的：KEEP 没有新的一块、文件库里已经有了（别的设备传完了）、设备吊销了。登记着、文件没了的不算有：
        传到一半的这份正是来补它的；
      · 传完的（uploaded）：有记录引用了的不再管；还没有记录引用、设备吊销了的，从文件库里删掉，连登记。
    传到一半的文件在提交以前删。传完没人用的先去掉登记、记下要删的文件（erase_files）、提交，再删文件（erase.finish_files，
    和删除是同一段代码）：提交失败时文件还在，不会“登记着、文件没了”（那样 held 说有，手机就不再传）；提交以后没来得及删的，
    常驻的投影器接着删；删以前再看一眼，同一个文件这期间又传完、又登记了的不删。
    第一样和后两步分开事务：chunk 先锁 uploads 的行、再拿收件的锁，第一样锁 uploads 的行时不能拿着收件的锁。"""
    with pool.connection() as conn:
        with conn.transaction():
            have = present(conn, store, [r["sha256"] for r in conn.execute("SELECT sha256 FROM uploads")])
            parts = conn.execute(
                "DELETE FROM uploads u USING devices d WHERE d.device_id = u.device_id AND (u.updated_at < now() - %s"
                " OR d.revoked_at IS NOT NULL OR u.sha256 = ANY(%s)) RETURNING u.device_id, u.sha256", (KEEP, list(have))).fetchall()
            for r in parts:
                part_path(store, r["device_id"], r["sha256"]).unlink(missing_ok=True)
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            referenced(conn)
            unused = [r["sha256"] for r in conn.execute(
                "DELETE FROM uploaded u USING devices d WHERE d.device_id = u.device_id AND d.revoked_at IS NOT NULL RETURNING u.sha256")]
            keys = erase.drop_files(conn.cursor(), unused)
        erase.finish_files(conn, store, keys)
    if parts or unused:
        log.info("分块上传：清掉 %d 个传到一半的、吊销了的设备传完了没有记录引用的 %d 个文件", len(parts), len(unused))
    return len(parts), len(unused)
