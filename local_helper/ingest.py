"""收件：把一批上传的记录原样封存，再追加进日志。

一批数据 = 若干行 JSON（JSONL），可以用 zstd 或 gzip 压缩。
第一行可以是批次头：{"local_helper_batch": 1, "created_ms": …, "cursors": {来源: 书签}}
其余每行一条记录，字段见 docs/protocol.md。

本人删掉的（erase.py，docs/删除.md）再送来不留：按身份删的拒收；落在某次删除的时间窗里、符合那次条件的收下就补删。
回答里的 refused 是这两样一共几条，封存的批次里也不留它们的行；MP4 段里有删掉的帧，那几帧换成黑帧再收。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
import logging
import os
from typing import Any, Callable

import zstandard
from psycopg import Connection, Cursor, pq
from psycopg.types.json import Jsonb

from .blobstore import BlobStore, batch_key

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"

# 收件的锁：写总账、删总账里的内容、往文件库里放和从文件库里删，都拿着它。保证 seq 的顺序就是提交的顺序。
# 锁的先后，全项目一条，从左到右拿，不许反着（反着会互相等死）：
#   MEMORY_LOCK（secretary/memory.locked）→ uploads 的行（secretary/uploads.py）→ LEDGER_LOCK
#   → projections（删除锁整张表 erase._quiet；投影器每一批锁自己那一行）→ erase_files 的行 → diary_days 的行 → 别的表
# 投影器的事务里不写总账、不拿 LEDGER_LOCK；问模型、连网、编码 MP4 都在拿这几样以前做。
LEDGER_LOCK = 727274
ERASE = "ledger.erase"        # 删除记录（erase.py）：谁、什么时候、删的范围、各删了多少
# 只能由本机进程直接写（append_batch 带 local=True）的来源和种类：秘书 App 的入口（secretary/）、秘书网关（gateway.py）、
# 删除（erase.py）。8090 的收件接口拒收：拿采集端的写令牌写一版这些记录，就能删掉提醒、改掉轮次的状态（投影器按采集时间挑当前版本）。
LOCAL_SOURCES = ("secretary", "mac:gateway", "local-helper")
LOCAL_KINDS = ("gateway.turn", "push.sent", ERASE)
log = logging.getLogger("local_helper.ingest")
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

    rec = {
        "source": source,
        "kind": kind,
        "t_event_ms": t_event,
        "t_event_end_ms": t_end,
        "t_event": ms_to_dt(t_event),          # type: ignore[arg-type]
        "t_event_end": ms_to_dt(t_end) if t_end is not None else None,
        "tz_offset_min": tz,
        "t_captured": ms_to_dt(t_captured) if t_captured is not None else None,
        "gone": gone,
        "payload": payload,
        "blobs": blobs,
    }
    rec["content_sha256"] = content_sha = _content_sha(rec)

    ext_id = obj.get("ext_id")
    if ext_id is None or ext_id == "":
        ext_id = content_sha
    ext_id = str(ext_id)
    if len(ext_id) > 500:
        ext_id = sha256_hex(ext_id.encode("utf-8"))
    rec["ext_id"] = ext_id
    return rec


def _content_sha(r: dict) -> str:
    """内容指纹：这一版的内容 + 它所带文件的指纹。内容不变，指纹就不变。"""
    return sha256_hex(canonical({
        "payload": r["payload"],
        "blobs": sorted([b["sha256"], b["role"]] for b in r["blobs"]),
        "gone": r["gone"],
        "t_event_ms": r["t_event_ms"],
        "t_event_end_ms": r["t_event_end_ms"],
    }))


def identity(r: dict) -> tuple[str, str, str]:
    return r["source"], r["kind"], r["ext_id"]


def _line(obj: dict) -> dict:
    """封存的一行记录 → 认它要的几样（来源、种类、ext_id、t_event），和收件时算的一样；别的不再校验（规矩以后改严了也照样认）。"""
    t, end = float(obj["t_event_ms"]), obj.get("t_event_end_ms")
    ext_id = obj.get("ext_id")
    if ext_id is None or ext_id == "":
        ext_id = _content_sha({
            "payload": obj.get("payload", {}), "gone": bool(obj.get("gone", False)), "t_event_ms": t,
            "t_event_end_ms": None if end is None else float(end),
            "blobs": [{"sha256": b["sha256"], "role": str(b.get("role") or "original")[:50]} for b in obj.get("blobs") or []]})
    ext_id = str(ext_id)
    if len(ext_id) > 500:
        ext_id = sha256_hex(ext_id.encode("utf-8"))
    return {"source": obj["source"], "kind": obj["kind"], "ext_id": ext_id, "t_event": ms_to_dt(t)}


def batch_lines(raw: bytes) -> tuple[str, list[tuple[bytes, dict | None]]]:
    """封存的一批：（压缩后缀，[(这一行原样, 认它要的几样；批次头是 None)]）。"""
    data, suffix = _decompress(raw, len(raw) * 1000)
    out: list[tuple[bytes, dict | None]] = []
    for line in data.split(b"\n"):
        if line.strip():
            obj = json.loads(line)
            out.append((line, None if "local_helper_batch" in obj else _line(obj)))
    return suffix, out


def strip_batch(raw: bytes, drop: Callable[[dict], bool]) -> bytes:
    """这批原始字节去掉 drop 说要去掉的记录的行，其余的行原样，按原来的压缩方式再压回去。"""
    suffix, lines = batch_lines(raw)
    body = b"".join(line + b"\n" for line, r in lines if r is None or not drop(r))
    if suffix == ".jsonl.zst":
        return zstandard.ZstdCompressor(level=6).compress(body)
    if suffix == ".jsonl.gz":
        return gzip.compress(body, mtime=0)
    return body


def local_only(source: str, kind: str) -> bool:
    return source in LOCAL_SOURCES or kind in LOCAL_KINDS or kind.startswith("chat.")


def append_batch(conn: Connection, blobs: BlobStore, device_id: str, batch_sha: str,
                 raw: bytes, max_bytes: int, *, local: bool = False) -> dict:
    """把一批记录追加进日志。同一批重发：什么都不改，照样回答成功。
    local：本机进程直接写的（入口、秘书网关）。不是的不许写 LOCAL_SOURCES、LOCAL_KINDS 和 chat.*；
    是的回答里多一项 seqs：每条记录的编号（和这一版内容一样的已经在了：那一条的编号；拒收的不在里面）。

    本人删掉的（erase.py，docs/删除.md）：按身份删的（秘书的对话、问答，tombstones）拒收；落在某次删除的时间窗里、
    又符合那次的条件的，收下以后在同一个事务里对那个窗再跑一遍同一个删除计划（erase.rerun）。两样都数进回答的 refused，
    封存的批次里也不留它们的行。MP4 段里有删掉的帧：那几帧换成黑帧再收（erase.black_incoming）。

    这些带出来的文件活（新编的 MP4 放进文件库、扫掉的文件删掉，erase_files）要在提交以后做（erase.finish_files）。
    conn 已经在调用方的事务里（入口、网关为了拿着收件的锁先查对话删没删再写）：这里的事务只是一个保存点，
    还没提交，文件活不在这里做，留给常驻的投影器的后台活（一分钟内，erase.RulesJob）；外层回滚了，erase_files 跟着回滚，
    编了一半的临时文件过 TMP_AGE 清掉，已经封存的这一批的文件由后台活删掉（_seal、clean_pending）。
    自己开的事务：提交以后马上做。"""
    from . import erase

    nested = conn.info.transaction_status != pq.TransactionStatus.IDLE
    header, recs, suffix = parse_batch(raw, max_bytes)
    if not local and (bad := next((r for r in recs if local_only(r["source"], r["kind"])), None)):
        raise BatchError(f"来源 {bad['source']}、种类 {bad['kind']} 只能由这台 Mac 上的入口和秘书网关直接写")
    now = datetime.now(timezone.utc)

    made: list[str] = []     # 删掉的帧换黑以后的新 MP4（临时文件）：提交以后才放进文件库；没提交就删掉
    try:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            dup = cur.execute("SELECT new_records, record_count FROM batches WHERE batch_sha256 = %s",
                              (batch_sha,)).fetchone()
            if dup:
                out = {"status": "duplicate", "records": dup["record_count"], "new": 0, "refused": 0}
                return {**out, "seqs": [s for s in (_seq_of(cur, r) for r in recs) if s]} if local else out

            shas = sorted({b["sha256"] for r in recs for b in r["blobs"]})
            n, (recs, banned) = len(recs), _refuse(cur, recs)
            wanted = {b["sha256"] for r in recs for b in r["blobs"]}
            if wanted:
                have = {r["sha256"] for r in cur.execute(
                    "SELECT sha256 FROM blobs WHERE sha256 = ANY(%s)", (list(wanted),))}
                if wanted - have:
                    raise MissingBlobs(sorted(wanted - have))
            files = erase.black_incoming(cur, blobs, recs, made)
            out, seqs = _append(cur, device_id, batch_sha, raw, header, recs, now, suffix)
            gone, more = erase.rerun(conn, blobs, recs, max_bytes, made)
            files += more + erase.sweep(cur, shas)
            refused = n - len(recs) + sum(1 for r in recs if (identity(r), r["t_event"]) in gone)
            # 原始字节最后封存：拒收的、补删的行去掉。事务没提交：留下的文件由后台活删掉（_seal）
            drop = (lambda r: identity(r) in banned or (identity(r), r["t_event"]) in gone) if refused else None
            mark = _seal(blobs, _inbox_key(cur, batch_sha), strip_batch(raw, drop) if drop else raw)
            out["refused"] = refused
            out["new"] -= sum(1 for q, r in zip(seqs, recs) if q is not None and (identity(r), r["t_event"]) in gone)
            if local:
                out["seqs"] = [s if s is not None else _seq_of(cur, r) for s, r in zip(seqs, recs)
                               if (identity(r), r["t_event"]) not in gone]
    except BaseException:
        for m in made:
            os.unlink(m)
        raise
    if refused:
        log.warning("收件：这一批 %d 条里拒收、补删了 %d 条（本人删掉的，见 docs/删除.md）", n, refused)
    if not nested:
        Path(mark).unlink(missing_ok=True)      # 提交了。后台活可能已经看到提交、先删了
        erase.finish_files(conn, blobs, files)
    return out


# 封存的批次“可能没提交”的标记：文件库 tmp/ 里的 batch-<年>-<月>-<批次的指纹><后缀>，对应 inbox/<年>/<月>/<指纹><后缀>
PENDING = "batch-"
_MARK = re.compile(r"batch-(\d{4})-(\d{2})-([0-9a-f]{64})(\.jsonl|\.jsonl\.zst|\.jsonl\.gz)")


def _seal(blobs: BlobStore, key: str, data: bytes) -> str:
    """封存一批（inbox/…）。在事务里、提交以前写（文件先于记录，不会“有记录、没文件”）；事务可能没提交（包在调用方的事务里、
    外层回滚了，或者进程中途死了），所以先在 tmp/ 里留一个标记，写明这个文件还没定。标记的名字就是封存文件的 key 换个写法，
    后台活从名字算回 key（不看内容）。自己开的事务提交以后马上删标记；别的留给后台活（clean_pending）。返回标记的路径。"""
    _, year, month, name = key.split("/")
    mark = os.path.join(blobs.tmp_dir(), f"{PENDING}{year}-{month}-{name}")
    with open(mark, "w", encoding="utf-8") as f:     # 空文件，有它就行
        os.fsync(f.fileno())
    blobs.put_bytes(key, data)       # 上次没提交的同一批留下的，整个换掉：那以后可能删过东西，这次要去掉的行更多
    return mark


def _mark_key(name: str) -> tuple[str, str] | None:
    """标记的名字 →（批次的指纹，封存文件的 key）。名字不是标记该有的样子：None。"""
    m = _MARK.fullmatch(name)
    return m and (m[3], batch_key(m[3], int(m[1]), int(m[2]), m[4]))


def clean_pending(conn: Connection, blobs: BlobStore) -> int:
    """后台活（erase.RulesJob，每分钟）：tmp/ 里封存批次的标记。拿着 LEDGER_LOCK 看：写标记的事务都拿着这把锁，
    拿到锁时它们都结束了。这一批在 batches 里（提交了）：删标记；不在（没提交）：封存的文件删掉，再删标记。
    只看 tmp/ 里的标记，不扫 inbox/。返回删了几个没提交的封存文件。
    封存文件的 key 从标记的名字算（_mark_key），不看标记的内容；名字对不上（写坏了的、别的东西）只删标记，不删任何文件。"""
    marks = list(Path(blobs.tmp_dir()).glob(PENDING + "*"))
    if not marks:
        return 0
    n = 0
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        keys = {m: _mark_key(m.name) for m in marks}
        done = {r["batch_sha256"] for r in conn.execute("SELECT batch_sha256 FROM batches WHERE batch_sha256 = ANY(%s)",
                                                        ([k[0] for k in keys.values() if k],))}
        for m, k in keys.items():
            if k and k[0] not in done:
                blobs.delete(k[1])
                n += 1
            m.unlink(missing_ok=True)       # 自己开的事务提交以后已经删了的
    if n:
        log.warning("删掉了 %d 个没提交的批次留下的封存文件", n)
    return n


def _seq_of(cur: Cursor, r: dict) -> int | None:
    row = cur.execute("SELECT seq FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                      " AND content_sha256 = %s", (r["source"], r["kind"], r["ext_id"], r["content_sha256"])).fetchone()
    return row and row["seq"]


def _inbox_key(cur: Cursor, batch_sha: str) -> str:
    return cur.execute("SELECT object_key FROM batches WHERE batch_sha256 = %s", (batch_sha,)).fetchone()["object_key"]


def append_records(conn: Connection, blobs: BlobStore, device_id: str, lines: list[dict], max_bytes: int) -> list[int]:
    """本机直接写一批（删除命令写删除记录、MP4 段的新版本）：照常封存、写进总账，不拒收、不补删。返回每条的编号。
    调用方已经在事务里、拿着 LEDGER_LOCK。"""
    raw = b"".join(json.dumps(x, ensure_ascii=False).encode() + b"\n" for x in lines)
    header, recs, suffix = parse_batch(raw, max_bytes)
    batch_sha = sha256_hex(raw)
    with conn.transaction():
        cur = conn.cursor()
        _, seqs = _append(cur, device_id, batch_sha, raw, header, recs, datetime.now(timezone.utc), suffix)
        _seal(blobs, _inbox_key(cur, batch_sha), raw)      # 包在调用方的事务里：标记留给后台活
    return [s if s is not None else _seq_of(conn.cursor(), r) for s, r in zip(seqs, recs)]


def _append(cur: Cursor, device_id: str, batch_sha: str, raw: bytes, header: dict, recs: list[dict], now: datetime,
            suffix: str) -> tuple[dict, list[int | None]]:
    """登记这一批、写进记录（同一版内容已经在的跳过），更新来源。返回（回答，每条的编号：跳过的是 None）。"""
    key = batch_key(batch_sha, now.year, now.month, suffix)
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
    return {"status": "stored", "records": len(recs), "new": total_new}, seqs


def _refuse(cur: Cursor, recs: list[dict]) -> tuple[list[dict], set[tuple[str, str, str]]]:
    """拒收按身份删掉的（tombstones：秘书的对话、问答），和整件删掉的办的事的每一条（erase.WHOLE_ERRAND：那边可能还没停，接着送来）。
    返回（留下的记录，拒收的身份）。"""
    from .erase import WHOLE_ERRAND

    if not recs:
        return recs, set()
    ids = [identity(r) for r in recs]
    banned = {(r["s"], r["k"], r["x"]) for r in cur.execute(
        "SELECT r.s, r.k, r.x FROM unnest(%s::text[], %s::text[], %s::text[]) r(s, k, x) WHERE EXISTS (SELECT 1 FROM tombstones t"
        " WHERE t.source_id = r.s AND ((t.kind, t.ext_id) = (r.k, r.x) OR (t.source_id, t.kind, t.ext_id) = (%s, %s, split_part(r.x, '/', 1))))",
        [*(list(x) for x in zip(*ids)), *WHOLE_ERRAND])}
    return [r for r in recs if identity(r) not in banned], {i for i in ids if i in banned}


def register_blob(conn: Connection, sha256: str, size: int, mime: str | None) -> bool:
    with conn.transaction():
        cur = conn.execute(
            "INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s)"
            " ON CONFLICT (sha256) DO NOTHING", (sha256, size, mime))
        return cur.rowcount == 1
