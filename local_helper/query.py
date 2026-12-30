"""Direct reads of authorized observations. No projections or model required."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from psycopg import Connection


def parse_time(v: str | None) -> datetime | None:
    """接受毫秒时间戳（11 到 13 位数字）、秒时间戳（10 位），或 ISO 格式的日期/时间（没写时区按 UTC）。别的写法、空的（不当成没给）抛 ValueError。"""
    if v is None:
        return None
    if re.fullmatch(r"-?\d{10,13}", v):
        return datetime.fromtimestamp(int(v) / (1 if len(v.lstrip("-")) == 10 else 1000), tz=timezone.utc)
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# 旧版本可能在撤回后又存过一份。列表、正文和下载均以撤回标记为准。
_VISIBLE = """r.erased_by IS NULL AND NOT r.gone AND NOT (
    r.source_id = 'iphone:voice' AND r.kind = 'voice.memo' AND EXISTS (
        SELECT 1 FROM records m WHERE m.source_id = r.source_id AND m.kind = r.kind
        AND m.ext_id = r.ext_id AND m.erased_by IS NULL AND m.gone))"""


def list_records(conn: Connection, *, kinds=None, source=None, t_from=None, t_to=None, ext_id=None, q=None,
                 limit: int = 100, newest_first: bool = True, offset: int = 0) -> list[dict]:
    """Current versions overlapping [from,to). Never revive old versions through a filter."""
    tests = [_VISIBLE]
    args = []
    for predicate, value in (("r.source_id = %s", source), ("r.kind = ANY(%s)", list(kinds) if kinds is not None else None),
                             ("r.ext_id = %s", ext_id), ("r.t_event < %s", t_to)):
        if value is not None:
            tests.append(predicate)
            args.append(value)
    if t_from is not None:
        tests.append("(r.t_event >= %s OR r.t_event_end > %s)")
        args.extend([t_from, t_from])
    if q is not None:
        tests.append("strpos(lower(coalesce(r.payload->>'text', r.payload->>'body', r.payload->>'app', '')), lower(%s)) > 0")
        args.append(q)
    order = "DESC" if newest_first else "ASC"
    return conn.execute(
        "SELECT r.seq, r.source_id AS source, r.kind, r.ext_id, r.device_id, r.t_event, r.t_event_end,"
        " r.tz_offset_min, r.t_captured, r.t_received, r.payload FROM records r WHERE " + " AND ".join(tests) +
        " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
        "   AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        f" ORDER BY r.t_event {order}, r.seq {order} LIMIT %s OFFSET %s",
        [*args, limit, offset],
    ).fetchall()


def may_download(conn: Connection, sha: str) -> bool:
    """一个文件可以有多个来源。只要有一份仍可查看的引用，原件就能读取。"""
    return bool(conn.execute(
        "SELECT 1 FROM record_blobs b JOIN records r ON r.seq = b.record_seq WHERE b.sha256 = %s AND "
        + _VISIBLE + " LIMIT 1", (sha,)).fetchone())


def get_record(conn: Connection, seq: int) -> dict | None:
    rec = conn.execute(
        "SELECT seq, source_id AS source, kind, ext_id, content_sha256, t_event, t_event_end,"
        " tz_offset_min, t_captured, t_received, device_id, batch_sha256, gone, erased_by, image_erased_by, payload"
        " FROM records r WHERE r.seq = %s AND " + _VISIBLE, (seq,)).fetchone()
    if not rec:
        return None
    rec["blobs"] = conn.execute(
        "SELECT rb.sha256, rb.role, rb.name, COALESCE(rb.mime, b.mime) AS mime, b.byte_size"
        " FROM record_blobs rb JOIN blobs b USING (sha256) WHERE rb.record_seq = %s", (seq,)).fetchall()
    rec["versions"] = conn.execute(
        "SELECT seq, t_captured, t_received, gone, content_sha256, erased_by FROM records"
        " WHERE source_id = %s AND kind = %s AND ext_id = %s AND erased_by IS NULL ORDER BY t_captured DESC, seq DESC",
        (rec["source"], rec["kind"], rec["ext_id"])).fetchall()
    # 当前版本：没删的（erase.py）版本里采集时间最新的那版
    rec["is_current"] = next((v["seq"] for v in rec["versions"] if v["erased_by"] is None), None) == seq
    if rec["kind"] == "owner.note" and rec["source"] in {"mac:manual", "iphone:manual"}:
        # 不覆盖原话。时间相同时按采集时刻、入库编号固定次序。
        fixes = conn.execute(
            "SELECT seq FROM records WHERE source_id = %s AND device_id = %s AND kind = 'owner.correction'"
            " AND payload->>'target' = %s AND erased_by IS NULL AND NOT gone"
            " ORDER BY t_event, t_captured, seq", (rec["source"], rec["device_id"], rec["ext_id"]))
        rec["corrections"] = [r["seq"] for r in fixes]
        rec["effective_seq"] = rec["corrections"][-1] if rec["corrections"] else seq
    return rec


def bookmark(cursor, name: str = "") -> tuple[list[str], dict[str, dict]]:
    """采集器的书签（旧版 Mark）里说的：还没收成的（没搬成的那几个，和从第几个起停住了），一样一句；
    丢了的，哪个文件夹、哪张表 → {n, last, why, day}。"""
    stuck, lost = [], {}
    for k, v in cursor.items() if isinstance(cursor, dict) else ():
        if k == "stuck" and isinstance(v, dict):
            stuck += [f"{name} {i}：{why}" for i, why in v.items()]
        elif k == "down" and isinstance(v, dict):
            since = f"从第 {v['from']} 个起" if "from" in v else "整个"
            stuck.append(f"{name} {since}停住了（{v.get('day')} 起）：{v.get('why')}")
        elif k == "lost" and isinstance(v, dict):       # 邮件写在文件夹自己那一项里；搬运器放在一起，按哪张表
            lost |= {table: x for table, x in ({name: v} if "n" in v else v).items() if isinstance(x, dict)}
        else:
            more = bookmark(v, k)
            stuck, lost = stuck + more[0], lost | more[1]
    return stuck, lost


def gone(where: str, x: dict) -> str:
    """丢了的一样，写成一句。"""
    return f"{where} 丢了 {x.get('n')} 个，最后一个是第 {x.get('last')} 个（{x.get('day')}）：{x.get('why')}"


def status(conn: Connection, stale_hours: int) -> dict:
    now = datetime.now(timezone.utc)
    sources = conn.execute(
        "SELECT s.source_id, s.device_id, d.name AS device_name, s.first_received, s.last_received,"
        " s.last_event, s.record_count, s.cursor FROM sources s LEFT JOIN devices d USING (device_id)"
        " ORDER BY s.source_id").fetchall()
    for s in sources:
        age = (now - s["last_received"]).total_seconds() / 3600 if s["last_received"] else None
        s["hours_since_last_received"] = round(age, 2) if age is not None else None
        s["stale"] = age is None or age > stale_hours
        # stuck：那头还有、没收成的；空的就是都收了。lost：没收成，那头又删掉了的，找不回来
        s["stuck"], lost = bookmark(s.pop("cursor"))
        s["lost"] = [gone(where, x) for where, x in lost.items()]

    blobs = conn.execute("SELECT count(*) AS n, COALESCE(sum(byte_size), 0) AS bytes FROM blobs").fetchone()
    return {
        "server_time": now,
        "blobs": {"count": blobs["n"], "bytes": int(blobs["bytes"])},
        "sources": sources,
        "stale_sources": [s["source_id"] for s in sources if s["stale"]],
    }
