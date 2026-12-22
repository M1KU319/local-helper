-- 022：Windows 那台换了运行框架（Basalt，docs/模型接口.md），同一个模型的型号名变了。
-- 型号名写在这三个投影器的指纹开头，指纹一变就清空重做；模型没变，写好的描述、总结、扫过的名字留着：只把指纹里的旧名字换成新的。
UPDATE projections SET fingerprint = replace(fingerprint, 'qwen4-35b-a3b-ud-iq3_xxs|', 'qwen4-35b-a3b|')
WHERE name IN ('screen_descriptions', 'screen_summaries', 'name_scan')
  AND starts_with(fingerprint, 'qwen4-35b-a3b-ud-iq3_xxs|');
