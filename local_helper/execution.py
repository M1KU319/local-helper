"""Authenticated, model-free tool invocation. Only the host constructs the registry and adapters."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass
from time import monotonic
from typing import Literal

from psycopg.errors import QueryCanceled, UniqueViolation
from pydantic import ValidationError

from . import operations as ops
from .contracts import Conflict, Contract
from .operations import Binding, approve, grant
from .tool_protocol import Receipt, check_name, prepare

__all__ = ["Binding", "Call", "Kernel", "Receipt", "Tool", "Verified", "approve", "grant"]

COMMON = {
    "invalid_schema": "Correct the fields in evidence and submit a new operation.",
    "invalid_operation_id": "Supply a UUID, or let the client generate one.",
    "invalid_timeout": "Specify a timeout in seconds greater than zero and at most 1800.",
    "tool_unavailable": "Discover the currently installed tools again.",
    "not_found": "Check the operation identifier and owner.",
    "invalid_output": "The adapter returned invalid evidence. Check operation status before retrying.",
    "adapter_failed": "Check the operation status and service availability.",
    "privacy_unavailable": "The host must recheck the privacy policy for previously delivered sources.",
    "erased": "The underlying evidence was erased. It cannot be recovered.",
    "forbidden": "An active user policy forbids this effect.",
    "scope_denied": "The host must authorize this resource and effect.",
    "revoked": "The device or token is no longer active.",
    "grant_changed": "Obtain the current host grant and read the target again.",
    "binding_changed": "Reobserve the resource. The earlier approval cannot cover the change.",
    "unbound_effect": "The adapter could not identify the resource, effect and version.",
    "wrong_effect": "The adapter attempted an operation outside its declared effect.",
    "not_dispatched": "No dispatch was recorded. Check the adapter.",
    "unverified": "Dispatch alone does not prove the outcome. Reconcile before retrying.",
    "approval_required": "Resume the same operation only after trusted review of its exact parameters.",
    "operation_conflict": "The operation number already identifies another request.",
    "unresolved_effect": "Reconcile the prior operation before resubmitting this effect.",
    "local_only": "Data or access is restricted to this host.",
    "timeout": "Check status and reconcile any dispatch before retrying.",
    "cancelled": "Nothing was dispatched or committed.",
}


@dataclass(frozen=True)
class Verified:
    data: Contract
    state: Literal["confirmed", "partial", "unknown", "dispatched", "failed"] = "confirmed"
    code: str = "ok"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[Contract]
    output: type[Contract]
    execute: Callable[[Call, Contract], Contract | Verified]
    _: KW_ONLY
    resource: str
    scope: Literal["read", "write"] = "read"
    effect: Literal["read", "local", "external"] = "read"
    errors: dict[str, str]
    evidence: tuple[str, ...]
    bind: Callable[[Contract], Binding] | None = None
    recover: Callable | None = None  # reconstruct a receipt only from live, authorized record versions
    reconcile: Callable | None = None  # trusted, non-mutating provider status check
    connection: Callable | None = None  # resource-specific lock or synchronization, outside the write

    def serialize(self, value):
        """Do not trust preconstructed instances or any extra fields on adapter subclasses."""
        if not isinstance(value, self.output):
            raise Conflict("invalid_output", retryable=False)
        return self.output.model_validate_json(value.model_dump_json(by_alias=True)).model_dump(mode="json", by_alias=True)

    def describe(self):
        return dict(name=self.name, description=self.description, resource=self.resource, effect=self.effect,
                    scope=self.scope, input=self.params.model_json_schema(), output=self.output.model_json_schema(),
                    errors={**COMMON, **self.errors}, evidence=list(self.evidence))


def _failure(key, error):
    return Receipt(key, "failed", error.code, evidence=error.evidence, retryable=error.retryable)


def _receipt(row, data=None, *, evidence=None, replayed=False):
    proof = dict(evidence or {})
    if row["refs"]:
        proof["records"] = list(row["refs"])
    if row["dispatched"]:
        proof["dispatched_at"] = row["dispatched"].isoformat()
    return Receipt(str(row["operation_id"]), row["state"], row["code"], data, proof, row["retryable"], replayed)


class Call:
    """Only a registered adapter receives this host capability. Never part of input or model context."""

    def __init__(self, conn, kernel, tool, rule, key, deadline, params=None):
        self.conn, self.settings = conn, kernel.settings
        self.device_id, self.revision, self.targets = rule["device_id"], rule["revision"], rule["targets"]
        self.operation_id, self._owner, self._deadline = key, rule["owner"], deadline
        self._tool, self._params, self._guard = tool, params, kernel.guard
        self._access = kernel._access
        self._sent = False
        self.binding = None
        self.refs = []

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

    def _permit(self, binding, approved, *, lock=True):
        self.binding = binding
        rule, row = self._live(lock=lock)
        self.require(binding.resource)
        if rule["local_only"] or rule["restricted"]:
            raise Conflict("local_only", retryable=False)
        if self._guard:
            self._guard(self, binding)
        elif self.conn.execute("SELECT 1 FROM tool_observations WHERE owner=%s LIMIT 1", (self._owner,)).fetchone():
            raise Conflict("privacy_unavailable", retryable=False)
        if row["binding_hash"] and row["binding_hash"] != binding.fingerprint:
            raise Conflict("binding_changed", retryable=False)
        if self._tool.effect == "external" and self.conn.execute(
            "SELECT 1 FROM tool_operations WHERE effect_key=%s AND state IN ('dispatched','unknown','partial')",
            (binding.key,)).fetchone():
            raise Conflict("unresolved_effect", retryable=False)
        if not approved and not row["approved"]:
            raise Conflict("approval_required")
        return row

    def preflight(self, binding: Binding):
        """Skip a pointless prompt. This grants nothing and dispatch always checks again."""
        if self._tool.effect != "external":
            raise Conflict("wrong_effect", retryable=False)
        self._permit(binding, True, lock=False)

    def outbound(self, binding: Binding):
        """Check a read which discloses parameters. The approval covers only this read."""
        if self._tool.effect != "read":
            raise Conflict("wrong_effect", retryable=False)
        self._permit(binding, False)
        # An external read is not part of the transaction that checks credentials.
        self.conn.commit()

    def dispatch(self, *, approved=False):
        """Record the actual point of no return. 'approved' comes only from a trusted driver gate."""
        if self._tool.effect != "external" or self._sent or self._params is None:
            raise Conflict("wrong_effect", retryable=False)
        binding = self._tool.bind(self._params)
        if not isinstance(binding, Binding):
            raise Conflict("unbound_effect", retryable=False)
        self._permit(binding, approved is True)
        try:
            self.conn.execute(
                "UPDATE tool_operations SET state='dispatched',code='dispatched',dispatched=clock_timestamp(),"
                " effect_key=%s,binding_hash=%s,approved_until=NULL WHERE operation_id=%s",
                (binding.key, binding.fingerprint, self.operation_id))
            self.conn.commit()
        except UniqueViolation:
            raise Conflict("unresolved_effect", retryable=False) from None
        self._sent = True


class Kernel:
    def __init__(self, pool, settings, tools, *, guard=None, gate=None, context=()):
        self.pool, self.settings, self.guard = pool, settings, guard
        self.gate, self.context = gate, tuple(context)
        self.tools = {}
        for t in tools:
            if (not t.name or t.name in self.tools or not t.description or not t.resource
                    or not issubclass(t.params, Contract) or not issubclass(t.output, Contract)
                    or (t.effect == "external" and not t.bind)
                    or t.scope not in ("read", "write") or t.effect not in ("read", "local", "external")
                    or t.effect != "read" and t.scope != "write"):
                raise ValueError(f"invalid tool registration: {t.name}")
            self.tools[t.name] = t

    def _access(self, conn, owner, name=None, scope=None, *, lock=False):
        rule = ops.access(conn, owner, name, scope, lock=lock)
        if self.gate:
            self.gate(conn, rule)
        return rule

    def client(self, token: str) -> Client:
        return Client(self, ops.owner(token))


class Client:
    """In-process transport for trusted hosts. Remote clients receive only the six data operations."""
    def __init__(self, kernel, owner):
        self._host, self._owner = kernel, owner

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

    def call(self, name: str, args: dict, operation_id: str | None = None, timeout: float = 60) -> Receipt:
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
        call = None
        try:
            try:
                params = tool.params.model_validate(args)
            except ValidationError as error:
                raise Conflict("invalid_schema", fields=[dict(path=list(x["loc"]), error=x["type"])
                                for x in error.errors(include_input=False, include_url=False)]) from None
            pool = self._host.pool
            with (tool.connection(pool, self._host.settings) if tool.connection else pool.connection()) as conn:
                call = Call(conn, self._host, tool, rule, key, deadline, params)
                call.check()
                conn.execute("SELECT set_config('statement_timeout',%s,true)", (str(max(1,int(call.remaining()*1000))),))
                value = tool.execute(call, params)
                receipt = self._complete(call, value)
            return receipt
        except Conflict as problem:
            error = problem
        except (TimeoutError, QueryCanceled):
            error = Conflict("timeout", retryable=False)
        except Exception:
            # Adapter exception messages may contain credentials or source material.
            error = Conflict("adapter_failed", retryable=False)
        return self._interrupted(key, error.result, call)

    def _complete(self, call, value):
        tool = call._tool
        if tool.effect == "external" and not call._sent:
            raise Conflict("not_dispatched", retryable=False)
        if not isinstance(value, Verified):
            value = Verified(value, "unknown", "unverified") if call._sent else Verified(value)
        if not isinstance(value.data, tool.output) or value.state not in ("confirmed", "partial", "unknown", "dispatched", "failed"):
            raise Conflict("invalid_output", retryable=False)
        data = tool.serialize(value.data)
        _, row = call._live(lock=True)
        state = value.state
        code = state if state != "confirmed" and value.code == "ok" else value.code
        if not call._sent and state not in ("confirmed", "partial"):
            raise Conflict(code, retryable=False)
        row = ops.finish(call.conn, row, state, code, refs=call.refs)
        return _receipt(row, data)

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
                if tool.recover and row["state"] in ("confirmed", "partial"):
                    ctx = Call(conn, self._host, tool, rule, key, monotonic() + 60)
                    try:
                        value = tool.recover(ctx, row["refs"])
                        if value is not None:
                            data = tool.serialize(value)
                            return _receipt(row, data, replayed=True)
                    except Conflict:
                        raise
                    except Exception:
                        return _receipt(row, evidence={"recovery": "unavailable"}, replayed=True)
                if not tool.reconcile or row["state"] not in ("unknown", "partial", "dispatched"):
                    return _receipt(row, replayed=True)

            # No database locks during a provider check. Recheck ownership and state before delivery.
            try:
                value = tool.reconcile(key, rule["device_id"])
                if value is not None:
                    if (not isinstance(value, Verified) or not isinstance(value.data, tool.output)
                            or value.state not in ("confirmed", "failed", "partial", "unknown")):
                        raise ValueError("invalid evidence")
                    data = tool.serialize(value.data)
                proof = {}
            except Exception:
                value, proof = None, {"reconciliation": "unavailable"}
            with self._host.pool.connection() as conn:
                _, current, _ = self._owned(conn, key)
                if value is None or current["state"] != row["state"]:
                    return _receipt(current, evidence=proof, replayed=True)
                updated = ops.finish(conn, current, value.state, value.code, refs=current["refs"])
                return _receipt(updated, data, replayed=True)
        except Conflict as error:
            return _failure(key, error.result)

    def status(self, operation_id):
        return self._lookup(operation_id)

    def cancel(self, operation_id):
        return self._lookup(operation_id, cancel=True)

    def result(self, operation_id):
        return self._lookup(operation_id, result=True)
