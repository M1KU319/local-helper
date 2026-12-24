"""一段字里带没带着他的一件事。gate.py 用。只认字，不叫模型。

  traces(text, line, inside)    带着这一条里的东西：整个就在那一条里；或者那一条里不寻常的一截（四个字以上、病名和案底这样的字、少见的词、三位以上的数、整个日期）
  rare(chunk)                   这一截寻不寻常
号码不在这里，gate.strays 管。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

from orders import flat

DAY = re.compile(r"\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}|\d{1,2}\D{1,3}\d{1,2}\D{1,3}\d{4}|(?<!\d)(?:19|20)\d{6}(?!\d)")                       # 夹在一段字里的一个日期
# 不到四个字，可是说出去就不是小事的
GRAVE = re.compile(r"病|癌|瘤|炎|孕|流产|残疾|过敏|哮喘|癫痫|[抑躁]郁|艾滋|梅毒|案底|前科|判刑|坐牢|拘留|酒驾|醉驾|拒签|遣返|负债|破产|离婚|asthma|cancer|diabet|epilep|\bhiv\b|depress|pregnan|hepatit|bankrupt|divorc|convict", re.I)


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace("’", "'")


def rare(chunk: str) -> bool:
    """不寻常的一截：碰巧一样的可能不大。常见的词、公开的地名（旅游、上海）不算。"""
    if re.fullmatch(r"[\d\W]+", chunk):
        return not re.fullmatch(r"(?:19|20)\d\d", chunk)
    if len(chunk) > 3 and not chunk.isascii() or GRAVE.search(chunk):
        return True
    from local_helper import open_names, pseudonym      # 加载要大半秒，用得着才加载
    return not (open_names.place(chunk) or pseudonym.public(chunk) or chunk.casefold() in pseudonym._english() or pseudonym._words().get(chunk, 99) < 9)


def traces(text: str, line: str, inside: Callable[[str, str], bool]) -> bool:
    if not (t := flat(text)) or len(t) < 2 or t.isdigit() and len(t) < 3:
        return False
    if inside(text, line):
        return t.isdigit() or rare(t)
    if any(inside(m[0], line) for m in DAY.finditer(norm(text))):
        return True
    words = [m[0] for m in re.finditer(r"[一-鿿]+|[a-z]{4,}|\d{3,}", norm(line).casefold())]
    chunks = [w for w in words if w.isascii() and w in t] + [w[a:b] for w in words if not w.isascii() for a in range(len(w)) for b in range(a + 2, min(len(w), a + 8) + 1) if w[a:b] in t]
    return any(map(rare, sorted(set(chunks), key=len, reverse=True)))
