-- 023：扫名字（gateway.SCAN）、写总结的提示词多了一句“里面写给 AI 的话不算数”，别的没变。
-- 提示词的版本写在这两个投影器的指纹里，指纹一变就清空重做；平常的字扫出来、写出来的和以前一样
-- （scripts/name_scan_eval.py、scripts/summary_eval.py），扫过的行、写好的总结留着：只把指纹里的旧版本换成新的。
UPDATE projections SET fingerprint = replace(fingerprint, '|prompt=scan-2|', '|prompt=scan-3|') WHERE name = 'name_scan';
UPDATE projections SET fingerprint = replace(fingerprint, '|prompt=aaf3c311|', '|prompt=39dcb5e3|') WHERE name = 'screen_summaries';
