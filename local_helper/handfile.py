"""程序写、用户也手改的文件（docs/ 下的 关于我.md、我的习惯.md、词典.md）怎么读、怎么换。

程序写出去的每一份末尾带一行版次（Obsidian 的注释，阅读时看不见）：%% 第 42 版 %%。用户存盘时这一行跟着回来，程序就知道他是在哪一份上改的：
编辑器里开着旧的一份再存盘，少了的不一定是他删的（secretary/memory.py、dictionary.py 各自照版次比）。
这一行在哪儿都认，和别的字写在同一行也认；去掉它剩下的都是用户的字。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

_MARK = re.compile(r"%%[ \t]*第[ \t]*([0-9]{1,15})[ \t]*版[ \t]*%%")
SETTLE = 0.05                  # 刚动过的文件过多少秒再读


def mark(version: int) -> str:
    return f"%% 第 {version} 版 %%"


def versions(text: str) -> set[int]:
    """文件里写着的版次：平常一个；他删了那一行是空的，几份拼在一起是几个。"""
    return {int(m[1]) for m in _MARK.finditer(text)}


def bare(text: str) -> str:
    """去掉版次剩下的字。"""
    return _MARK.sub("", text)


def read(path: Path) -> str:
    """文件的全文。编辑器存盘是先清空再写的：刚动过的、读的时候在变的，等它写完重读，读到一半的不能当成他删了。断在一个字中间的，那半个字不算
    （断过的文件末尾没有版次，不会被当成完整的）。没有这个文件：FileNotFoundError；不是 UTF-8 的：UnicodeDecodeError。"""
    while True:
        a, raw, b = path.stat(), path.read_bytes(), path.stat()
        if (a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_ino, b.st_size, b.st_mtime_ns) and not 0 <= time.time() - b.st_mtime < SETTLE:
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError as e:
                if e.reason != "unexpected end of data":
                    raise
                return raw[:e.start].decode("utf-8-sig")
        time.sleep(SETTLE)


def swap(path: Path, seen: str | None, text: str) -> bool:
    """整个换成 text：先写临时文件、落盘，再改名，断在哪一步文件都是完整的一份。seen：刚才读到的（没有这个文件是 None）；换之前再读一眼，
    用户又存过盘了就不换，返回 False：重新读过再来。"""
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    if (read(path) if path.exists() else None) != seen:
        tmp.unlink()
        return False
    os.replace(tmp, path)
    return True
