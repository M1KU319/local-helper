"""收件：把一批上传的记录原样封存，再追加进日志。

一批数据 = 若干行 JSON（JSONL），可以用 zstd 或 gzip 压缩。
第一行可以是批次头：{"local_helper_batch": 1, "created_ms": …, "cursors": {来源: 书签}}
写 2 的另带 "if_cursors": {来源: 版本}：书签还是问到时的那一版才收，不是就整批不收（BookmarkChanged）。
其余每行一条记录，字段见 docs/protocol.md。

一批要么每一条都有着落，要么什么都没变：有一行不对，整批不收（BatchError，写明每一行为什么），书签也不动。检查在 parse_batch，两个入口都用它。
一条记录存不存新的一版、哪一版是当前的，规则在 History。同一批再来，回第一次的回答（batches.receipt）。

本人删掉的（erase.py，docs/删除.md）再送来不留：按身份删的拒收；落在某次删除的时间窗里、符合那次条件的收下就补删。
回答里的 refused 是这两样一共几条，封存的批次里也不留它们的行；MP4 段里有删掉的帧，那几帧换成黑帧再收。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import zlib
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

import zstandard
from psycopg import Connection, Cursor, pq
from psycopg.types.json import Jsonb

from . import authorization
from .blobstore import BlobStore, batch_key, blob_key, present, sync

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
HEADER = {"local_helper_batch", "created_ms", "cursors", "if_cursors"}      # 批次头 2 只有这几个键
# 书签里一条流的这一项归本人：{确认哪一样: 编号}，只有 local-helper confirm（confirm）写得进去，采集端用过就去掉（collectors/streams.py）
CONFIRMED = "confirmed_by_owner"
# 书签里一条流写着 true：这一项只能带着条件换（批次头 2）。采集端自己写上的；没写的照旧，谁后写算谁的
CONDITIONAL = "conditional"
CLAIMS = ("new-source", "new-stream", "device", "account", "library")
log = logging.getLogger("local_helper.ingest")
MAX_LINES = 200_000
MAX_PAYLOAD_BYTES = 512 * 1024
MAX_EXPAND = 4                 # 解压以后最多是压缩上限的几倍

_SOURCE_RE = re.compile(r"[A-Za-z0-9_.:@+\-/]{1,200}")
_KIND_RE = re.compile(r"[a-z0-9_.\-]{1,100}")
FIELDS = {"source", "kind", "ext_id", "t_event_ms", "t_event_end_ms", "tz_offset_min", "t_captured_ms", "gone", "payload", "blobs"}      # 一行记录的字段（docs/protocol.md 第 3 节）
_SHA_RE = re.compile(r"[0-9a-f]{64}")


MAX_BAD = 100                  # 回答里最多列几行不对的


class BatchError(ValueError):
    """这批数据不对，什么都没存；原样重发也没用，采集端找出不对的那几条、隔离它们。bad：不对的那几行（最多头 MAX_BAD 行）
    [{"line": 第几行（从 1 数）, "error": 为什么}]，不带内容；整批读不了的是空的。"""

    def __init__(self, detail: str, bad: list[dict] | None = None):
        super().__init__(detail)
        self.bad = bad or []


class MissingBlobs(Exception):
    """记录引用的文件还没上传；采集端先传文件，再重发这批。"""

    def __init__(self, missing: list[str]):
        super().__init__("missing blobs")
        self.missing = missing


class BookmarkChanged(Exception):
    """带条件的一批（if_cursors）：这几个来源的书签不是采集端问到时的那一版了。整批没收；采集端重新问，再决定接着送还是停。"""
    error = "bookmark_changed"

    def __init__(self, sources: list[str]):
        super().__init__(f"{self.error}: " + ", ".join(sources))
        self.sources = sources


class BookmarkProtected(BookmarkChanged):
    """不带条件的一批，要改掉、去掉的里面有只能带着条件换的一项（CONDITIONAL、CONFIRMED）。整批没收；再送一遍也一样，要换成会带条件的采集器。"""
    error = "bookmark_protected"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def ms_to_dt(ms: float | int) -> datetime:
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)


def _frames(raw: bytes) -> Iterator[bytes]:
    """一批的原始字节 → 解开的内容，一小块一小块给。几帧（gzip 是几个成员）可以接在一起，每一帧都读到它的结束标记；
    断在半截的、后面有多余字节的抛 BatchError。没压缩的原样给。"""
    if raw[:4] == ZSTD_MAGIC:
        start = lambda: zstandard.ZstdDecompressor().decompressobj()      # noqa: E731
        feed = 1024        # zstd 的一块最少 4 字节，最多解出 128 KB：一次喂这么多，最多解出 32 MB
    elif raw[:2] == GZIP_MAGIC:
        start = lambda: zlib.decompressobj(wbits=31)      # noqa: E731
        feed = 32 * 1024   # deflate 最多约一千倍，也是 32 MB
    else:
        yield raw
        return
    at = 0
    while at < len(raw):
        frame = start()
        while not frame.eof:
            if at >= len(raw):
                raise BatchError("压缩数据不完整：最后一帧没有读到结尾")
            try:
                yield frame.decompress(raw[at:at + feed])
            except (zstandard.ZstdError, zlib.error) as e:
                raise BatchError(f"压缩数据坏了，或者后面有多余的字节：{e}") from None
            at = min(at + feed, len(raw))
        at -= len(frame.unused_data)


def _decompress(raw: bytes, limit: int | None) -> tuple[bytes, str]:
    """整个解开，返回（内容，封存文件的后缀）。超过 limit 个字节马上停。封存的批次收的时候量过，不再限。"""
    parts, size = [], 0
    for part in _frames(raw):
        size += len(part)
        if limit is not None and size > limit:
            raise BatchError(f"解压后太大：超过 {limit} 字节")
        parts.append(part)
    return b"".join(parts), ".jsonl.zst" if raw[:4] == ZSTD_MAGIC else ".jsonl.gz" if raw[:2] == GZIP_MAGIC else ".jsonl"


def _compress(body: bytes, suffix: str) -> bytes:
    if suffix == ".jsonl.zst":
        return zstandard.ZstdCompressor(level=6).compress(body)
    return gzip.compress(body, mtime=0) if suffix == ".jsonl.gz" else body


@dataclass
class Batch:
    """读好的一批。"""
    header: dict = field(default_factory=dict)
    head: bytes | None = None                             # 批次头那一行原样
    records: list[dict] = field(default_factory=list)     # raw 是那一行原样，line 是第几行
    suffix: str = ".jsonl"


def parse_batch(raw: bytes, max_bytes: int, admit: Callable[[str, str], str | None] | None = None, header: bool = True) -> Batch:
    """每一行都看完，有不对的抛 BatchError，写明是哪几行。
    max_bytes：压缩后的上限，解开的最多是它的 MAX_EXPAND 倍。admit：这个入口收不收这个来源、种类，不收返回为什么。
    header：收不收批次头；不收的入口里，带批次头那个键的一行不对。"""
    data, suffix = _decompress(raw, max_bytes * MAX_EXPAND)
    if data.count(b"\n", 0, len(data) - 1) >= MAX_LINES:
        raise BatchError(f"一批最多 {MAX_LINES} 行")
    out, bad, count = Batch(suffix=suffix), [], 0
    first = True
    for n, line in enumerate(data.split(b"\n"), 1):
        if not line.strip():
            continue
        try:
            try:
                obj = json.loads(line.decode("utf-8", "surrogatepass"))
            except json.JSONDecodeError as e:
                raise _Bad(f"不是合法 JSON：{e.msg}（第 {e.pos + 1} 个字符）") from None
            except UnicodeDecodeError:
                raise _Bad("不是 UTF-8") from None
            except (ValueError, RecursionError):
                raise _Bad("读不了：数字太长，或者套得太深") from None
            if header and isinstance(obj, dict) and "local_helper_batch" in obj:
                if not first:
                    raise _Bad("批次头只能出现在第一行")
                out.header, out.head = _header(obj), line
            else:
                out.records.append({**_normalize(obj, out.header, admit), "raw": line, "line": n})
        except _Bad as e:
            count += 1
            if len(bad) < MAX_BAD:
                bad.append({"line": n, "error": str(e)})
        first = False
    if bad:
        raise BatchError(f"第 {bad[0]['line']} 行：{bad[0]['error']}" + (f"（一共 {count} 行不对）" if count > 1 else ""), bad)
    return out


class _Bad(ValueError):
    """这一行不对。"""


def _storable(value: Any, what: str) -> int:
    """数据库存不存得下：没有 NaN、无穷大，字符串（连同键）里没有 \\u0000、没有落单的代理字符。返回写成 JSON 有多少字节。"""
    try:
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        size = len(text.encode())
    except UnicodeEncodeError:
        raise _Bad(f"{what} 里有落单的代理字符，不是完整的文字") from None
    except ValueError:
        raise _Bad(f"{what} 里有 NaN 或无穷大：数字只能是有限的") from None
    except RecursionError:
        raise _Bad("读不了：套得太深") from None
    if "\\u0000" in text and _has_nul(value):       # 字面上写着反斜杠 u0000 的一句话不算
        raise _Bad(f"{what} 里有 \\u0000：存不下，发之前去掉")
    return size


def _has_nul(value: Any) -> bool:
    todo = [value]
    while todo:
        x = todo.pop()
        if isinstance(x, str) and "\0" in x:
            return True
        todo += [*x, *x.values()] if isinstance(x, dict) else x if isinstance(x, list) else []
    return False


def _time(obj: dict, key: str) -> datetime | None:
    v = obj.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _Bad(f"{key} 必须是数字（毫秒）")
    try:
        t = ms_to_dt(v)
    except (OverflowError, ValueError, OSError):       # NaN、无穷大也在这里
        t = None
    if t is None or not 1 < t.year < 9999:             # 两头各留一年：后面要加减时间、换时区
        raise _Bad(f"{key} 不是能表示的时间（公元 2 年到 9998 年）")
    return t


def _header(obj: dict) -> dict:
    """批次头 → {created, cursors, if_cursors}。1 里不认得的键照旧不管；条件只能写在 2 里：只认 1 的服务器整批不收，不会当没看见。"""
    try:
        if isinstance(obj["local_helper_batch"], bool) or obj["local_helper_batch"] not in (1, 2):
            raise _Bad("local_helper_batch 只认 1、2")
        cursors = obj.get("cursors")
        if cursors is not None and not isinstance(cursors, dict):
            raise _Bad("cursors 必须是一个对象")
        for s in cursors or {}:
            if not _SOURCE_RE.fullmatch(s):
                raise _Bad("cursors 里的来源名不合法")
        _storable(cursors, "cursors")
        expected = obj.get("if_cursors")
        if obj["local_helper_batch"] == 1:
            if "if_cursors" in obj:
                raise _Bad("if_cursors 要和 local_helper_batch 2 一起写")
        elif odd := sorted(set(obj) - HEADER):
            raise _Bad("local_helper_batch 2 里不认得的键：" + "、".join(k[:40].encode("utf-8", "replace").decode() for k in odd[:3]))
        elif not cursors or not isinstance(expected, dict) or set(expected) != set(cursors) or not all(isinstance(v, str) for v in expected.values()):
            raise _Bad("local_helper_batch 2 要有 cursors，if_cursors 里同样的每个来源写一个版本")
        return {"created": _time(obj, "created_ms"), "cursors": cursors or {}, "if_cursors": expected or {}}
    except _Bad as e:
        raise _Bad(f"批次头：{e}") from None


def _normalize(obj: Any, header: dict, admit: Callable[[str, str], str | None] | None) -> dict:
    """一行 → 一条记录。类型不对的、认不出的不猜，抛 _Bad。"""
    if not isinstance(obj, dict):
        raise _Bad("必须是一个对象")
    if "local_helper_batch" in obj:
        raise _Bad("这个接口不收批次头")
    if odd := sorted(set(obj) - FIELDS):         # 写错了一个字母的 payload、gone 不能当成没写
        raise _Bad("不认得的字段：" + "、".join(k[:40].encode("utf-8", "replace").decode() for k in odd[:3]) + (f" 等 {len(odd)} 个" if len(odd) > 3 else ""))
    source, kind = obj.get("source"), obj.get("kind")
    if not isinstance(source, str) or not _SOURCE_RE.fullmatch(source):
        raise _Bad("source 不合法")
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise _Bad("kind 不合法（小写字母、数字、点、下划线、连字符）")
    if admit and (why := admit(source, kind)):
        raise _Bad(why)

    gone = obj.get("gone", False)
    if not isinstance(gone, bool):
        raise _Bad("gone 只能是 true 或 false")
    payload = obj.get("payload", {})
    if not isinstance(payload, dict):
        raise _Bad("payload 必须是一个对象")
    if _storable(payload, "payload") > MAX_PAYLOAD_BYTES:
        raise _Bad("payload 太大；大块内容请作为文件上传，在 blobs 里引用")

    t_event = _time(obj, "t_event_ms")
    if t_event is None:
        raise _Bad("缺少 t_event_ms")
    t_captured = _time(obj, "t_captured_ms")
    tz = obj.get("tz_offset_min")
    if tz is not None and (isinstance(tz, bool) or not isinstance(tz, int) or abs(tz) >= 1440):
        raise _Bad("tz_offset_min 必须是整数（分钟），不到 24 小时")
    ext_id = obj.get("ext_id")
    if ext_id is not None and (isinstance(ext_id, bool) or not isinstance(ext_id, (str, int))):
        raise _Bad("ext_id 必须是字符串或整数")
    _storable(ext_id, "ext_id")
    rec = {
        "source": source, "kind": kind, "t_event": t_event, "t_event_end": _time(obj, "t_event_end_ms"), "tz_offset_min": tz,
        "t_captured": header.get("created") if t_captured is None else t_captured, "gone": gone, "payload": payload,
        "blobs": _blobs(obj.get("blobs", [])),
    }
    if kind == "screen.video":
        _video(rec)
    return {**rec, "ext_id": _ext_id(obj)}


def _blobs(blobs: Any) -> list[dict]:
    if not isinstance(blobs, list):
        raise _Bad("blobs 必须是一个数组")
    out = []
    for b in blobs:
        if not isinstance(b, dict) or not isinstance(b.get("sha256"), str) or not _SHA_RE.fullmatch(b["sha256"]):
            raise _Bad("blobs 里每项都要有 64 位十六进制的 sha256")
        for key in ("role", "name", "mime"):
            if b.get(key) is not None and not isinstance(b[key], str):
                raise _Bad(f"blobs 里的 {key} 必须是字符串")
        out.append({"sha256": b["sha256"], "role": b.get("role") or "original", "name": b.get("name") or None, "mime": b.get("mime") or None})
    if _storable(out, "blobs") > MAX_PAYLOAD_BYTES:
        raise _Bad("blobs 太大")
    return out


def _video(rec: dict) -> None:
    """MP4 段：收件时要照 frames 把删掉的帧换黑（erase.black_incoming），缺了就没法对。没了的（gone）不换，所以不许带文件。"""
    if rec["gone"]:
        if rec["blobs"]:
            raise _Bad("gone 的 screen.video 不能带文件")
        return
    frames = rec["payload"].get("frames")
    if not isinstance(frames, list) or not all(
            isinstance(f, dict) and isinstance(f.get("ext_id"), str) and isinstance(f.get("offset_index"), int) and not isinstance(f["offset_index"], bool)
            and 0 <= f["offset_index"] < 2**31 for f in frames):
        raise _Bad("screen.video 的 payload.frames 必须是数组，每项有 ext_id 和 offset_index")
    if not any(b["role"] == "original" for b in rec["blobs"]):
        raise _Bad("screen.video 要带一个 role 是 original 的文件")


def _ext_id(obj: dict) -> str:
    """一行记录的 ext_id。没写的用内容算一个（来源没有编号的，内容一样就是同一条），太长的用它的指纹。
    封存的批次里没写的也这样认，所以算法不能变；它是身份，和内容指纹（record_content）是两回事。"""
    ext_id, end = obj.get("ext_id"), obj.get("t_event_end_ms")
    if ext_id is None or ext_id == "":
        return sha256_hex(canonical({
            "payload": obj.get("payload", {}), "gone": bool(obj.get("gone", False)),
            "blobs": sorted([b["sha256"], str(b.get("role") or "original")[:50]] for b in obj.get("blobs") or []),
            "t_event_ms": float(obj["t_event_ms"]), "t_event_end_ms": None if end is None else float(end)}))
    ext_id = str(ext_id)
    return ext_id if len(ext_id) <= 500 else sha256_hex(ext_id.encode("utf-8"))


def identity(r: dict) -> tuple[str, str, str]:
    return r["source"], r["kind"], r["ext_id"]


def _line(obj: dict) -> dict:
    """封存的一行记录 → 认它要的几样（来源、种类、ext_id、t_event），和收件时算的一样；别的不再校验（规矩以后改严了也照样认）。"""
    return {"source": obj["source"], "kind": obj["kind"], "ext_id": _ext_id(obj), "t_event": ms_to_dt(obj["t_event_ms"])}


def batch_lines(raw: bytes) -> tuple[str, list[tuple[bytes, dict | None]]]:
    """封存的一批：（压缩后缀，[(这一行原样, 认它要的几样；批次头是 None)]）。"""
    data, suffix = _decompress(raw, None)
    out: list[tuple[bytes, dict | None]] = []
    for line in data.split(b"\n"):
        if line.strip():
            obj = json.loads(line)
            out.append((line, None if "local_helper_batch" in obj else _line(obj)))
    return suffix, out


def strip_batch(raw: bytes, drop: Callable[[dict], bool]) -> bytes:
    """这批原始字节去掉 drop 说要去掉的记录的行，其余的行原样，按原来的压缩方式再压回去。"""
    suffix, lines = batch_lines(raw)
    return _compress(b"".join(line + b"\n" for line, r in lines if r is None or not drop(r)), suffix)


def local_only(source: str, kind: str) -> bool:
    return source in LOCAL_SOURCES or kind in LOCAL_KINDS or kind.startswith("chat.")


def _from_outside(source: str, kind: str) -> str | None:
    if local_only(source, kind):
        return f"来源 {source}、种类 {kind} 只能由这台 Mac 上的入口和秘书网关直接写"
    return None


# ───────────── 书签：换的条件、本人的确认（docs/collector-contract.md 第 3、6 节）─────────────

def bookmark_version(kept: Mapping[str, Any], source: str) -> str:
    """这个来源的书签现在是哪一版。kept：{来源: 书签}，没见过的来源不在里面，是 new；没有书签、清空过的是 null 那一版。采集端原样还回来，不用懂。"""
    return sha256_hex(canonical(kept[source])) if source in kept else "new"


def check_bookmarks(header: dict, kept: Mapping[str, Any], local: bool = False) -> None:
    """这一批能不能换掉书签。拿着收件的锁看，和换是同一个事务。kept：要换的来源现在的书签。
    不是带来的那一版：BookmarkChanged。外面送来的（local 不是真）书签里，本人的确认只能原样带着或者去掉，写一个新的：BatchError；
    没带条件，只能带着条件换的那几项又不是原样：BookmarkProtected。"""
    expected, cursors = header.get("if_cursors", {}), {} if local else header.get("cursors", {})
    if changed := sorted(s for s, v in expected.items() if bookmark_version(kept, s) != v):
        raise BookmarkChanged(changed)
    for s, cursor in cursors.items():
        had = _confirmations(kept.get(s))
        if any(k not in had or had[k] != v for k, v in _confirmations(cursor).items()):
            why = f"批次头：{CONFIRMED} 只有 local-helper confirm 能写，采集端只能原样带着，或者去掉"
            raise BatchError(f"第 1 行：{why}", [{"line": 1, "error": why}])
    if bare := sorted(s for s, cursor in cursors.items() if s not in expected and not _carried(kept.get(s), cursor)):
        raise BookmarkProtected(bare)


def _carried(before: Any, after: Any) -> bool:
    """只能带着条件换的那几项，after 里是不是都原样带着。还没用掉的确认也算：旧采集器盖掉它，本人的话就丢了。"""
    guarded = {k: e for k, e in before.items() if isinstance(e, dict) and (e.get(CONDITIONAL) is True or CONFIRMED in e)} if isinstance(before, dict) else {}
    return not guarded or isinstance(after, dict) and all(k in after and canonical(after[k]) == canonical(e) for k, e in guarded.items())


def _confirmations(cursor: Any) -> dict[str, Any]:
    return {k: e[CONFIRMED] for k, e in cursor.items() if isinstance(e, dict) and CONFIRMED in e} if isinstance(cursor, dict) else {}


def confirmed(cursor: Any, stream: str, claim: str, code: str) -> dict:
    """书签里这条流记上本人的一次确认，别的都不动。"""
    cursor = {} if cursor is None else cursor
    entry = cursor.get(stream) if isinstance(cursor, dict) else cursor
    if not isinstance(entry, dict | None):
        raise ValueError("这个来源的书签不是一条流一项的样子，记不上")
    entry = entry or {}
    return {**cursor, stream: {**entry, CONFIRMED: {**entry.get(CONFIRMED, {}), claim: code}}}


def unbound(source: str, erased: Iterable[str], rules: authorization.Rules) -> list[str]:
    """哪些别的来源上有管不到 source 的限制：只限那个来源的删除（erased）；写明了不准它（拒绝、收回、过期）、source 却准的一项；
    对某台设备关着（Rules.closed：书签不给看、不让换）、source 却没关的。只照名字列，不猜谁和谁是同一个。"""
    # * 不是一台设备、一个去处的编号：换成谁都没点名的那一个来问（""，没有这样的编号）。原样拿去问，撤了、过期的 * access * 就成了点名关着它
    asked = {(a, "" if p == authorization.ANY else p) for _, a, p in rules.decisions}

    def open_here(s: str, activity: str, party: str) -> bool:
        said_no = (r := rules.refusal(s, activity, party)) and r.reason != "not_authorized" and not rules.refusal(source, activity, party)
        return bool(said_no or activity == authorization.ACCESS and rules.closed([s], party) and not rules.closed([source], party))
    return sorted(({s for s, _, _ in rules.decisions if s != authorization.ANY and any(open_here(s, a, p) for a, p in asked)} | set(erased)) - {source})


def confirm(conn: Connection, source: str, stream: str, claim: str, code: str, outside: Iterable[str] = ()) -> None:
    """本人确认采集器停下来问的那一件（local-helper confirm，只有 cli.py 调）。编号是采集器照那一刻的事实算的，事实变了就不算数。
    new-source 是说“这是另一个来源，不是哪一个改了名”：别的来源上的删除和不准管不到它，所以那几个要另外一个一个写在 outside 里。"""
    if claim not in CLAIMS or not _SOURCE_RE.fullmatch(source) or not re.fullmatch(r"[0-9a-f]{16}", code):
        raise ValueError(f"照采集器说的那一行原样写：来源、流、{' | '.join(CLAIMS)}、16 位的编号")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        row = conn.execute("SELECT cursor, last_received FROM sources WHERE source_id = %s", (source,)).fetchone()
        if (claim == "new-source") == bool(row and row["last_received"]):
            raise ValueError(f"{source} " + ("收过，不是新的来源" if claim == "new-source" else "还没收过，要确认的是 new-source"))
        if claim == "new-source":
            erased = [r["source"] for r in conn.execute("SELECT DISTINCT source FROM erase_scopes WHERE source IS NOT NULL")]
            if left := [s for s in unbound(source, erased, authorization.load(conn)) if s not in set(outside)]:
                raise ValueError(f"没有确认。这几个来源上有只管它们自己的删除或者不准，管不到 {source}：{'、'.join(left)}。\n"
                                 "是其中一个改了名：不要确认，让采集器接着用原来的来源编号，那些限制就都还在。\n"
                                 "真是另一个来源，里面的东西不受那些限制：加上 " + " ".join(f"--outside {s}" for s in left))
        conn.execute("INSERT INTO sources (source_id, cursor) VALUES (%s, %s) ON CONFLICT (source_id) DO UPDATE SET cursor = EXCLUDED.cursor",
                     (source, Jsonb(confirmed(row and row["cursor"], stream, claim, code))))


def append_batch(conn: Connection, blobs: BlobStore, device_id: str, batch_sha: str, raw: bytes, max_bytes: int, *,
                 local: bool = False, admit: Callable[[str, str], str | None] = _from_outside, header: bool = True) -> dict:
    """把一批记录追加进日志。回答：records 这批几条，new 新存的几条，same 和总账里已有的一样、没存的几条，refused 本人删过所以
    不留的几条；三样加起来就是 records，每一条都有着落。同一批再来：什么都不改，status 写 duplicate，别的和第一次一样
    （第一次的回答可能没送到）。有一行不对的抛 BatchError，缺文件的抛 MissingBlobs，有一个来源没被允许采集或保留的抛
    authorization.NotAuthorized，带着条件、书签却换过了的抛 BookmarkChanged，没带条件、要换只能带着条件换的抛 BookmarkProtected：
    什么都没存，书签没动。

    admit、header：这个入口收什么（parse_batch）。
    local：本机进程直接写的（入口、秘书网关），什么来源和种类都能写；写在最后的就是当前版（_store）。
    回答里多一项 seqs：每条记录是总账里的哪一版（没存新的：和它一样的那一版；拒收的不在里面）。

    本人删掉的（erase.py，docs/删除.md）：按身份删的（秘书的对话、问答，tombstones）拒收；落在某次删除的时间窗里、
    又符合那次的条件的，收下以后在同一个事务里对那个窗再跑一遍同一个删除计划（erase.rerun）。两样都数进回答的 refused，
    封存的批次里也不留它们的行。MP4 段里有删掉的帧：那几帧换成黑帧再收（erase.black_incoming）。

    换黑的 MP4 在拿锁以前编（erase.Encoder）：锁里算出要编哪几份，没编过就退回来、放开锁，编好再从头来。这一批里的 MP4 要换黑、
    又编不出来（文件坏了、两分钟没编完）：那一行不对，抛 BatchError。总账里早就有的一段坏了：再算一遍，那一段整段删，这一批照收；
    它没坏、这一次没编成：不对的是要它换黑的帧那几行。

    这些带出来的文件活（新编的 MP4 放进文件库、扫掉的文件删掉，erase_files）要在提交以后做（erase.finish_files）。
    conn 已经在调用方的事务里（入口、网关为了拿着收件的锁先查对话删没删再写）：这里的事务只是一个保存点，
    还没提交，文件活不在这里做，留给常驻的投影器的后台活（一分钟内，erase.RulesJob）；外层回滚了，erase_files 跟着回滚，
    编了一半的临时文件过 TMP_AGE 清掉，已经封存的这一批的文件由后台活删掉（_seal、clean_pending）。
    自己开的事务：提交以后马上做。"""
    from . import erase

    nested = conn.info.transaction_status != pq.TransactionStatus.IDLE
    with conn.transaction():        # 收过的先认出来，不用再解一遍；拿到锁以后再看一次
        if again := _again(conn.cursor(), batch_sha, local):
            return again
    batch = parse_batch(raw, max_bytes, None if local else admit, header)
    now = datetime.now(timezone.utc)

    encoder = erase.Encoder(blobs, outside=not nested)     # 删掉的帧换黑以后的新 MP4：提交以后才放进文件库；没提交就删掉
    try:
        while True:
            encoder.taken = set()
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
                    if again := _again(cur, batch_sha, local):
                        return again
                    out, files, mark = _accept(conn, blobs, device_id, batch_sha, raw, batch, now, max_bytes, local, encoder)
                encoder.commit()
                break
            except erase.NotReady as e:           # 退回来了，锁放开了：编好再从头来
                encoder.ahead(e.wants)
            except erase.Broken as e:
                if mine := [r for r in batch.records if any(blob_key(b["sha256"]) == e.src for b in r["blobs"])]:
                    raise _refused(mine, e) from e
                # 总账里早就有的一段：记在 encoder.broken 里了，再算一遍，整段删
    except (authorization.NotAuthorized, BookmarkChanged):
        if not nested:           # 这一批的文件可能先传上来了：没有别的记录在用的，这时就删，不等那一天
            erase.drop_unused(conn, blobs, sorted({b["sha256"] for r in batch.records for b in r["blobs"]}))
        raise
    except erase.Undone as e:
        # 这一批带来的一段；没有，就是总账里早就有的一段，这一批的帧要它换黑
        rows = [r for r in batch.records if any(blob_key(b["sha256"]) == e.src for b in r["blobs"])] or [r for r in batch.records if r["kind"] == erase.FRAME]
        if not rows:
            raise
        raise _refused(rows, e) from e
    finally:
        encoder.close()
    if out["refused"]:
        log.warning("收件：这一批 %d 条里拒收、补删了 %d 条（本人删掉的，见 docs/删除.md）", out["records"], out["refused"])
    if not nested:
        Path(mark).unlink(missing_ok=True)      # 提交了。后台活可能已经看到提交、先删了
        erase.finish_files(conn, blobs, files)
    return {"status": "stored", **out}


def _refused(rows: list[dict], e: Exception) -> BatchError:
    return BatchError(f"第 {rows[0]['line']} 行：{e}", [{"line": r["line"], "error": str(e)} for r in rows])


def _accept(conn: Connection, blobs: BlobStore, device_id: str, batch_sha: str, raw: bytes, batch: Batch, now: datetime, max_bytes: int,
            local: bool, encoder: erase.Encoder) -> tuple[dict, list[str], str]:
    """收下这一批，在一个事务里、拿着收件的锁。返回（回答，erase_files 里这次的 key，封存的标记）。"""
    from . import erase

    cur = conn.cursor()
    cursors = set(batch.header.get("cursors") or {})
    if not local:
        rules = authorization.load(conn)
        # 看不到书签的设备也不能换掉它：没认出“不给看”的采集端会当成从没收到过，拿从头开始的书签盖住存着的那个
        if refusals := rules.storing({r["source"] for r in batch.records} | cursors) + rules.closed(cursors, device_id):
            raise authorization.NotAuthorized(refusals)
    if cursors:        # 先看准不准，再看条件：不给看书签的，也不说它换没换过
        check_bookmarks(batch.header, {r["source_id"]: r["cursor"] for r in cur.execute(
            "SELECT source_id, cursor FROM sources WHERE source_id = ANY(%s)", (sorted(cursors),))}, local)
    shas = sorted({b["sha256"] for r in batch.records for b in r["blobs"]})
    recs = _allowed(cur, [dict(r) for r in batch.records])        # 下面会改：可能要从头再来
    wanted = {b["sha256"] for r in recs for b in r["blobs"]}
    if wanted:
        if missing := wanted - present(conn, blobs, wanted).keys():
            raise MissingBlobs(sorted(missing))
    files = erase.black_incoming(cur, encoder, recs)
    key = _append(cur, device_id, batch_sha, len(raw), batch, recs, now, local)
    gone, more = erase.rerun(conn, blobs, recs, max_bytes, encoder)
    files += more + erase.sweep(cur, shas)
    kept = [r for r in recs if r["seq"] not in gone]
    out = _receipt(cur, batch_sha, batch, kept, local)
    # 原始字节最后封存：拒收的、补删的行去掉。事务没提交：留下的文件由后台活删掉（_seal）
    return out, files, _seal(blobs, key, raw if len(kept) == out["records"] else _compress(b"".join(
        x + b"\n" for x in ([batch.head] if batch.head else []) + [r["raw"] for r in kept]), batch.suffix))


def _receipt(cur: Cursor, batch_sha: str, batch: Batch, kept: list[dict], seqs: bool) -> dict:
    """这一批的回答，记进 batches.receipt。kept：留在总账里的那几条。"""
    new = sum(r["new"] for r in kept)
    out = {"records": len(batch.records), "new": new, "same": len(kept) - new, "refused": len(batch.records) - len(kept),
           **({"seqs": [r["seq"] for r in kept]} if seqs else {})}
    cur.execute("UPDATE batches SET receipt = %s WHERE batch_sha256 = %s", (Jsonb(out), batch_sha))
    return out


def _again(cur: Cursor, batch_sha: str, local: bool) -> dict | None:
    """这一批收过：第一次的回答。seqs 里后来彻底删掉的不给。"""
    row = cur.execute("SELECT receipt FROM batches WHERE batch_sha256 = %s", (batch_sha,)).fetchone()
    if not row:
        return None
    seqs = row["receipt"].pop("seqs", [])
    out = {"status": "duplicate", **row["receipt"]}
    if local:
        left = {r["seq"] for r in cur.execute("SELECT seq FROM records WHERE seq = ANY(%s) AND erased_by IS NULL", (seqs,))}
        out["seqs"] = [s for s in seqs if s in left]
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
    sync(blobs.tmp_dir())            # 标记先落盘，再写封存文件：断电以后不会只剩封存文件、没有标记
    blobs.put_bytes(key, data)       # 上次没提交的同一批留下的，整个换掉：那以后可能删过东西，这次要去掉的行更多
    return mark


def _mark_key(name: str) -> tuple[str, str] | None:
    """标记的名字 →（批次的指纹，封存文件的 key）。名字不是标记该有的样子：None。"""
    m = _MARK.fullmatch(name)
    return m and (m[3], batch_key(m[3], int(m[1]), int(m[2]), m[4]))


def clean_pending(conn: Connection, blobs: BlobStore) -> int:
    """后台活（erase.RulesJob，每分钟）：tmp/ 里封存批次的标记。拿着 LEDGER_LOCK 看：写标记的事务都拿着这把锁，
    拿到锁时它们都结束了。batches 里这一批封存的就是这个文件（提交了）：删标记；不是（没提交，或者同一批过了一个月才又送来、
    封存在新的那个月下面）：这个文件删掉，再删标记。
    只看 tmp/ 里的标记，不扫 inbox/。返回删了几个没提交的封存文件。
    封存文件的 key 从标记的名字算（_mark_key），不看标记的内容；名字对不上（写坏了的、别的东西）只删标记，不删任何文件。"""
    marks = list(Path(blobs.tmp_dir()).glob(PENDING + "*"))
    if not marks:
        return 0
    n = 0
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        keys = {m: _mark_key(m.name) for m in marks}
        done = {r["object_key"] for r in conn.execute("SELECT object_key FROM batches WHERE batch_sha256 = ANY(%s)",
                                                      ([k[0] for k in keys.values() if k],))}
        for m, k in keys.items():
            if k and k[1] not in done:
                blobs.delete(k[1])
                n += 1
            m.unlink(missing_ok=True)       # 自己开的事务提交以后已经删了的
    if n:
        log.warning("删掉了 %d 个没提交的批次留下的封存文件", n)
    return n


def append_records(conn: Connection, blobs: BlobStore, device_id: str, lines: list[dict], max_bytes: int) -> list[int]:
    """本机直接写几条（删除命令写删除记录、MP4 段的新版本）：照常封存、写进总账，不拒收、不补删。返回每条的编号，先后不变。
    一次删除可以换下几万段，所以一批满 max_bytes 就另起一批，和采集端送来的一样大。调用方已经在事务里、拿着 LEDGER_LOCK。"""
    raws, seqs = [bytearray()], []
    for x in lines:
        line = json.dumps(x, ensure_ascii=False).encode() + b"\n"
        if raws[-1] and len(raws[-1]) + len(line) > max_bytes:
            raws.append(bytearray())
        raws[-1] += line
    with conn.transaction():
        cur = conn.cursor()
        for raw in map(bytes, raws):
            batch, batch_sha = parse_batch(raw, max_bytes), sha256_hex(raw)
            key = _append(cur, device_id, batch_sha, len(raw), batch, batch.records, datetime.now(timezone.utc), True)
            seqs += _receipt(cur, batch_sha, batch, batch.records, True)["seqs"]
            _seal(blobs, key, raw)      # 包在调用方的事务里：标记留给后台活
    return seqs


def _allowed(cur: Cursor, recs: list[dict]) -> list[dict]:
    """去掉按身份删掉的（tombstones：秘书的对话、问答），和整件删掉的办的事的每一条（erase.WHOLE_ERRAND：那边可能还没停，接着送来）。"""
    from .erase import WHOLE_ERRAND

    if not recs:
        return []
    banned = {(r["s"], r["k"], r["x"]) for r in cur.execute(
        "SELECT r.s, r.k, r.x FROM unnest(%s::text[], %s::text[], %s::text[]) r(s, k, x) WHERE EXISTS (SELECT 1 FROM tombstones t"
        " WHERE t.source_id = r.s AND ((t.kind, t.ext_id) = (r.k, r.x) OR (t.source_id, t.kind, t.ext_id) = (%s, %s, split_part(r.x, '/', 1))))",
        [*(list(x) for x in zip(*map(identity, recs))), *WHOLE_ERRAND])}
    return [r for r in recs if identity(r) not in banned]


def _append(cur: Cursor, device_id: str, batch_sha: str, size: int, batch: Batch, recs: list[dict], now: datetime, local: bool) -> str:
    """登记这一批、照版本规则写进记录（_store），更新来源。recs：这一批里要存的。返回封存文件的 key。回答由调用方写（_receipt）。"""
    key = batch_key(batch_sha, now.year, now.month, batch.suffix)
    cur.execute(
        "INSERT INTO batches (batch_sha256, device_id, record_count, new_records, byte_size, object_key, receipt)"
        " VALUES (%s, %s, %s, 0, %s, %s, '{}')", (batch_sha, device_id, len(recs), size, key))
    cursors = batch.header.get("cursors") or {}
    sources = sorted({r["source"] for r in recs} | set(cursors))
    for s in sources:
        cur.execute("INSERT INTO sources (source_id, device_id) VALUES (%s, %s)"
                    " ON CONFLICT (source_id) DO NOTHING", (s, device_id))

    added = _store(cur, device_id, batch_sha, recs, now, local) if recs else {}
    last_event: dict[str, datetime] = {}
    for r in recs:
        if r["t_event"] <= now:        # 以后的事（日历）、写错了日期的信不算：不然“数据截至”一直停在那一天
            last_event[r["source"]] = max(r["t_event"], last_event.get(r["source"], r["t_event"]))
    for s in sources:
        cur.execute(
            "UPDATE sources SET device_id = %s, last_received = %s,"
            " first_received = COALESCE(first_received, %s),"
            " last_event = GREATEST(last_event, %s),"
            " record_count = record_count + %s,"
            " cursor = COALESCE(%s, cursor) WHERE source_id = %s",
            (device_id, now, now, last_event.get(s), added.get(s, 0),
             Jsonb(cursors[s]) if s in cursors else None, s),
        )
    cur.execute("UPDATE batches SET new_records = %s WHERE batch_sha256 = %s", (sum(r["new"] for r in recs), batch_sha))
    cur.execute("NOTIFY local_helper_records")
    return key


# ───────────── 版本规则（docs/protocol.md 第 3 节）─────────────

@dataclass
class Said:
    """来源说过一次：一条记录在 t 的时候是什么内容。"""
    t: datetime          # 采集时间
    n: int               # 谁先到（records.seq、record_seen.n，同一个序列里取的号）
    content: str         # 内容指纹（record_content）
    seq: int             # 总账里的哪一版
    device: str          # 哪台设备、哪一批说的
    batch: str

    @property
    def own(self) -> bool:
        """这一次自己就是那一版；不是的话，是说“和那一版一样，没变”。"""
        return self.n == self.seq


class History:
    """一条记录（来源、种类、ext_id）来源说过的每一次，按采集时间、谁先到排；彻底删掉的不算。总账里的版本是它的变化点：
    内容和前一次不一样的那一次存成一版。所以当前版（采集时间最晚、同一刻里后到的那版）的内容，就是来源最后一次说的。"""

    def __init__(self, said: list[Said]) -> None:
        self.said = sorted(said, key=self._order)
        self._at = {(s.t, s.content): s for s in said}

    @staticmethod
    def _order(s: Said) -> tuple[datetime, int]:
        return s.t, s.n

    def add(self, new: Said, number: Callable[[], int]) -> tuple[bool, tuple[Said, int] | None]:
        """来源又说了一次。new.n 比以前的都大，new.seq 先写成 new.n（自己是新的一版）。返回（记不记这一次，要补的一版）。
          1. 同一刻说过一样的：重传，不记；new.seq 改成那一版。
          2. 不晚于它的里头最新的那次一样：没变，new.seq 改成那一版。
          3. 别的：存成新的一版。它插在一次“没变”前面时，来源那时候是又变回去了，那一次也要成一版：换一个新的号（number），
             和它原来等于的那一版的号一起返回，内容照那一版抄。同一刻后来又改了的不用补。"""
        if old := self._at.get((new.t, new.content)):
            new.seq = old.seq
            return False, None
        self._at[new.t, new.content] = new
        i = bisect_right(self.said, self._order(new), key=self._order)
        before = self.said[i - 1] if i else None
        self.said.insert(i, new)
        if before and before.content == new.content:
            new.seq = before.seq
            return True, None
        after = self.said[i + 1:i + 3]
        if not after or after[0].own or (len(after) > 1 and after[1].t == after[0].t):
            return True, None
        back, old_seq = after[0], after[0].seq
        back.n = back.seq = number()
        for s in self.said[i + 2:]:
            if s.seq != old_seq:
                break
            s.seq = back.seq
        return True, (back, old_seq)


def _store(cur: Cursor, device_id: str, batch_sha: str, recs: list[dict], now: datetime, local: bool) -> dict[str, int]:
    """照版本规则（History）定每条存不存，写进 records、record_blobs、record_seen。每条写上 seq（总账里的哪一版）、new（是不是新存的）。
    返回每个来源多了几版。

    local：这台 Mac 上的程序自己写的，写在最后的就是当前的。采集时间取“它写的时刻”和“这条最后一次的时刻加 1 毫秒”里晚的：
    钟往回拨过、两个线程抢着写，先后也和编号（App 按编号合并）一致。采集端送来的照它们自己的时刻。"""
    cur.executemany("SELECT record_content(%s, %s, %s, %s, %s, %s) AS content",
                    [(Jsonb(r["payload"]), r["gone"], r["t_event"], r["t_event_end"], r["tz_offset_min"], Jsonb(r["blobs"])) for r in recs],
                    returning=True)
    content = [cur.fetchone()["content"]]
    while cur.nextset():
        content.append(cur.fetchone()["content"])

    said: dict[tuple, list[Said]] = {identity(r): [] for r in recs}
    known: dict[int, int] = {}       # record_seen 里现在的：号 → 哪一版
    for r in cur.execute(
            "WITH v AS (SELECT r.* FROM unnest(%s::text[], %s::text[], %s::text[]) i(s, k, x) JOIN records r ON r.source_id = i.s"
            " AND r.kind = i.k AND r.ext_id = i.x WHERE r.erased_by IS NULL)"
            " SELECT source_id, kind, ext_id, t_captured, seq AS n, content_sha256, seq, device_id, batch_sha256 FROM v UNION ALL"
            " SELECT v.source_id, v.kind, v.ext_id, s.t_captured, s.n, v.content_sha256, s.seq, s.device_id, s.batch_sha256"
            " FROM record_seen s JOIN v ON v.seq = s.seq", [list(x) for x in zip(*said)]).fetchall():
        said[r["source_id"], r["kind"], r["ext_id"]].append(
            Said(r["t_captured"], r["n"], r["content_sha256"], r["seq"], r["device_id"], r["batch_sha256"]))
        if r["n"] != r["seq"]:
            known[r["n"]] = r["seq"]
    history = {i: History(s) for i, s in said.items()}

    # 先用一串比谁都大的假号排先后，都定下来再从序列里取真的：要几个取几个，先后不变
    fresh: dict[int, int] = {}

    def number() -> int:
        n = (1 << 62) + len(fresh)
        fresh[n] = n
        return n

    unused, copies = [], []
    for r, c in zip(recs, content):
        h, t, n = history[identity(r)], r["t_captured"] or now, number()
        if local and h.said:
            t = max(t, h.said[-1].t + timedelta(milliseconds=1))
        r["said"] = Said(t, n, c, n, device_id, batch_sha)
        noted, back = h.add(r["said"], number)
        r["new"] = noted and r["said"].own
        if not noted:
            unused.append(n)
        if back:
            copies.append((r["source"], *back))
    for n in unused:
        del fresh[n]
    fresh = dict(zip(sorted(fresh), sorted(x["n"] for x in cur.execute(
        "SELECT nextval(pg_get_serial_sequence('records', 'seq')) AS n FROM generate_series(1, %s)", (len(fresh),)))))
    real = lambda n: fresh.get(n, n)      # noqa: E731

    for r in recs:
        r["seq"] = real(r["said"].seq)
    own = [r for r in recs if r["new"]]
    cur.executemany(
        "INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_event_end, tz_offset_min, t_captured,"
        " device_id, batch_sha256, gone, payload) OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        [(r["seq"], r["source"], r["kind"], r["ext_id"], r["said"].content, r["t_event"], r["t_event_end"], r["tz_offset_min"],
          r["said"].t, device_id, batch_sha, r["gone"], Jsonb(r["payload"])) for r in own])
    cur.executemany("INSERT INTO record_blobs (record_seq, sha256, role, name, mime) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    [(r["seq"], b["sha256"], b["role"], b["name"], b["mime"]) for r in own for b in r["blobs"]])
    for _, back, old in copies:
        cur.execute("INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_event_end, tz_offset_min, t_captured,"
                    " device_id, batch_sha256, gone, payload, image_erased_by) OVERRIDING SYSTEM VALUE SELECT %s, source_id, kind, ext_id,"
                    " content_sha256, t_event, t_event_end, tz_offset_min, %s, %s, %s, gone, payload, image_erased_by FROM records WHERE seq = %s",
                    (real(back.seq), back.t, back.device, back.batch, real(old)))
        cur.execute("INSERT INTO record_blobs (record_seq, sha256, role, name, mime) SELECT %s, sha256, role, name, mime FROM record_blobs"
                    " WHERE record_seq = %s", (real(back.seq), real(old)))

    seen = {real(s.n): s for h in history.values() for s in h.said if not s.own}
    cur.execute("DELETE FROM record_seen WHERE n = ANY(%s)", ([n for n in known if n not in seen],))
    cur.executemany("UPDATE record_seen SET seq = %s WHERE n = %s",
                    [(real(s.seq), n) for n, s in seen.items() if n in known and known[n] != real(s.seq)])
    cur.executemany("INSERT INTO record_seen (n, seq, t_captured, device_id, batch_sha256) VALUES (%s, %s, %s, %s, %s)",
                    [(n, real(s.seq), s.t, s.device, s.batch) for n, s in seen.items() if n not in known])
    added: dict[str, int] = {}
    for source in [r["source"] for r in own] + [c[0] for c in copies]:
        added[source] = added.get(source, 0) + 1
    return added


def register_blob(conn: Connection, sha256: str, size: int, mime: str | None) -> None:
    """文件放进了文件库，登记。本来就登记着的（文件没了、又传来的）：大小、时刻照这一次的，类型不动。
    时刻是“没有记录用的留多久”从哪儿算起（erase.sweep_unused）：照以前的算，刚补回来的马上就会被当成早没人用的删掉。"""
    conn.execute("INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s)"
                 " ON CONFLICT (sha256) DO UPDATE SET byte_size = EXCLUDED.byte_size, created_at = now()", (sha256, size, mime))
