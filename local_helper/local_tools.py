"""Personal ledger adapters. Both script calls and signed turns use the same catalog and change set."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from . import authorization, erase, operations
from .contracts import Change, Conflict, Contract, Create, Move, Query, Remember, Rename, Schedule, TimePreference
from .operation_log import Grants
from .tool_schema import Tool
from .secretary import (FACT, HABIT, INBOX, REMINDER, SOURCE, authority, catalog, changes, consent,
                        ledger, memory)


if TYPE_CHECKING:
    from .execution import Call


class Reminders(Query):
    """UTC millisecond range [after_ms, before_ms) on the selected ordering. Reuse next with identical filters."""
    resource: Literal["reminders"] = "reminders"


class Memories(Query):
    """Facts and preferences, ordered by creation or modification, with applied policy and version."""
    resource: Literal["memory"] = "memory"
    order: Literal["created", "modified"] = "modified"


class Version(Contract):
    id: str
    version: int
    created_ms: int
    modified_ms: int
    current: bool
    status: str
    origin: str | None


class Reminder(Version):
    text: str
    tz: str
    repeat: dict | None
    due_ms: int
    fired_ms: int | None
    source: dict


class Entry(Version):
    line: str
    kind: str
    ban: bool
    enforcement: str | None
    rule: dict | None
    deny: list[str] | None
    section: str | None
    values: list[dict] | None


class Page(Contract):
    resource: Literal["memory", "reminders"]
    items: list[Reminder | Entry]
    next: str | None
    missing: list[str] | None = None
    as_of_seq: int


class Timing(Schedule):
    """Use ISO times with T in zone. Provide an offset if ambiguous. Recurrences use whole seconds."""
    at: str = Field(min_length=1, description="Future regular start. Local time or explicit offset.")
    zone: str = Field(min_length=1, description="IANA time zone.")
    repeat: str | None = Field(default=None, description="daily, weekdays, weekly, weekly:1,3 (Mon=1), monthly or 1–9999 followed by m/h/d/w.")
    until: str | None = Field(default=None, description="Inclusive ISO time. Only for a series.")
    first_at: str | None = Field(default=None, description="Replace only the first occurrence. Must precede the second.")


class NewReminder(Create):
    text: str = Field(min_length=1, max_length=memory.MAX_LINE, description="A single nonempty line.")
    schedule: Timing
    tool: Literal["remind"] = "remind"


class Reschedule(Move):
    schedule: Timing
    scope: Literal["once", "every"] = Field(description="once requires no repeat. every requires both a series and a repeat.")
    tool: Literal["move"] = "move"


class Retitle(Rename):
    text: str = Field(min_length=1, max_length=memory.MAX_LINE, description="A single nonempty line.")
    tool: Literal["rename"] = "rename"


class Cancel(Change):
    tool: Literal["cancel"] = "cancel"


class Skip(Change):
    tool: Literal["skip"] = "skip"


class Write(Remember):
    """A local-only memory. Only facts have sections. Only habits have a structured time preference."""
    line: str = Field(min_length=1, max_length=memory.MAX_LINE, description="One nonempty line, including space for any date markers.")
    section: Literal[*memory.SECTIONS] | None = None
    rule: TimePreference | None = None
    tool: Literal["remember"] = "remember"
    kind: Literal["habit", "fact"]
    watch: None = None
    deny: None = None
    enforcement: None = None
    replaces: str | None = None
    version: int | None = None
    starts: str | None = Field(default=None, description="Inclusive ISO date, supplied separately from line.")
    ends: str | None = Field(default=None, description="Exclusive ISO date after both starts and today.")


class Forget(Change):
    tool: Literal["forget"] = "forget"


class Mutation(Contract):
    id: str
    version: int
    resource: Literal["reminders", "memory"]
    status: str


READ_ERRORS = {"target_required": "Supply the authorized ids for a target-limited grant.",
               "invalid_query": "Remove NUL characters from ids and contains.",
               "invalid_cursor": "Use the opaque next cursor with the original selection and grant.",
               "stale_cursor": "The selection changed. Start a new read.",
               "invalid_interval": "The end is exclusive and must be greater than the start."}
FILE_ERRORS = {"memory_unavailable": "The host must configure both local memory files."}
EDIT_ERRORS = {**FILE_ERRORS,
               "write_rejected": "The ledger rejected the batch. No change was committed.",
               "verification_failed": "The committed result could not be verified.",
               "invalid_line": "Use one nonblank line without NUL, within the length limit.",
               "invalid_change": "Read the target and check the requested change.",
               "missing_evidence": "The operation record is incomplete. Check the ledger before retrying.",
               "stale": "Read the new version and select the target again.",
               "not_found": "Read the current object with this grant first.",
               "invalid_version": "Supply the exact delivered version.",
               "inactive": "The resource is no longer active."}
MEMORY_ERRORS = {"protected_memory": "Use the trusted memory editor.",
                 "publication_pending": "The ledger was updated. Sync the local files without repeating the write."}
TIME_ERRORS = {"past": "Choose a future instant.", "invalid_zone": "Use an IANA time zone.",
               "invalid_time": "Use an ISO date and time.",
               "ambiguous_time": "Supply an explicit UTC offset for this instant.",
               "nonexistent_time": "Choose an instant that exists in the selected zone.",
               "invalid_precision": "Include T. At most millisecond precision is supported.",
               "invalid_repeat": "Use the declared recurrence syntax.",
               "invalid_recurrence_start": "Choose a whole second outside the second daylight-saving fold.",
               "off_schedule": "The regular start must be on a selected weekday.",
               "occurrence_exists": "Select a time distinct from the other occurrences.",
               "invalid_until": "Use a whole second outside the second fold, at or after both starts.",
               "until_without_recurrence": "until requires a repeating schedule.",
               "invalid_first": "The first occurrence must precede the next regular one.",
               "first_without_recurrence": "first_at requires a repeating schedule."}


def _files(pool, settings, blobs):
    if not settings.about_me or not settings.habits:
        raise Conflict("memory_unavailable", retryable=False)
    return memory.Files(pool, blobs, settings.max_batch_bytes, Path(settings.about_me), Path(settings.habits))


def _synchronized(blobs, publish):
    @contextmanager
    def connection(pool, settings):
        files = _files(pool, settings, blobs)
        with memory.locked(pool) as conn:
            memory.pull(files, conn)
            yield conn
            conn.commit()
            if publish:
                try:
                    memory.publish(files, conn)
                except OSError:
                    raise Conflict("publication_pending", retryable=False) from None
    return connection


def _access(call):
    """Reminders and memories are the assistant's own records. A device reads them only while it has access to that source."""
    if authorization.load(call.conn).refusal(SOURCE, authorization.ACCESS, call.device_id):
        raise Conflict("scope_denied", retryable=False)


def _read(call: Call, req: Query):
    conn = call.conn
    _access(call)
    if call.targets is not None:
        if req.ids is None:
            raise Conflict("target_required", field="ids")
        for target in req.ids:
            call.require(target)
    since = erase.ledger_top(conn)
    snap = catalog.Snapshot(since, {}, set(), {}, set())
    if prior := operations.page_position(call, req):
        snap.cursors[req.cursor] = req.model_dump(exclude={"limit", "cursor"}), *prior
    data, observe = catalog.page(conn, call, snap, req)
    call.check()
    if erase.wiped(conn, since):
        raise Conflict("erased", retryable=False)
    _access(call)
    observe()
    if data["next"]:
        _, stamp, offset = snap.cursors[data["next"]]
        operations.save_page(call, req, stamp, offset, data["next"])
    items = data["items"]
    for item in items:
        if req.resource == "memory":
            version = conn.execute("SELECT payload FROM records WHERE seq=%s AND erased_by IS NULL",
                                   (item["version"],)).fetchone()
            if not version:
                raise Conflict("erased", retryable=False)
            p = version["payload"]
            item.update(section=p.get("section"), values=p.get("values"))
    if items:
        conn.execute("INSERT INTO tool_observations(owner,revision,seq,editable)"
                     " SELECT %s,%s,x,x=ANY(%s::bigint[]) FROM unnest(%s::bigint[]) x"
                     " ON CONFLICT (revision,seq) DO UPDATE SET editable=tool_observations.editable OR excluded.editable",
                     (call._owner, call.revision, list(snap.versions.values()), [v["version"] for v in items]))
        if consent.held(conn, {0: snap.sources}):
            call.protect()
    return Page(**data, as_of_seq=since)


def outgoing(conn, sources, to):
    """Reading a source never approves passing it on: a call to an outside service needs `disclose` there for each source read before it."""
    try:
        authorization.outgoing(conn, sources, to)
    except authorization.NotAuthorized:
        raise Conflict("local_only", retryable=False) from None


def guard(call, binding):
    """Recheck observed personal sources and effective policies at every delegated disclosure."""
    conn = call.conn
    if binding.effect in authority.TOOLS:
        authority.require(conn, binding.effect)
    rows = conn.execute(
        "SELECT DISTINCT r.seq,r.kind,r.source_id,r.ext_id,r.t_event,r.t_captured,r.payload,r.erased_by"
        " FROM tool_observations o JOIN records r ON r.seq=o.seq WHERE o.owner=%s", (call._owner,)).fetchall()
    if any(r["erased_by"] is not None for r in rows):
        raise Conflict("erased", retryable=False)
    if rows:
        outgoing(conn, {r["source_id"] for r in rows}, binding.to)
        data = [ledger.memory_entry(r) if r["kind"] in memory.KINDS else r for r in rows]
        if consent.closed(conn, data, erase.ledger_top(conn)):
            raise Conflict("local_only", retryable=False)


def _evidence(row):
    return Mutation(id=row["ext_id"], resource="reminders" if row["kind"] == REMINDER else "memory",
                    status=row["payload"]["status"], version=row["seq"])


def _recover(call, refs):
    if len(refs) != 1:
        raise Conflict("missing_evidence", retryable=False)
    row = call.conn.execute("SELECT seq,ext_id,kind,payload FROM records WHERE seq=%s AND source_id=%s"
                            " AND erased_by IS NULL", (refs[0], SOURCE)).fetchone()
    if not row:
        raise Conflict("erased", retryable=False)
    return _evidence(row)


def _apply(call, action, blobs):
    conn = call.conn
    target = getattr(action, "target", None) or getattr(action, "replaces", None)
    versions = {}
    if target is None:
        call.require("memory" if isinstance(action, Remember) else "reminders")
    else:
        call.require(target)
        observed = conn.execute(
            "SELECT r.seq FROM tool_observations o JOIN records r ON r.seq=o.seq"
            " WHERE o.revision=%s AND o.editable AND r.ext_id=%s AND r.erased_by IS NULL"
            " ORDER BY r.seq DESC LIMIT 1", (call.revision, target)).fetchone()
        if observed:
            versions[target] = observed["seq"]

    def require(tool, identifier, **_):
        call.require(identifier)

    now, t = datetime.now(timezone.utc), ledger.now_ms()
    where = dict(by="tool", operation=call.operation_id, device_id=call.device_id, conversation_id=INBOX, turn=None)
    origin = dict(where, tz="UTC", t_ms=t)
    private = {action.line: True} if isinstance(action, Remember) else {}
    batch = changes.Batch(conn, call.device_id, call.settings, now, t, where, origin, {consent.UNCLEAR},
                          versions, require, {}, private)
    with memory.writing(conn):
        call.check()
        batch.apply([action], _files(None, call.settings, blobs))
        effect, = batch.effects
        kind = memory.kind_of(effect["id"]) if batch.memories else REMINDER
        result = ledger.head(conn, kind, effect["id"])
        if not result:
            raise Conflict("verification_failed", retryable=False)
        call.refs.append(result["seq"])
        return _evidence(result)


def tools(blobs):
    """Install only the host's supported capabilities. New services need no local action or stage."""
    read = _synchronized(blobs, False)
    write = _synchronized(blobs, True)
    result = [
        Tool("reminders.list", "List reminder versions and due dates, including recurrence exceptions.",
             Reminders, Page, _read, resource="reminders", errors=READ_ERRORS, evidence=("items", "as_of_seq")),
        Tool("memory.list", "Read local facts, preferences and enforceable bans.", Memories, Page, _read,
             resource="memory", errors={**READ_ERRORS, **FILE_ERRORS}, evidence=("items", "as_of_seq"), connection=read),
    ]
    for name, model, description, errors in (
        ("reminders.create", NewReminder, "Create one reminder, optionally with a first-occurrence exception.", TIME_ERRORS),
        ("reminders.move", Reschedule, "Move a single occurrence or the entire series, keeping its time zone.",
         {**TIME_ERRORS, "zone_mismatch": "Keep the current zone.",
          "invalid_once": "Omit repeat for one occurrence.", "invalid_series": "Both schedules must repeat."}),
        ("reminders.rename", Retitle, "Change only the title on a delivered reminder.", {}),
        ("reminders.cancel", Cancel, "Cancel the delivered reminder or series.", {}),
        ("reminders.skip", Skip, "Skip the next occurrence of a series.",
         {"not_recurring": "A series is required.", "last_occurrence": "There is no subsequent occurrence."}),
        ("memory.write", Write, "Store a local fact or preference. To replace one, supply both replaces and version.",
         {**MEMORY_ERRORS,
          "invalid_date": "Use ISO dates for starts and ends.",
          "invalid_period": "Keep date markers out of line. ends must be after starts and today.",
          "invalid_rule": "Only habits accept a time preference.",
          "invalid_section": "Only facts have a section.",
          "kind_conflict": "Replacement must keep the existing kind.",
          "duplicate_destination": "Read the existing entry before replacing another one.",
          "conflicting_section": "The stored entry belongs to a different section.",
          "conflicting_preference": "Read the current preference before requesting a replacement.",
          "invalid_private_value": "Use exact spans in line. Only a person may have a who span.",
          "mask_review_required": "An earlier privacy review is pending. Use the trusted memory editor.",
          "conflicting_mask": "A required existing mask conflicts with the proposed change.",
          "missing_version": "Use replaces and version together."}),
        ("memory.forget", Forget, "Withdraw a delivered unprotected assistant memory.",
         MEMORY_ERRORS),
    ):
        resource = name.partition(".")[0]
        result.append(Tool(name, description, model, Mutation, lambda c, a: _apply(c, a, blobs),
                           resource=resource, scope="write", effect="local", evidence=("id", "version", "status"),
                           errors={**EDIT_ERRORS, **errors}, connection=write if resource == "memory" else read,
                           recover=_recover))
    return result


class LocalData(Grants):
    """The closed set of local-helper resources installed at application startup."""

    def __init__(self, pool, settings, blobs, *, accounts=None, gate=None, context=(), allowed=None):
        from . import archive_tools

        self.settings = settings
        entries = [*tools(blobs), *archive_tools.tools(blobs)]
        if accounts is not None:
            from .mail_tools import tools as local_mail
            entries.extend(local_mail(blobs, accounts))
        if allowed is not None:
            entries = [t for t in entries if t.name in allowed]
        super().__init__(pool, entries, gate, context)

    def client(self, token: str):
        from .execution import Client
        return Client(self, operations.owner(token))
