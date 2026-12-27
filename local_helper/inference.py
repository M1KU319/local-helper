"""Local inference configuration, wire adaptation and provider-neutral failures."""

from __future__ import annotations

import logging
import tomllib
from copy import copy
from pathlib import Path
from typing import Callable, Literal, Protocol, TypeVar

from pydantic import PositiveInt

from .contracts import Plan, Policy, Reply, Request
from .model_types import (STRING, STRINGS, BadAnswer, ContextLimit, CutOff, Interrupted, ModelChoiceUnreadable,
                          ModelError, ModelUnavailable, Rejected, Silent, TooLong, schema)

T = TypeVar("T")
log = logging.getLogger(__name__)


class Probe(Protocol):
    def ping(self) -> None: ...


def asking(backend: Probe, call: Callable[[], T], tries: int = 1) -> T:
    """后台为一件事问模型（call），没问成的当场再问，一共最多 tries 次。连不上、报错、不收：先发那个极小的请求（ping）。它也不成，是模型断了，
    或者换了参数什么都不收：抛 ModelUnavailable，不算在这一件上。它成了，是这一件的事：不收的再问也一样，马上抛 Rejected；没答完的、回答不能用的再问，
    最后一次还不成，抛 Interrupted、那一次的 BadAnswer。日志里不写模型答的字。"""
    for i in range(1, tries + 1):
        try:
            return call()
        except Rejected:
            backend.ping()
            raise
        except ModelUnavailable as e:
            backend.ping()
            failed: BadAnswer = Interrupted(str(e), e.answer)
        except BadAnswer as e:
            failed = e
        log.warning("问模型第 %d 次没问成（%s），一共问 %d 次", i, type(failed).__name__, tries)
    raise failed


PROFILES = Path(__file__).with_name("profiles")


class Profile(Policy):
    system: str
    cloud_system: str
    task_system: dict[str, str] = {}
    examples: list[str]
    descriptions: dict[str, str]
    planning: str
    review: str
    recovery: str
    context_chars: PositiveInt
    context_limits: dict[str, PositiveInt] = {}
    context_tokens: PositiveInt = 131072
    token_limits: dict[str, PositiveInt] = {}
    guidance: dict[str, str] = {}
    templates: dict[str, str] = {}
    output: Literal["schema", "wrapped"]
    per_item: dict[str, PositiveInt] = {}
    tokens: dict[str, PositiveInt]
    effort: dict[str, str]
    prompt: dict[str, str]

    def budget(self, name: str, schema: dict) -> tuple[int, str]:
        return self.tokens[name] + self.per_item.get(name, 0) * len(schema.get("properties", {})), self.effort[name]


def profile(name: str | None, root: Path = PROFILES) -> Profile:
    def read(path):
        with path.open("rb") as f:
            return tomllib.load(f)
    config = read(root / "default/profile.toml")
    config["templates"] = read(root / "default/templates.toml")
    if name and Path(name).name == name and name not in (".", "..", "default"):
        path = root / name / "profile.toml"
        if path.is_file():
            if (templates := path.with_name("templates.toml")).is_file():
                config["templates"].update(read(templates))
            for key, value in read(path).items():
                config[key] = config[key] | value if isinstance(config.get(key), dict) else value
    p = Profile.model_validate(config)
    required = {"outline", "actions", "errand", "memo", "infer", "search", "expand", "supplement"}
    tasks = {name.partition(":")[0] for name in p.templates}
    if (not required <= p.prompt.keys() or "schedule" not in p.prompt or
            not (required | tasks) <= p.tokens.keys() & p.effort.keys()):
        raise ValueError("incomplete task configuration")
    if len(p.stages) > p.turn_steps or p.stages.count("why") > 1 or p.stages[-1] not in ("answer", "local") or {"answer", "local"}.intersection(p.stages[:-1]):
        raise ValueError("invalid turn stages")
    if set(p.tools) - p.descriptions.keys() or set(p.tools) - config_tools():
        raise ValueError("unknown tool description")
    return p


def config_tools():
    definitions = Plan.model_json_schema()["$defs"].values()
    return {name for d in definitions if (t := d["properties"].get("tool"))
            for name in t.get("enum", [t.get("const")])}


class VisionModel:
    """OpenAI-style transport. No business logic or grants are exposed here."""

    def __init__(self, backend):
        self.backend = backend
        self._bound = False
        self._spec = None

    def for_request(self):
        """Use one capability snapshot for metering and generation, including delayed streams."""
        model = copy(self)
        model._bound = True
        return model

    def output_reserve(self, request: Request) -> int:
        spec = self._spec or getattr(self.backend, "spec", None)
        if self._bound:
            self._spec = spec
        return request.tokens + (spec.thinking(request.effort) if spec else 0)

    def infer(self, request: Request, abort=None) -> Reply:
        content = [*request.media, {"type": "text", "text": request.prompt}]
        options = dict(schema=request.schema, think=request.effort)
        if self._spec is not None:
            options["spec"] = self._spec
        if request.system:
            options["system"] = request.system
        if request.stream:
            usage = {}
            return Reply(self.backend.stream(content, request.tokens, usage, abort, **options), usage)
        value, usage, _ = self.backend.ask(content, request.tokens, abort, **options)
        return Reply(value, usage or {})

    def ping(self):
        self.backend.ping()

    def idle(self):
        status = self.backend.status()
        return not status.busy if self.backend.ready(status) else None
