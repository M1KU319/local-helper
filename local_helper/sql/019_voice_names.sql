-- 019：口述备忘里听着像词典里名字的地方（homophones.py，docs/语音转文字.md「词典里的名字」）。
-- 投影器 voice_transcripts 的后台活转完时和文字一起算；词典改了（names_dict 和现在的对不上）只重算这两列，不重转。
ALTER TABLE voice_transcripts
  ADD COLUMN names      jsonb,   -- [{"heard": 原文里的写法, "name": 词典里的写法, "real": 那一行的真名（name 是别名时才有）}]，
                                 -- 同一对只记一次，按第一次出现的先后；没有是 []；没转成、还没算是 NULL
  ADD COLUMN names_dict text;    -- 算 names 时词典的指纹（homophones.Names.fingerprint）
