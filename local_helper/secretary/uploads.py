"""手机经入口传文件（docs/秘书接口.md 第 3.7 节）：分块传，断了接着传。

一个文件一块一块地 PUT，每块最多 CHUNK 字节（base64 放在信封里，一次请求连加密层在外层 1 MiB 以内）。
收下的接在临时文件后面（文件库的 tmp/upload-<设备>-<指纹>），收了多少记在 uploads 表（sql/014）。
最后一块到了：重算指纹，对上了进文件库（blobstore.keep，和 8090 的 PUT /v1/blobs/… 同一段代码），对不上整个作废。
一台设备只能接着传自己传到一半的（主键里有设备）。UPLOAD_TTL 没有新的一块的：gc 删掉。
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import timedelta
from pathlib import Path

from psycopg_pool import ConnectionPool

from ..blobstore import BlobStore, HashMismatch, keep, known

log = logging.getLogger("local_helper.secretary")

CHUNK = 512 * 1024                 # 一块最多这么多字节（解开 base64 以后）
MAX_FILE = 256 * 1024 * 1024       # 一个文件最多这么大：64 kbps 的 AAC 约 8 小时
UPLOAD_TTL = timedelta(days=7)     # 传到一半，这么久没有新的一块：删掉
MAX_HELD = 1000                    # 一次最多问这么多个指纹


class Refused(Exception):
    """这一块不收：状态码、错误代号、说明，另带的字段（docs/秘书接口.md 第 3.5、3.7 节）。"""

    def __init__(self, status: int, error: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.error, self.detail, self.extra = status, error, detail, extra


def part_path(store: BlobStore, device_id: str, sha256: str) -> Path:
    return Path(store.tmp_dir()) / f"upload-{device_id}-{sha256}"


def held(conn, device_id: str, shas: list[str]) -> dict:
    """这些文件：文件库里已经有的（held），没有的（missing），没有的里面这台设备传到一半的收了多少（partial）。"""
    have = {r["sha256"] for r in conn.execute("SELECT sha256 FROM blobs WHERE sha256 = ANY(%s)", (shas,))}
    partial = {r["sha256"]: r["received"] for r in conn.execute(
        "SELECT sha256, received FROM uploads WHERE device_id = %s AND sha256 = ANY(%s) AND received > 0",
        (device_id, [s for s in shas if s not in have]))}
    return {"held": sorted(have), "missing": sorted(set(shas) - have), "partial": partial}


def chunk(pool: ConnectionPool, store: BlobStore, device_id: str, sha256: str, offset: int, size: int,
          mime: str | None, data: bytes) -> tuple[int, dict]:
    """收一块，返回（状态码，回答）。不收的抛 Refused。整个在一个事务里、锁着这一行做：同一个文件同时来两块，一块一块来。"""
    path = part_path(store, device_id, sha256)
    with pool.connection() as conn:
        with conn.transaction():
            if known(conn, sha256):                   # 已经有了（以前传过，或者别的设备刚传完）：不用再传
                if conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s",
                                (device_id, sha256)).rowcount:
                    path.unlink(missing_ok=True)
                return 200, {"status": "exists"}
            conn.execute("INSERT INTO uploads (device_id, sha256, size, mime) VALUES (%s, %s, %s, %s)"
                         " ON CONFLICT DO NOTHING", (device_id, sha256, size, mime))
            row = conn.execute("SELECT size, mime, received FROM uploads WHERE device_id = %s AND sha256 = %s"
                               " FOR UPDATE", (device_id, sha256)).fetchone()
            if (row["size"], row["mime"]) != (size, mime):
                raise Refused(400, "bad_request", f"size、mime 和这个文件第一块说的不一样（{row['size']}、{row['mime']}）")
            if offset != row["received"]:
                raise Refused(409, "offset_mismatch", f"这个文件收到第 {row['received']} 字节，从那里接着传",
                              received=row["received"])
            with open(path, "r+b" if offset else "wb") as f:
                f.truncate(offset)                    # 上次写进去了、没来得及记下的那一截不算
                f.seek(offset)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            received = offset + len(data)
            if received < size:
                conn.execute("UPDATE uploads SET received = %s, updated_at = now() WHERE device_id = %s AND sha256 = %s",
                             (received, device_id, sha256))
                return 200, {"status": "partial", "received": received, "size": size}
            conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s", (device_id, sha256))
            digest = hashlib.sha256()
            with open(path, "rb") as f:
                while b := f.read(1 << 20):
                    digest.update(b)
            try:
                keep(conn, store, sha256, str(path), size, mime, digest.hexdigest())
                bad = None
            except HashMismatch as e:                 # 作废：这一行照样删掉（提交），临时文件删掉
                path.unlink()
                bad = e
        if bad:
            log.warning("分块上传：%s 传完了指纹对不上，作废", sha256[:12])
            raise Refused(422, "hash_mismatch", "传完的文件算出来的指纹和说的不一样：整个作废，从头再传",
                          expected=bad.expected, actual=bad.actual)
    log.info("分块上传：收全了一个文件 %s，%d 字节", sha256[:12], size)
    return 201, {"status": "stored", "size": size}


def gc(pool: ConnectionPool, store: BlobStore) -> int:
    """删掉 UPLOAD_TTL 没有新的一块的，和文件库里已经有了的（别的设备传完了）。返回删了几个。
    临时文件在提交以前删：同一个文件这时又从头传来，等这里提交了才建新的临时文件。"""
    with pool.connection() as conn, conn.transaction():
        rows = conn.execute(
            "DELETE FROM uploads u WHERE u.updated_at < now() - %s OR EXISTS (SELECT 1 FROM blobs b WHERE b.sha256 = u.sha256)"
            " RETURNING device_id, sha256", (UPLOAD_TTL,)).fetchall()
        for r in rows:
            part_path(store, r["device_id"], r["sha256"]).unlink(missing_ok=True)
    if rows:
        log.info("分块上传：清掉 %d 个传到一半的文件", len(rows))
    return len(rows)
