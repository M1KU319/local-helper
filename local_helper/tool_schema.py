"""Shared data contract for tool descriptions and evidence. No dispatcher or data access."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass
from hashlib import sha256
import json
from typing import Any, Literal

from .contracts import Conflict, Contract


def digest(value) -> str:
    try:
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError):
        raise Conflict("invalid_schema", reason="json_required") from None


@dataclass(frozen=True)
class Binding:
    """Stable effect identity from a trusted adapter, including the reviewed version.

    to is the http(s) address the call sends its data to. Without one, no personal data that was read may go along."""
    resource: str
    effect: str
    version: str
    to: str | None = None

    def __post_init__(self):
        if not all(isinstance(k, str) and k.strip() for k in (self.resource, self.effect, self.version)):
            raise Conflict("unbound_effect", retryable=False)

    @property
    def key(self):
        return digest([self.resource, self.effect])

    @property
    def fingerprint(self):
        return digest([self.key, self.version])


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
    execute: Callable[[Any, Contract], Contract | Verified]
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

    def __post_init__(self):
        if (not self.name or not self.description or not self.resource
                or not issubclass(self.params, Contract) or not issubclass(self.output, Contract)
                or (self.effect == "external" and not self.bind)
                or self.scope not in ("read", "write") or self.effect not in ("read", "local", "external")
                or self.effect != "read" and self.scope != "write"):
            raise ValueError(f"invalid tool registration: {self.name}")

    def serialize(self, value):
        """Do not trust preconstructed instances or any extra fields on adapter subclasses."""
        if not isinstance(value, self.output):
            raise Conflict("invalid_output", retryable=False)
        return self.output.model_validate_json(value.model_dump_json(by_alias=True)).model_dump(mode="json", by_alias=True)

    def describe(self):
        return dict(name=self.name, description=self.description, resource=self.resource, effect=self.effect,
                    scope=self.scope, input=self.params.model_json_schema(), output=self.output.model_json_schema(),
                    errors={**COMMON, **self.errors}, evidence=list(self.evidence))
