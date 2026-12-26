"""Run a data-only agent against host-supplied validation and bounded execution."""
from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Callable, Protocol

from pydantic import ValidationError

from .contracts import Agent, Conflict, Contract, Model, Outline, Plan, Policy, Result, Task
from .inference import BadAnswer, Profile, VisionModel, profile


class Health(Protocol):
    def ping(self) -> None: ...
    def idle(self) -> bool | None: ...


@dataclass(frozen=True)
class Assistant:
    agent: Agent
    name: str | None = None
    policy: Policy = field(default_factory=Policy)
    health: Health | None = None

    def ping(self):
        if self.health:
            self.health.ping()

    def idle(self):
        return self.health.idle() if self.health else True

    def read(self, name: str, context: dict, schema: dict, abort=None):
        """Read-only tasks cannot submit actions. Callers check references and security invariants."""
        try:
            reply = self.agent.decide(Task(name, deepcopy(context), deepcopy(schema)), abort)
        except Conflict as e:
            raise BadAnswer(e.result.code) from None
        if not isinstance(reply.value, dict):
            raise BadAnswer("invalid_output")
        return reply.value, {"model": self.name, **reply.usage}

    def stream(self, name, context, schema, usage, abort=None):
        try:
            answer = self.agent.decide(Task(name, deepcopy(context), deepcopy(schema), stream=True), abort)
            parts = [answer.value] if isinstance(answer.value, dict) else answer.value
            last = None
            for part in parts:
                if not isinstance(part, dict):
                    raise BadAnswer("invalid_output")
                last = part
                yield part
            if last is None:
                raise BadAnswer("empty_output")
            usage.update({"model": self.name, **answer.usage})
        except Conflict as e:
            raise BadAnswer(e.result.code) from None

    def run(self, name: str, context: dict, contract: type[Contract], execute: Callable[[Contract], Result],
            trace: list, abort=None, *, refresh: Callable[[Result], tuple[dict, dict]] | None = None) -> Result:
        """Only a known, uncommitted conflict can trigger a new decision. Never resubmit a plan."""
        tools = self.policy.tools if name != "errand" else ["remember"]
        form = tool_form(contract, tools)
        refreshed = False
        for attempt in range(self.policy.retries + 1):
            if abort:
                abort.check()
            if name == "actions" and self.policy.workflow == "outline" and (not attempt or refreshed):
                outline = self.run("outline", context, Outline, lambda p: Result("outlined", p.model_dump()), trace, abort)
                if outline.code != "outlined":
                    return outline
                context = {**context, "outline": outline.evidence}
            started = time.monotonic()
            event = {"task": name, "raw": None, "usage": {}}
            feedback = tuple(e for e in trace if e["task"] == name)
            trace.append(event)
            try:
                task = Task(name, deepcopy(context), deepcopy(form), deepcopy(feedback))
                try:
                    reply = self.agent.decide(task, abort)
                except BadAnswer as e:
                    event["raw"] = e.answer
                    raise Conflict("bad_output", type=type(e).__name__) from None
                raw = reply.value if reply.raw is None else reply.raw
                event.update(raw=deepcopy(raw), usage=dict(reply.usage))
                if reply.raw is not None:
                    event["decision"] = deepcopy(reply.value)
                try:
                    decision = contract.model_validate(reply.value)
                except ValidationError as e:
                    raise Conflict("invalid_schema", fields=[{"path": list(x["loc"]), "error": x["type"]}
                                   for x in e.errors(include_input=False, include_url=False)]) from None
                event["model_ms"] = round((time.monotonic() - started) * 1000, 3)
                result = execute(decision)
            except Conflict as e:
                result = e.result
            except Exception as e:
                event["result"] = {"code": "interrupted", "evidence": {"type": type(e).__name__}}
                raise
            finally:
                event["ms"] = round((time.monotonic() - started) * 1000, 3)
            event["result"] = asdict(result)
            if not result.retryable or attempt == self.policy.retries:
                break
            refreshed = result.code in {"stale", "conflicting_edits"}
            if refreshed:
                if not refresh:
                    break
                context, event["refresh"] = refresh(result)
        return result


def configured(model: Model, name: str | None, settings: Profile | None = None, *, health=None) -> Assistant:
    """Composition point for the built-in strategy with any local inference protocol."""
    from .agent import LocalAgent

    settings = settings or profile_for(name)
    return Assistant(LocalAgent(model, settings), name, settings, health)


profile_for = lru_cache(maxsize=16)(profile)


def local(vision) -> Assistant | None:
    if vision is None:
        return None
    adapter = VisionModel(vision)
    return configured(adapter, vision.model, health=adapter)


def tool_form(contract, allowed):
    form = contract.model_json_schema()
    if contract is Plan:
        choices = form["properties"]["actions"]["items"]["anyOf"]
        kept = []
        for ref in choices:
            name = ref["$ref"].split("/")[-1]
            tool = form["$defs"][name]["properties"]["tool"]
            names = [n for n in allowed if n in tool.get("enum", [tool.get("const")])]
            if not names:
                del form["$defs"][name]
                continue
            if "enum" in tool:
                tool["enum"] = names
            kept.append(ref)
        if kept:
            choices[:] = kept
        else:
            form["properties"]["actions"].update(items={}, maxItems=0)
    return form
