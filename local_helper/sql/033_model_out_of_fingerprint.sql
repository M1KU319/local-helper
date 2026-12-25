-- 033：看图描述、总结、扫名字的指纹里不再有型号（models.py：哪件活用哪个型号随时能换）。写好的留着，换型号只管以后的。
-- 指纹一变就清空重做，所以把记着的指纹开头那一段型号去掉（「型号|width=…」→「width=…」），这一次升级也不重做。
UPDATE projections SET fingerprint = substr(fingerprint, strpos(fingerprint, '|') + 1)
WHERE name IN ('screen_descriptions', 'screen_summaries', 'name_scan') AND fingerprint ~ '^[^|=]+\|';
