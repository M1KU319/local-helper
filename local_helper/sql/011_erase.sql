-- 011：彻底删除和只删图（local_helper/erase.py，docs/删除.md）。

-- 总账里被删的行：内容清空（payload 换成 {}、内容指纹换掉、gone 标成 true），这一列记着是哪一条删除记录（ledger.erase）删的。
-- 只删图：帧的各版本记着是哪一条删除记录删了它的图（MP4 里换成了黑帧、帧自带的图删了）；字留着。
ALTER TABLE records
  ADD COLUMN erased_by       bigint,
  ADD COLUMN image_erased_by bigint;
CREATE INDEX records_erased ON records (erased_by) WHERE erased_by IS NOT NULL;

-- 拒收的记录是哪一次删除定下的
ALTER TABLE tombstones ADD COLUMN erase_seq bigint;

-- 删掉的文件的指纹：再送来不收（问有没有时说有，上传时不存，引用它的记录拒收）
CREATE TABLE erased_blobs (
  sha256     text PRIMARY KEY,
  erase_seq  bigint,                    -- 哪一条删除记录；收件时把 MP4 里删掉的帧换黑、换下来的旧文件是 NULL
  created_at timestamptz NOT NULL DEFAULT now()
);

-- 删除提交以后要动的文件：blobs/… 删掉，inbox/… 去掉拒收的记录的行重写。做完记 done_at；中途断了下次接着做
CREATE TABLE erase_files (
  key        text PRIMARY KEY,
  erase_seq  bigint,
  done_at    timestamptz
);

-- 删除时种类、来源由删除命令自己写（这台设备没有令牌）
INSERT INTO devices (device_id, name, platform) VALUES ('dev_erase', 'erase', 'server') ON CONFLICT DO NOTHING;

-- 向量缓存只留还有人用的：删 chunks 时，文字不再出现的那些向量一起删（按文字指纹找）
CREATE INDEX chunks_text ON chunks (text_sha256);
