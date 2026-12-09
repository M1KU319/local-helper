-- 017：口述备忘的文字（docs/语音转文字.md）。由投影器 voice_transcripts 算出来（后台在这台 Mac 上跑 Qwen3-ASR），
-- 随时可以清空重算。每条带录音的 voice.memo（当前版本）一行：投影器建一行等着转（transcribed_at 为空），后台活转完写进来。
-- 那条记录换了版本、被删（erase.py）：投影器删掉这一行。正在转的写不进来：写的时候这一行要还在、记录没删。
CREATE TABLE voice_transcripts (
  record_seq     bigint PRIMARY KEY,      -- 转的是哪一版（records.seq）
  source_id      text NOT NULL,
  ext_id         text NOT NULL,
  t_event        timestamptz NOT NULL,    -- 开始录的时刻（同那条记录）
  audio_sha256   text NOT NULL,           -- 录音文件
  segments       jsonb,                   -- [{"start": 秒, "end": 秒, "text": "…"}]，秒从录音开头算；没说话的地方不成段
  text           text,                    -- 全文：各段的字，一段一行；录音里没人说话是空字符串
  error          text,                    -- 没转成的原因（这时 segments、text 为空）
  model          text,                    -- 模型和切段的做法（transcribe.VERSION）
  audio_s        real,                    -- 解出来的音频有几秒
  took_ms        int,                     -- 用时：整个子进程，含加载模型
  transcribed_at timestamptz              -- 转完（或失败）的时刻；为空是还在等
);
CREATE INDEX voice_transcripts_identity ON voice_transcripts (source_id, ext_id);
CREATE INDEX voice_transcripts_time ON voice_transcripts (source_id, t_event);
CREATE INDEX voice_transcripts_waiting ON voice_transcripts (t_event) WHERE transcribed_at IS NULL;
