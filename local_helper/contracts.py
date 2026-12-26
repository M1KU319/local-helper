"""Data crossing the planner boundary. Authority is deliberately absent from the wire format."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


HISTORY = 6  # Maximum history covered by the consent check.


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, populate_by_name=False)


class Search(Contract):
    keywords: list[str]
    start: str | None = Field(alias="from")
    end: str | None = Field(alias="to")


class Schedule(Contract):
    at: str
    zone: str
    repeat: str | None
    until: str | None


class Create(Contract):
    tool: Literal["remind"]
    text: str
    schedule: Schedule


class Target(Contract):
    target: str
    version: int


class Move(Target):
    tool: Literal["move"]
    scope: Literal["once", "every"]
    schedule: Schedule


class Change(Target):
    tool: Literal["cancel", "skip", "forget"]


class Rename(Target):
    tool: Literal["rename"]
    text: str


class PrivateValue(Contract):
    value: str
    type: str
    who: str | None = None


class TimePreference(Contract):
    kind: Literal["time", "morning", "afternoon", "evening", "followup"]
    at: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


class Quota(Contract):
    kind: Literal["daily"]
    n: int = Field(ge=0, le=20)


class Window(Contract):
    kind: Literal["hours"]
    start: int = Field(ge=0, le=23)
    end: int = Field(ge=1, le=24)


class Remember(Contract):
    tool: Literal["remember"]
    kind: Literal["fact", "habit", "ban"]
    line: str
    replaces: str | None
    version: int | None
    starts: str | None
    ends: str | None
    rule: TimePreference | Quota | Window | None = None
    section: str | None = None
    values: list[PrivateValue] | None = None
    deny: list[Literal["remind", "move", "rename", "skip", "cancel", "remember", "forget", "followup"]] | None = None


Action = Create | Move | Change | Rename | Remember


class Plan(Contract):
    actions: list[Action]
    question: str | None


class Followup(Contract):
    habit: str | None = None
    segment: int
    what: str
    when: str


class Followups(Contract):
    followups: list[Followup]


class MemoItem(Contract):
    origin: Literal["asked", "heard"]
    segment: int
    text: str
    schedule: Schedule | None


class Memo(Contract):
    reminders: list[MemoItem]


@dataclass(frozen=True)
class Result:
    code: str
    evidence: dict
    retryable: bool = False


class Conflict(Exception):
    def __init__(self, code: str, *, retryable: bool = True, **evidence):
        super().__init__(code)
        self.result = Result(code, evidence, retryable)


class Planner(Protocol):
    def decide(self, task: str, context: dict, contract: type[Contract], feedback: list[dict]) -> tuple[dict, dict]: ...
