"""Signed message protocol. Offsets count Unicode code points, not UTF-8 bytes.

Only the entrance supplies scope. No operation can interpret a selection of
material, previous answers or tool output as a grant. No duplicate text in storage.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, get_args
from uuid import UUID

from pydantic import Field, field_validator

from ..contracts import Conflict, Contract, DeniedTool, Topic


class Span(Contract):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    kind: Literal["web", "paste", "document", "tool"]


class Scope(Contract):
    tools: list[DeniedTool]
    capabilities: list[str] = []  # Can only narrow an existing host delegation.
    receipts: list[str] = Field(default_factory=list, max_length=12)
    targets: list[str] | None = None
    spans: list[Span] = []
    local_only: bool = False
    suspend: list[Topic] = []  # Signed, restrictive only. Never accepted on an Agent action.

    @field_validator("receipts")
    @classmethod
    def valid_handles(cls, keys):
        if len(set(keys)) != len(keys) or any(str(UUID(k)) != k for k in keys):
            raise ValueError("invalid receipt reference")
        return keys


@dataclass(frozen=True)
class Message:
    user: str
    references: list[dict]
    scope: Scope | None

    @property
    def permissions(self):
        # Existing clients delegate reversible local operations. With embedded
        # data only additive local reminders and facts are implicit.
        if self.scope is None:
            tools = ["remind", "remember"] if self.references else list(get_args(DeniedTool))
        else:
            tools = list(self.scope.tools)
        targets = self.scope.targets if self.scope else None
        if self.references and targets is None:
            targets = []
        return dict(tools=tools if self.user.strip() else [], targets=targets,
                    new_facts_only=bool(self.references and self.scope is None),
                    local_only=bool(self.references or self.scope and (self.scope.local_only or self.scope.suspend)))

    def view(self, source: str, *, current=False) -> dict:
        result = dict(user=self.user, source=source)
        if self.references:
            result["references"] = self.references
        if current:
            result["permissions"] = self.permissions
        return result

    def is_copy(self, value: str) -> bool:
        """Evidence for erasing independent copies. No permission or intent is derived here."""
        return not self.references and self.user == value

    def stamp(self, record: dict):
        """Carry only boundaries into the existing turn. Never duplicate reference text."""
        if self.permissions["local_only"]:
            record["stay"] = "past"
        if self.scope and self.scope.suspend:
            record["suspended"] = list(dict.fromkeys(self.scope.suspend))
        if self.scope and self.scope.spans:
            record["material_spans"] = [s.model_dump() for s in self.scope.spans]

    def prompt(self):
        if not self.references:
            return self.user
        return json.dumps(dict(instruction=self.user, references=self.references), ensure_ascii=False)

    def require(self, tool: str, target: str | None = None, *, kind: str | None = None):
        if not self.user.strip():
            raise Conflict("no_instruction", retryable=False)
        policy = self.permissions
        restricted = tool == "remember" and policy["new_facts_only"] and kind != "fact"
        outside = target is not None and policy["targets"] is not None and target not in policy["targets"]
        if tool not in policy["tools"] or restricted or outside:
            raise Conflict("scope_denied", retryable=False, tool=tool, target=target)


def read(text: str, scope: dict | None = None) -> Message:
    """Partition explicit data ranges, Markdown block quotes and fenced blocks.

    Strip no characters from data. The signed spans take precedence and cannot
    open or close a fence outside their own bounds.
    """
    limits = Scope.model_validate(scope) if scope is not None else None
    roles = [None] * len(text)
    cursor = 0
    for span in limits.spans if limits else ():
        if not cursor <= span.start < span.end <= len(text):
            raise ValueError("invalid material range")
        roles[span.start:span.end] = [span.kind] * (span.end - span.start)
        cursor = span.end
    fence, offset = None, 0
    for line in text.splitlines(keepends=True):
        end = offset + len(line)
        visible = "".join(c if not role else " " for c, role in zip(line, roles[offset:end])).strip()
        role = None
        if fence:
            role = "code"
            if visible.startswith(fence) and not visible.strip(fence[0]):
                fence = None
        elif visible.startswith(("```", "~~~")):
            role = "code"
            fence = visible[:len(visible) - len(visible.lstrip(visible[0]))]
        elif visible.startswith(">"):
            role = "quote"
        if role:
            roles[offset:end] = [x or role for x in roles[offset:end]]
        offset = end
    user, refs = [], []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and roles[end] == roles[start]:
            end += 1
        if roles[start]:
            refs.append(dict(kind=roles[start], start=start, end=end, text=text[start:end]))
        else:
            user.append(text[start:end])
        start = end
    return Message("\n".join(user), refs, limits)


def prior(turn: dict) -> Message:
    return read(turn["question"], {"tools": [], "spans": turn.get("material_spans", [])})


def stored(payload: dict) -> Message:
    return read(payload["text"], payload.get("scope"))
