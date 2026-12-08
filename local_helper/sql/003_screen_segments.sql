-- 003：屏幕片段。由片段投影器（screen_segments）从总账里的 screen.frame 算出来，随时可以清空重算。
-- 片段 = 同一块屏上，连续在同一个 App、窗口、网址里、前后两帧隔不到 60 秒的几帧，不跨整 10 分钟。

CREATE TABLE screen_segments (
  source_id   text NOT NULL,
  ext_id      text NOT NULL,            -- 第一帧的 ext_id
  display     text,
  t_start     timestamptz NOT NULL,     -- 第一帧的时间
  t_end       timestamptz NOT NULL,     -- 最后一帧的时间
  app         text,
  window_name text,
  url         text,
  frame_seqs  bigint[] NOT NULL,        -- 每一帧在总账里的编号，按时间
  text        text NOT NULL,            -- 各帧的字按行去重，每行只留第一次出现的
  PRIMARY KEY (source_id, ext_id)
);
CREATE INDEX screen_segments_time ON screen_segments (t_start);
