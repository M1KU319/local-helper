"""转出的文字里“听着像词典里的名字”的地方：机器转写的人名常是读音对了、字挑错了（杭一舟 → 杭一周）。原文不改。
docs/语音转文字.md「词典里的名字」。

规矩（2026-12-09 量过，见文档）：
  · 只管词典（docs/词典.md）里 2–8 个汉字的写法：各节的真名、别名，和「待确认」里的（和秘书网关一样当名字；
    也在「不换」里的不算）。「不换」里的不认。
  · 读音一样，不看声调；两个字的名字要声调一样（轻声算对得上）。名字的字取各种读音，原文的字按上下文的读音（pypinyin）。
  · 原文那几个字本身就是词典里的写法、碰到词典里某个写法出现的地方、本身是常用词（jionlp 自带的词频表 idf.txt）：不算。
  · 两个字的名字：原文那两个字，头一个字和它前面的字、或者末一个字和它后面的字能拼成常用词的，不算
    （前后两个词各取一半凑出来的读音：「这里|压着」→ 里压、「到时|自己」→ 时自）。
  · 几处重叠的，留长的。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from functools import lru_cache
from pathlib import Path

from psycopg import Connection
from pypinyin import Style, pinyin

from . import dictionary
from .pseudonym import Dictionary, key

RULES = "same-sound-v2"    # 规矩改了就改这个：转写表里的名字跟着重算（voice.py）
HAN = re.compile(r"[一-鿿]+")
_READING = re.compile(r"([a-zü]+)([1-5]?)")


def _parse(s: str) -> tuple[str, int]:
    m = _READING.fullmatch(s.replace("v", "ü"))
    return (m[1], int(m[2] or 0)) if m else ("", -1)


@lru_cache(maxsize=1 << 14)
def _char(ch: str) -> tuple[tuple[str, int], ...]:
    """名字里一个字的各种读音：（拼音，声调；0 是轻声）。"""
    return tuple(dict.fromkeys(_parse(s) for s in pinyin(ch, style=Style.TONE3, heteronym=True,
                                                          neutral_tone_with_five=False)[0]))


@lru_cache(maxsize=1)
def common_words() -> frozenset[str]:
    """常用词：jionlp 自带的词频表（27 万词），只留 2–8 个汉字的。直接读文件，不加载 jionlp。"""
    path = Path(importlib.util.find_spec("jionlp").submodule_search_locations[0]) / "dictionary" / "idf.txt"
    with path.open(encoding="utf-8") as f:
        return frozenset(w for w in (line.split("\t", 1)[0] for line in f) if 2 <= len(w) <= 8 and HAN.fullmatch(w))


class Names:
    """一本词典里要认的名字（真名、别名）。fingerprint：这些写法和规矩的指纹，变了就重算（voice.py）。"""

    def __init__(self, dictionary: Dictionary):
        kept = {key(v) for v in dictionary.keep}
        pairs = {v: real for v, real in [(v, v) for v in dictionary.pending if key(v) not in kept]       # 后面的盖前面的：
                 + [(v, values[0]) for _, values in dictionary.entries for v in values]                     # 各节压过「待确认」
                 if 2 <= len(v) <= 8 and HAN.fullmatch(v)}
        self.fingerprint = hashlib.sha256(json.dumps([RULES, sorted(pairs.items())], ensure_ascii=False).encode()
                                          ).hexdigest()[:16]
        self.names = sorted(pairs)          # 要认的写法
        self._real = pairs
        self._exact = re.compile("|".join(map(re.escape, sorted(pairs, key=len, reverse=True)))) if pairs else None
        self._by_first: dict[str, list[tuple[str, list]]] = {}
        for v in pairs:
            forms = [_char(c) for c in v]
            for base in {b for b, _ in forms[0]}:
                self._by_first.setdefault(base, []).append((v, forms))

    def find(self, text: str) -> list[dict]:
        """听着像名字的地方，按位置：{heard: 原文里的写法, name: 词典里的写法, real: 那一行的真名（name 是别名时才有）,
        start, end}。"""
        if self._exact is None:
            return []
        exact, taken = bytearray(len(text)), bytearray(len(text))        # 每个字：就是名字的一部分；已经归了一处
        for m in self._exact.finditer(text):
            exact[m.start():m.end()] = b"\1" * len(m[0])
        common = common_words()
        hits = []
        for run in HAN.finditer(text):
            s = run.group()
            heard = [_parse(x[0]) for x in pinyin(s, style=Style.TONE3, neutral_tone_with_five=False)]
            for i, (base, _) in enumerate(heard):
                for v, forms in self._by_first.get(base, ()):
                    w = s[i:i + len(v)]
                    a, b = run.start() + i, run.start() + i + len(v)
                    if (len(w) < len(v) or w == v or w in common or any(exact[a:b])
                            or not all(_same(heard[i + k], forms[k], len(v) == 2) for k in range(len(v)))
                            or (len(v) == 2 and (text[max(a - 1, 0):a + 1] in common or text[b - 1:b + 1] in common))):
                        continue
                    hits.append({"heard": w, "name": v, **({"real": self._real[v]} if self._real[v] != v else {}),
                                 "start": a, "end": b})
        kept: list[dict] = []
        for h in sorted(hits, key=lambda h: (h["start"] - h["end"], h["start"])):
            if not any(taken[h["start"]:h["end"]]):
                taken[h["start"]:h["end"]] = b"\1" * (h["end"] - h["start"])
                kept.append(h)
        return sorted(kept, key=lambda h: h["start"])

    def pairs(self, text: str) -> list[dict]:
        """find 的结果，同一对（原文的写法、词典的写法）只留一次，按第一次出现的先后；不带位置。"""
        out: dict[tuple[str, str], dict] = {}
        for h in self.find(text):
            out.setdefault((h["heard"], h["name"]), {k: v for k, v in h.items() if k not in ("start", "end")})
        return list(out.values())


def _same(heard: tuple[str, int], forms: tuple[tuple[str, int], ...], tone: bool) -> bool:
    base, t = heard
    return any(b == base and (not tone or n == t or n == 0 or t == 0) for b, n in forms)


def load(conn: Connection, path: Path) -> Names:
    """要认的名字：和要换代号发出去时用的是同一本词典（dictionary.load：文件里的，加上总账里判过的；读不了报错）。"""
    return Names(dictionary.load(conn, path))
