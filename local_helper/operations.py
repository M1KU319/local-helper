"""Host-owned grants and recovery records. Arguments and response bodies stay out of this store."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import uuid

from .contracts import Conflict


def digest(value) -> str:
    try:
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError):
        raise Conflict("invalid_schema", reason="json_required") from None


def owner(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def identifier(value: str | None = None) -> str:
    if value is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise Conflict("invalid_operation_id") from None


@dataclass(frozen=True)
class Binding:
    """Stable effect identity from a trusted adapter, including the reviewed version."""
    resource: str
    effect: str
    version: str

    def __post_init__(self):
        if not all(isinstance(k, str) and k.strip() for k in (self.resource, self.effect, self.version)):
            raise Conflict("unbound_effect", retryable=False)

    @property
    def key(self):
        return digest([self.resource, self.effect])

    @property
    def fingerprint(self):
        return digest([self.key, self.version])


def grant(conn, token, *, tools, targets=None, local_only=True, seconds=None):
    """Host setup only. The existing device/token scopes remain an upper bound."""
    who = owner(token)
    if not conn.execute("SELECT 1 FROM tokens t JOIN devices d USING(device_id)"
                        " WHERE token_sha256=%s AND t.revoked_at IS NULL AND d.revoked_at IS NULL FOR SHARE",
                        (who,)).fetchone():
        raise Conflict("revoked", retryable=False)
    if type(local_only) is not bool or seconds is not None and (type(seconds) is not int or seconds <= 0):
        raise ValueError("bad grant")
    row = conn.execute(
        "INSERT INTO tool_access(owner,tools,targets,local_only,expires)"
        " VALUES (%s,%s,%s,%s,clock_timestamp()+%s * interval '1 second')"
        " ON CONFLICT(owner) DO UPDATE SET revision=nextval('tool_grant_revision'), tools=excluded.tools,"
        " targets=excluded.targets, local_only=excluded.local_only, expires=excluded.expires"
        " RETURNING revision", (who, sorted(set(tools)), None if targets is None else sorted(set(targets)),
                                local_only, seconds)).fetchone()
    return row["revision"]


def access(conn, who, name=None, scope=None, *, lock=False):
    actor = conn.execute("SELECT t.device_id,t.scopes FROM tokens t JOIN devices d USING(device_id)"
                         " WHERE token_sha256=%s AND t.revoked_at IS NULL AND d.revoked_at IS NULL"
                         + (" FOR SHARE" if lock else ""), (who,)).fetchone()
    if not actor:
        raise Conflict("revoked", retryable=False)
    # Dedicated tool credentials do not imply raw /records, /blobs, ingestion, or chat access.
    actor["scopes"] = [s.removeprefix("tools:") for s in actor["scopes"]]
    rule = conn.execute("SELECT * FROM tool_access WHERE owner=%s AND (expires IS NULL OR expires>clock_timestamp())"
                        + (" FOR SHARE" if lock else ""), (who,)).fetchone()
    if not rule or name and name not in rule["tools"] or scope and scope not in actor["scopes"]:
        raise Conflict("scope_denied", retryable=False)
    return {**actor, **rule}


def approve(conn, token, operation_id, name, args, binding: Binding, *, seconds=300):
    """Called only after the trusted UI displays this exact proposal. Never registered as a tool."""
    if type(seconds) is not int or not 1 <= seconds <= 3600:
        raise ValueError("invalid approval lifetime")
    who, key = owner(token), identifier(operation_id)
    rule = access(conn, who, name, lock=True)
    if rule["local_only"] or rule["restricted"]:
        raise Conflict("local_only", retryable=False)
    changed = conn.execute(
        "UPDATE tool_operations SET approved_until=clock_timestamp()+%s * interval '1 second'"
        " WHERE operation_id=%s AND owner=%s AND revision=%s AND tool=%s AND request_hash=%s"
        " AND binding_hash=%s AND state='waiting' AND dispatched IS NULL",
        (seconds, key, who, rule["revision"], name, digest(args), binding.fingerprint))
    if not changed.rowcount:
        raise Conflict("approval_mismatch", retryable=False)


def find(conn, who, key, *, lock=False):
    row = conn.execute("SELECT *,deadline<=clock_timestamp() AS expired,"
                       " coalesce(approved_until>clock_timestamp(),false) AS approved"
                       " FROM tool_operations WHERE owner=%s AND operation_id=%s" + (" FOR UPDATE" if lock else ""),
                       (who, key)).fetchone()
    if not row:
        raise Conflict("not_found", retryable=False)
    return row


def reserve(conn, rule, key, name, fingerprint, timeout, *, context=()):
    """Commit a claim before invoking any adapter. Concurrent duplicates see that claim."""
    who = rule["owner"]
    inserted = conn.execute(
        "INSERT INTO tool_operations(operation_id,owner,revision,tool,request_hash,state,code,context_refs,deadline)"
        " VALUES (%s,%s,%s,%s,%s,'running','running',%s,clock_timestamp()+%s * interval '1 second')"
        " ON CONFLICT DO NOTHING", (key, who, rule["revision"], name, fingerprint, list(context), timeout))
    if inserted.rowcount:
        return None
    row = find(conn, who, key, lock=True)
    if tuple(row["context_refs"]) != context:
        raise Conflict("not_found", retryable=False)
    if row["tool"] != name or row["request_hash"] != fingerprint:
        raise Conflict("operation_conflict", retryable=False)
    if row["revision"] != rule["revision"]:
        raise Conflict("grant_changed", retryable=False)
    if row["state"] == "waiting" and row["approved"]:
        conn.execute("UPDATE tool_operations SET state='running',code='running',retryable=false,"
                     " finished=NULL,deadline=clock_timestamp()+%s * interval '1 second' WHERE operation_id=%s",
                     (timeout, key))
        return None
    return expire(conn, row)


def expire(conn, row):
    """A crashed worker cannot commit after its deadline. Dispatched work needs reconciliation."""
    if row["expired"] and row["state"] in ("running", "dispatched"):
        return finish(conn, row, "unknown" if row["dispatched"] else "failed", "timeout")
    return row


def finish(conn, row, state, code, *, retryable=False, refs=(), binding=None):
    return conn.execute(
        "UPDATE tool_operations SET state=%s,code=%s,retryable=%s,finished=clock_timestamp(),"
        " refs=%s, approved_until=NULL, binding_hash=coalesce(%s,binding_hash) WHERE operation_id=%s RETURNING *",
        (state, code, retryable, list(refs), binding and binding.fingerprint, row["operation_id"])).fetchone()

def page_position(call, request):
    """Keep paging authority and selection on the server. A cursor grants no additional scope."""
    if request.cursor is None:
        return None
    row = call.conn.execute("SELECT watermark, position FROM tool_pages WHERE id::text=%s AND revision=%s"
                            " AND selection=%s AND expires>clock_timestamp()",
                            (request.cursor, call.revision, _selection(call, request))).fetchone()
    if not row:
        raise Conflict("invalid_cursor")
    return row["watermark"], row["position"]


def save_page(call, request, stamp, offset, key=None):
    key = key or str(uuid.uuid4())
    call.conn.execute("DELETE FROM tool_pages WHERE expires<=clock_timestamp()")
    call.conn.execute("INSERT INTO tool_pages(id,revision,selection,watermark,position) VALUES (%s,%s,%s,%s,%s)",
                      (key, call.revision, _selection(call, request), stamp, offset))
    return key


def _selection(call, request):
    return digest([call._tool.name, request.model_dump(exclude={"limit", "cursor"})])
