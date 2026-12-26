"""User-facing consequences of structured denial and commit evidence."""

REASONS = {
    "mail_unauthorized": "尚未获得持续读取该邮箱的授权。",
    "mail_unavailable": "邮件来源或指定会话不可用。",
    "missing_mail_source": "请先核对允许读取的邮箱和对应会话。",
    "invalid_watch": "需要核对触发对象、对应会话和通知条件。",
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
