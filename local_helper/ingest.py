"""收件：把一批上传的记录原样封存，再追加进日志。

一批数据 = 若干行 JSON（JSONL），可以用 zstd 或 gzip 压缩。
第一行可以是批次头：{"local_helper_batch": 1, "created_ms": …, "cursors": {来源: 书签}}
其余每行一条记录，字段见 docs/protocol.md。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

import zstandard
from psycopg import Connection
from psycopg.types.json import Jsonb

from .blobstore import BlobStore, batch_key

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"

LEDGER_LOCK = 727274          # 追加日志时拿的锁：保证 seq 的顺序就是提交的顺序
# 只能由本机进程直接写（append_batch 带 local=True）的来源和种类：秘书 App 的入口（secretary/）、秘书网关（gateway.py）。
# 8090 的收件接口拒收：拿采集端的写令牌写一版这些记录，就能删掉提醒、改掉轮次的状态（投影器按采集时间挑当前版本）。
LOCAL_SOURCES = ("secretary", "mac:gateway")
LOCAL_KINDS = ("gateway.turn", "push.sent")
MAX_LINES = 200_000
MAX_PAYLOAD_BYTES = 512 * 1024

_SOURCE_RE = re.compile(r"^[A-Za-z0-9_.:@+\-/]{1,200}$")
_KIND_RE = re.compile(r"^[a-z0-9_.\-]{1,100}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class BatchError(ValueError):
    """这批数据格式不对；重发也没用，采集端应当隔离它。"""


class MissingBlobs(Exception):
    """记录引用的文件还没上传；采集端先传文件，再重发这批。"""

    def __init__(self, missing: list[str]):
        super().__init__("missing blobs")
        self.missing = missing


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def ms_to_dt(ms: float | int) -> datetime:
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)


def _decompress(raw: bytes, limit: int) -> tuple[bytes, str]:
    if raw[:4] == ZSTD_MAGIC:
        data = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
        suffix = ".jsonl.zst"
    elif raw[:2] == GZIP_MAGIC:
        data = gzip.decompress(raw)
        suffix = ".jsonl.gz"
    else:
        data, suffix = raw, ".jsonl"
    if len(data) > limit * 20:
        raise BatchError("解压后太大")
    return data, suffix


def _num(obj: dict, key: str, required: bool = False) -> float | None:
    v = obj.get(key)
    if v is None:
        if required:
            raise BatchError(f"缺少 {key}")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise BatchError(f"{key} 必须是数字（毫秒）")
    return float(v)


def parse_batch(raw: bytes, max_bytes: int) -> tuple[dict, list[dict], str]:
    """返回（批次头，规范化后的记录，封存文件的后缀）。"""
    data, suffix = _decompress(raw, max_bytes)
    header: dict = {}
    records: list[dict] = []
    lines = data.split(b"\n")
    if len(lines) > MAX_LINES:
        raise BatchError("一批最多 %d 行" % MAX_LINES)
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise BatchError(f"第 {n} 行不是合法 JSON：{e}") from None
        if not isinstance(obj, dict):
            raise BatchError(f"第 {n} 行必须是一个对象")
        if "local_helper_batch" in obj:
            if records or header:
                raise BatchError("批次头只能出现在第一行")
            header = obj
            continue
        try:
            records.append(_normalize(obj, header))
        except BatchError as e:
            raise BatchError(f"第 {n} 行：{e}") from None
    return header, records, suffix


def _normalize(obj: dict, header: dict) -> dict:
    source, kind = obj.get("source"), obj.get("kind")
    if not isinstance(source, str) or not _SOURCE_RE.match(source):
        raise BatchError("source 不合法")
    if not isinstance(kind, str) or not _KIND_RE.match(kind):
        raise BatchError("kind 不合法（小写字母、数字、点、下划线、连字符）")

    payload = obj.get("payload", {})
    if not isinstance(payload, dict):
        raise BatchError("payload 必须是一个对象")
    if len(canonical(payload)) > MAX_PAYLOAD_BYTES:
        raise BatchError("payload 太大；大块内容请作为文件上传，在 blobs 里引用")

    blobs = []
    for b in obj.get("blobs") or []:
        if not isinstance(b, dict) or not _SHA_RE.match(str(b.get("sha256", ""))):
            raise BatchError("blobs 里每项都要有 64 位十六进制的 sha256")
        blobs.append({
            "sha256": b["sha256"],
            "role": str(b.get("role") or "original")[:50],
            "name": (str(b["name"])[:500] if b.get("name") else None),
            "mime": (str(b["mime"])[:200] if b.get("mime") else None),
        })

    t_event = _num(obj, "t_event_ms", required=True)
    t_end = _num(obj, "t_event_end_ms")
    t_captured = _num(obj, "t_captured_ms") or _num(header, "created_ms")
    gone = bool(obj.get("gone", False))
    tz = obj.get("tz_offset_min")
    if tz is not None and (isinstance(tz, bool) or not isinstance(tz, int)):
        raise BatchError("tz_offset_min 必须是整数（分钟）")

    # 内容指纹：这一版的内容 + 它所带文件的指纹。内容不变，指纹就不变。
    content = {
        "payload": payload,
        "blobs": sorted([b["sha256"], b["role"]] for b in blobs),
        "gone": gone,
        "t_event_ms": t_event,
        "t_event_end_ms": t_end,
    }
    content_sha = sha256_hex(canonical(content))

    ext_id = obj.get("ext_id")
    if ext_id is None or ext_id == "":
        ext_id = content_sha
    ext_id = str(ext_id)
    if len(ext_id) > 500:
        ext_id = sha256_hex(ext_id.encode("utf-8"))

    return {
        "source": source,
        "kind": kind,
        "ext_id": ext_id,
        "content_sha256": content_sha,
        "t_event": ms_to_dt(t_event),          # type: ignore[arg-type]
        "t_event_end": ms_to_dt(t_end) if t_end is not None else None,
        "tz_offset_min": tz,
        "t_captured": ms_to_dt(t_captured) if t_captured is not None else None,
        "gone": gone,
        "payload": payload,
        "blobs": blobs,
    }


def local_only(source: str, kind: str) -> bool:
    return source in LOCAL_SOURCES or kind in LOCAL_KINDS or kind.startswith("chat.")


def append_batch(conn: Connection, blobs: BlobStore, device_id: str, batch_sha: str,
                 raw: bytes, max_bytes: int, *, local: bool = False) -> dict:
    """把一批记录追加进日志。同一批重发：什么都不改，照样回答成功。
    local：本机进程直接写的（入口、秘书网关）。不是的不许写 LOCAL_SOURCES、LOCAL_KINDS 和 chat.*；
    是的回答里多一项 seqs：每条记录的编号（和这一版内容一样的已经在了：那一条的编号）。"""
    header, recs, suffix = parse_batch(raw, max_bytes)
    if not local and (bad := next((r for r in recs if local_only(r["source"], r["kind"])), None)):
        raise BatchError(f"来源 {bad['source']}、种类 {bad['kind']} 只能由这台 Mac 上的入口和秘书网关直接写")
    now = datetime.now(timezone.utc)

    def seq_of(r: dict) -> int:
        return cur.execute("SELECT seq FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                           " AND content_sha256 = %s", (r["source"], r["kind"], r["ext_id"], r["content_sha256"])
                           ).fetchone()["seq"]

    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))

        dup = cur.execute("SELECT new_records, record_count FROM batches WHERE batch_sha256 = %s",
                          (batch_sha,)).fetchone()
        if dup:
            out = {"status": "duplicate", "records": dup["record_count"], "new": 0}
            return {**out, "seqs": [seq_of(r) for r in recs]} if local else out

        wanted = {b["sha256"] for r in recs for b in r["blobs"]}
        if wanted:
            have = {r["sha256"] for r in cur.execute(
                "SELECT sha256 FROM blobs WHERE sha256 = ANY(%s)", (list(wanted),))}
            if wanted - have:
                raise MissingBlobs(sorted(wanted - have))

        if recs:
            banned = {(r["source_id"], r["kind"], r["ext_id"]) for r in cur.execute(
                "SELECT source_id, kind, ext_id FROM tombstones WHERE source_id = ANY(%s)",
                (list({r["source"] for r in recs}),))}
            if banned:
                recs = [r for r in recs if (r["source"], r["kind"], r["ext_id"]) not in banned]

        # 先把原始字节封存，再写数据库。事务失败时最多多出一个没人引用的文件，无害。
        key = batch_key(batch_sha, now.year, now.month, suffix)
        blobs.put_bytes(key, raw)

        cur.execute(
            "INSERT INTO batches (batch_sha256, device_id, record_count, new_records, byte_size, object_key)"
            " VALUES (%s, %s, %s, 0, %s, %s)",
            (batch_sha, device_id, len(recs), len(raw), key),
        )
        sources = sorted({r["source"] for r in recs} | set((header.get("cursors") or {}).keys()))
        for s in sources:
            if not _SOURCE_RE.match(s):
                raise BatchError("cursors 里的来源名不合法")
            cur.execute("INSERT INTO sources (source_id, device_id) VALUES (%s, %s)"
                        " ON CONFLICT (source_id) DO NOTHING", (s, device_id))

        new_by_source: dict[str, int] = {}
        last_event: dict[str, datetime] = {}
        seqs: list[int | None] = []
        if recs:
            cur.executemany(
                "INSERT INTO records (source_id, kind, ext_id, content_sha256, t_event, t_event_end,"
                " tz_offset_min, t_captured, device_id, batch_sha256, gone, payload)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (source_id, kind, ext_id, content_sha256) DO NOTHING RETURNING seq",
                [(r["source"], r["kind"], r["ext_id"], r["content_sha256"], r["t_event"],
                  r["t_event_end"], r["tz_offset_min"], r["t_captured"] or now, device_id,
                  batch_sha, r["gone"], Jsonb(r["payload"])) for r in recs],
                returning=True,
            )
            blob_rows = []
            for r in recs:
                row = cur.fetchone()
                seqs.append(row["seq"] if row else None)
                if row:
                    new_by_source[r["source"]] = new_by_source.get(r["source"], 0) + 1
                    for b in r["blobs"]:
                        blob_rows.append((row["seq"], b["sha256"], b["role"], b["name"], b["mime"]))
                if r["source"] not in last_event or r["t_event"] > last_event[r["source"]]:
                    last_event[r["source"]] = r["t_event"]
                cur.nextset()
            if blob_rows:
                cur.executemany(
                    "INSERT INTO record_blobs (record_seq, sha256, role, name, mime)"
                    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", blob_rows)

        cursors = header.get("cursors") or {}
        for s in sources:
            cur.execute(
                "UPDATE sources SET device_id = %s, last_received = %s,"
                " first_received = COALESCE(first_received, %s),"
                " last_event = GREATEST(last_event, %s),"
                " record_count = record_count + %s,"
                " cursor = COALESCE(%s, cursor) WHERE source_id = %s",
                (device_id, now, now, last_event.get(s), new_by_source.get(s, 0),
                 Jsonb(cursors[s]) if s in cursors else None, s),
            )
        total_new = sum(new_by_source.values())
        cur.execute("UPDATE batches SET new_records = %s WHERE batch_sha256 = %s", (total_new, batch_sha))
        cur.execute("NOTIFY local_helper_records")
        out = {"status": "stored", "records": len(recs), "new": total_new}
        if local:
            out["seqs"] = [s if s is not None else seq_of(r) for s, r in zip(seqs, recs)]
    return out


def register_blob(conn: Connection, sha256: str, size: int, mime: str | None) -> bool:
    with conn.transaction():
        cur = conn.execute(
            "INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s)"
            " ON CONFLICT (sha256) DO NOTHING", (sha256, size, mime))
        return cur.rowcount == 1
