-- 002：向量模型可以换（OpenAI 或本地模型），维度不再写死在表结构里。

-- 投影器的“指纹”：版本号以外的配置（比如向量模型、维度、切段长度）变了，也要清空重放。
-- last_error：投影器卡住的原因（比如连不上向量模型），在 /v1/status 里能看到。
ALTER TABLE projections
  ADD COLUMN fingerprint   text NOT NULL DEFAULT '',
  ADD COLUMN last_error    text,
  ADD COLUMN last_error_at timestamptz;

-- 向量缓存：按“向量空间”（模型@维度，有文档前缀时再加前缀的指纹）分开存，维度不固定。
-- 以前算过的 OpenAI 向量改个名字留着，换回去时不用重新付费。
ALTER TABLE embed_cache RENAME COLUMN model TO space;
ALTER TABLE embed_cache ALTER COLUMN embedding TYPE vector;
UPDATE embed_cache SET space = space || '@' || vector_dims(embedding);

-- 向量段：列的维度和 HNSW 索引改由向量投影器按当前模型设置（第一次运行和换模型时）。
DROP INDEX IF EXISTS chunks_hnsw;
ALTER TABLE chunks RENAME COLUMN model TO space;
ALTER TABLE chunks ALTER COLUMN embedding TYPE vector;
