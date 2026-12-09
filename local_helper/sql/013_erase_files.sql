-- 013：删除的第四轮（local_helper/erase.py，docs/删除.md）。

-- 新编出来的 MP4 是从哪个文件（from_key）把哪几帧（black）换成黑帧编的，原文件有几帧（frames）。
-- 原文件等新的确实放进文件库以后才删；新的放不进去，就从原文件照样再编一份。放之前核对帧数：和原文件自己的帧数比。
ALTER TABLE erase_files
  ADD COLUMN from_key text,
  ADD COLUMN black    int[],
  ADD COLUMN frames   int;
CREATE INDEX erase_files_from ON erase_files (from_key) WHERE done_at IS NULL;

-- 屏幕上的对话：同一个 Screenpipe 解析编号的各次解析（erase.py 的 _chat，收件时补删也跑）
CREATE INDEX records_semantic_run_id ON records (((payload->>'id')::bigint)) WHERE kind = 'screen.semantic_run';
