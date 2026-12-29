"""What a collector states about its reading, under `observed` in its bookmark entry (docs/collector-contract.md section 6).

Data only: collectors/streams.py loads this on the reading side, coverage.py reports from it. No database, no server module.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from .contracts import Contract

SPANS = 64                                   # ranges and gaps one entry may name. A collector joins the ones that touch

Ms = Annotated[int, Field(ge=-62_104_060_800_000, lt=253_370_764_800_000)]      # the years 2 to 9998, as for a record
Kind = Annotated[str, Field(pattern=r"^[a-z0-9_.\-]{1,100}$")]
Result = Literal["read", "partial", "not_enabled", "no_access", "failed"]


class Span(Contract):
    """Event times, start included, end excluded."""
    from_ms: Ms
    to_ms: Ms

    @model_validator(mode="after")
    def forward(self):
        if self.from_ms >= self.to_ms:
            raise ValueError("a range ends after it starts")
        return self


class Gap(Span):
    state: Literal["pending", "lost"]        # still at the source, or gone from it
    n: int | None = Field(default=None, ge=1)


class Observed(Contract):
    """One stream, one kind. Everything but the last try is optional: what the source cannot tell is left out."""
    kind: Kind
    tried_ms: Ms                             # when the last try ended, successful or not
    result: Result                           # how it ended
    read_ms: Ms | None = None                # when a try last ended with everything read
    ranges: list[Span] | None = Field(default=None, max_length=SPANS)
    gaps: list[Gap] | None = Field(default=None, max_length=SPANS)
    reach_ms: Ms | None = None               # the oldest time the source can still give
    available: int | None = Field(default=None, ge=0)      # how many items the source says it has
    fidelity: Literal["full", "partial"] | None = None     # whether every declared field could be read

    @model_validator(mode="after")
    def coherent(self):
        if self.result == "read" and self.read_ms != self.tried_ms:
            raise ValueError("a try that read everything is the last good one")
        return self


def stated(value: Any) -> Observed | None:
    """The statement under `observed`. None: it breaks the rules, or a collector keeps something of its own under that name."""
    try:
        return Observed.model_validate_json(json.dumps(value))
    except ValidationError:
        return None
