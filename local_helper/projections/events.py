"""事件投影器（第一种）：读邮件里自带的 schema.org 结构化数据。

很多订票、订酒店、下单的确认信在 HTML 里内嵌了一段机器可读的 JSON，
写明这是一次 FlightReservation / LodgingReservation / Order……
这个投影器不调用任何模型，只把这段数据读出来，写成字段固定的事件。

以后的提取器（kitinerary、模型）各写各的投影器，往同一张 events 表里写，
用 extractor 一栏区分。

第二种：手机日历（CalendarEventsProjector）。秘书 App 采的 calendar.event 一个日程一行，type 是 calendar。
"""

from __future__ import annotations

from datetime import datetime, timezone

from psycopg import Cursor
from psycopg.types.json import Jsonb

from ..textview import email_parts, jsonld_objects, parse_email
from . import Ctx, Projector

_WANTED_EXACT = {"Order", "Invoice", "ParcelDelivery", "Ticket"}
_ID_PATHS = (
    "reservationNumber", "reservationId", "confirmationNumber", "orderNumber",
    "reservedTicket.ticketNumber", "ticketNumber", "trackingNumber",
)
_START_PATHS = (
    "reservationFor.departureTime", "reservationFor.startDate", "checkinTime", "checkinDate",
    "startTime", "orderDate", "expectedArrivalFrom",
)
_END_PATHS = (
    "reservationFor.arrivalTime", "reservationFor.endDate", "checkoutTime", "checkoutDate", "endTime",
    "expectedArrivalUntil",
)


def _dig(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, list):
            obj = obj[0] if obj else None
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    if isinstance(obj, dict):
        obj = obj.get("@value") or obj.get("name")
    return obj


def _types(obj: dict) -> list[str]:
    t = obj.get("@type")
    types = t if isinstance(t, list) else [t]
    return [str(x).rsplit("/", 1)[-1] for x in types if x]


def _parse_dt(v) -> datetime | None:
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _flight_no(obj: dict) -> str | None:
    number = _dig(obj, "reservationFor.flightNumber")
    if not number:
        return None
    code = _dig(obj, "reservationFor.airline.iataCode") or ""
    number = str(number)
    return number if number.upper().startswith(str(code).upper()) and code else f"{code}{number}"


def _title(obj: dict, type_: str) -> str:
    flight = _flight_no(obj)
    if flight:
        dep = _dig(obj, "reservationFor.departureAirport.iataCode") or _dig(obj, "reservationFor.departureAirport")
        arr = _dig(obj, "reservationFor.arrivalAirport.iataCode") or _dig(obj, "reservationFor.arrivalAirport")
        return f"{flight} {dep or '?'}→{arr or '?'}"
    name = _dig(obj, "reservationFor.name") or _dig(obj, "reservationFor") or obj.get("name") \
        or _dig(obj, "seller") or _dig(obj, "merchant")
    return f"{type_}: {name}" if isinstance(name, str) and name else type_


def event_of(obj: dict) -> dict | None:
    types = _types(obj)
    type_ = next((t for t in types if t.endswith("Reservation") or t in _WANTED_EXACT), None)
    if not type_:
        return None
    ids = [str(v) for v in (_dig(obj, p) for p in _ID_PATHS) if v]
    flight = _flight_no(obj)
    if flight:
        ids.append(flight)
    return {
        "type": type_,
        "t_start": next((d for d in (_parse_dt(_dig(obj, p)) for p in _START_PATHS) if d), None),
        "t_end": next((d for d in (_parse_dt(_dig(obj, p)) for p in _END_PATHS) if d), None),
        "title": _title(obj, type_),
        "identifiers": list(dict.fromkeys(ids)),
        "data": obj,
    }


class JsonLdEventsProjector(Projector):
    name = "events_jsonld"
    version = 2              # 2：改回旧值、删了又恢复的也收得到（总账的版本规则）

    def wants(self, rec: dict) -> bool:
        return rec["kind"] == "email"

    def reset(self, cur: Cursor, ctx: Ctx) -> None:
        cur.execute("DELETE FROM events WHERE extractor = %s", (self.name,))

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        cur.execute(
            "DELETE FROM events WHERE extractor = %s AND source_id = %s AND kind = %s AND ext_id = %s",
            (self.name, rec["source_id"], rec["kind"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        raw_sha = next((b["sha256"] for b in head["blobs"] if b["role"] == "original"), None)
        if not raw_sha:
            return
        _body, htmls, _names = email_parts(parse_email(ctx.get_blob(raw_sha)))
        for obj in jsonld_objects(htmls):
            ev = event_of(obj)
            if not ev:
                continue
            cur.execute(
                "INSERT INTO events (type, t_start, t_end, title, identifiers, data, source_id, kind,"
                " ext_id, record_seq, extractor, extractor_version)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (ev["type"], ev["t_start"] or head["t_event"], ev["t_end"], ev["title"],
                 ev["identifiers"], Jsonb(ev["data"]), head["source_id"], head["kind"],
                 head["ext_id"], head["seq"], self.name, self.version),
            )


class CalendarEventsProjector(Projector):
    """手机日历（来源 iphone:…，种类 calendar.event，秘书 App 采的，docs/protocol.md 第 4 节）→ events：一个日程一行。
    type 是 calendar；起止是记录的 t_event、t_event_end；标题是 title；identifiers 是日历自己的编号（event_id、external_id）
    和记录的 ext_id；data 是 App 送来的 payload 原样（地点、备注、参与人、组织者、全天、状态、重复规则、提醒……）。
    改了的换掉，删掉的（gone）清掉。锻炼、到访不进 events（它们在时间序列里）。"""
    name = "events_calendar"
    version = 2              # 2：同上

    def wants(self, rec: dict) -> bool:
        return rec["kind"] == "calendar.event" and rec["source_id"].startswith("iphone:")

    def reset(self, cur: Cursor, ctx: Ctx) -> None:
        cur.execute("DELETE FROM events WHERE extractor = %s", (self.name,))

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        cur.execute("DELETE FROM events WHERE extractor = %s AND source_id = %s AND kind = %s AND ext_id = %s",
                    (self.name, rec["source_id"], rec["kind"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        p = head["payload"]
        ids = [str(x) for x in (p.get("event_id"), p.get("external_id"), head["ext_id"]) if x]
        cur.execute(
            "INSERT INTO events (type, t_start, t_end, title, identifiers, data, source_id, kind, ext_id, record_seq,"
            " extractor, extractor_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("calendar", head["t_event"], head["t_event_end"], p.get("title") or None, list(dict.fromkeys(ids)),
             Jsonb(p), head["source_id"], head["kind"], head["ext_id"], head["seq"],
             self.name, self.version))
