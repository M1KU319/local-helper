"""The host's authorization and operation journal. It cannot invoke a tool or contact a provider."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from types import MappingProxyType

from pydantic import ValidationError

from . import operations as ops
from .contracts import Conflict, Contract
from .tool_protocol import Receipt, check_name, prepare
from .tool_schema import Tool


def _failure(key, error):
    return Receipt(key, "failed", error.code, evidence=error.evidence, retryable=error.retryable)


def _receipt(row, data=None, *, evidence=None, replayed=False):
    proof = dict(evidence or {})
    if row["refs"]:
        proof["records"] = list(row["refs"])
    if row["dispatched"]:
        proof["dispatched_at"] = row["dispatched"].isoformat()
    return Receipt(str(row["operation_id"]), row["state"], row["code"], data, proof, row["retryable"], replayed)


@dataclass(frozen=True)
class Claim:
    tool: Tool
    rule: dict
    key: str
    deadline: float
    params: Contract | None


class Lease:
    """Check the same owner, grant and deadline again at the actual point of use."""

    def __init__(self, conn, host, claim):
        rule = claim.rule
        self.conn, self.context = conn, host.context
        self.device_id, self.revision, self.targets = rule["device_id"], rule["revision"], rule["targets"]
        self.operation_id, self._owner, self._deadline = claim.key, rule["owner"], claim.deadline
        self._tool, self._access = claim.tool, host._access
        self.binding = None

    def remaining(self):
        return max(0., self._deadline - monotonic())

    def require(self, target):
        if self.targets is not None and target not in self.targets:
            raise Conflict("scope_denied", retryable=False)

    def protect(self):
        """Remember restricted disclosure on this grant, without recording any of the content."""
        self.conn.execute("UPDATE tool_access SET restricted=true WHERE revision=%s AND NOT restricted", (self.revision,))

    def _live(self, *, lock=False):
        rule = self._access(self.conn, self._owner, self._tool.name, self._tool.scope, lock=lock)
        if rule["revision"] != self.revision:
            raise Conflict("grant_changed", retryable=False)
        row = ops.find(self.conn, self._owner, self.operation_id, lock=lock)
        if row["state"] == "cancelled":
            raise Conflict("cancelled", retryable=False)
        if not self.remaining() or row["expired"]:
            raise Conflict("timeout", retryable=False)
        if row["state"] not in ("running", "dispatched"):
            raise Conflict("operation_conflict", retryable=False)
        return rule, row

    def check(self):
        self._live()

    def finish(self, state, code, *, data, refs=()):
        _, row = self._live(lock=True)
        return _receipt(ops.finish(self.conn, row, state, code, refs=refs), data)


class Grants:
    """A scope over a finite set of descriptors. There is no call or forwarding method here."""

    def __init__(self, pool, descriptions, gate, context):
        self.pool, self.gate, self.context = pool, gate, tuple(context)
        names = {t.name: t for t in descriptions}
        if len(names) != len(descriptions):
            raise ValueError("duplicate tool name")
        self.tools = MappingProxyType(names)

    def _access(self, conn, owner, name=None, scope=None, *, lock=False):
        rule = ops.access(conn, owner, name, scope, lock=lock)
        if self.gate:
            self.gate(conn, rule)
        return rule


class Journal:
    """Both kinds of caller use the same operation identifiers and revocation facts."""

    def __init__(self, host, owner):
        self._host, self._owner = host, owner

    def list_tools(self):
        with self._host.pool.connection() as conn:
            rule = self._host._access(conn, self._owner)
            return [dict(name=t.name, description=t.description, effect=t.effect, resource=t.resource)
                    for t in self._host.tools.values() if t.name in rule["tools"] and t.scope in rule["scopes"]]

    def _tool(self, name):
        if not isinstance(name, str) or name not in self._host.tools:
            raise Conflict("tool_unavailable", retryable=False)
        return self._host.tools[name]

    def describe_tool(self, name):
        check_name(name)
        with self._host.pool.connection() as conn:
            tool = self._tool(name)
            self._host._access(conn, self._owner, name, tool.scope)
            return tool.describe()

    def start(self, name, args, operation_id, timeout) -> Claim | Receipt:
        req = prepare(operation_id, name=name, args=args, timeout=timeout)
        if isinstance(req, Receipt):
            return req
        key, args, timeout = req.operation_id, req.args, req.timeout
        try:
            deadline = monotonic() + timeout
            tool = self._tool(name)
            with self._host.pool.connection() as conn:
                rule = self._host._access(conn, self._owner, name, tool.scope, lock=True)
                previous = ops.reserve(conn, rule, key, name, ops.digest(args), timeout, context=self._host.context)
            if previous:
                return self.result(key)
        except Conflict as error:
            return _failure(key, error.result)
        try:
            params = tool.params.model_validate(args)
        except ValidationError as exc:
            fields = [dict(path=list(x["loc"]), error=x["type"])
                      for x in exc.errors(include_input=False, include_url=False)]
            return self._interrupted(key, Conflict("invalid_schema", fields=fields).result, None)
        return Claim(tool, rule, key, deadline, params)

    def _interrupted(self, key, error, call):
        with self._host.pool.connection() as conn:
            row = ops.find(conn, self._owner, key, lock=True)
            if row["state"] == "confirmed" and call and call._tool.effect == "local":
                # An adapter failed during publication after committing the authoritative records.
                ops.finish(conn, row, "partial", error.code, refs=row["refs"])
            elif row["state"] not in ("running", "dispatched"):
                return _receipt(row)
            else:
                pending = error.code == "approval_required" and call is not None and call.binding is not None
                state = "unknown" if row["dispatched"] else "waiting" if pending else "failed"
                row = ops.finish(conn, row, state, error.code, retryable=error.retryable and not row["dispatched"],
                                 binding=call.binding if pending else None)
                return _receipt(row, evidence=error.evidence)
        return self.result(key)

    def _owned(self, conn, key):
        rule = self._host._access(conn, self._owner, lock=True)
        row = ops.find(conn, self._owner, key, lock=True)
        if tuple(row["context_refs"]) != self._host.context:
            raise Conflict("not_found", retryable=False)
        tool = self._tool(row["tool"])
        if (rule["revision"] != row["revision"] or tool.scope not in rule["scopes"]
                or tool.name not in rule["tools"]):
            raise Conflict("grant_changed", retryable=False)
        return rule, ops.expire(conn, row), tool

    def _lookup(self, operation_id, *, cancel=False, result=False):
        req = prepare(operation_id)
        if isinstance(req, Receipt):
            return req
        key = req.operation_id
        try:
            with self._host.pool.connection() as conn:
                rule, row, tool = self._owned(conn, key)
                if cancel and row["state"] in ("running", "waiting"):
                    row = ops.finish(conn, row, "cancelled", "cancelled")
                if not result:
                    return _receipt(row)
                evidence = self._restore(conn, rule, row, tool)
                if evidence is not None:
                    return evidence
            # Reconciliation runs outside of all locks, with a second check before delivery.
            return self._reconcile(key, rule, row, tool)
        except Conflict as error:
            return _failure(key, error.result)

    def _restore(self, conn, rule, row, tool):
        return None

    def _reconcile(self, key, rule, row, tool):
        return _receipt(row, replayed=True)

    def status(self, operation_id):
        return self._lookup(operation_id)

    def cancel(self, operation_id):
        return self._lookup(operation_id, cancel=True)

    def result(self, operation_id):
        return self._lookup(operation_id, result=True)
