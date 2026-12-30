"""以前程序写、用户也手改的文件（docs/ 下的 关于我.md、我的习惯.md、词典.md）怎么读。程序不再写它们，留下的归用户。

以前写出去的每一份末尾带一行版次（Obsidian 的注释，阅读时看不见）：%% 第 42 版 %%。这一行总在最末：存到一半断了、磁盘满了、清空了，缺的一定有它。
备份照它看文件到没到数据库记着的那一版（backup.py）；删除去掉它，看剩下的字（erase._copies）。
这一行在哪儿都认，和别的字写在同一行也认；去掉它剩下的都是用户的字。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

MARK = re.compile(r"%%[ \t]*第[ \t]*([0-9]{1,15})[ \t]*版[ \t]*%%")
_CUT = re.compile(r"(?:\A|(?<=\n))%(?:%(?: (?:第(?: (?:[0-9]+(?: (?:版(?: %?)?)?)?)?)?)?)?)?\Z")      # 版次那一行只写了前一截
SETTLE = 0.05                  # 刚动过的文件过多少秒再读


class Unreadable(ValueError):
    """文件不是文字：读不懂，不能当成没有字。"""


def mark(version: int) -> str:
    return f"%% 第 {version} 版 %%"


def bare(text: str) -> str:
    """去掉版次剩下的字。版次那一行断在中间的，那一截也去掉。"""
    return _CUT.sub("", MARK.sub("", text))


def read(path: Path) -> str:
    """文件的全文。编辑器存盘是先清空再写的：刚动过的、读的时候在变的，等它写完重读。真断在一半的照样读得到（断在一个字中间的，那半个字
    不算）。没有这个文件：FileNotFoundError；不是文字的（不是 UTF-8、夹着 \\0）：Unreadable。"""
    while True:
        a, raw, b = path.stat(), path.read_bytes(), path.stat()
        if (a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_ino, b.st_size, b.st_mtime_ns) and not 0 <= time.time() - b.st_mtime < SETTLE:
            if b"\0" in raw:
                raise Unreadable(f"{path.name} 读不懂：里面有不是文字的东西")
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError as e:
                if e.reason != "unexpected end of data":
                    raise Unreadable(f"{path.name} 读不懂：不是 UTF-8 的文字") from None
                return raw[:e.start].decode("utf-8-sig")
        time.sleep(SETTLE)
