-- 031：向量模型算不出来的那一段字（projections/vectors.py）。行照样留着，没有向量，refused 是原因；同一篇的别的段照样有向量。
-- 这一行在不在，和有向量的行一样定：重算、换版本、删除（erase._unindex）都跟着走；projection_errors 里的错照它算。
ALTER TABLE chunks ALTER COLUMN embedding DROP NOT NULL;
ALTER TABLE chunks ADD COLUMN refused text;
CREATE INDEX chunks_refused ON chunks (record_seq) WHERE refused IS NOT NULL;
