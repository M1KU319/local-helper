"""Default local strategy. It only sees the supplied task and an inference port."""
from __future__ import annotations

import json

from .contracts import Conflict, Model, Reply, Request, Task
from .inference import BadAnswer, Profile


class LocalAgent:
    def __init__(self, model: Model, profile: Profile):
        self.model, self.profile = model, profile

    def decide(self, task: Task, abort=None) -> Reply:
        p, name = self.profile, task.name.partition(":")[0]
        parts = [p.guidance.get(name, "")]
        if name in p.prompt:
            parts.append(p.prompt[name])
            if name == "outline":
                parts.append(p.planning)
            if name in ("actions", "memo"):
                parts.append(p.prompt["schedule"])
            if name in ("actions", "errand"):
                names = p.tools if name == "actions" else ["remember"]
                parts.extend(f"{k} — {p.descriptions[k]}" for k in names)
                parts.extend([p.planning, *p.examples, p.review])
            if task.feedback:
                parts.append(p.recovery)
            parts.append(json.dumps({"input": task.context, "attempts": task.feedback}, ensure_ascii=False))
        else:
            parts.append(render(p.templates, task))
        prompt = "\n".join(filter(None, parts))
        limit = p.context_limits.get(name, p.context_chars)
        if len(prompt) > limit:
            raise Conflict("context_limit", size=len(prompt), limit=limit, retryable=False)
        form = task.schema
        if p.output == "wrapped":
            form = dict(form)
            defs = form.pop("$defs", {})
            form = {"type": "object", "properties": {"result": form}, "required": ["result"],
                    "additionalProperties": False, "$defs": defs}
        tokens, effort = p.budget(name, task.schema)
        request = Request(task.name, prompt, form, p.task_system.get(name, p.system), tokens, effort,
                          task.stream, tuple(task.context.get("media", ())))
        answer = self.model.infer(request, abort)
        if p.output == "schema":
            return answer
        if isinstance(answer.value, dict):
            return Reply(_unwrap(answer.value), answer.usage, answer.value if answer.raw is None else answer.raw)
        return Reply((_unwrap(part) for part in answer.value if part), answer.usage)


def _unwrap(value):
    if not isinstance(value, dict) or set(value) != {"result"} or not isinstance(value["result"], dict):
        raise BadAnswer("invalid_wrapper", json.dumps(value, ensure_ascii=False))
    return value["result"]


def render(templates: dict[str, str], task: Task) -> str:
    """Turn task data into prompt text only inside the default strategy."""
    data = dict(task.context)
    if task.name == "answer":
        data["memory"] = "".join(
            f"{title}：\n<<<\n" + "\n".join(f"{mark.format(i)} {x}" for i, x in enumerate(data[key], 1)) + "\n>>>\n"
            for title, mark, key in (("他的提醒清单（程序列的，前面是编号）", "{}.", "reminders"),
                                     ("关于他的事（他自己在电脑上记下的，用得上就用）", "-", "facts"),
                                     ("他的习惯（照着办）", "-", "habits")) if data[key])
        data["ask"] = templates["answer:opened" if data["opened"] else "answer:open"]
        data["note"] = templates["answer:note"].format(note=data["note"]) if data["note"] else templates["answer:none"]
        data["why"] = templates["answer:" + data["opening"]].format(said=data["said"])
        data["span"] = f"检索范围和关键词：{data['span']}。\n" if data["span"] else ""
        if data["opened"]:
            data["materials"] += "\n（打开看的全文）\n" + data["opened"]
    elif task.name == "verify_needs":
        changes = data["changed"]
        data["changed"] = templates["verify_needs:changed"].format(lines="\n".join(changes)) if changes else ""
    elif task.name == "verify_item":
        feedback = data["feedback"]
        data["feedback"] = templates["verify_item:retry"].format(
            answer=json.dumps(feedback["answer"], ensure_ascii=False) if feedback["answer"] is not None else "（不是 JSON）",
            errors="\n".join(f"- {x}" for x in feedback["errors"])) if feedback else ""
    elif task.name == "listing":
        data["data"] = json.dumps(data.pop("selection"), ensure_ascii=False)
    elif task.name == "learn":
        others = [templates["learn:other"].format(**item) for item in data["others"]]
        known = [f"- {x}" for x in data["known"]]
        data["others"] = templates["learn:others"].format(lines="\n".join(others)) if others else ""
        data["known"] = templates["learn:known"].format(lines="\n".join(known)) if known else ""
    return templates[task.name].format_map(data)
