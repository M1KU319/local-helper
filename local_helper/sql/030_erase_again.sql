-- 030：彻底删除第二轮（local_helper/erase.py，docs/删除.md）。

-- 按时间段删的，Screenpipe 那边还没删的几段（前闭后开）。和窗（erase_scopes）在同一个事务里记下，提交以后才叫它删，它回了删好了再去掉；
-- 连不上、断在中间的留在这里，常驻的投影器下一分钟再叫（erase.drop_ranges）
CREATE TABLE screenpipe_ranges (
  erase_seq bigint PRIMARY KEY,           -- 哪一条删除记录
  t_from    timestamptz NOT NULL,
  t_to      timestamptz NOT NULL
);
