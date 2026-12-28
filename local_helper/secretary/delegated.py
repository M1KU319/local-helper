"""Signed message identity and local evidence. No tool registration or routing."""
from .. import mail_tools, operations as ops
from ..contracts import Conflict
from . import MESSAGE, inputs, ledger, watches


def message(conn, seq, device):
    row = ledger.by_seq(conn, seq)
    if not row or row["erased_by"] is not None:
        raise Conflict("erased", retryable=False)
    if row["kind"] != MESSAGE or row["device_id"] != device:
        raise Conflict("not_found", retryable=False)
    current = ledger.head(conn, MESSAGE, row["ext_id"])
    if not current or current["seq"] != seq:
        raise Conflict("erased", retryable=False)
    return row


def accepted(app, run, owner, gate):
    with app.pool.connection() as conn:
        gate(conn)
        rule = ops.access(conn, owner)
        row = ledger.head(conn, MESSAGE, run.message_id)
        if not row or row["device_id"] != run.device_id or rule["device_id"] != run.device_id:
            raise Conflict("unauthorized", retryable=False)
        if inputs.stored(row["payload"]) != run.message:
            raise Conflict("unauthorized", retryable=False)
        return row["seq"], rule


def current_mail(conn, box, evidence):
    watches.bound_source(conn, box.source, box.collector)
    if evidence["revision"]:
        original = ledger.by_seq(conn, evidence["record_seq"]) if evidence["record_seq"] else None
        key = original["ext_id"] if original else None
        if ops.digest(mail_tools._snapshot(conn, box, key)[0]) != evidence["revision"]:
            raise Conflict("mail_changed")


def observed(conn, owner, revision, context, linked) -> set[int]:
    """Exact returned versions for this signed entrance and validated earlier receipts."""
    rows = conn.execute(
        "SELECT d.record_seq FROM tool_operations o JOIN tool_deliveries d USING(operation_id)"
        " WHERE o.owner=%s AND o.revision=%s AND o.context_refs <> '{}' AND o.state='confirmed'"
        " AND (o.context_refs=%s::bigint[] OR o.operation_id=ANY(%s::uuid[]))",
        (owner, revision, list(context), list(linked)))
    return {r["record_seq"] for r in rows}
