"""Transport-neutral request envelopes and receipts. No registry, credentials or database."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from pydantic import ConfigDict, Field, JsonValue, ValidationError, field_validator

from .contracts import Conflict, Contract


@dataclass(frozen=True)
class Receipt:
    operation_id: str
    state: Literal["running", "waiting", "cancelled", "failed", "dispatched", "unknown", "partial", "confirmed"]
    code: str
    data: dict | None = None
    evidence: dict = field(default_factory=dict)
    retryable: bool = False
    replayed: bool = False


class Describe(Contract):
    name: str = Field(min_length=1, max_length=128)


def check_name(name):
    try:
        Describe(name=name)
    except ValidationError as error:
        failure = rejected({}, error.errors(include_input=False, include_url=False))
        raise Conflict(failure.code, **failure.evidence) from None


class Operation(Contract):
    operation_id: str

    @field_validator("operation_id")
    @classmethod
    def canonical(cls, value):
        return str(UUID(value))


class RequestArgs(Operation, Describe):
    model_config = ConfigDict(allow_inf_nan=False)
    args: dict[str, JsonValue]
    timeout: float = Field(default=60, gt=0, le=1800)


def rejected(body, errors):
    """The envelope failed before reservation. Never echo invalid inputs or exception text."""
    fields = []
    for error in errors:
        loc = list(error["loc"])
        if loc[:1] == ["body"]:
            loc = loc[1:]
        fields.append(dict(path=loc, error=error["type"]))
    invalid = {f["path"][0] for f in fields if f["path"]}
    code = ("invalid_operation_id" if "operation_id" in invalid else
            "invalid_timeout" if "timeout" in invalid else "invalid_schema")
    key = body.get("operation_id") if isinstance(body, dict) else None
    try:
        key = str(UUID(key)) if isinstance(key, str) and code != "invalid_operation_id" else ""
    except ValueError:
        # An unrelated envelope error may have short-circuited ID validation.
        key = ""
    return Receipt(key, "failed", code, evidence=dict(fields=fields, dispatched=False), retryable=True)


def prepare(operation_id, **call) -> RequestArgs | Operation | Receipt:
    """Only a new call may omit its ID. A status/result/cancel request must identify existing work."""
    fields = dict(operation_id=str(uuid4()) if call and operation_id is None else operation_id, **call)
    try:
        return (RequestArgs if call else Operation).model_validate(fields)
    except ValidationError as e:
        return rejected(fields, e.errors(include_input=False, include_url=False))
