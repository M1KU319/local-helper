"""手写习惯随填值一次返回条款与适用范围。无权授予许可或解除禁令。"""

from ..model_types import schema
from . import rules

BAN, TELL, DO, NEITHER = "别做", "告诉他", "要做", "都不是"
KINDS = (BAN, TELL, DO, NEITHER)
# Host-registered only. Never offered to the file-filling model or legacy TELL scheduler.
WATCH, DEPENDENCY = "条件任务", "任务依赖"
NONE = dict(kind=NEITHER, on=None, but=None, days=None, about=None, except_days=None, except_about=None)

_TEXT = {"type": ["string", "null"]}
_DAYS = {"type": ["array", "null"], "items": {"type": "integer", "minimum": 0, "maximum": 6}}
SCHEMA = schema(kind={"type": "string", "enum": list(KINDS)}, on=_TEXT, but=_TEXT,
                days=_DAYS, about=_TEXT, except_days=_DAYS, except_about=_TEXT)


def kind_of_watch(watch):
    # The earlier mail-only scheduler must leave a newer dependency untouched.
    return DEPENDENCY if "task_ids" in watch else WATCH


def check(item: dict, line: str) -> tuple[dict, dict | None]:
    """原文只用于核验引文。条件缺少可执行范围时，绝不扩大成全局偏好。"""
    terms, raw = item.get("terms"), item.get("rule")
    if not isinstance(terms, dict) or terms.keys() != NONE.keys() or terms["kind"] not in KINDS:
        raise ValueError("invalid_terms")
    if not isinstance(raw, dict) or raw.keys() != rules.NONE.keys():
        raise ValueError("invalid_rule")
    for key in ("on", "but", "about", "except_about"):
        s = terms[key]
        if s is not None and not (isinstance(s, str) and s.strip() and s in line):
            raise ValueError("invalid_quote")
    keep = {k: terms[k] for k in ("kind", "on", "but")}
    if keep["kind"] == BAN:
        keep["enforcement"] = "recorded"
    if raw == rules.NONE:
        return keep, None
    if keep["kind"] != (BAN if raw.get("kind") in ("hours", "daily") else DO):
        raise ValueError("invalid_rule_kind")
    days, skip = terms["days"], terms["except_days"]
    for xs in (days, skip):
        if xs is not None and not (isinstance(xs, list) and xs and all(type(x) is int and x in rules.ALL for x in xs)
                                    and len(xs) == len(set(xs))):
            raise ValueError("invalid_weekdays")
    if keep["on"] and not (days or terms["about"]) or keep["but"] and not (skip or terms["except_about"]):
        raise ValueError("missing_scope")
    include = frozenset(days) if days else rules.ALL
    if terms["except_about"]:
        excluded = rules.scope(frozenset(skip) if skip else rules.ALL, terms["except_about"])
    else:
        excluded = None
        include -= frozenset(skip or ())
    scope = rules.scope(include, terms["about"], excluded)
    rule = rules.check({**raw, "on": scope or None})
    if rule is None:
        raise ValueError("invalid_rule")
    if keep["kind"] == BAN:
        keep["enforcement"] = "enforced"
    return keep, rule
