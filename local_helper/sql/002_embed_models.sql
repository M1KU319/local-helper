-- 保留历史结构，兼容从 001 升级的旧库。新的空库没有向量扩展。
ALTER TABLE projections
  ADD COLUMN fingerprint   text NOT NULL DEFAULT '',
  ADD COLUMN last_error    text,
  ADD COLUMN last_error_at timestamptz;

ALTER TABLE embed_cache RENAME COLUMN model TO space;
ALTER TABLE chunks RENAME COLUMN model TO space;

DO $migration$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
    WHERE a.attrelid = 'embed_cache'::regclass AND a.attname = 'embedding' AND t.typname = 'vector'
  ) THEN
    ALTER TABLE embed_cache ALTER COLUMN embedding TYPE vector;
    UPDATE embed_cache SET space = space || '@' || vector_dims(embedding);
    DROP INDEX IF EXISTS chunks_hnsw;
    ALTER TABLE chunks ALTER COLUMN embedding TYPE vector;
  END IF;
END
$migration$;
