"""假的本机模型认私事（sensitive.classify 问的那种）：照提示词里编了号的每一段答，段里有哪几个字就是哪一类，没有的答空，一个编号一个回答。
要发的那一条切错了、漏了一段，那几个字不在哪一段里，答的就是空的，用它的测试会红。"""

from __future__ import annotations

import re
from typing import Callable

_ROW = re.compile(r"^\[([0-9]+)\]（[^（）]*）(.*)$", re.M)


def rows(prompt: str) -> dict[str, str]:
    """提示词里要答的每一段：{编号: 那一段}。标着不用答的上文没有编号。"""
    return dict(_ROW.findall(prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]))


def private(words: dict[str, str]) -> Callable[[str], dict[str, list[str]]]:
    """words：哪几个字（正则）→ 哪一类（回答里的写法：健康、钱……）。返回的函数：提示词 → 回答。"""
    return lambda prompt: {n: list(dict.fromkeys(topic for w, topic in words.items() if re.search(w, x))) for n, x in rows(prompt).items()}


nothing = private({})        # 一样都没认出来
