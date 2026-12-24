-- 025：晚写的不把删掉的写回来（local_helper/erase.py 开头，docs/删除.md）。

-- 日记文件（docs/总结/，projections/summary.py）要重写的那几天。总结变了的那个事务里记下，提交以后写完再去掉；
-- 断在中间的留在这里，常驻的投影器下一分钟接着写。升级以前没写完的几天搬过来；erase_files 里只剩文件库的文件。
CREATE TABLE diary_days (
  day date PRIMARY KEY
);
INSERT INTO diary_days SELECT DISTINCT substr(key, 7)::date FROM erase_files WHERE starts_with(key, 'diary/') AND done_at IS NULL;
DELETE FROM erase_files WHERE starts_with(key, 'diary/');

-- 办的事（./do）在 data/errand/ 里的文件夹要删的那几件：删除的事务里记下，提交以后删掉再去掉（erase.drop_errands）
CREATE TABLE errand_folders (
  errand_id text PRIMARY KEY
);

-- 开始删这个文件的时刻：那时看见它在。删到一半进程没了，再来时文件不在、这里有值，才算上次已经删掉了；
-- 文件不在、这里又是空的，是从来没见过它（拿着的是另一个文件库）：不算做完，报出来（erase._drop）。
ALTER TABLE erase_files ADD COLUMN dropping_at timestamptz;

-- 出错的原因里可能抄着记录里的字、又不挂在哪一条记录上的，删除管不到：只留类型（name_scan.py、projections.where）
UPDATE name_lines SET error = 'BadAnswer' WHERE error IS NOT NULL;
UPDATE projections SET last_error = NULL, last_error_at = NULL, state = state - 'error' - 'error_at';
