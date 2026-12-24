-- 030：彻底删除第二轮（local_helper/erase.py，docs/删除.md）。

-- 按时间段删的，Screenpipe 那边还没删的几段（前闭后开）。和窗（erase_scopes）在同一个事务里记下，提交以后才叫它删，它回了删好了再去掉；
-- 连不上、断在中间的留在这里，常驻的投影器下一分钟再叫（erase.drop_ranges）
CREATE TABLE screenpipe_ranges (
  erase_seq bigint PRIMARY KEY,           -- 哪一条删除记录
  t_from    timestamptz NOT NULL,
  t_to      timestamptz NOT NULL
);

-- 一次删除牵涉到的编号，只有数字，没有内容。不写进删除记录：删的时间长了有几万个，一条记录最多 512 KB，放不下就整个删不成
CREATE TABLE erase_lists (
  erase_seq      bigint PRIMARY KEY,      -- 哪一条删除记录
  segment_starts bigint[] NOT NULL,       -- 重切以前含被删帧的屏幕片段的第一帧：片段重切以后，靠它认出哪些回答用过（erase.touches_erased）
  reindex        bigint[] NOT NULL        -- 换进检索的消息：同一句话去重后留在检索里的那条被删了，换成没删的这几条（projections._forget）
);
INSERT INTO erase_lists
SELECT seq, coalesce((SELECT array_agg(x::bigint) FROM jsonb_array_elements_text(payload->'segment_starts') x), '{}'),
       coalesce((SELECT array_agg(x::bigint) FROM jsonb_array_elements_text(payload->'reindex') x), '{}')
FROM records WHERE source_id = 'local-helper' AND kind = 'ledger.erase';
