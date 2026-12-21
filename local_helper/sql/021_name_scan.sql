-- 021：扫名字（projections/name_scan.py，docs/秘书后台.md「哪些名字是隐私」）：每条带字的记录切成行、去重，后台让本地模型列出名字，
-- 交给 secretary/names.py 判断。由投影器 name_scan 从总账算出来，随时可以清空重算。彻底删除（erase.py）当场删被删记录的那一行，
-- 和别的记录里都没有的行（连同列出的名字）。
CREATE TABLE name_texts (
  id        bigserial PRIMARY KEY,
  source_id text NOT NULL,
  kind      text NOT NULL,               -- 记录的种类；口述备忘转出的文字是 voice.transcript，办事一件一篇是 errand.doc
  ext_id    text NOT NULL,
  seqs      bigint[] NOT NULL,           -- 字来自哪几条记录（records.seq）
  t_event   timestamptz NOT NULL,
  lines     bigint[] NOT NULL,           -- 有哪几行（name_lines.hash）
  UNIQUE (source_id, kind, ext_id)
);
CREATE INDEX name_texts_lines ON name_texts USING gin (lines);
CREATE INDEX name_texts_seqs ON name_texts USING gin (seqs);

CREATE TABLE name_lines (
  hash       bigint PRIMARY KEY,         -- 这一行字的指纹（sha256 的前 8 字节）
  line       text NOT NULL,
  first_seq  bigint NOT NULL,            -- 第一次见到它的那条记录：新的先扫
  pos        int NOT NULL,               -- 在那条里是第几行：同一条里的按次序一起扫
  names      jsonb,                      -- 列出的名字 [{"text", "type"}]，没有是 []；还没扫、没扫成是空
  error      text,                       -- 没扫成的原因
  model      text,
  prompt     text,                       -- 提示词版本（gateway.SCAN_VERSION）
  scanned_at timestamptz                 -- 扫完（或没扫成）的时刻；为空是还在等
);
CREATE INDEX name_lines_waiting ON name_lines (first_seq DESC, pos) WHERE scanned_at IS NULL;
