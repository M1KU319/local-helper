"""Bounded, data-only turn orchestration. No database, model or grant is exposed."""
from __future__ import annotations

from copy import deepcopy

from pydantic import ValidationError

from ..contracts import Choice, Plan, Reply, Search, Stage, Task, Workflow
from ..runtime import tool_form


class InvalidStage(Exception):
    """The route was invalid. The trace retains the exact protocol failure."""


def advance(assistant, message, trace, abort, *, actions):
    """Each capability may run once. Reads and transaction retries have separate host limits."""
    if abort:
        abort.check()
    policy = assistant.policy
    completed = [e["decision"]["step"] for e in trace]
    workflow = assistant.workflow
    if workflow is None and isinstance(assistant.agent, Workflow):
        workflow = assistant.agent
    if workflow is None:
        order = [s for s in policy.stages if actions or s != "actions"]
        reply = Reply({"step": order[len(completed)] if len(completed) < len(order) else "local"})
    else:
        capabilities = dict(search=Search.model_json_schema(), why={}, local={}, answer={})
        if actions:
            capabilities["actions"] = tool_form(Choice if policy.read_steps else Plan, policy.tools)
        context = dict(input=message, capabilities=capabilities, completed=completed,
                       limits=dict(reads=policy.read_steps, page_chars=policy.page_chars, retries=policy.retries))
        reply = workflow.route(Task("workflow", deepcopy(context), Stage.model_json_schema(),
                                    tuple(deepcopy(e["result"]) for e in trace)), abort)
    event = {"raw": deepcopy(reply.value if reply.raw is None else reply.raw), "usage": dict(reply.usage)}
    trace.append(event)
    try:
        decision = Stage.model_validate(reply.value)
    except ValidationError:
        event["result"] = {"code": "invalid_schema"}
        raise InvalidStage("工作流返回了无效的步骤。") from None
    event["decision"] = decision.model_dump()
    step = decision.step
    if (step in completed or step == "actions" and not actions or
            decision.use_search and (step != "actions" or "search" not in completed)):
        event["result"] = {"code": "invalid_stage"}
        raise InvalidStage("该步骤已执行或缺少前置资料，已停止。")
    event["result"] = {"step": step, "code": "interrupted"}
    if abort:
        abort.check()
    return decision
