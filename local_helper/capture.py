"""5.5 只收这几种原始观察：一行对不对（validate），一批和总账里已有的合不合（check_batch）。

  iphone:location                location.visit                      iphone:voice                   voice.memo（带一段录音，或者 gone）
  iphone:manual、mac:manual      owner.note、owner.correction        mac:activity、windows:activity activity.interval、activity.gap

只看，不改、不存、不连网：ref 是本人写的一个标签，写的是网址也不去取。字段是封闭的，多一个、少一个都不收。
看的是 JSONL 里解出来的那一行（docs/protocol.md 第 3 节），不是 ingest 整理过的那一份。
不对的抛 ValueError，只说哪一项不对，不带内容，也不带不认得的字段的名字。

gone 只有录音能写：手机上删了这一条（App 的 Collector.addGone）。它不带内容，只把 Mac 上的原件藏起来，彻底删要本人另外删（docs/删除.md）。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from psycopg import Connection

VISIT, VOICE, NOTE, CORRECTION = "location.visit", "voice.memo", "owner.note", "owner.correction"
INTERVAL, GAP = "activity.interval", "activity.gap"
PAIRS = {("iphone:location", VISIT), ("iphone:voice", VOICE),
         ("iphone:manual", NOTE), ("iphone:manual", CORRECTION), ("mac:manual", NOTE), ("mac:manual", CORRECTION),
         ("mac:activity", INTERVAL), ("mac:activity", GAP), ("windows:activity", INTERVAL), ("windows:activity", GAP)}
REQUIRED = {"source", "kind", "ext_id", "t_event_ms", "payload"}
RETIRED = REQUIRED | {"t_captured_ms", "gone"}       # 手机上删了的那一行，正好这几个字段
TIMES = {"t_event_ms", "t_event_end_ms", "t_captured_ms"}
STOPS = {"user", "interrupted", "limit", "failed", "recovered"}      # App 的 VoiceMemo.Stop（Voice.swift）
REASONS = {"offline", "restart", "locked", "idle", "unavailable", "clock"}
MAX_MS = 253_370_764_799_999         # 9998 年底，和 ingest 收的一样
MAX_TEXT, MAX_REF, MAX_APP = 16_384, 256, 255      # 字数
MAX_DURATION_S = 86_400              # App 录满 4 小时就停，多留一些
MAX_ACCURACY_M = 20_100_000          # 地球的半圈
NOT_IN_APP = set('/\\:*?"<>|') | {chr(c) for c in (*range(32), *range(127, 160))}      # 路径、网址才有的，和控制字符


class Refused(ValueError):
    """这一批不能收。bad：[(records 里第几条，从 0 数；为什么)]，不带内容。"""

    def __init__(self, bad: dict[int, str]):
        self.bad = sorted(bad.items())
        n, why = self.bad[0]
        super().__init__(f"第 {n + 1} 条：{why}" + (f"（一共 {len(bad)} 条不对）" if len(bad) > 1 else ""))


def _must(ok: bool, why: str) -> None:
    if not ok:
        raise ValueError(why)


def _fields(obj: Any, required: set[str], optional: set[str], what: str) -> None:
    _must(type(obj) is dict, f"{what} 必须是一个对象")
    _must(required <= obj.keys(), f"{what} 缺了字段")
    _must(obj.keys() <= required | optional, f"{what} 里有不收的字段")


def _ms(v: Any) -> bool:
    return type(v) is int and 0 <= v <= MAX_MS


def _number(v: Any, low: int, high: int) -> bool:
    return type(v) in (int, float) and low <= v <= high      # NaN、无穷大、大得出奇的整数也比不过


def _uuid(v: Any) -> bool:
    """小写、带连字符的 UUID：只认一种写法，同一个编号不会有两个样子。"""
    try:
        return type(v) is str and str(UUID(v)) == v
    except ValueError:
        return False


def _text(v: Any, limit: int) -> bool:
    """一段存得下的文字：没有 NUL，没有落单的代理字符。"""
    return type(v) is str and len(v) <= limit and not any(c == "\0" or "\ud800" <= c <= "\udfff" for c in v)


def app_name(v: Any) -> bool:
    """程序的文件名或者 bundle id。桌面采集器记以前也问这一个（collectors/desktop.py）：这里不收的，那边记成缺口。"""
    return _text(v, MAX_APP) and v == v.strip() and bool(v.strip(".")) and NOT_IN_APP.isdisjoint(v)


def _visit(r: dict, p: dict) -> None:
    _fields(p, {"lat", "lon", "accuracy_m"}, {"arrival_ms", "departure_ms"}, "payload")
    _must(_number(p["lat"], -90, 90) and _number(p["lon"], -180, 180) and _number(p["accuracy_m"], 0, MAX_ACCURACY_M), "坐标、精度不对")
    _must(all(_ms(p[k]) for k in ("arrival_ms", "departure_ms") if k in p), "到达、离开的时间必须是整数毫秒")
    came, left = p.get("arrival_ms"), p.get("departure_ms")
    # 和 Mapping.visit 一样：编号、起止都从到达和离开的时间来；不知道什么时候到的，编号是 d 加离开的时间
    want = (f"d{left}", left, None) if came is None else (str(came), came, left)
    _must((r["ext_id"], r["t_event_ms"], r.get("t_event_end_ms")) == want, "到访的编号、起止和到达、离开的时间对不上")


def _voice(r: dict, p: dict) -> None:
    _fields(p, {"duration_s", "stop"}, {"continues"}, "payload")
    _must(_number(p["duration_s"], 0, MAX_DURATION_S), "duration_s 不对")
    _must(type(p["stop"]) is str and p["stop"] in STOPS, "stop 不认得")
    _must("continues" not in p or _uuid(p["continues"]) and p["continues"] != r["ext_id"], "continues 必须是另一条录音的编号")
    _must(type(r["blobs"]) is list and len(r["blobs"]) == 1, "录音必须正好带一个文件")
    b = r["blobs"][0]
    _fields(b, {"sha256", "role", "mime", "name"}, set(), "blobs")
    _must(type(b["sha256"]) is str and len(b["sha256"]) == 64 and set(b["sha256"]) <= set("0123456789abcdef"), "blobs 的 sha256 不对")
    _must((b["role"], b["mime"], b["name"]) == ("original", "audio/aac", f"{r['ext_id']}.aac"), "录音的文件必须是这一条自己的 aac 原件")


def _manual(r: dict, p: dict) -> None:
    note = r["kind"] == NOTE
    _fields(p, {"text"} if note else {"text", "target"}, {"ref"} if note else set(), "payload")
    _must(_text(p["text"], MAX_TEXT) and bool(p["text"].strip()), "text 是空的、太长，或者不是存得下的文字")
    if note:
        _must("ref" not in p or _text(p["ref"], MAX_REF), "ref 太长，或者不是存得下的文字")
    else:
        _must(_uuid(p["target"]) and p["target"] != r["ext_id"], "target 必须是另一条的编号")


def _activity(r: dict, p: dict) -> None:
    _must("t_event_end_ms" in r, "缺少 t_event_end_ms")
    if r["kind"] == GAP:
        _fields(p, {"reason"}, set(), "payload")
        _must(type(p["reason"]) is str and p["reason"] in REASONS, "reason 不认得")
        return
    _fields(p, {"app", "actor"}, set(), "payload")
    _must(app_name(p["app"]), "app 必须是程序的文件名或者 bundle id，不能是路径、网址")
    _must(p["actor"] == "unknown", "actor 只能是 unknown：在前台不说明是谁在用")


CHECKS = {VISIT: _visit, VOICE: _voice, NOTE: _manual, CORRECTION: _manual, INTERVAL: _activity, GAP: _activity}


def validate(record: dict) -> None:
    """一行记录对不对，只看它自己。不对：ValueError。"""
    _must(type(record) is dict, "记录必须是一个对象")
    source, kind = record.get("source"), record.get("kind")
    _must(type(source) is str and type(kind) is str and (source, kind) in PAIRS, "不收这个来源的这个种类")
    if kind == VOICE and "gone" in record:
        _fields(record, RETIRED, set(), "手机上删了的录音")
        _must(record["gone"] is True and record["payload"] == {}, "手机上删了的录音：gone 只能是 true，payload 是空的")
        _must(_ms(record["t_event_ms"]) and _ms(record["t_captured_ms"]), "时间必须是整数毫秒，1970 年到 9998 年")
        _must(_uuid(record["ext_id"]), "ext_id 必须是小写的 UUID")
        return
    _fields(record, REQUIRED | ({"blobs"} if kind == VOICE else set()), TIMES | {"tz_offset_min"}, "记录")
    _must(all(_ms(record[k]) for k in TIMES if k in record), "时间必须是整数毫秒，1970 年到 9998 年")
    _must(record.get("t_event_end_ms", record["t_event_ms"]) >= record["t_event_ms"], "结束不能早于开始")
    tz = record.get("tz_offset_min", 0)
    _must(type(tz) is int and -720 <= tz <= 840, "tz_offset_min 必须是整数分钟，-720 到 840")
    _must(kind == VISIT or _uuid(record["ext_id"]), "ext_id 必须是小写的 UUID")
    CHECKS[kind](record, record["payload"])


def check_batch(conn: Connection, device_id: str, records: list[dict]) -> None:
    """一批能不能收：每一行都对（validate），而且和总账合得上。有不对的抛 Refused，整批都不该存。
    准不准采集已经看过、拿着收件的锁（ingest.LEDGER_LOCK）时调，和存在同一个事务里；整批原样重送的在这以前就回了第一次的回答。
    只管采集端送来的，本机自己写的（删除记录）不归这里看。

    编号归第一个用它的设备（总账里 seq 最小的那版，删掉的也算），别的设备不能再用，抄得一模一样也不行。以前混着几台设备的，只认第一台说的；
    别的设备写过的版本也不当没有：分不清就不收。重新配对过的手机是另一台设备，以前的编号它也不能再用。
    到访可以再送：离开了补一版，晚到的旧一版也收，哪版是当前的照 ingest.History。
    别的一个编号只有一份内容：一样的再来是重传，照收；不一样的不收。t_captured_ms 是什么时候读到的，不算内容。
    本人删掉的（erase.py）内容没了，时间还在：起止、时区都一样的放过去，收件时照那次删除补删；差一样，是拿删掉的编号写别的，不收。
    手机上删了的录音（gone）可以比录音先到。编号从此退役：录音再来，读到的时间再新也不收，只有总账里已经有的那一次原样重传照收。
      gone 要和录音同一个开始；不能比录音读到得早（藏不住它），也不能比已经有的 gone 早（会多存一版）。
    更正指的要是这台设备在同一个来源记的一条 owner.note，没删过、只有一份内容；这一批里的也算，不分先后。
    有永久删除标记的本机目标只交给 erase._refuse_corrections 计入 refused，不能封存。没有标记或身份不清的整批拒绝。
    更正自己在总账里了就不再看它指的：原话后来删了，它重传还是重传。"""
    from psycopg.types.json import Jsonb
    from .ingest import canonical, identity, ms_to_dt      # ingest 用这里的，不能在顶上互相引

    bad: dict[int, str] = {}
    for i, r in enumerate(records):
        try:
            validate(r)
        except ValueError as e:
            bad[i] = str(e)
    if bad:
        raise Refused(bad)
    if not records:
        return

    here = {identity(r) for r in records}
    targets = {i: (r["source"], NOTE, r["payload"]["target"]) for i, r in enumerate(records) if r["kind"] == CORRECTION}
    kept: dict[tuple, list[dict]] = {}
    # t_captured、last：这一版最早、最后一次说是什么时候（record_seen：又说了一遍、没变，不成一版；晚到的可以比存下的那次早）
    for row in conn.execute(
            "SELECT r.source_id, r.kind, r.ext_id, r.device_id, r.t_event, r.t_event_end, r.tz_offset_min, r.gone, r.content_sha256,"
            " r.erased_by IS NOT NULL AS erased,"
            " r.erased_by IS NOT NULL AND EXISTS (SELECT 1 FROM tombstones ts WHERE"
            " (ts.source_id,ts.kind,ts.ext_id) = (r.source_id,r.kind,r.ext_id)) AS banned,"
            " least(r.t_captured, (SELECT min(w.t_captured) FROM record_seen w WHERE w.seq = r.seq)) AS t_captured,"
            " greatest(r.t_captured, (SELECT max(w.t_captured) FROM record_seen w WHERE w.seq = r.seq)) AS last"
            " FROM unnest(%s::text[], %s::text[], %s::text[]) i(s, k, x)"
            " JOIN records r ON r.source_id = i.s AND r.kind = i.k AND r.ext_id = i.x ORDER BY r.seq",
            [list(x) for x in zip(*sorted(here | set(targets.values())))]).fetchall():
        kept.setdefault((row["source_id"], row["kind"], row["ext_id"]), []).append(row)

    # 内容一不一样，和收件存的时候用同一个指纹（sql/024 的 record_content）
    known = [(i, r) for i, r in enumerate(records) if r["kind"] != VISIT and "gone" not in r and any(not row["erased"] for row in kept.get(identity(r), []))]
    content: dict[int, str] = {}
    if known:
        cur = conn.cursor()
        cur.executemany("SELECT record_content(%s, %s, %s, %s, %s, %s) AS content",
                        [(Jsonb(r["payload"]), False, ms_to_dt(r["t_event_ms"]), ms_to_dt(r["t_event_end_ms"]) if "t_event_end_ms" in r else None,
                          r.get("tz_offset_min"), Jsonb(r.get("blobs", []))) for _, r in known], returning=True)
        for i, _ in known:
            content[i] = cur.fetchone()["content"]
            cur.nextset()

    # 这一批里前面收下的，都按编号：第一次说的内容；开始的时间；录音最晚一次、gone 第一次是什么时候读到的
    first: dict[tuple, bytes] = {}
    starts: dict[tuple, datetime] = {}
    heard: dict[tuple, datetime] = {}
    retired: dict[tuple, datetime] = {}
    for i, r in enumerate(records):
        key, rows = identity(r), kept.get(identity(r), [])
        if rows and rows[0]["device_id"] != device_id:
            bad[i] = "这个编号是别的设备先用的"
            continue
        if r["kind"] == VISIT:
            continue
        live, own = [row for row in rows if not row["erased"]], [row for row in rows if row["device_id"] == device_id]
        start, end, at = (ms_to_dt(r[k]) if k in r else None for k in ("t_event_ms", "t_event_end_ms", "t_captured_ms"))
        if "gone" in r:
            since = [row["t_captured"] if row["gone"] else row["last"] for row in live] + [t[key] for t in (heard, retired) if key in t]
            if any(t != start for t in [row["t_event"] for row in rows] + [starts.get(key, start)]):
                bad[i] = "手机上删了的录音：开始的时间和这个编号的录音对不上"
            elif any(at < t for t in since):
                bad[i] = "手机上删了的录音：读到的时间比已经收下的早"
            else:
                starts[key] = start
                retired.setdefault(key, min([at] + [row["t_captured"] for row in live if row["gone"]]))
            continue
        same = [row for row in own if not row["erased"] and row["content_sha256"] == content[i]]
        if key in retired or any(row["gone"] for row in live):
            if not any(at and row["t_captured"] <= at <= row["last"] for row in same):
                bad[i] = "这条录音手机上删了：编号不再用"
            continue
        # 删掉的只剩时间可比；还有没删的，就只和没删的比
        ok = same if live else not rows or any((row["t_event"], row["t_event_end"], row["tz_offset_min"]) == (start, end, r.get("tz_offset_min")) for row in own)
        said = canonical({k: v for k, v in r.items() if k != "t_captured_ms"})      # 60 和 60.0 在总账里是两份内容，== 看不出来
        if not ok or first.setdefault(key, said) != said:
            bad[i] = "这个编号已经用过，内容不一样：记下的不能改"
            continue
        starts[key] = start
        at = at or ms_to_dt(MAX_MS)      # 没写什么时候读到的，收件时才定：当成最晚
        heard[key] = max(heard.get(key, at), at)
        if i in targets and not rows:
            notes = kept.get(targets[i])
            if notes and all(n["device_id"] == device_id and n["banned"] for n in notes):
                continue  # 本机的迟到更正，由删除逻辑拒收，不牵连同批其他记录
            if not (notes[0]["device_id"] == device_id and not any(n["erased"] for n in notes) and len({n["content_sha256"] for n in notes}) == 1
                    if notes else targets[i] in here):
                bad[i] = "target 不是这台设备在这个来源记的、还在的一条"
    if bad:
        raise Refused(bad)
