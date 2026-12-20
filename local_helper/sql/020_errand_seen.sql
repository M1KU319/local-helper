-- 020：办事（./do）记进总账的，秘书后台处理过了没有（secretary/errands.py，docs/秘书后台.md「办事」）：
-- 填的一格、停下来问的写成决定记录，他说的一句摘过要记住的事。和写出来的东西在同一个事务里写（拿着收件的锁，写之前确认这一版没删）。
-- 彻底删除（erase.py）删掉这一版时，这一行一起删。
CREATE TABLE errand_seen (
  record_seq bigint PRIMARY KEY,        -- 处理的是哪一版（records.seq）
  seen_at    timestamptz NOT NULL DEFAULT now()
);
-- 按一件事找它写出来的决定、更正（App 的“它替你定的”、删除都按这个找）；按来源找办事的记录走 records_identity
CREATE INDEX records_errand ON records ((payload->'errand'->>'id')) WHERE source_id = 'secretary';
