-- 009：秘书 App 的入口（docs/秘书接口.md 第 7 节，做法见 docs/秘书后台.md）。

-- ───────── 账本层 ─────────

-- 配对过的 App 设备：签名公钥（每个请求验签用）、推送公钥、推送用哪把发件钥匙、最近一次来的时间和版本。
ALTER TABLE devices
  ADD COLUMN sign_pub     bytea,           -- P-256 未压缩点，65 字节；有它的才是 App 设备
  ADD COLUMN push_pub     bytea,           -- iPhone 的推送公钥（65 字节）；Mac 版为空
  ADD COLUMN push_k       int,             -- 这台设备最近一次 hello（或配对）拿到的最新推送发件钥匙编号
  ADD COLUMN last_seen_at timestamptz,
  ADD COLUMN app_version  text,
  ADD COLUMN os_version   text;

-- 入口自己写的记录（建对话、主动消息、到点发提醒、推送留底）记在这台设备名下。没有令牌，也不能签名。
INSERT INTO devices (device_id, name, platform) VALUES ('dev_secretary', 'secretary', 'server') ON CONFLICT DO NOTHING;

-- 推送令牌：每台设备最多一个有效的，新的替掉旧的；作废时记原因（Apple 的 reason、replaced、revoked）。
CREATE TABLE push_tokens (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  device_id  text NOT NULL REFERENCES devices,
  token      text NOT NULL,                -- 十六进制
  env        text NOT NULL,                -- sandbox | production
  created_at timestamptz NOT NULL DEFAULT now(),
  invalid_at timestamptz,
  reason     text
);
CREATE UNIQUE INDEX push_tokens_valid ON push_tokens (device_id) WHERE invalid_at IS NULL;

-- 防重放：见过的请求（HPKE 临时公钥 enc 的 SHA-256），只留 180 秒。记在库里，入口重启后照样算。
CREATE TABLE seen_requests (
  enc_sha256 bytea PRIMARY KEY,
  seen_at    timestamptz NOT NULL DEFAULT now()
);

-- 同步按 seq 读 App 的记录和秘书网关的每一轮
CREATE INDEX records_secretary ON records (seq) WHERE source_id IN ('secretary', 'mac:gateway');

-- ───────── 投影层（投影器 chat，随时可以清空重算）─────────

CREATE TABLE chat_conversations (
  conversation_id text PRIMARY KEY,
  title           text NOT NULL,
  created_at      timestamptz NOT NULL,
  record_seq      bigint NOT NULL
);

-- App 里你发的每条消息是一轮；status 是秘书网关这一轮当前版本的状态（还没写是空的：在查资料、换代号）
CREATE TABLE chat_turns (
  conversation_id text NOT NULL,
  turn            int  NOT NULL,
  message_id      text NOT NULL,
  status          text,                    -- NULL | sent | done | failed
  record_seq      bigint NOT NULL,
  PRIMARY KEY (conversation_id, turn)
);

CREATE TABLE chat_reminders (
  reminder_id     text PRIMARY KEY,
  conversation_id text   NOT NULL,
  text            text   NOT NULL,
  due_ms          bigint NOT NULL,
  tz              text   NOT NULL,
  status          text   NOT NULL,         -- active | done | cancelled
  fired_ms        bigint,
  record_seq      bigint NOT NULL
);
CREATE INDEX chat_reminders_due ON chat_reminders (due_ms) WHERE status = 'active' AND fired_ms IS NULL;
