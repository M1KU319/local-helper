-- 018：口述备忘筛过了没有（secretary/memos.py，docs/秘书后台.md「口述备忘」）。不是投影：转写表（voice_transcripts）
-- 换模型会清空重转，重转不能再筛一遍、再建一遍提醒，所以“筛过了”记在这里。
-- 一条备忘（来源 + 编号）的一份录音只筛一次：换了版本、录音没变（比如手机补送了 stop），不再筛；录音换了，再筛。
-- 和筛出来的提醒、消息、留底在同一个事务里写（拿着收件的锁，写之前确认这一版没删）。
-- 彻底删除（erase.py）删掉这一版时，这一行一起删。
CREATE TABLE memo_screens (
  record_seq   bigint PRIMARY KEY,      -- 筛的是哪一版（records.seq）
  source_id    text NOT NULL,
  ext_id       text NOT NULL,
  audio_sha256 text NOT NULL,
  screened_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memo_screens_identity ON memo_screens (source_id, ext_id, audio_sha256);
