"""Stateless time-zone conversion for the caller. No local-helper connection required."""
from typing import Annotated

from pydantic import Field

from ..contracts import Contract
from ..time_values import TIME_ERRORS, instant, zone
from ..tool_schema import Tool

Key = Annotated[str, Field(min_length=1, max_length=512)]


class Convert(Contract):
    at: Key = Field(description="ISO date or timestamp. Give a numeric offset for an ambiguous wall time.")
    zone: Key = Field(description="Input IANA zone when at has no offset.")
    to: Key = Field(description="Destination IANA zone.")


class Instant(Contract):
    local: str
    utc: str


def _convert(call, req):
    moment = instant(req.at, zone(req.zone))
    return Instant(local=moment.astimezone(zone(req.to)).isoformat(), utc=moment.isoformat())


def tools():
    return [
        Tool("time.convert", "Convert an explicit instant between time zones.", Convert, Instant, _convert,
             resource="time", errors=TIME_ERRORS, evidence=("utc", "local")),
    ]
