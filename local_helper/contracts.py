"""Data-only boundaries. A decision has no executor, database handle or grant."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from .abort import Abort


HISTORY = 6  # Maximum history covered by the consent check.


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, populate_by_name=False)


Topic = Literal["health", "money", "status", "legal", "belief"]


class Privacy(Contract):
    """A reference into the one supplied source, never a grant or an executable command."""
    source: Literal[1]
    action: Literal["none", "local", "review", "pause"]
    target: Literal["source", "cloud"]
    topics: list[Topic]

    @model_validator(mode="after")
    def coherent(self):
        if (self.action in ("none", "local")) != (self.target == "source"):
            raise ValueError("wrong privacy target")
        if (self.target == "source" and self.topics) or len(self.topics) != len(set(self.topics)):
            raise ValueError("invalid privacy scope")
        return self

    @property
    def private(self) -> bool:
        return self.action != "none"

    @classmethod
    def unresolved(cls):
        return cls(source=1, action="review", target="cloud", topics=[])


class Search(Contract):
    keywords: list[str]
    start: str | None = Field(alias="from")
    end: str | None = Field(alias="to")


class Schedule(Contract):
    at: str
    zone: str
    repeat: str | None
    until: str | None
    first_at: str | None = None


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


ValueType = Literal["人物", "地点", "地址", "机构", "公司", "证件", "电话", "银行卡", "日期", "号码"]


class PrivateValue(Contract):
    """用于脱敏的原文片段。value 必须出现在 line 中。只有人物可标注同句中的称呼 who。"""
    value: str = Field(min_length=1)
    type: ValueType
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


DeniedTool = Literal["remind", "move", "rename", "skip", "cancel", "remember", "forget", "followup"]
Enforcement = Literal["enforced", "clarify", "recorded"]


class MailWatch(Contract):
    """One reply thread on an already authorized collector. Notification is local only."""
    source: str = Field(min_length=1)
    device: str = Field(min_length=1)
    sender: str = Field(min_length=1)
    reply_to: str = Field(min_length=1)
    every_minutes: int = Field(ge=30, multiple_of=30)
    once: bool
    paused: bool
    notice: str = Field(min_length=1)


class TaskWatch(Contract):
    """An inbox reminder after all or any named tasks complete, using local calendar days."""
    task_ids: list[str] = Field(min_length=1)
    match: Literal["all", "any"]
    delay_days: int = Field(ge=0)
    zone: str
    paused: bool
    notice: str = Field(min_length=1)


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
    values: list[PrivateValue] | None = Field(default=None, description="脱敏片段。省略或 null 为待核验，空列表表示未提供需替换的片段。")
    deny: list[DeniedTool] | None = None
    enforcement: Enforcement | None = None
    watch: MailWatch | TaskWatch | None = None


Action = Create | Move | Change | Rename | Remember


class Plan(Contract):
    actions: list[Action]
    question: str | None = Field(description="仅在缺少执行所需信息时向用户追问。无需补充填 null。普通回答和摘要交给回答步骤，执行回执由宿主生成。")
    supplement: bool = Field(default=False, description="有执行回执且另需普通答复时为 true。普通问答与摘要使用空 actions、空 question，由回答步骤生成。")


class Supplement(Contract):
    """Publish the separate answer candidate or omit it. No tools or generated receipt fields."""
    publish: bool


class Query(Contract):
    """Selection supplied by an Agent. Time bounds concern the requested order, in UTC ms."""
    resource: Literal["reminders", "memory", "history"]
    ids: list[str] | None = Field(default=None, max_length=100)
    status: Literal["active", "inactive", "all"] = "active"
    versions: bool = False
    contains: str | None = Field(default=None, max_length=1024)
    order: Literal["created", "modified", "due"] = "modified"
    direction: Literal["asc", "desc"] = "desc"
    after_ms: int | None = None
    before_ms: int | None = None
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=60)


class MailSources(Contract):
    """列出已授权的本机邮件来源和采集设备。续页只使用本轮同一查询交付的 next。"""
    resource: Literal["mail_sources"]
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=60)


class MailThreads(Contract):
    """在 mail_sources 返回的一对来源与设备下查询信头。续页使用同一查询的 next。"""
    resource: Literal["mail_threads"]
    source: str = Field(min_length=1, description="mail_sources 返回的 source")
    device: str = Field(min_length=1, description="同一行的 device")
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=60)


MailQuery = MailSources | MailThreads


class Choice(Plan):
    """A read or a final decision, never both in a single step."""
    read: Query | MailQuery | None = None
    answer_ids: list[str] | None = Field(default=None, max_length=100)


class Followup(Contract):
    habit: str | None = None
    segment: int
    what: str
    when: str


class Followups(Contract):
    followups: list[Followup]


class FollowupQuery(Query):
    """Only current, shareable pending reminders and habits in the follow-up inventory."""
    resource: Literal["reminders", "memory"]
    status: Literal["active"] = "active"
    versions: Literal[False] = False


class FollowupChoice(Followups):
    read: FollowupQuery | None = None


class MemoItem(Contract):
    origin: Literal["asked", "heard"]
    segment: int
    text: str
    schedule: Schedule | None


class Memo(Contract):
    reminders: list[MemoItem]


class MemoQuery(FollowupQuery):
    resource: Literal["memory"]


class MemoChoice(Memo):
    read: MemoQuery | None = None


@dataclass(frozen=True)
class Result:
    code: str
    evidence: dict
    retryable: bool = False


class Conflict(Exception):
    def __init__(self, code: str, *, retryable: bool = True, **evidence):
        super().__init__(code)
        self.result = Result(code, evidence, retryable)


class Alternatives(Contract):
    words: list[str]


class Outline(Contract):
    steps: list[str]
    checks: list[str]


Step = Literal["search", "why", "actions", "answer", "local"]


class Stage(Contract):
    step: Step
    use_search: bool = False


class Policy(Contract):
    """What to offer, never what is authorized. The kernel applies its own upper bounds."""
    version: PositiveInt = 1
    tools: list[str] = ["remind", "move", "rename", "skip", "cancel", "remember", "forget"]
    workflow: Literal["direct", "outline"] = "direct"
    stages: list[Step] = Field(default=["actions", "search", "why", "answer"], min_length=1, max_length=32)
    turn_steps: int = Field(default=8, ge=1, le=32)
    turn_timeout: int = Field(default=600, ge=1, le=1800)
    auto_followup: bool = True
    retries: int = Field(default=1, ge=0, le=5)
    history: int = Field(default=HISTORY, ge=0)
    memory: Literal["active", "habits", "none"] = "active"
    context_mode: Literal["adaptive", "catalog", "full"] = "adaptive"
    initial_chars: PositiveInt = 12000
    read_steps: int = Field(default=12, ge=0, le=64)
    page_chars: PositiveInt = 24000
    expand_queries: bool = False
    aliases: bool = False
    why_candidates: PositiveInt = 24


@dataclass(frozen=True)
class Task:
    name: str
    context: dict
    schema: dict
    feedback: tuple[dict, ...] = ()
    stream: bool = False


@dataclass(frozen=True)
class Request:
    """Provider-neutral inference, including one-shot and incremental structured outputs."""
    task: str
    prompt: str
    schema: dict
    system: str
    tokens: int
    effort: str
    stream: bool
    media: tuple[dict, ...] = ()


@dataclass(frozen=True)
class Reply:
    value: dict | Iterator[dict]
    usage: dict = field(default_factory=dict)
    # Set when the model's original output differs from the proposed decision.
    raw: object | None = None


class Agent(Protocol):
    def decide(self, task: Task, abort: Abort | None = None) -> Reply: ...


@runtime_checkable
class Workflow(Protocol):
    """Chooses the next step from data. A route never receives host callbacks."""
    def route(self, task: Task, abort: Abort | None = None) -> Reply: ...


class ExternalModel(Protocol):
    """Separate channel for already authorized, masked, text-only traffic."""
    model: str

    def stream(self, messages: list[dict], usage: dict, state: dict, abort: Abort | None = None) -> Iterator[str]: ...


class Model(Protocol):
    def infer(self, request: Request, abort: Abort | None = None) -> Reply: ...
