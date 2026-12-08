-- 005：屏幕片段的看图描述。由投影器 screen_descriptions 算出来（后台调 Windows 上的 Qwen 原版档），随时可以清空重算。

CREATE TABLE screen_descriptions (
  source_id    text NOT NULL,
  ext_id       text NOT NULL,           -- 片段第一帧的 ext_id（同 screen_segments）
  frame_seqs   bigint[] NOT NULL,       -- 描述时这段的每一帧；和 screen_segments 对不上就是过期了
  t_start      timestamptz NOT NULL,
  t_end        timestamptz NOT NULL,
  app          text,
  window_name  text,
  url          text,
  what         text,                    -- 一句话：这段时间在干什么
  details      text[],                  -- 关键事实，最多 3 条
  entities     text[],                  -- 专有名词
  category     text,                    -- 工作 | 学习 | 沟通 | 娱乐 | 系统 | 其他
  error        text,                    -- 模型没给出能用的结果时的原因（这时上面四项为空）
  model        text NOT NULL,
  prompt       text NOT NULL,           -- 提示词版本
  image_width  int  NOT NULL,           -- 图缩到多宽
  image_seqs   bigint[] NOT NULL,       -- 给模型看了哪几帧的图
  usage        jsonb,                   -- 模型返回的 token 数
  took_ms      int  NOT NULL,
  described_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source_id, ext_id)
);
CREATE INDEX screen_descriptions_time ON screen_descriptions (t_start);

-- 投影器以外的地方要某个投影器把某个来源的某个 10 分钟重算一遍：比如新写好一条描述，全文和向量要把它收进去。
CREATE TABLE projection_touches (
  name      text NOT NULL,
  source_id text NOT NULL,
  bucket    timestamptz NOT NULL,       -- 那个 10 分钟的起点
  PRIMARY KEY (name, source_id, bucket)
);

-- 后台活自己的状态（比如看图描述唤醒过模型、要把默认档改回去），重启后接着用；/v1/status 原样给。
ALTER TABLE projections ADD COLUMN state jsonb;
