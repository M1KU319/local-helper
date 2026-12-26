"""User-facing consequences of structured denial and commit evidence."""

REASONS = {
    "mail_unauthorized": "尚未获得持续读取该邮箱的授权。",
    "mail_unavailable": "邮件来源或指定会话不可用。",
    "missing_mail_source": "请先核对允许读取的邮箱和对应会话。",
    "invalid_watch": "需要核对触发对象、对应会话和通知条件。",
    "dependency_cycle": "这些任务会互相等待，请核对依赖关系。",
    "invalid_dependency": "需要核对依赖任务、完成条件和时区。",
    "dependency_cancelled": "依赖任务已取消。",
    "unauthorized_watch": "该设备没有修改这项通知的授权。",
}


def condition(outcome):
    """Keep condition requests and the associated mail headers on the device."""
    error = outcome.get("error")
    if error in REASONS:
        return "本批操作未执行。" + REASONS[error]
    if any(e.get("watch") for e in outcome.get("effects", ())):
        return "条件通知处理结果"
    return None


def registered(entry, label):
    spec = entry["terms"]["watch"]
    if "task_ids" in spec:
        match = "全部" if spec["match"] == "all" else "任一"
        events = "、".join(spec["task_ids"])
        after = f"{events} {match}完成后，按 {spec['zone']} 当地日历推迟 {spec['delay_days']} 天"
    else:
        after = "指定邮件会话有对应回复后"
    mode = "通知一次" if spec["once"] else "有新回复时持续通知"
    return (f"条件通知 {entry['id']} 已登记，{label}。{after}{mode}。"
            f"每 {spec['every_minutes']} 分钟检查，通知受时窗和额度限制。")
