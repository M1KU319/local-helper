-- 026：程序写、用户也手改的文件（docs/ 下的 关于我.md、我的习惯.md、词典.md）：程序写出去的每一份末尾带版次（local_helper/handfile.py）。

-- 记住的事的两个文件，每写一次是一版。用户存盘时带着版次回来，读回就照他改的那一版比（secretary/memory.py 的 read_back）：程序没写完的、
-- 后来才加的，不当成他删的。只存编号和摘要，不存原文；彻底删一条时它在这里的也删掉。
CREATE TABLE memory_exports (
    kind     text        NOT NULL,               -- chat.fact（关于我.md）、chat.habit（我的习惯.md）
    version  bigint      NOT NULL,
    made_at  timestamptz NOT NULL DEFAULT now(),
    placed   boolean     NOT NULL DEFAULT false, -- 换成文件了（先写这一行、再换文件；断在中间是 false）
    lines    jsonb       NOT NULL,               -- 写出去时有哪几条：编号 → [那一行的摘要, 节的摘要]
    seen     jsonb,                              -- 他在这一版上改过、读回了：读到的那一份有哪几条（没编号的新行记上刚发的编号）；没改过是 NULL
    restored integer     NOT NULL DEFAULT 0,     -- 写这一版时补回去了几条（那时的文件没带版次，可能没存完整）；告诉过用户就清零
    PRIMARY KEY (kind, version)
);

-- 词典.md 最后一次完整的样子（dictionary.tend）：文件没了、存到一半断了，照它补回来。他自己手写的名字只在那个文件里，总账里没有。
-- 只有一行，文件一变就跟着换，不留旧的。
CREATE TABLE dictionary_copy (
    one  boolean PRIMARY KEY DEFAULT true CHECK (one),
    text text    NOT NULL
);
