-- 010：秘书的“主动”（docs/秘书后台.md）。提醒分明说的（asked：你要它提醒的，命令行建的也算）和推断的（inferred：
-- 秘书从你的话里自己记下的跟进）。明说的到点就发；推断的由入口的心跳在允许的时段里处理。投影器 chat 升到第 2 版，重放。
ALTER TABLE chat_reminders ADD COLUMN origin text NOT NULL DEFAULT 'asked';
DROP INDEX chat_reminders_due;
CREATE INDEX chat_reminders_due ON chat_reminders (origin, due_ms) WHERE status = 'active' AND fired_ms IS NULL;
