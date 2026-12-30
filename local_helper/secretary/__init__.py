"""配对收件及旧档案清理使用的历史类型标识。"""
SOURCE = "secretary"
CONVERSATION, MESSAGE, PROACTIVE, REMINDER, PUSH_SENT = (
    "chat.conversation", "chat.message", "chat.proactive", "chat.reminder", "push.sent")
DECISION = "chat.decision"
FACT, HABIT = "chat.fact", "chat.habit"
CORRECTION, LEARN = "chat.correction", "chat.learn"
AUDIT_ASKED, AUDIT_INFERRED, AUDIT_FOLLOWUP, AUDIT_CHECK, AUDIT_MEMO, AUDIT_REMEMBER = (
    "audit.asked", "audit.inferred", "audit.followup", "audit.check", "audit.memo", "audit.remember")
AUDIT_CORRECT, AUDIT_LEARN = "audit.correct", "audit.learn"
AUDIT_TYPED = "audit.typed"
AUDIT_TOLD = "audit.told"
CHECKLIST = "checklist"
VOICE_MEMO = "voice.memo"
INBOX = "00000000-0000-4000-8000-000000000000"
