-- 007：秘书网关的代号对照。由投影器 gateway_codes 从总账里的每一轮（gateway.turn）算出来，随时可以清空重算。
-- 每个对话的每个代号一行，记在起用它的那一轮名下。发出前最后一查拿全部对话的真值再对一遍。

CREATE TABLE gateway_codes (
  conversation text   NOT NULL,
  code         text   NOT NULL,          -- <人物1>
  category     text   NOT NULL,          -- 人物
  value        text   NOT NULL,          -- 真值
  turn         int    NOT NULL,          -- 第几轮起用的
  source_id    text   NOT NULL,
  ext_id       text   NOT NULL,          -- 那一轮的记录：对话/轮
  record_seq   bigint NOT NULL,
  PRIMARY KEY (conversation, code)
);
CREATE INDEX gateway_codes_turn ON gateway_codes (source_id, ext_id);
