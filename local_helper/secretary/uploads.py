"""手机经入口传录音：分块传，断了接着传；录音的记录收下以前要查的两样（settle）；本人在 Mac 上彻底删了哪些（erased）。
只收口述备忘的原始录音：来源 SOURCE，类型 MIME，别的不收。记录写得对不对、和总账合不合，都归 capture.py，这里不另查一遍。

一个文件一块一块地 PUT，每块最多 CHUNK 字节（base64 放在信封里，一次请求连加密层在外层 1 MiB 以内）。
收下的接在临时文件后面（文件库的 tmp/upload-<设备>-<指纹>），收了多少记在 uploads 表（sql/014）。
临时文件不在了或比记下的短（入口重启、上次收完那一步半路失败）：收了多少按临时文件的实际长度算。
最后一块到了：重算指纹，对上了进文件库（blobstore.keep，和 8090 的 PUT /v1/blobs/… 同一段代码），对不上整个作废。
这时临时文件先换个名字（_whole），登记提交以后才删；没登记成的归 erase._clean_tmp，手机从头再传。

每一块（登记也在最后一块里）都拿着收件的锁再查一遍：设备没吊销、来源还准采集和保留（barred）。不行的，这一块不写，已经收下的一半也删掉。
锁拿到事务结束，所以最后一块算指纹时也拿着：最大的文件（MAX_FILE）不到一秒，平常的录音几十毫秒。
开头不是 ADTS 的 AAC 的，第一块就不收（adts）。只看头两帧，不解码：后面是什么不保证。

一台设备只看得见自己的（own）：自己传完了的，和自己的录音记录里引用着的。文件库里别的（别的设备传的、别的来源的旧文件）
一律当没有，和真的没有分不出来；要用就得自己把每个字节传一遍。传完的记在 uploaded 表（sql/016），自己的记录引用了就不再管它。

手机上删了的（gone）：那台手机自己送过标记，同一条录音才到的，不收（settle）。标记本身收不收，capture.check_batch 定。
Mac 上彻底删了的：设备拿着编号来问，才答删了（erased）。录音、手记、更正都问得到。

gc：KEEP 没有新的一块的、吊销了的、来源不再获准的，传到一半的删掉；吊销了的设备传完还没有记录引用的马上删掉；
传完一天还没有记录引用的，不管是谁传的，erase.sweep_unused 删。同一个文件有记录在用就不删。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from psycopg_pool import ConnectionPool

from .. import authorization, capture
from ..blobstore import BlobStore, HashMismatch, keep, present
from ..ingest import LEDGER_LOCK, ms_to_dt

log = logging.getLogger("local_helper.secretary")

SOURCE, KIND, MIME = "iphone:voice", capture.VOICE, "audio/aac"      # 只收这一种文件
PART = "upload-"                   # 传到一半的临时文件（tmp/ 里）名字的开头
CHUNK = 512 * 1024                 # 一块最多这么多字节（解开 base64 以后）
MAX_FILE = 256 * 1024 * 1024       # 一个文件最多这么大：64 kbps 的 AAC 约 8 小时
KEEP = timedelta(days=1)           # 传到一半这么久没有新的一块、传完这么久没有记录引用：删掉
MAX_HELD = 1000                    # 一次最多问这么多个指纹
MAX_IDS = 100                      # 一次最多问这么多条删没删
SHA = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")      # 问删没删的编号：小写的 UUID


class Refused(Exception):
    """不收、不答：状态码、错误代号、说明，另带的字段。说明是写死的，不抄送来的东西。"""

    def __init__(self, status: int, error: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.error, self.detail, self.extra = status, error, detail, extra


def _forbidden(refusals: list[authorization.Refusal], detail: str = "你没有允许采集、保留这个来源：什么都没存") -> Refused:
    return Refused(403, "not_authorized", detail, denied=authorization.NotAuthorized(refusals).body()["denied"])


def _wrong_type() -> Refused:
    return Refused(422, "wrong_type", "这个文件不是收得下的录音：要 ADTS 的 AAC")


# ───────────── 分块传 ─────────────

def adts(head: bytes) -> bool:
    """开头是不是 ADTS 的 AAC（App 的 AudioRecorderEngine 录的就是）：同步字、layer 是 0、采样率的编号有效、这一帧的长度说得通；
    下一帧的头也在这一段里的，也要对。"""
    def length(at: int) -> int:
        """从 at 开始的一帧多长；不是帧头是 0。"""
        h = head[at:at + 7]
        if len(h) < 7 or h[0] != 0xFF or h[1] & 0xF6 != 0xF0 or (h[2] >> 2 & 15) > 12:
            return 0
        n = (h[3] & 3) << 11 | h[4] << 3 | h[5] >> 5
        return n if n > (7 if h[1] & 1 else 9) else 0
    first = length(0)
    return first > 0 and (len(head) < first + 7 or length(first) > 0)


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


def own(conn, store: BlobStore, device_id: str, shas: list[str]) -> set[str]:
    """这些文件里这台设备能引用、能知道有的：登记的类型是 MIME，而且是它自己传完的，或者它自己没删掉的录音记录里当 MIME 引用着。文件也要在。"""
    mine = [r["sha256"] for r in conn.execute(
        "SELECT b.sha256 FROM blobs b WHERE b.sha256 = ANY(%s) AND b.mime = %s"
        " AND (EXISTS (SELECT 1 FROM uploaded u WHERE u.sha256 = b.sha256 AND u.device_id = %s)"
        " OR EXISTS (SELECT 1 FROM record_blobs rb JOIN records r ON r.seq = rb.record_seq WHERE rb.sha256 = b.sha256 AND rb.mime = b.mime"
        " AND r.source_id = %s AND r.kind = %s AND r.device_id = %s AND r.erased_by IS NULL))",
        (shas, MIME, device_id, SOURCE, KIND, device_id)).fetchall()]
    return set(present(conn, store, mine)) if mine else set()


def held(conn, store: BlobStore, device_id: str, shas: list[str]) -> dict:
    """这些文件：这台设备已经传好的（held），别的都是没有（missing），没有的里面它传到一半的收了多少（partial）。来源不准采集保留的不答。"""
    with conn.transaction():
        if denied := authorization.load(conn).storing([SOURCE]):
            raise _forbidden(denied)
        have, partial = own(conn, store, device_id, shas), {}
        for r in conn.execute("SELECT sha256, received FROM uploads WHERE device_id = %s AND sha256 = ANY(%s)"
                              " AND received > 0 FOR UPDATE", (device_id, [s for s in shas if s not in have])).fetchall():
            if n := _received(conn, store, device_id, r["sha256"], r["received"]):
                partial[r["sha256"]] = n
    return {"held": sorted(have), "missing": sorted(set(shas) - have), "partial": partial}


def barred(conn, device_id: str, sources: Iterable[str] = (SOURCE,)) -> Refused | None:
    """拿收件的锁，再看这台设备还能不能存：没吊销、这些来源都准采集和保留。能是 None。查过的到这次事务结束都作数：改授权要拿同一把锁，
    吊销要等设备这一行（FOR SHARE）；正在吊销的，等它提交了再看。锁的先后：uploads 的行 → 收件的锁 → devices 的行；吊销不拿前两样。"""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    if not conn.execute("SELECT 1 FROM devices WHERE device_id = %s AND revoked_at IS NULL FOR SHARE", (device_id,)).fetchone():
        return Refused(403, "revoked", "这台设备吊销了：什么都没存")      # 它收不到这句：入口回外层 401
    denied = authorization.load(conn).storing(sources)
    return _forbidden(denied) if denied else None


def chunk(pool: ConnectionPool, store: BlobStore, device_id: str, sha256: str, offset: int, size: int,
          data: bytes) -> tuple[int, dict]:
    """收一块，返回（状态码，回答）。不收的抛 Refused。在一个事务里、锁着这一行做：同一个文件同时来两块，一块一块来。
    不收的情形在事务提交以后才抛：退回的“收到多少”、作废的那一行要留下来。"""
    if not offset and not adts(data):
        raise _wrong_type()
    path, exists = part_path(store, device_id, sha256), False
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("INSERT INTO uploads (device_id, sha256, size, mime) VALUES (%s, %s, %s, %s)"
                         " ON CONFLICT DO NOTHING", (device_id, sha256, size, MIME))
            row = conn.execute("SELECT size, mime, received FROM uploads WHERE device_id = %s AND sha256 = %s"
                               " FOR UPDATE", (device_id, sha256)).fetchone()
            refused = barred(conn, device_id)
            if refused is None:
                exists = sha256 in own(conn, store, device_id, [sha256])        # 它自己传过了：不用再传
            if refused or exists:
                conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s", (device_id, sha256))
                path.unlink(missing_ok=True)
            else:
                refused = _write(conn, store, path, device_id, sha256, row, offset, size, data)
        if refused is not None:
            raise refused
    if exists:
        return 200, {"status": "exists"}
    if offset + len(data) < size:
        return 200, {"status": "partial", "received": offset + len(data), "size": size}
    _whole(store, device_id, sha256).unlink(missing_ok=True)
    log.info("分块上传：收全了一个文件 %s，%d 字节", sha256[:12], size)
    return 201, {"status": "stored", "size": size}


def _write(conn, store: BlobStore, path: Path, device_id: str, sha256: str, row: dict, offset: int, size: int, data: bytes) -> Refused | None:
    """接上这一块；是最后一块就进文件库（_register）。接不上、进不了的返回 Refused。"""
    received = _received(conn, store, device_id, sha256, row["received"])
    if (row["size"], row["mime"]) != (size, MIME):
        return Refused(400, "bad_request", "size 和这个文件第一块说的不一样")
    if offset != received:
        return Refused(409, "offset_mismatch", f"这个文件收到第 {received} 字节，从那里接着传", received=received)
    with open(path, "r+b" if offset else "wb") as f:
        f.truncate(offset)                            # 上次写进去了、没来得及记下的那一截不算
        f.seek(offset)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if offset + len(data) == size:
        return _register(conn, store, path, device_id, sha256, size)
    conn.execute("UPDATE uploads SET received = %s, updated_at = now() WHERE device_id = %s AND sha256 = %s",
                 (offset + len(data), device_id, sha256))
    return None


def _register(conn, store: BlobStore, path: Path, device_id: str, sha256: str, size: int) -> Refused | None:
    """收全了：核对指纹、进文件库、记进 uploaded。进不了的，这一行和临时文件都删掉，返回 Refused。
    开头再看一遍类型：这条规矩以前传到一半的，第一块没查过。以前当别的类型登记过的同一个文件也不收，说法一样。"""
    conn.execute("DELETE FROM uploads WHERE device_id = %s AND sha256 = %s", (device_id, sha256))
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        head = f.read(1 << 20)
        digest.update(head)
        while b := f.read(1 << 20):
            digest.update(b)
    path.rename(whole := _whole(store, device_id, sha256))
    was = conn.execute("SELECT mime FROM blobs WHERE sha256 = %s", (sha256,)).fetchone()
    if digest.hexdigest() == sha256 and (not adts(head) or was and was["mime"] != MIME):
        whole.unlink()
        return _wrong_type()
    try:
        keep(conn, store, sha256, str(whole), size, MIME, digest.hexdigest(), SOURCE)
    except authorization.NotAuthorized as e:          # 有期限的授权，正好这时到期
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


# ───────────── 录音的记录 ─────────────

def settle(conn, store: BlobStore, device_id: str, sources: set[str], voices: list[tuple[int, dict]]) -> tuple[set[int], list[str]]:
    """一批里录音的几条（第几条，capture.validate 查过的记录）交给收件以前看两样，返回：
      · 晚到的是哪几条：这台设备自己早说过手机上删了的同一条录音（编号、开始的时刻都一样），总账里没有它的原件。不收，告诉手机不用再送；
      · 引用的文件里这台设备没有传好的（own）。别人的、别的来源的旧文件也在这里，和没有的分不出来。
    先看准不准（barred；sources 是整批的来源），再看别的：不准的抛 Refused，有没有、删没删都不说。整批都晚到的不再经过收件，
    准不准就以这一次为准，和看总账在同一个事务里。
    “不收”等于叫手机把自己那一份也删掉，所以只认说得准的。编号是别的设备先用的、开始的时刻对不上的、原件还在总账里的，都不算晚到，
    照样交给收件：不对的那边回 422，手机留着。标记也交给那边查；它不对，整批都不收，照它算的晚到也就不作数。
    同一批里照先后：标记在前、录音在后才算晚到；录音在前的先收下，再藏起来，和分两批送一样。
    本人彻底删过的（tombstones）不要文件：收件时照编号拒收，用不着叫手机把删掉的录音再传一遍。"""
    named = {r["blobs"][0]["sha256"] for _, r in voices if "gone" not in r}
    ids = sorted({r["ext_id"] for _, r in voices})
    with conn.transaction():
        refused = barred(conn, device_id, sources)
        mine = own(conn, store, device_id, sorted(named)) if named else set()
        if refused is None:
            late, need = _late(conn, device_id, voices, ids)
    if refused is not None:
        if mine:        # 文件先传上来了，这一批不准留：没有别的记录在用的，这时就删，和收件的那一步一样
            from .. import erase        # erase 引着这个模块
            erase.drop_unused(conn, store, sorted(mine), device_id=device_id)
        raise refused
    return late, sorted(need - mine)


def _late(conn, device_id: str, voices: list[tuple[int, dict]], ids: list[str]) -> tuple[set[int], set[str]]:
    """（晚到的是哪几条，别的录音要用的文件）。规矩见 settle。"""
    kept: dict[str, list[dict]] = {}
    for row in conn.execute("SELECT ext_id, device_id, t_event, gone, erased_by FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s)"
                            " ORDER BY seq", (SOURCE, KIND, ids)).fetchall():
        kept.setdefault(row["ext_id"], []).append(row)
    banned = {r["ext_id"] for r in conn.execute("SELECT ext_id FROM tombstones WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s)",
                                                (SOURCE, KIND, ids)).fetchall()}
    retired: set[tuple[str, datetime]] = set()        # 这台设备说过手机上删了的：（编号，开始的时刻）
    for x, rows in kept.items():
        live = [r for r in rows if r["erased_by"] is None]
        if rows[0]["device_id"] == device_id and all(r["gone"] for r in live):
            retired |= {(x, r["t_event"]) for r in live if r["device_id"] == device_id}
    late, need, came = set(), set(), set()
    for n, r in voices:
        x, start = r["ext_id"], ms_to_dt(r["t_event_ms"])
        if "gone" in r:
            if x not in kept and x not in came:
                retired.add((x, start))
        elif (x, start) in retired:
            late.add(n)
        else:
            came.add(x)
            if x not in banned:
                need.add(r["blobs"][0]["sha256"])
    return late, need


# ───────────── Mac 上彻底删了的 ─────────────

def erased(conn, device_id: str, source: str, kind: str, ext_ids: list[str]) -> list[str]:
    """这些编号里，这个来源、这个种类在 Mac 上彻底删了的，照问的先后。别的（还在、没收到过、手机自己说删了、是别的种类的）都不提，分不出来。
    要你明写着允许这台设备看这个来源（access，写给所有设备的也算）：没写过、收回了、过期了、不准的，一律不答。
    采集、保留收回了照样答，不然删掉的又会留在设备上。
    不看当初是哪台设备送的：重新配对以后同一台手机是新的编号，以前送的也要问得到。能问的凭据是编号本身，设备随机生成，猜不出来。"""
    with conn.transaction():
        if no := authorization.load(conn).refusal(source, authorization.ACCESS, device_id):
            raise _forbidden([no], "你没有允许这台设备看这个来源")
        found = {r["ext_id"] for r in conn.execute(
            "SELECT ext_id FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s) GROUP BY ext_id"
            " HAVING bool_or(erased_by IS NOT NULL) AND NOT bool_or(erased_by IS NULL AND NOT gone)", (source, kind, ext_ids)).fetchall()}
    return [x for x in ext_ids if x in found]


# ───────────── 清理 ─────────────

def referenced(conn) -> None:
    """uploaded 里不用再管的：传它的那台设备自己的记录引用了、文件已经删掉了（登记没了）、过了 KEEP。
    只是别的设备的记录引用着的不算：这台刚传完，它的记录还没到，去掉就又成了没传过。"""
    conn.execute("DELETE FROM uploaded u WHERE u.stored_at < now() - %s OR NOT EXISTS (SELECT 1 FROM blobs b WHERE b.sha256 = u.sha256)"
                 " OR EXISTS (SELECT 1 FROM record_blobs rb JOIN records r ON r.seq = rb.record_seq"
                 " WHERE rb.sha256 = u.sha256 AND r.device_id = u.device_id)", (KEEP,))


def _strays(conn, store: BlobStore) -> int:
    """传到一半、表里却没有记着的临时文件（写进去了、没提交就断了），放了 KEEP 的删掉。返回几个。"""
    n, known = 0, None
    for f in Path(store.tmp_dir()).glob(PART + "*"):
        try:
            if time.time() - f.stat().st_mtime < KEEP.total_seconds():
                continue
        except FileNotFoundError:       # 正好传完了
            continue
        if known is None:
            known = {part_path(store, r["device_id"], r["sha256"]) for r in conn.execute("SELECT device_id, sha256 FROM uploads").fetchall()}
        if f not in known:
            f.unlink(missing_ok=True)
            n += 1
    return n


def gc(pool: ConnectionPool, store: BlobStore) -> tuple[int, int]:
    """清两样，返回（传到一半的删了几个，传完没人用的删了几个）：
      · 传到一半的：KEEP 没有新的一块、设备吊销了、来源不再准采集保留；表里没记着的临时文件也在内（_strays）；
      · 传完还没有记录引用的：设备吊销了的马上删；别的过了一天删，不管是谁传的（erase.sweep_unused）。
    传到一半的文件在提交以前删。传完没人用的先去掉登记、提交，再删文件（erase.finish_files）：提交失败时文件还在，
    不会“登记着、文件没了”。finish_files 把以前没做完的文件活也一起做完。
    几步分开事务：chunk 先锁 uploads 的行、再拿收件的锁，这里锁 uploads 的行时不能拿着收件的锁。"""
    from .. import erase        # erase 引着这个模块

    with pool.connection() as conn:
        with conn.transaction():
            closed = bool(authorization.load(conn).storing([SOURCE]))
            parts = conn.execute(
                "DELETE FROM uploads u USING devices d WHERE d.device_id = u.device_id AND (%s OR u.updated_at < now() - %s"
                " OR d.revoked_at IS NOT NULL) RETURNING u.device_id, u.sha256", (closed, KEEP)).fetchall()
            for r in parts:
                part_path(store, r["device_id"], r["sha256"]).unlink(missing_ok=True)
            halves = len(parts) + _strays(conn, store)
        with conn.transaction():
            referenced(conn)
            left = [r["sha256"] for r in conn.execute(
                "DELETE FROM uploaded u USING devices d WHERE d.device_id = u.device_id AND d.revoked_at IS NOT NULL RETURNING u.sha256,"
                " EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = u.sha256) AS used").fetchall() if not r["used"]]
        if left:
            erase.drop_unused(conn, store, left)
        unused = len(left) + len(erase.sweep_unused(conn))
        erase.finish_files(conn, store)
    if halves or unused:
        log.info("分块上传：清掉 %d 个传到一半的、%d 个传完了没有记录引用的文件", halves, unused)
    return halves, unused
