"""Local inference configuration, wire adaptation and provider-neutral failures."""

from __future__ import annotations

import logging
import tomllib
from copy import copy
from pathlib import Path
from typing import Callable, Literal, Protocol, TypeVar

from pydantic import PositiveInt

from .contracts import Plan, Policy, Reply, Request

T = TypeVar("T")
log = logging.getLogger(__name__)


class Probe(Protocol):
    def ping(self) -> None: ...


class ModelError(Exception):
    """问模型没问成。话里不抄模型答的、服务回的原文：里面可能有屏幕上的字、真名，写进错误列、状态、日志，彻底删除（erase.py）清不到。
    原文在 answer 上，只给 scripts/ 里的评测看（shown）。看状态、ping 的请求里没有他的内容，服务回的照写。"""

    def __init__(self, what: str, answer: str | None = None):
        super().__init__(what)
        self.answer = answer

    def shown(self) -> str:
        """连着原文头上的一段：只给评测打印，话都是编的。"""
        return f"{self}：{self.answer[:300]}" if self.answer else str(self)


class ModelUnavailable(ModelError):
    """连不上、服务出错：后台活过一会儿再试。"""


class Silent(ModelUnavailable):
    """连上了，SILENCE 秒没有动静。"""


class ModelChoiceUnreadable(ModelUnavailable):
    """在用哪个型号读不出来：一个请求都没发。"""


class ContextLimit(ModelError):
    """The trusted renderer could not admit this request. No inference took place."""
    def __init__(self, stage: str, budget: dict):
        super().__init__(f"context_limit ({stage}, not dispatched)")
        self.evidence = {**budget, "stage": stage, "code": "context_limit", "dispatched": False}


class BadAnswer(ModelError):
    """这一次的回答不能用（断在半截，或意思上不对）：记下来，跳过。"""


class CutOff(BadAnswer):
    """写到 max_tokens，断在半截。"""


class Rejected(BadAnswer):
    """模型不收这一个请求（格式不对）。多半是这一个请求的错，再问别的照样能答；服务换了参数、什么都不收，也是这个：拿 ping 分。"""


class TooLong(Rejected):
    """提示加上回答的上限，超过这个型号的上下文。"""


class Interrupted(Rejected):
    """这一个请求没答完（没有动静、断在半截、5xx）；极小的请求却答得成，不是模型断了。"""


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


STRING, STRINGS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，照这个次序写，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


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
