"""Run a data-only agent against host-supplied validation and bounded execution."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from functools import lru_cache, partial
from typing import Callable, Protocol

from pydantic import ValidationError

from .contracts import (Agent, Choice, Conflict, Contract, FollowupChoice, Followups, MailQuery, Memo, MemoChoice, Model,
                        Outline, Plan, Policy, Query, Result, Task, Workflow)
from .inference import BadAnswer, ContextLimit, Profile, VisionModel, profile


class Renderer(Protocol):
    def prepare(self, task: Task) -> Callable: ...


class Health(Protocol):
    def ping(self) -> None: ...
    def idle(self) -> bool | None: ...


@dataclass(frozen=True)
class Assistant:
    agent: Agent
    name: str | None = None
    policy: Policy = field(default_factory=Policy)
    health: Health | None = None
    # Trusted composition only. A replacement Agent with decide() receives the
    # supplied data immediately, regardless of its eventual answer or error.
    renderer: Renderer | None = None
    workflow: Workflow | None = None
    guard: Callable[[], None] | None = None

    def ping(self):
        if self.health:
            self.health.ping()

    def idle(self):
        return self.health.idle() if self.health else True

    @contextmanager
    def _response(self, task: Task, abort):
        try:
            dispatch = self._admit(task, abort)
        except Conflict as e:
            if self.agent is self.renderer and e.result.code == "context_limit":
                raise ContextLimit(task.name, e.result.evidence) from None
            raise BadAnswer(e.result.code) from None
        # A failure from decide/infer cannot prove a request was never sent.
        try:
            yield dispatch(abort)
        except ContextLimit:
            raise BadAnswer("dispatch_failed") from None
        except Conflict as e:
            raise BadAnswer(e.result.code) from None

    def read(self, name: str, context: dict, schema: dict, abort=None):
        """Read-only tasks cannot submit actions. Callers check references and security invariants."""
        with self._response(Task(name, deepcopy(context), deepcopy(schema)), abort) as reply:
            if not isinstance(reply.value, dict):
                raise BadAnswer("invalid_output")
            return reply.value, {"model": self.name, **reply.usage}

    def stream(self, name, context, schema, usage, abort=None):
        with self._response(Task(name, deepcopy(context), deepcopy(schema), stream=True), abort) as answer:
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

    def _admit(self, task, abort, before_dispatch=None):
        # Only a trusted renderer may reject an input before dispatch. A
        # replacement Agent sees its input even when decide() later fails.
        dispatch = self.renderer.prepare(task) if self.agent is self.renderer else partial(self.agent.decide, task)
        if abort:
            abort.check()
        # Calls with a narrower host snapshot supply its own turn + source check.
        check = before_dispatch or self.guard
        if check:
            check()
        return dispatch

    def _page(self, request, query, event):
        data, observe = query(request)
        size = len(json.dumps(data, ensure_ascii=False))
        if size > self.policy.page_chars:
            raise Conflict("page_too_large", size=size, limit=self.policy.page_chars,
                           requested=request.limit, narrow=True)

        def deliver():
            observe()
            proof = event["result"]["evidence"]
            proof.update(delivered=True, items=[[x["id"], x["version"]] for x in data["items"] if "version" in x])

        result = Result("read", dict(resource=request.resource, size=size, more=bool(data["next"]), delivered=False))
        return data, deliver, result

    def run(self, name: str, context: dict, contract: type[Contract], execute: Callable[[Contract], Result],
            trace: list, abort=None, *, refresh: Callable[[Result], tuple[dict, dict]] | None = None,
            before_dispatch: Callable[[], None] | None = None,
            query: Callable[[Query | MailQuery], tuple[dict, Callable[[], None]]] | None = None) -> Result:
        """Only a known, uncommitted conflict can trigger a new decision. Never resubmit a plan."""
        tools = self.policy.tools if name != "errand" else ["remember"]
        decision_type = contract
        if query and self.policy.read_steps:
            decision_type = {Plan: Choice, Followups: FollowupChoice, Memo: MemoChoice}.get(contract, contract)
        form = tool_form(decision_type, tools)
        attempt = reads = 0
        refreshed = False
        page = pending = None
        while True:
            if abort:
                abort.check()
            if name == "actions" and self.policy.workflow == "outline" and (not reads and not attempt or refreshed):
                outline = self.run("outline", context, Outline, lambda p: Result("outlined", p.model_dump()),
                                   trace, abort, before_dispatch=before_dispatch)
                if outline.code != "outlined":
                    return outline
                context = {**context, "outline": outline.evidence}
            started = time.monotonic()
            event = {"task": name, "raw": None, "usage": {}}
            feedback = tuple(e for e in trace if e["task"] == name and e["result"]["code"] != "read")
            trace.append(event)
            try:
                view = {**context, "page": page} if page is not None else context
                task = Task(name, deepcopy(view), deepcopy(form), deepcopy(feedback))
                try:
                    dispatch = self._admit(task, abort, before_dispatch)
                    if pending:
                        pending()
                        pending = None
                    reply = dispatch(abort)
                except BadAnswer as e:
                    event["raw"] = e.answer
                    raise Conflict("bad_output", type=type(e).__name__) from None
                raw = reply.value if reply.raw is None else reply.raw
                event.update(raw=deepcopy(raw), usage=dict(reply.usage))
                if reply.raw is not None:
                    event["decision"] = deepcopy(reply.value)
                try:
                    decision = decision_type.model_validate(reply.value)
                except ValidationError as e:
                    raise Conflict("invalid_schema", fields=[{"path": list(x["loc"]), "error": x["type"]}
                                   for x in e.errors(include_input=False, include_url=False)]) from None
                event["model_ms"] = round((time.monotonic() - started) * 1000, 3)
                if abort:
                    abort.check()
                if isinstance(decision, (Choice, FollowupChoice, MemoChoice)) and decision.read:
                    if isinstance(decision, FollowupChoice):
                        mixed = bool(decision.followups)
                    elif isinstance(decision, MemoChoice):
                        mixed = bool(decision.reminders)
                    else:
                        mixed = bool(decision.actions) or decision.question is not None or decision.supplement or decision.answer_ids is not None
                    if mixed:
                        raise Conflict("separate_read_and_write")
                    if reads >= self.policy.read_steps:
                        raise Conflict("read_limit", limit=reads, retryable=False)
                    reads += 1
                    page, pending, result = self._page(decision.read, query, event)
                else:
                    result = execute(decision)
            except Conflict as e:
                result = e.result
                # A page may fit the host cap but exceed a narrower model budget.
                if result.code == "context_limit" and page is not None:
                    result = Result("context_limit", dict(**result.evidence, narrow=True), True)
                    page = pending = None
            except Exception as e:
                event["result"] = {"code": "interrupted", "evidence": {"type": type(e).__name__}}
                raise
            finally:
                event["ms"] = round((time.monotonic() - started) * 1000, 3)
            event["result"] = asdict(result)
            if result.code == "read":
                refreshed = False
                continue
            if not result.retryable or attempt == self.policy.retries:
                break
            attempt += 1
            page = pending = None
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
    agent = LocalAgent(model, settings)
    return Assistant(agent, name, settings, health, renderer=agent)


profile_for = lru_cache(maxsize=16)(profile)


def local(vision) -> Assistant | None:
    if vision is None:
        return None
    adapter = VisionModel(vision)
    return configured(adapter, vision.model, health=adapter)


def tool_form(contract, allowed):
    form = contract.model_json_schema()
    if issubclass(contract, Plan):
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
