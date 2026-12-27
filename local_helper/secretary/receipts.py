"""User-facing consequences of structured denial and commit evidence."""

from datetime import datetime
from typing import Literal

from ..contracts import Move, Target

TOOLS = {"followup": "跟进", "rename": "改名", "skip": "跳过本次", "cancel": "取消提醒", "remind": "创建提醒",
         "move": "改期", "remember": "记录记忆", "forget": "移除记忆"}
STATUS = {"executed": "已执行", "unchanged": "无变化", "not_executed": "未执行", "needs_authorization": "待授权",
          "needs_input": "待补充", "conflict": "冲突", "unknown": "结果未知"}

REASONS = {
    "conflicting_edits": "对同一提醒的修改有冲突，无法同时满足，也没有指定优先顺序。",
    "duplicate_action": "本轮中有重复操作。",
    "duplicate_target": "同一对象不能在本批重复修改。",
    "stale": "目标已在别处修改，请核对当前版本。",
    "invalid_version": "计划使用的版本与当前版本不一致。",
    "inactive": "目标已不在使用。",
    "not_found": "没有读到指定的当前记录。",
    "forbidden": "受已生效的禁令限制。",
    "protected_memory": "受保护的记忆需要通过记忆管理操作。",
    "scope_denied": "本次授权不包括这项操作或目标。",
    "no_instruction": "只有参考资料，缺少用户指令。",
    "tool_unavailable": "这次需要的工具没有全部启用。",
    "invalid_series": "系列改期需要重复提醒和新的重复规则。",
    "occurrence_exists": "目标时间已有这条提醒的另一次安排。",
    "invalid_first": "首次例外需为可明确表示的整秒时间，且在下一次常规响铃之前。",
    "first_without_recurrence": "首次例外需要重复规则。",
    "invalid_until": "截止时间与计划的响铃时间不一致。",
    "nonexistent_time": "指定时区不存在这个当地时间。",
    "ambiguous_time": "当地时间有两种可能，请补充时区偏移。",
    "invalid_schema": "操作参数不完整或格式不正确。",
    "invalid_private_value": "脱敏标注与原文不一致或重复，未提交。",
    "conflicting_mask": "指定的脱敏标注与现有标注冲突，未提交。",
    "mask_review_required": "原有脱敏标注尚待核验，请在记忆管理中处理。",
    "context_limit": "本轮资料超出可处理的范围。",
    "read_limit": "本轮读取次数已达上限。",
    "verification_failed": "未能核对写入记录，已回滚。",
    "mail_unauthorized": "尚未获得持续读取该邮箱的授权。",
    "mail_unavailable": "邮件来源或指定会话不可用。",
    "missing_mail_source": "请先核对允许读取的邮箱和对应会话。",
    "invalid_watch": "需要核对触发对象、对应会话和通知条件。",
    "dependency_cycle": "这些任务会互相等待，请核对依赖关系。",
    "invalid_dependency": "需要核对依赖任务、完成条件和时区。",
    "dependency_cancelled": "依赖任务已取消。",
    "unauthorized_watch": "该设备没有修改这项通知的授权。",
}


def registered(mid, spec, state):
    label = "已通知" if state["notified"] else "可按计划检查" if state["runnable"] else "暂不可运行"
    if "task_ids" in spec:
        match = "全部" if spec["match"] == "all" else "任一"
        events = "、".join(spec["task_ids"])
        after = f"{events} {match}完成后，按 {spec['zone']} 当地日历推迟 {spec['delay_days']} 天"
    else:
        after = "指定邮件会话有对应回复后"
    mode = "通知一次" if spec["once"] else "有新回复时持续通知"
    return (f"条件通知 {mid} 已登记，{label}。{after}{mode}。"
            f"每 {spec['every_minutes']} 分钟检查，通知受时窗和额度限制。")


def operation(action):
    if not isinstance(action, Move):
        return TOOLS[action.tool]
    label = "单次改期" if action.scope == "once" else "系列改期"
    spec = action.schedule
    try:
        nominal = datetime.fromisoformat(spec.at)
        first = datetime.fromisoformat(spec.first_at) if spec.first_at else None
        return f"{label}到 {nominal:%Y-%m-%d %H:%M}" + (f"，首次 {first:%Y-%m-%d %H:%M}" if first else "")
    except ValueError:
        return label


def status(code):
    if code in {"scope_denied", "mail_unauthorized", "unauthorized_watch", "protected_memory", "unauthorized"}:
        return "needs_authorization"
    if code in {"stale", "invalid_version", "conflicting_edits", "duplicate_target", "occurrence_exists",
                "conflicting_ban", "dependency_cycle"}:
        return "conflict"
    if code in {"invalid_schema", "no_instruction", "missing_mail_source", "invalid_watch", "invalid_dependency",
                "invalid_ban", "ban_scope_required", "ambiguous_time", "nonexistent_time", "invalid_time"}:
        return "needs_input"
    return "not_executed"


def committed(effects):
    return [dict(tool=e["tool"], id=e["id"], status="unchanged" if e.get("unchanged") else "executed")
            for e in effects]


def confirmed(plan, effects, added, changes, conditions):
    """Render in proposal order, only after the write set and watch state have been read back."""
    created = {r["reminder_id"]: r for r in added}
    changed = {r["id"]: r["line"] for r in changes}
    lines = []
    for action, effect in zip(plan.actions, effects, strict=True):
        key = effect["id"]
        if phase := effect.get("watch"):
            if phase == "registered":
                text = registered(key, conditions[key], effect["condition"])
            else:
                text = f"条件通知 {key} " + ("已暂停" if phase == "paused" else "已撤销")
        elif effect["tool"] == "forget":
            text = "已移除记忆 " + key
        elif effect["tool"] == "remember":
            if effect.get("enforcement") == "recorded":
                text = f"{key} 仅保存原文，尚未启用强制约束"
            elif effect["created"]:
                text = f"已记下 {key}" + (f"，替换了 {action.replaces}" if action.replaces else "")
            else:
                text = f"已有相同记忆 {key}"
        elif effect["tool"] == "remind":
            row = created[key]
            due = datetime.fromisoformat(row["due"])
            rule = f"{row['repeat']}，首次 " if row["repeat"] else ""
            text = f"已建提醒「{row['what']}」{rule}{due.year} 年 {due.month} 月 {due.day} 日 {due:%H:%M} {action.schedule.zone}"
        elif effect.get("unchanged"):
            text = f"{operation(action)}，已经是指定状态"
        else:
            text = changed[effect["correction"]]
        lines.append(text + ("，无变化" if effect.get("unchanged") else ""))
    return committed(effects), lines


def rejected(proposal, failure, versions):
    """The transaction rejected every item. Only the host's observed IDs may appear."""
    items, lines = [], []
    state = status(failure.code)
    label = "未执行" + (f"（{STATUS[state]}）" if state != "not_executed" else "")
    reason = REASONS.get(failure.code, "本批操作未通过校验，未提交修改。")
    for a in (proposal.actions if proposal else ()) or (None,):
        item = dict(tool=a.tool if a else None, status=state)
        target = a.target if isinstance(a, Target) else getattr(a, "replaces", None)
        if target in versions:
            item["id"] = target
        items.append(item)
        lines.append(f"{operation(a) if a else '操作'}{label}。{reason}")
    return items, lines


Part = Literal["answer", "clarification", "receipt", "incomplete"]


def parts(turn: dict) -> list[Part]:
    """Expose the host's known channels without another copy or classification of the text."""
    result: list[Part] = []
    operations = turn.get("operations") or []
    pending_operation = bool(operations and operations[-1]["state"] != "confirmed")
    if pending_operation and not turn.get("itemized"):
        result.append("incomplete")
    elif turn.get("receipt") or turn.get("itemized"):
        steps = [r for r in turn.get("steps", ()) if r["name"] == "changes.apply"] or [
                 item["result"] for item in turn.get("workflow", ())
                 if item.get("decision", {}).get("step") == "actions"]
        refused = any(step["code"] not in ("ok", "replayed") for step in steps)
        if not refused or any(step.get("effects") for step in steps):
            result.append("receipt")
        if refused or pending_operation:
            result.append("incomplete")
    elif not (turn.get("ask") or {}).get("whole"):
        result.append("answer")
    if turn.get("receipt_first"):
        result.append("answer" if turn.get("supplement_review", {}).get("published") else "incomplete")
    if (turn.get("ask") or {}).get("agent"):
        result.append("clarification")
    return result


def heading(outcome):
    if any(e.get("watch") for e in outcome.get("effects", ())):
        return "条件通知处理结果"
    if outcome.get("error") or outcome.get("lines") and not outcome.get("supplement"):
        return "本机操作结果"
    return None


REFERENCE = "附加答复（仅供参考）"


def quote(text):
    """Frame every line, including blank lines and Unicode line breaks."""
    return "\n".join("> " + line for line in text.splitlines())


def clarification(ask):
    return "待补充\n" + quote(ask["said"]) if ask.get("agent") else ask["said"]


def pairs(outcome):
    """Rejections consume no effect. A successful label must match the next verified effect."""
    effects = iter(outcome.get("effects") or [])
    items = outcome.get("items") or []
    if not items:  # Old atomic receipts contained effects only.
        for effect in effects:
            unchanged = effect.get("unchanged") or effect.get("created") is False and not effect.get("watch")
            yield {**effect, "status": "unchanged" if unchanged else "executed"}, effect
        return
    for item in items:
        if item["status"] not in ("executed", "unchanged"):
            yield item, {}
            continue
        effect = next(effects, {})
        actual = "unchanged" if effect.get("unchanged") else "executed"
        if (not effect.get("id") or item["status"] != actual or item.get("tool") != effect["tool"]
                or item.get("id") != effect["id"]):
            yield {"tool": item.get("tool"), "status": "unknown"}, {}
        else:
            yield item, effect
    for extra in effects:
        yield {"tool": extra.get("tool"), "status": "unknown"}, {}


def external(outcome):
    """One line per local result for erasure. Never copy memory or condition IDs."""
    lines = list(outcome.get("lines", ()))
    for index, (item, effect) in enumerate(pairs(outcome)):
        if not effect:
            if item["status"] == "unknown":
                return "操作结果未知"
            continue
        if effect.get("watch"):
            lines[index] = "条件通知已处理"
        elif effect["tool"] == "forget":
            lines[index] = "已移除记忆"
        elif effect["tool"] == "remember":
            if effect.get("enforcement") == "recorded":
                lines[index] = "仅保存原文，尚未启用强制约束"
            elif effect.get("created"):
                lines[index] = "已记下记忆" + ("，替换了原记录" if effect.get("replaced") else "")
            else:
                lines[index] = "已有相同记忆" + ("，无变化" if effect.get("unchanged") else "")
    return "\n".join(lines) or None


def pending(state):
    return {"waiting": "操作正在等待授权。", "running": "操作仍在执行。",
            "dispatched": "操作已派发，尚未确认结果。", "partial": "操作仅部分完成，请核对结果。",
            "unknown": "操作结果未知，请先核对，勿重复提交。"}[state]


def completed(operations):
    if not operations:
        return "本轮未提交修改。"
    return "工具已返回确认回执。" if operations[-1]["state"] == "confirmed" else "操作未完成。"
