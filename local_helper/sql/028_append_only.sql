-- 028：总账的行只增不减。删行、清表在库里就报错，不管是谁、从哪儿来（程序、psql、写错的脚本）；
-- 彻底删除（local_helper/erase.py）是 UPDATE 清空内容，行留着，不受影响。

CREATE FUNCTION records_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '总账（records）的行不许删（%）：要彻底删除用 local-helper erase，它清空内容、留下行', TG_OP;
END $$;

CREATE TRIGGER records_append_only BEFORE DELETE OR TRUNCATE ON records
  FOR EACH STATEMENT EXECUTE FUNCTION records_append_only();
