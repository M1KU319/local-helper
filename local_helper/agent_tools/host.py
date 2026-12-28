"""Trusted host for Agent calls that carry a device grant or may use personal observations.

This is not the data service. Only the authorization journal is shared. Independent
providers with their own credentials can be used directly by Runner without this host.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from psycopg.errors import QueryCanceled, UniqueViolation

from .. import operations as ops
from ..contracts import Conflict
from ..operation_log import Grants, Journal, Lease, _receipt
from ..tool_protocol import Receipt, prepare
from ..tool_schema import Binding, Verified


@dataclass(frozen=True, slots=True)
class Permission:
    """Narrow capabilities for a trusted host adapter. No settings, SQL connection or token."""
    device_id: str
    operation_id: str
    revision: int
    targets: frozenset[str] | None
    check: Callable
    remaining: Callable
    require: Callable
    protect: Callable
    preflight: Callable
    outbound: Callable
    dispatch: Callable
    record: Callable


class _Dispatch(Lease):
    def __init__(self, conn, host, claim):
        super().__init__(conn, host, claim)
        self._guard, self._params = host.guard, claim.params
        self._observe = host.observe
        self._sent = False

    def permission(self):
        return Permission(self.device_id, self.operation_id, self.revision,
                          None if self.targets is None else frozenset(self.targets),
                          self.check, self.remaining, self.require, self.protect,
                          self.preflight, self.outbound, self.dispatch, self._record)

    def _record(self, evidence):
        if self._observe:
            self._observe(self.conn, self.operation_id, self._tool.name, evidence)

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


    def record(self, value):
        if self._tool.effect == "external" and not self._sent:
            raise Conflict("not_dispatched", retryable=False)
        if not isinstance(value, Verified):
            value = Verified(value, "unknown", "unverified") if self._sent else Verified(value)
        if value.state not in ("confirmed", "partial", "unknown", "dispatched", "failed"):
            raise Conflict("invalid_output", retryable=False)
        data = self._tool.serialize(value.data)
        code = value.state if value.state != "confirmed" and value.code == "ok" else value.code
        if not self._sent and value.state not in ("confirmed", "partial"):
            raise Conflict(code, retryable=False)
        return self.finish(value.state, code, data=data)


class Host(Grants):
    def __init__(self, pool, tools, *, guard=None, gate=None, context=(), observe=None):
        entries = tuple(tools)
        if any(t.connection or t.recover for t in entries):
            raise ValueError("A provider cannot bind the local database")
        super().__init__(pool, entries, gate, context)
        self.guard, self.observe = guard, observe

    def client(self, token: str):
        return Client(self, ops.owner(token))


class Client(Journal):
    def call(self, name, args, operation_id=None, timeout=60):
        claim = self.start(name, args, operation_id, timeout)
        if isinstance(claim, Receipt):
            return claim
        lease = None
        try:
            with self._host.pool.connection() as conn:
                lease = _Dispatch(conn, self._host, claim)
                lease.check()
                value = claim.tool.execute(lease.permission(), claim.params)
                receipt = lease.record(value)
            return receipt
        except Conflict as problem:
            error = problem
        except (TimeoutError, QueryCanceled):
            error = Conflict("timeout", retryable=False)
        except Exception:
            # SDK exceptions may include private content or credentials.
            error = Conflict("adapter_failed", retryable=False)
        return self._interrupted(claim.key, error.result, lease)

    def _reconcile(self, key, rule, row, tool):
        if not tool.reconcile or row["state"] not in ("unknown", "partial", "dispatched"):
            return _receipt(row, replayed=True)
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


class Paired:
    """Two independent clients on a single device grant. Only the Agent resolves the names."""

    def __init__(self, local, provider):
        self.local, self.provider = local, provider
        self._owner, self._context = local._owner, local._host.context
        if (provider._owner != self._owner or provider._host.context != self._context
                or provider._host.pool is not local._host.pool
                or local._host.tools.keys() & provider._host.tools.keys()):
            raise ValueError("providers must share the principal and have disjoint names")

    def list_tools(self):
        return self.local.list_tools() + self.provider.list_tools()

    def _channel(self, name):
        return self.local if isinstance(name, str) and name in self.local._host.tools else self.provider

    def describe_tool(self, name):
        return self._channel(name).describe_tool(name)

    def call(self, name, args, operation_id=None, timeout=60):
        return self._channel(name).call(name, args, operation_id, timeout)

    def _lookup(self, key, action):
        req = prepare(key)
        if isinstance(req, Receipt):
            return req
        try:
            with self.local._host.pool.connection() as conn:
                row = ops.find(conn, self._owner, req.operation_id)
                if tuple(row["context_refs"]) != self._context:
                    raise Conflict("not_found", retryable=False)
            return getattr(self._channel(row["tool"]), action)(req.operation_id)
        except Conflict as exc:
            return Receipt(req.operation_id, "failed", exc.result.code)

    def result(self, key):
        return self._lookup(key, "result")

    def cancel(self, key):
        return self._lookup(key, "cancel")

    def status(self, key):
        return self._lookup(key, "status")
