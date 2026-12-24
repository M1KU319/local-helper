-- 028：总账的行只增不改。删行、清表、改一行，在库里就报错，不管是谁、从哪儿来（程序、psql、写错的脚本）。
-- 唯一的例外是彻底删除（local_helper/erase.py），它只有两种改法：
--   清空一行：内容、指纹换掉，写上是哪次删除（erased_by 从空变成编号）；别的一列都不动，清空过的再也不能动。
--   只删图：写上是哪次删除（image_erased_by 从空变成编号），别的一列都不动。
-- 以后的升级脚本要重算哪一列，自己先 ALTER TABLE records DISABLE TRIGGER records_erase_only，改完再打开。

CREATE FUNCTION records_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '总账（records）的行不许删（%）：要彻底删除用 local-helper erase，它清空内容、留下行', TG_OP;
END $$;

CREATE TRIGGER records_append_only BEFORE DELETE OR TRUNCATE ON records
  FOR EACH STATEMENT EXECUTE FUNCTION records_append_only();

CREATE FUNCTION records_erase_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  emptied text[] := ARRAY['payload', 'gone', 'content_sha256', 'erased_by'];
BEGIN
  IF OLD.erased_by IS NULL AND NEW.erased_by IS NOT NULL AND NEW.payload = '{}' AND NEW.gone
     AND NEW.content_sha256 = 'erased:' || OLD.seq AND to_jsonb(NEW) - emptied = to_jsonb(OLD) - emptied THEN
    RETURN NEW;
  END IF;
  IF OLD.erased_by IS NULL AND OLD.image_erased_by IS NULL AND NEW.image_erased_by IS NOT NULL
     AND to_jsonb(NEW) - 'image_erased_by' = to_jsonb(OLD) - 'image_erased_by' THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION '总账（records）的行不许改（编号 %）：要改就写一个新版本；要彻底删除用 local-helper erase', OLD.seq;
END $$;

CREATE TRIGGER records_erase_only BEFORE UPDATE ON records
  FOR EACH ROW EXECUTE FUNCTION records_erase_only();
