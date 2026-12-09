-- 006：每小时、每天的总结。由投影器 screen_summaries 算出来（后台调 Windows 上的 Qwen 原版档），随时可以清空重算。
-- 小时和天都按用户的本地时间切；起止存成 UTC。

CREATE TABLE screen_summaries (
  source_id     text NOT NULL,
  level         text NOT NULL,            -- hour | day
  t_start       timestamptz NOT NULL,     -- 本地的整点 / 零点
  t_end         timestamptz NOT NULL,
  day           date NOT NULL,            -- 本地日期
  tz_offset_min int  NOT NULL,            -- 本地时间比 UTC 早多少分钟
  seq           bigint NOT NULL,          -- 这一小时 / 这一天的第一帧（检索结果里的 seq）
  basis         text NOT NULL,            -- 喂给模型的资料的指纹；资料变了，这条就过期
  summary       text,                     -- 小时 2–4 句，天 3–5 句
  blocks        jsonb,                    -- 小时：[{start, end, title}]，时间是本地的 HH:MM
  entities      text[],                   -- 小时：专有名词
  done          text[],                   -- 天：有结果的事
  open          text[],                   -- 天：没做完的事
  timeline      jsonb,                    -- 天：[{start, end, title}]
  apps          jsonb,                    -- 天：[{app, minutes}]，从帧算的
  error         text,                     -- 模型没给出能用的结果时的原因（这时上面几项为空）
  model         text NOT NULL,
  prompt        text NOT NULL,            -- 提示词版本
  usage         jsonb,
  took_ms       int  NOT NULL,
  summarized_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source_id, level, t_start)
);
CREATE INDEX screen_summaries_day ON screen_summaries (day);
