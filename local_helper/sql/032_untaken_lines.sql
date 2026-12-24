-- 032：记住的事的两个文件（026 的 memory_exports）再记两样（secretary/memory.py）。
ALTER TABLE memory_exports
    ADD COLUMN untaken jsonb NOT NULL DEFAULT '[]',   -- 写这一版时没收的几行，只记编号：那个编号有彻底删掉的字，分不清这一行是不是它。告诉过用户就清空
    ADD COLUMN front   text  NOT NULL DEFAULT '';     -- 文件最开头两行 --- 之间的几行（Obsidian 的文档属性），原文：只在文件里有，存到一半断了照它补回来
