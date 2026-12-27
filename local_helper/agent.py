"""Model-facing decisions. No credentials, resources or application handles enter a Task."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import json
from time import monotonic
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from .contracts import Conflict, Contract, Result, Task
from .model_types import BadAnswer


class Decision(Contract):
    """Choose a capability from this turn, inspect one, or address the user."""
    action: Literal["call", "describe", "question", "answer", "finish", "cancel"]
    name: str | None = Field(default=None, min_length=1, max_length=128)
    args: dict | None = None
    text: str | None = Field(default=None, min_length=1)
    answer_ids: list[str] | None = Field(default=None, max_length=100)
    clarification: str | None = Field(default=None, min_length=1)
    local_only: bool = False

    @model_validator(mode="after")
    def fields_for_action(self):
        if (self.action in ("call", "describe")) != (self.name is not None):
            raise ValueError("name is required only for tool requests")
        if (self.action == "call") != (self.args is not None):
            raise ValueError("only a call has arguments")
        if self.action == "question" and self.text is None:
            raise ValueError("missing question")
        if self.action not in ("question", "answer") and self.text is not None:
            raise ValueError("only answers and questions can carry text")
        if self.action != "answer" and self.clarification is not None:
            raise ValueError("clarification requires an answer")
        if self.action not in ("answer", "call") and self.answer_ids is not None:
            raise ValueError("unexpected selection")
        if any(x is not None and not x.strip() for x in (self.text, self.clarification)):
            raise ValueError("empty text")
        return self


def validate(contract, value):
    try:
        return contract.model_validate(value)
    except ValidationError as error:
        raise Conflict("invalid_schema", fields=[dict(path=list(e["loc"]), error=e["type"])
                       for e in error.errors(include_url=False, include_input=False)]) from None


def propose(assistant, name, context, contract, trace, abort=None, *, admit=None, feedback=(), form=None):
    """One metered dispatch. Only the trusted host can acknowledge delivery."""
    event = dict(task=name, raw=None, usage={})
    started = monotonic()
    task = Task(name, deepcopy(context), deepcopy(form or contract.model_json_schema()), tuple(deepcopy(feedback)))
    trace.append(event)
    try:
        dispatch = assistant._admit(task, abort, admit)
        reply = dispatch(abort)
        event.update(raw=deepcopy(reply.value if reply.raw is None else reply.raw), usage=dict(reply.usage))
        if reply.raw is not None:
            event["decision"] = deepcopy(reply.value)
        if abort:
            abort.check()
        return validate(contract, reply.value)
    except BadAnswer as error:
        event["raw"] = error.answer
        raise Conflict("bad_output", type=type(error).__name__) from None
    except Conflict:
        raise
    except Exception as error:
        event["result"] = dict(code="interrupted", evidence=dict(type=type(error).__name__))
        raise
    finally:
        event["ms"] = event["model_ms"] = round((monotonic() - started) * 1000, 3)


class Decisions:
    """Default Runner callback. A caller may replace the whole callback, including context selection."""
    def __init__(self, assistant, context, *, abort=None, admit=None, trace=None):
        self.assistant = assistant
        self.context, self.abort, self.admit = context, abort, admit
        self.trace = [] if trace is None else trace
        self.last = None

    def __call__(self, view):
        if callable(self.context):
            data = self.context(view)
        else:
            data = dict(self.context, steps=view["history"], tools=[t["name"] for t in view["tools"]])
            if view.get("reply") is not None:
                data["description"] = view["reply"]
            if view.get("pending"):
                data["pending"] = view["pending"]
        feedback = []
        for event in reversed(self.trace):
            if not (event.get("result") or {}).get("retryable"):
                break
            feedback.insert(0, event)
        self.last = propose(self.assistant, "decide", data, Decision, self.trace, self.abort,
                            admit=self.admit, feedback=feedback)
        return self.last.model_dump(exclude_none=True)


def page(request, data, observe, limit, event):
    """A fetch alone never makes a version eligible for edits."""
    size = len(json.dumps(data, ensure_ascii=False))
    if size > limit:
        raise Conflict("page_too_large", size=size, limit=limit, requested=request.limit, narrow=True)

    def deliver():
        observe()
        event["result"]["evidence"].update(delivered=True, items=[
            [x["id"], x["version"]] for x in data["items"] if "version" in x])

    return deliver, Result("read", dict(resource=request.resource, size=size, more=bool(data["next"]), delivered=False))


def structured(assistant, name, context, contract, execute, trace, abort=None, *,
               before_dispatch=None, query=None, form=None):
    """A constrained extraction job has one typed output and, optionally, a read-only page capability.

    All model calls use the same dispatch and delivery boundary. Only explicit, uncommitted
    validation failures can be retried. Never retry exceptions from an execution callback.
    """
    policy = assistant.policy
    pending = current = None
    failures = reads = 0

    def admit():
        nonlocal pending
        if before_dispatch:
            before_dispatch()
        elif assistant.guard:
            assistant.guard()
        if pending:
            pending()
            pending = None

    while True:
        feedback = [e for e in trace if e["task"] == name and e["result"]["code"] != "read"]
        try:
            value = propose(assistant, name, context if current is None else dict(context, page=current),
                            contract, trace, abort, admit=admit, feedback=feedback, form=form)
            if query and (req := value.read):
                if any(v for k, v in value if k != "read"):
                    raise Conflict("separate_read_and_write")
                if reads >= policy.read_steps:
                    raise Conflict("read_limit", retryable=False, limit=reads)
                reads += 1
                current, observe = query(req)
                pending, result = page(req, current, observe, policy.page_chars, trace[-1])
                trace[-1]["result"] = asdict(result)
                continue
            result = execute(value)
        except Conflict as problem:
            result = problem.result
            if pending and result.code == "context_limit":
                result = Result("context_limit", dict(**result.evidence, narrow=True), True)
        except Exception as problem:
            trace[-1]["result"] = dict(code="interrupted", evidence=dict(type=type(problem).__name__))
            raise
        trace[-1]["result"] = asdict(result)
        if not result.retryable or failures >= policy.retries:
            return result
        failures += 1
        pending = current = None
