"""Local conditional notifications. A registration is a habit, checkpoints are audit.check.

Neither mail text nor the model can grant access. The host grant and both devices must
still be live when selecting a thread, reading new headers, and committing a message.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from email.parser import BytesHeaderParser
from email.utils import getaddresses
from hashlib import sha256
import uuid

from .. import authorization, erase
from ..blobstore import blob_key
from ..contracts import Conflict, MailWatch, TaskWatch
from ..textview import MAIL
from . import (AUDIT_CHECK, CONVERSATION, HABIT, INBOX, MESSAGE, PROACTIVE, SERVER, SOURCE,
               authority, consent, dependencies, ledger, memory, period)
from .dependencies import task as _policy

ALERT = "你在等的条件已经满足"

# Only use records from the granted collector with an actual original attached. A
# matching source_id on a different device, or a tombstoned version, is insufficient.
MAIL_ROWS = """SELECT r.seq,r.kind,r.t_event,r.ext_id,r.payload
    FROM records r
    WHERE r.source_id=%s AND r.device_id=%s AND r.kind='email' AND NOT r.gone AND r.erased_by IS NULL
    AND EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq=r.seq AND b.role='original' AND b.sha256=r.ext_id)
    AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id=r.source_id AND n.kind=r.kind
        AND n.ext_id=r.ext_id AND n.erased_by IS NULL AND (n.t_captured,n.seq)>(r.t_captured,r.seq))"""


def _access(conn, settings, owner, source, device):
    if (source, device, owner) not in settings.mail_watch_grants:
        raise Conflict("mail_unauthorized", retryable=False)
    authority.device(conn, owner)
    if authorization.load(conn).refusal(source, authorization.ACCESS, owner):
        raise Conflict("mail_unauthorized", retryable=False)
    bound_source(conn, source, device)


def bound_source(conn, source, device):
    """Verify the live collection binding after an independent grant check by the caller."""
    authority.collector(conn, device)
    if not conn.execute("SELECT 1 FROM sources WHERE source_id=%s AND device_id=%s", (source, device)).fetchone():
        raise Conflict("mail_unavailable")


def recheck(conn, settings, owner, reads):
    """A previous read is evidence of exposure, never a reusable mail grant."""
    for (source, device), seqs in reads.items():
        try:
            _access(conn, settings, owner, source, device)
        except Conflict:
            raise Conflict("mail_unauthorized", retryable=False) from None
        if seqs:
            count = conn.execute("SELECT count(*) AS n FROM (" + MAIL_ROWS + " AND r.seq=ANY(%s)) active",
                                 (source, device, list(seqs))).fetchone()["n"]
            if count != len(seqs):
                raise Conflict("mail_unavailable", retryable=False)


def sources(conn, run, settings) -> list[dict]:
    authority.device(conn, run.device_id)
    rows = []
    for source, device, owner in sorted(set(settings.mail_watch_grants)):
        if owner != run.device_id:
            continue
        try:
            _access(conn, settings, owner, source, device)
        except Conflict:
            continue
        if conn.execute(MAIL_ROWS + " LIMIT 1", (source, device)).fetchone():
            rows.append(dict(source=source, device=device))
    return rows


def threads(conn, run, settings, *, source, device, after=0, limit=20) -> dict:
    """The caller must carry these local references into its exposure trace."""
    _access(conn, settings, run.device_id, source, device)
    if type(limit) is not int or not 1 <= limit <= 100 or type(after) is not int or not 0 <= after < 2**63:
        raise Conflict("invalid_page")
    rows = conn.execute(MAIL_ROWS + " AND r.payload ? 'message_id' AND (%s::bigint=0 OR r.seq<%s)"
                        " ORDER BY r.seq DESC LIMIT %s", (source, device, after, after, limit + 1)).fetchall()
    page = [{**consent.ref(r), "message_id": r["payload"]["message_id"], "sender": r["payload"].get("from"),
             "to": r["payload"].get("to"), "subject": r["payload"].get("subject")} for r in rows[:limit]]
    return {"threads": page, "next": page[-1]["seq"] if len(rows) > limit else None}


def _addresses(*headers):
    return [address for _, address in getaddresses([str(h) for h in headers if h])]


def register(conn, run, spec: MailWatch | TaskWatch, now: datetime, settings, *, old=None) -> dict:
    """Bind a condition to a trusted requester and an independently verified source."""
    previous = _policy(old)
    task = isinstance(spec, TaskWatch)
    if not spec.notice.strip() or previous and task != ("task_ids" in previous):
        raise Conflict("invalid_watch")
    if previous and previous["owner"] != run.device_id:
        raise Conflict("unauthorized_watch" if task else "mail_unauthorized", retryable=False)
    if previous and spec.paused:
        # An owner can always stop a watch without making any mail query.
        authority.device(conn, run.device_id)
        if any(previous[k] != v for k, v in spec.model_dump().items() if k != "paused"):
            raise Conflict("invalid_watch")
        return {**previous, "paused": True}
    if task:
        authority.device(conn, run.device_id)
        dependencies.check(spec, now)
        value = dict(**spec.model_dump(), once=True, every_minutes=30)
        same = previous and set(previous["task_ids"]) == set(value["task_ids"])
        identity = ("match", "zone", "delay_days")
    else:
        value = dict(**spec.model_dump(), anchor=_anchor(conn, settings, run.device_id, spec))
        same = previous
        identity = ("source", "device", "anchor", "sender")
    if same and all(previous[k] == value[k] for k in identity):
        return {**previous, **value}
    return dict(**value, owner=run.device_id, id=str(uuid.uuid4()), issued_by=run.message_id,
                since=erase.ledger_top(conn), created_ms=ledger.ms(now))


def _anchor(conn, settings, owner, spec):
    if (_addresses(spec.sender) != [spec.sender] or "@" not in spec.sender
            or not spec.reply_to.startswith("<") or not spec.reply_to.endswith(">")
            or "@" not in spec.reply_to or any(c.isspace() for c in spec.reply_to)):
        raise Conflict("invalid_watch")
    _access(conn, settings, owner, spec.source, spec.device)
    matches = conn.execute(MAIL_ROWS + " AND r.payload->>'message_id'=%s LIMIT 2",
                           (spec.source, spec.device, spec.reply_to)).fetchall()
    if not matches:
        raise Conflict("mail_unavailable")
    p = matches[0]["payload"]
    if len(matches) != 1 or spec.sender not in _addresses(p.get("to"), p.get("cc")):
        raise Conflict("invalid_watch")
    return matches[0]["seq"]


def registered(entry):
    return _policy(entry) is not None


def _live(conn, entry, now, settings):
    item = _policy(entry)
    start, end = period.spans(entry["line"])
    if (not item or entry["status"] != "active" or item["paused"]
            or start and now.date() < start or end and now.date() >= end):
        raise Conflict("inactive_watch", retryable=False)
    origin = ledger.head(conn, MESSAGE, item["issued_by"])
    if not origin or origin["device_id"] != item["owner"]:
        raise Conflict("unauthorized_watch", retryable=False)
    if "task_ids" in item:
        authority.device(conn, item["owner"])
        return item
    _access(conn, settings, item["owner"], item["source"], item["device"])
    if not conn.execute(MAIL_ROWS + " AND r.seq=%s", (item["source"], item["device"], item["anchor"])).fetchone():
        raise Conflict("mail_unavailable")
    return item


def _last(conn, watch):
    return conn.execute("SELECT seq,payload FROM records WHERE source_id=%s AND kind=%s AND device_id=%s"
                        " AND erased_by IS NULL AND payload->>'watch'=%s ORDER BY seq DESC LIMIT 1",
                        (SOURCE, AUDIT_CHECK, SERVER, watch["id"])).fetchone()


def _evidence(conn, watch, now, settings):
    return dependencies.evidence(conn, watch, lambda e: _live(conn, e, now, settings))


def _sent(conn, message):
    # A permanently erased notification must not be regenerated on restart.
    return conn.execute("SELECT 1 FROM records WHERE source_id=%s AND kind=%s AND device_id=%s AND ext_id=%s",
                        (SOURCE, PROACTIVE, SERVER, message)).fetchone() is not None


def _message(watch, key):
    return str(uuid.uuid5(uuid.UUID(watch["id"]), "once" if watch["once"] else key))


def state(conn, entry, now, settings) -> dict | None:
    watch = _policy(entry)
    if not watch:
        return None
    head = memory.head(conn, HABIT, entry["id"])
    if not head or head["seq"] != entry["seq"]:
        return dict(phase="stale", runnable=False, triggered=False, notified=False)
    last = _last(conn, watch)
    phase = last["payload"]["phase"] if last else "registered"
    done = watch["once"] and _sent(conn, _message(watch, ""))
    result = dict(phase="notified" if done else phase, triggered=done or phase in ("triggered", "notified"),
                  notified=done or phase == "notified", runnable=False, paused=watch["paused"])
    if (calendar := authority.applicability(entry)) != "active":
        return {**result, "phase": calendar}
    if watch["paused"]:
        return {**result, "phase": "paused"}
    if not done:
        try:
            _live(conn, entry, now, settings)
            if "task_ids" in watch:
                _, result["due_ms"] = _evidence(conn, watch, now, settings)
            if phase == "unavailable":
                result["reason"] = "mail_unavailable"
            else:
                result["runnable"] = True
        except Conflict as exc:
            result["reason"] = exc.result.code
    return result


def reply_to(headers):
    """Use one explicit parent ID, or the final reference if no parent was supplied."""
    parents = headers.get_all("In-Reply-To", [])
    if not parents:
        refs = headers.get_all("References", [])
        parents = str(refs[0]).split()[-1:] if len(refs) == 1 else []
    return str(parents[0]).strip() if len(parents) == 1 else None


def _reply(blobs, row, watch):
    """Use the immutable RFC822 original, never a subject similarity or body match."""
    if _addresses(row["payload"].get("from")) != [watch["sender"]]:
        return None
    key = row["ext_id"]
    raw = blobs.get_bytes(blob_key(key))
    if sha256(raw).hexdigest() != key:
        raise Conflict("mail_unavailable")
    headers = BytesHeaderParser(policy=MAIL).parsebytes(raw)
    if _addresses(*headers.get_all("From", [])) != [watch["sender"]]:
        return None
    if reply_to(headers) != watch["reply_to"]:
        return None
    # Re-deliveries can differ in transport headers. Within one thread and
    # sender the immutable Message-ID is the event key, otherwise use the blob.
    message = str(headers.get("Message-ID", "")).strip()
    return sha256(message.encode()).hexdigest() if message else key


@dataclass(frozen=True)
class Check:
    """One host observation. Its audit and message are checked under the ledger lock."""
    item_id: str
    version: int
    last: int
    since: int
    cursor: int
    phase: str
    event: str | None
    found: list[dict]
    due_ms: int | None = None

    def payload(self, watch):
        told = self.phase == "notified"
        return dict(item_id=self.item_id, item=f"条件任务 {self.item_id}", watch=watch["id"], phase=self.phase, cursor=self.cursor,
                    found=self.found, event=self.event, message_id=_message(watch, self.event) if told else None,
                    tell=True if told else None, **({"due_ms": self.due_ms} if self.due_ms is not None else {}))


def _observe(app, entry, now):
    """Read only new authorized events. A failed read never advances the cursor."""
    from . import heartbeat

    with app.pool.connection() as conn:
        top = erase.ledger_top(conn)
        current = memory.head(conn, HABIT, entry["id"])
        if not current or current["seq"] != entry["seq"]:
            raise Conflict("stale_watch")
        heartbeat.authorize(conn, now, "heartbeat", default_hours=heartbeat.hours(app.s))
        w = _live(conn, current, now, app.s)
        previous = _last(conn, w)
        p = previous["payload"] if previous else {}
        if w["once"] and _sent(conn, _message(w, "")):
            return None
        after = max(w["since"], p.get("cursor", 0))
        args = (entry["id"], entry["seq"], previous["seq"] if previous else 0, top)
        if "task_ids" in w:
            found, due = _evidence(conn, w, now, app.s)
            if due is None:
                return None
            if p.get("phase") == "triggered" and found == p["found"] and due == p["due_ms"]:
                if ledger.ms(now) < due:
                    return None
                return Check(*args, p["cursor"], "notified", p["event"], found, due)
            return Check(*args, top, "triggered", w["id"], found, due)
        if p.get("phase") == "triggered":
            return Check(*args, after, "notified", p["event"], p["found"])
        if previous and ledger.ms(now) < p["checked_ms"] + w["every_minutes"] * 60_000:
            return None
        start = period.spans(entry["line"])[0]
        # Only one page resident. Deferred records are ordered by receipt, not by a
        # possibly older Date header that would silently lose late arrivals.
        while after < top:
            batch = conn.execute(MAIL_ROWS + " AND r.seq>%s AND r.seq<=%s ORDER BY r.seq LIMIT 100",
                                 (w["source"], w["device"], after, top)).fetchall()
            for r in batch:
                if ledger.ms(r["t_event"]) < w["created_ms"] or start and r["t_event"].astimezone(now.tzinfo).date() < start:
                    continue
                try:
                    event = _reply(app.ctx.blobs, r, w)
                except (OSError, Conflict):
                    return Check(*args, after, "unavailable", None, [])
                if event and not _sent(conn, _message(w, event)):
                    return Check(*args, r["seq"], "triggered", event, [consent.ref(r)])
            if len(batch) < 100:
                break
            after = batch[-1]["seq"]
        return Check(*args, top, "checked", None, [])


def claim(conn, check, records, since, now, settings, blobs) -> None:
    """Inside Entrance.write, before appending the message and its evidence atomically."""
    invalid = Conflict("unauthorized_watch", retryable=False)
    audits = [r for r in records if r["kind"] == AUDIT_CHECK]
    messages = [r for r in records if r["kind"] == PROACTIVE]
    if check is None:
        for r in audits + messages:
            p = r["payload"]
            mid = p.get("item_id") if r["kind"] == AUDIT_CHECK else p.get("check_id")
            if "watch" in p or mid and _policy(memory.head(conn, HABIT, mid)):
                raise invalid
        return
    if not isinstance(check, Check) or since != check.since or len(audits) != 1:
        raise invalid
    entry = memory.head(conn, HABIT, check.item_id)
    if not entry or entry["seq"] != check.version:
        raise Conflict("stale_watch")
    w = _live(conn, entry, now, settings)
    last = _last(conn, w)
    if check.last != (last["seq"] if last else 0):
        raise Conflict("stale_watch")
    audit = audits[0]
    expected = check.payload(w)
    if audit["payload"] != {**expected, "checked_ms": audit["t_event_ms"]}:
        raise invalid
    if check.phase in ("checked", "unavailable"):
        if len(records) != 1 or check.event or check.found:
            raise invalid
        return
    if check.cursor > since:
        raise invalid
    if "task_ids" in w:
        found, due = _evidence(conn, w, now, settings)
        if not found or found != check.found or due != check.due_ms or check.event != w["id"]:
            raise invalid
        if check.phase == "triggered" and len(records) == 1:
            return
        if ledger.ms(now) < due:
            raise invalid
    else:
        row = conn.execute(MAIL_ROWS + " AND r.seq=%s", (w["source"], w["device"], check.cursor)).fetchone()
        if not row or check.found != [consent.ref(row)]:
            raise invalid
    if "task_ids" not in w and check.phase == "triggered":
        previous = last["payload"] if last else {}
        start = period.spans(entry["line"])[0]
        if (len(records) != 1 or previous.get("phase") == "triggered" or not check.event
                or check.cursor <= max(w["since"], previous.get("cursor", 0))
                or ledger.ms(row["t_event"]) < w["created_ms"] or start and row["t_event"].astimezone(now.tzinfo).date() < start
                or _reply(blobs, row, w) != check.event or _sent(conn, _message(w, check.event))):
            raise invalid
        return
    if (check.phase != "notified" or not last or last["payload"]["phase"] != "triggered"
            or any(last["payload"][k] != expected[k] for k in ("event", "found", "cursor"))
            or len(messages) != 1 or _sent(conn, expected["message_id"])):
        raise invalid
    seen = consent.recalled([entry], since) | consent.drawn(conn, check.found, since)
    msg = messages[0]
    if (msg["ext_id"] != expected["message_id"] or msg["payload"] != dict(
        conversation_id=INBOX, message_id=msg["ext_id"], text=w["notice"], summary=ALERT, reason="heartbeat",
        reminder_id=None, seen=consent.pack(seen), check_id=entry["id"], watch=w["id"])
            or any(r not in (msg, audit) and (r["kind"], r["ext_id"]) != (CONVERSATION, INBOX) for r in records)):
        raise invalid


def poll(app, entry, now):
    """Persist a trigger first. A retry after interruption reconciles committed results."""
    w = _policy(entry)
    while True:
        check = _observe(app, entry, now)
        if not check:
            return None
        t = ledger.ms(now)
        p = {**check.payload(w), "checked_ms": t}
        audit = ledger.record(AUDIT_CHECK, f"{entry['id']}/{uuid.uuid4()}", p, t)
        if check.phase == "notified":
            with app.pool.connection() as conn:
                seen = consent.recalled([entry], check.since) | consent.drawn(conn, check.found, check.since)
            app.say(INBOX, "heartbeat", w["notice"], ALERT, since=check.since, seen=seen, also=[audit],
                    extra={"check_id": entry["id"], "watch": w["id"]}, message_id=p["message_id"], watch=check)
            return True
        app.write([audit], since=check.since, watch=check)
        if check.phase != "triggered" or check.due_ms is not None and check.due_ms > t:
            return False


def still(app, check: Check, message_id: str) -> bool:
    """Before each APNs dispatch, including retries. The committed message already spent its quota."""
    from . import heartbeat
    with app.pool.connection() as conn:
        now = app.now()
        entry = memory.head(conn, HABIT, check.item_id)
        message = ledger.head(conn, PROACTIVE, message_id)
        if (not entry or entry["seq"] != check.version or not message
                or message["t_event"].astimezone(now.tzinfo).date() != now.date()):
            return False
        try:
            w = _live(conn, entry, now, app.s)
            if "task_ids" in w:
                current = _evidence(conn, w, now, app.s) == (check.found, check.due_ms)
            else:
                current = conn.execute(MAIL_ROWS + " AND r.seq=%s", (w["source"], w["device"], check.cursor)).fetchone()
        except Conflict:
            return False
        limits = heartbeat._limits(conn, heartbeat.hours(app.s), now.date())
        return bool(current and message_id == _message(w, check.event) and limits.daily > 0
                    and heartbeat.in_window(limits.window, now))
