-- 011：彻底删除和只删图（local_helper/erase.py，docs/删除.md）。

-- 总账里被删的行：内容清空（payload 换成 {}、内容指纹换掉、gone 标成 true），这一列记着是哪一条删除记录（ledger.erase）删的。
-- 各处的“当前版本”都不算删掉的版本。只删图：帧的各版本记着是哪一条删除记录删了它的图；字留着。
ALTER TABLE records
  ADD COLUMN erased_by       bigint,
  ADD COLUMN image_erased_by bigint;
CREATE INDEX records_erased ON records (erased_by) WHERE erased_by IS NOT NULL;

-- 按身份删的（秘书的对话、问答）是哪一次删除定下的；以后再送来拒收
ALTER TABLE tombstones ADD COLUMN erase_seq bigint;

-- 按时间窗删的：窗和条件一直有效。收件时这一批里有落在窗里的，同一个事务里对这个窗再跑一遍同一个删除计划
CREATE TABLE erase_scopes (
  erase_seq  bigint PRIMARY KEY,           -- 下令的那条删除记录
  runs       bigint[] NOT NULL,            -- 这个窗的每一条删除记录（下令那次和收件时补删的）
  t_from     timestamptz,                  -- NULL：不限
  t_to       timestamptz NOT NULL,         -- 没写结束时间：下令那一刻
  source     text,
  app        text,
  chat       boolean NOT NULL DEFAULT false,   -- 屏幕上的一个对话
  title      text,                         -- 它的标题：晚到的帧要靠窗口标题认，搬运器搬过了窗的结尾就清空
  links      jsonb NOT NULL DEFAULT '{}'   -- 屏幕上的对话：认出的解析 {"runs": [[Screenpipe 的编号, 毫秒时间]]}
);
CREATE INDEX erase_scopes_window ON erase_scopes (t_to);

-- 删掉的文件的指纹：又传回来、没有记录引用的，收件时删掉；又被新记录正常用上的，从这里去掉
CREATE TABLE erased_blobs (
  sha256     text PRIMARY KEY,
  erase_seq  bigint,                       -- 哪一条删除记录；收件时换下来的 MP4 是 NULL
  created_at timestamptz NOT NULL DEFAULT now()
);

-- 删除提交以后要动的文件：tmp 有值的从文件库的 tmp/ 放进来，blobs/… 删掉，inbox/… 去掉删掉的记录的行重写。
-- 做完记 done_at；中途断了常驻的投影器下次醒来接着做
CREATE TABLE erase_files (
  key        text PRIMARY KEY,
  erase_seq  bigint,
  tmp        text,                         -- 新编出来的 MP4 的临时文件
  after_seq  bigint,                       -- 换下来的旧 MP4：等投影器 screen_video 跟过这一条再删
  done_at    timestamptz
);

-- 删除写记录用的设备（没有令牌）
INSERT INTO devices (device_id, name, platform) VALUES ('dev_erase', 'erase', 'server') ON CONFLICT DO NOTHING;

-- 每次删除以后，向量缓存里没有片段在用的都清掉（按文字指纹找）
CREATE INDEX chunks_text ON chunks (text_sha256);
