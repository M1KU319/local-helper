-- local-helper 库表 v1
-- 结构：一条只增不改的日志（records）+ 多个由日志“投影”出来的专用存储。
-- 账本层（devices … tombstones）是唯一事实来源；投影层（ts_points、search_docs、
-- chunks、events）随时可以清空，从日志重放重建。

CREATE EXTENSION IF NOT EXISTS vector;

-- ───────────────────────── 账本层 ─────────────────────────

CREATE TABLE devices (
  device_id   text PRIMARY KEY,
  name        text NOT NULL,
  platform    text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  revoked_at  timestamptz
);

CREATE TABLE tokens (
  token_sha256 text PRIMARY KEY,
  device_id    text NOT NULL REFERENCES devices,
  scopes       text[] NOT NULL,            -- write | read | admin
  created_at   timestamptz NOT NULL DEFAULT now(),
  revoked_at   timestamptz
);

CREATE TABLE pair_codes (
  code_sha256 text PRIMARY KEY,
  scopes      text[] NOT NULL,
  expires_at  timestamptz NOT NULL,
  used_at     timestamptz
);

-- 每个数据来源一行。“这个来源新到什么时候”从这里读。
CREATE TABLE sources (
  source_id      text PRIMARY KEY,         -- 例：iphone:health、mail:me@example.com
  device_id      text REFERENCES devices,
  cursor         jsonb,                    -- 采集端的书签，由服务器保管
  first_received timestamptz,
  last_received  timestamptz,
  last_event     timestamptz,
  record_count   bigint NOT NULL DEFAULT 0
);

-- 每批上传一行；批号 = 这批原始字节的 SHA-256。同一批重发直接认出来。
CREATE TABLE batches (
  batch_sha256 text PRIMARY KEY,
  device_id    text NOT NULL REFERENCES devices,
  received_at  timestamptz NOT NULL DEFAULT now(),
  record_count int NOT NULL,
  new_records  int NOT NULL,
  byte_size    bigint NOT NULL,
  object_key   text NOT NULL               -- 原样封存在对象存储里的位置
);

CREATE TABLE blobs (
  sha256     text PRIMARY KEY,
  byte_size  bigint NOT NULL,
  mime       text,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- 核心日志。每条记录的每个版本一行，只增不改。seq 是日志位置。
CREATE TABLE records (
  seq            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id      text NOT NULL,
  kind           text NOT NULL,
  ext_id         text NOT NULL,            -- 来源自己的编号；没有就用内容指纹
  content_sha256 text NOT NULL,
  t_event        timestamptz NOT NULL,     -- 事情发生的时间
  t_event_end    timestamptz,
  tz_offset_min  int,
  t_captured     timestamptz NOT NULL,     -- 采集端读到它的时间（采集端的钟）
  t_received     timestamptz NOT NULL DEFAULT now(),  -- 服务器收到的时间（服务器的钟）
  device_id      text NOT NULL,
  batch_sha256   text NOT NULL,
  gone           boolean NOT NULL DEFAULT false,      -- 来源声明“这条已删除”
  payload        jsonb NOT NULL,
  UNIQUE (source_id, kind, ext_id, content_sha256)
);
CREATE INDEX records_kind_time   ON records (kind, t_event DESC);
CREATE INDEX records_source_time ON records (source_id, t_event DESC);
CREATE INDEX records_identity    ON records (source_id, kind, ext_id, t_captured DESC, seq DESC);
CREATE INDEX records_time        ON records (t_event DESC);

CREATE TABLE record_blobs (
  record_seq bigint NOT NULL REFERENCES records (seq),
  sha256     text   NOT NULL REFERENCES blobs,
  role       text   NOT NULL DEFAULT 'original',
  name       text,
  mime       text,
  PRIMARY KEY (record_seq, sha256, role)
);
CREATE INDEX record_blobs_sha ON record_blobs (sha256);

-- 每条记录的当前版本：采集时间最新的那一版。
CREATE VIEW heads AS
  SELECT DISTINCT ON (source_id, kind, ext_id) *
  FROM records
  ORDER BY source_id, kind, ext_id, t_captured DESC, seq DESC;

-- 本人明确要求彻底删除的东西；再送来也拒收。
CREATE TABLE tombstones (
  source_id  text NOT NULL,
  kind       text NOT NULL,
  ext_id     text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source_id, kind, ext_id)
);

-- ───────────────────────── 投影器进度 ─────────────────────────

CREATE TABLE projections (
  name       text PRIMARY KEY,
  version    int    NOT NULL,
  cursor_seq bigint NOT NULL DEFAULT 0,
  updated_at timestamptz
);

CREATE TABLE projection_errors (
  name       text   NOT NULL,
  record_seq bigint NOT NULL,
  error      text   NOT NULL,
  at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (name, record_seq)
);

-- ───────────────────────── 投影层 1：时间序列 ─────────────────────────
-- 每个采样点一行：心率、步数、位置、每小时每个 App 的使用时长……

CREATE TABLE ts_points (
  t          timestamptz NOT NULL,
  series     text NOT NULL,                -- 例：health.sample.heart_rate、location.point、usage.app.seconds
  key        text NOT NULL DEFAULT '',     -- 维度，例：App 标识
  value      double precision,
  lat        double precision,
  lon        double precision,
  t_end      timestamptz,
  attrs      jsonb,
  source_id  text   NOT NULL,
  record_seq bigint NOT NULL
);
CREATE INDEX ts_points_series ON ts_points (series, key, t DESC);
CREATE INDEX ts_points_record ON ts_points (record_seq);

-- 有 TimescaleDB 就把它变成按周自动分块、30 天后自动压缩的时序表；没有就是普通表。
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') THEN
    CREATE EXTENSION IF NOT EXISTS timescaledb;
    PERFORM create_hypertable('ts_points', 't',
                              chunk_time_interval => INTERVAL '7 days',
                              if_not_exists => TRUE);
    BEGIN
      ALTER TABLE ts_points SET (timescaledb.compress,
                                 timescaledb.compress_segmentby = 'series, key',
                                 timescaledb.compress_orderby = 't DESC');
      PERFORM add_compression_policy('ts_points', INTERVAL '30 days', if_not_exists => TRUE);
    EXCEPTION WHEN OTHERS THEN
      RAISE NOTICE 'ts_points: 压缩策略未启用：%', SQLERRM;
    END;
  ELSE
    RAISE NOTICE 'timescaledb 不可用：ts_points 保持为普通表';
  END IF;
END $$;

-- ───────────────────────── 投影层 2：全文检索 ─────────────────────────
-- 词由程序切好（中文按单字 + 相邻两字，英文数字按词），不依赖数据库的分词和区域设置。
-- 长文切成多段，每段一行。

CREATE TABLE search_docs (
  source_id  text NOT NULL,
  kind       text NOT NULL,
  ext_id     text NOT NULL,
  seg        int  NOT NULL,
  record_seq bigint NOT NULL,
  t_event    timestamptz NOT NULL,
  title      text,
  body       text NOT NULL,
  tokens     tsvector NOT NULL,
  PRIMARY KEY (source_id, kind, ext_id, seg)
);
CREATE INDEX search_docs_tokens ON search_docs USING gin (tokens);
CREATE INDEX search_docs_time   ON search_docs (kind, t_event DESC);
CREATE INDEX search_docs_record ON search_docs (record_seq);

-- 同义词：搜“机票”时也去找“航班”“出票”“电子客票”……
CREATE TABLE synonyms (
  term text NOT NULL,
  alt  text NOT NULL,
  PRIMARY KEY (term, alt)
);
INSERT INTO synonyms (term, alt) VALUES
  ('机票','航班'), ('机票','出票'), ('机票','电子客票'), ('机票','行程单'), ('机票','登机牌'),
  ('机票','e-ticket'), ('机票','itinerary'), ('机票','flight'), ('机票','boarding pass'),
  ('火车票','车次'), ('火车票','12306'), ('火车票','铁路'), ('火车票','train ticket'),
  ('酒店','入住'), ('酒店','预订确认'), ('酒店','hotel'), ('酒店','check-in'),
  ('发票','电子发票'), ('发票','invoice'), ('发票','receipt'), ('发票','小票'),
  ('订单','order'), ('订单','订购'), ('订单','下单'),
  ('快递','物流'), ('快递','包裹'), ('快递','运单'), ('快递','tracking');

-- ───────────────────────── 投影层 3：向量 ─────────────────────────

CREATE TABLE chunks (
  chunk_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id   text NOT NULL,
  kind        text NOT NULL,
  ext_id      text NOT NULL,
  record_seq  bigint NOT NULL,
  ordinal     int NOT NULL,
  t_event     timestamptz NOT NULL,
  text        text NOT NULL,
  text_sha256 text NOT NULL,
  model       text NOT NULL,
  embedding   vector(1536) NOT NULL
);
CREATE INDEX chunks_hnsw     ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_time     ON chunks (kind, t_event DESC);
CREATE INDEX chunks_identity ON chunks (source_id, kind, ext_id);

-- 花钱算出来的向量按“文字指纹 + 模型”缓存；重建索引时不再付第二次钱。这张表不清空。
CREATE TABLE embed_cache (
  text_sha256 text NOT NULL,
  model       text NOT NULL,
  embedding   vector(1536) NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (text_sha256, model)
);

-- ───────────────────────── 投影层 4：事件 ─────────────────────────
-- 字段固定的结构化记录：一次航班预订、一张订单…… 类型名借用 schema.org。

CREATE TABLE events (
  event_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  type              text NOT NULL,          -- 例：FlightReservation
  t_start           timestamptz,
  t_end             timestamptz,
  title             text,
  identifiers       text[] NOT NULL DEFAULT '{}',   -- 订座编号、票号、航班号、订单号
  data              jsonb NOT NULL,
  source_id         text NOT NULL,
  kind              text NOT NULL,
  ext_id            text NOT NULL,
  record_seq        bigint NOT NULL,        -- 出处：从哪条原始记录读出来的
  extractor         text NOT NULL,
  extractor_version int  NOT NULL
);
CREATE INDEX events_type_time   ON events (type, t_start DESC);
CREATE INDEX events_identifiers ON events USING gin (identifiers);
CREATE INDEX events_identity    ON events (source_id, kind, ext_id);
