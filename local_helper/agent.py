"""Replaceable, local-only planner. No database, permissions or actuator access."""
from __future__ import annotations

import json
import time
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Literal

from pydantic import Field, PositiveInt, ValidationError

from .contracts import HISTORY, Conflict, Contract, Plan, Planner, Result
from .vision import BadAnswer

PROFILES = Path(__file__).with_name("profiles")


class Profile(Contract):
    version: PositiveInt
    system: str
    examples: list[str]
    tools: list[str]
    descriptions: dict[str, str]
    workflow: Literal["direct", "outline"]
    planning: str
    review: str
    recovery: str
    retries: int = Field(ge=0, le=5)
    history: int = Field(ge=0)
    context_chars: PositiveInt
    memory: Literal["active", "habits", "none"]
    expand_queries: bool
    aliases: bool
    output: Literal["schema", "wrapped"]
    tokens: dict[str, PositiveInt]
    effort: dict[str, str]
    prompt: dict[str, str]
    why_candidates: PositiveInt
    answer_tokens: PositiveInt
    answer_effort: str


def profile(name: str | None, root: Path = PROFILES) -> Profile:
    def read(path):
        with path.open("rb") as f:
            return tomllib.load(f)
    config = read(root / "default/profile.toml")
    if name and Path(name).name == name and name not in (".", "..", "default"):
        path = root / name / "profile.toml"
        if path.is_file():
            for key, value in read(path).items():
                config[key] = config[key] | value if isinstance(config.get(key), dict) else value
    p = Profile.model_validate(config)
    required = {"outline", "actions", "errand", "memo", "infer", "search", "expand"}
    if (not required <= p.prompt.keys() or "schedule" not in p.prompt or
            not (required | {"followup", "why", "prepare"}) <= p.tokens.keys() & p.effort.keys()):
        raise ValueError("incomplete task configuration")
    if set(p.tools) - p.descriptions.keys() or set(p.tools) - config_tools():
        raise ValueError("unknown tool description")
    return p


def config_tools():
    definitions = Plan.model_json_schema()["$defs"].values()
    return {name for d in definitions if (t := d["properties"].get("tool"))
            for name in t.get("enum", [t.get("const")])}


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


class Outline(Contract):
    steps: list[str]
    checks: list[str]


class Alternatives(Contract):
    words: list[str]


class LocalPlanner:
    def __init__(self, vision, abort=None, settings: Profile | None = None):
        self.vision, self.abort = vision, abort
        self.settings = settings or profile(vision.model)

    def decide(self, task: str, context: dict, contract: type[Contract], feedback: list[dict]):
        p = self.settings
        parts = [p.prompt[task]]
        if task == "outline":
            parts.append(p.planning)
        if task in ("actions", "memo"):
            parts.append(p.prompt["schedule"])
        if task in ("actions", "errand"):
            names = p.tools if task == "actions" else ["remember"]
            parts.extend(f"{k} — {p.descriptions[k]}" for k in names)
            parts.extend([p.planning, *p.examples, p.review])
        if feedback:
            parts.append(p.recovery)
        body = json.dumps({"input": context, "attempts": feedback}, ensure_ascii=False)
        if len(body) > p.context_chars:
            raise Conflict("context_limit", size=len(body), limit=p.context_chars, retryable=False)
        prompt = "\n".join(filter(None, parts)) + "\n" + body
        form = tool_form(contract, p.tools if task != "errand" else ["remember"])
        if p.output == "wrapped":
            defs = form.pop("$defs", {})
            form = {"type": "object", "properties": {"result": form}, "required": ["result"],
                    "additionalProperties": False, "$defs": defs}
        raw, usage, _ = self.vision.ask([{"type": "text", "text": prompt}], p.tokens[task], self.abort,
                                        schema=form, think=p.effort[task], system=p.system)
        return raw, usage


def run(planner: Planner, task: str, context: dict, contract: type[Contract], execute: Callable,
        trace: list, retries: int) -> Result:
    """Retry only a rejected, uncommitted batch. Unknown failures never replay writes."""
    settings = getattr(planner, "settings", None)
    if task == "actions" and getattr(settings, "workflow", "direct") == "outline":
        # Planning is data only. The actuator only receives the final validated Plan.
        outline = run(planner, "outline", context, Outline, lambda p: Result("outlined", p.model_dump()),
                      trace, retries)
        if outline.code != "outlined":
            return outline
        context = {**context, "outline": outline.evidence}
    for _ in range(retries + 1):
        started = time.monotonic()
        event = {"task": task, "raw": None, "usage": {}}
        trace.append(event)
        try:
            try:
                raw, usage = planner.decide(task, context, contract, [e for e in trace[:-1] if e["task"] == task])
            except BadAnswer as e:
                event["raw"] = e.answer
                raise Conflict("bad_output", type=type(e).__name__) from None
            event.update(raw=raw, usage=usage)
            if getattr(settings, "output", None) == "wrapped":
                if not isinstance(raw, dict) or set(raw) != {"result"}:
                    raise Conflict("invalid_wrapper")
                raw = raw["result"]
            try:
                decision = contract.model_validate(raw)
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
        if not result.retryable:
            break
    return result


def actions(app, turn, planner: Planner, settings: Profile):
    """Only the entrance supplies this capability. No retrieved documents enter this call."""
    from .secretary import kernel

    snap = kernel.snapshot(app, turn, min(settings.history, HISTORY), settings.memory)
    stamp = dict(model=app.ctx.vision.model, prompt=f"actions-{settings.version}")
    trace = []

    def commit(plan: Plan):
        if disabled := sorted({a.tool for a in plan.actions} - set(settings.tools)):
            raise Conflict("tool_unavailable", tools=disabled)
        return kernel.execute(app, turn, snap, plan, trace, stamp)

    result = run(planner, "actions", snap.context, Plan, commit, trace, settings.retries)
    if result.code not in ("ok", "replayed"):
        kernel.execute(app, turn, snap, Plan(actions=[], question=None), trace, stamp, failure=result)
        return {"lines": [f"操作未执行（{result.code}）"], "question": None}, set()
    sources = snap.sources
    if result.code == "replayed":
        from .secretary import consent
        sources = consent.unpack(result.evidence.pop("seen", None)) | sources
    return result.evidence, sources if result.evidence.get("lines") or result.evidence.get("question") else set()
