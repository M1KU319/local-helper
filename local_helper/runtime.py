"""One guarded request, shared by interactive tools and background model tasks."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache, partial
from typing import Callable, Protocol

from .contracts import Agent, Conflict, Model, Policy, Task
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


def configured(model: Model, name: str | None, settings: Profile | None = None, *, health=None) -> Assistant:
    """Composition point for the built-in strategy with any local inference protocol."""
    from .rendering import Renderer as PromptRenderer

    settings = settings or profile_for(name)
    agent = PromptRenderer(model, settings)
    return Assistant(agent, name, settings, health, renderer=agent)


profile_for = lru_cache(maxsize=16)(profile)


def local(vision) -> Assistant | None:
    if vision is None:
        return None
    adapter = VisionModel(vision)
    return configured(adapter, vision.model, health=adapter)
