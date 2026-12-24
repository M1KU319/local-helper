"""切词：中文按“单字 + 相邻两字”，英文和数字按词。

入库和查询用同一套切法，结果直接写成 PostgreSQL 的 tsvector / tsquery，
不经过数据库自带的分词器，所以结果不随数据库的区域设置变化。

位置规则：一个英文/数字词占一个位置；一个汉字占一个位置，
单字和以它开头的两字词共用这个位置。例如“电子客票”：
    电(1) 电子(1) 子(2) 子客(2) 客(3) 客票(3) 票(4)

号码（快递单号、电话、订单号）有人分几组写、有人连着写：正文里分着写的，紧挨着的几组连起来的样子也各算一个词，占第一组的位置
（“QH7 TRK”另有 qh7trk）；查的词里分着写的，连起来的样子也算对上。这样两边怎么写都搜得到。
"""

from __future__ import annotations

import re
import unicodedata

# 汉字、假名、谚文
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿ가-힯]")

MAX_POSITION = 16383          # tsvector 的位置上限
MAX_POSITIONS_PER_LEXEME = 256
SEGMENT_CHARS = 4000          # 长文切段，保证位置不超上限
SEGMENT_OVERLAP = 200
MAX_WORD = 200

# 号码的一组：带数字的，或者几个大写字母（正文里平常的英文词不算；查的词可以是小写的）。中间隔一个空格或者横线。
# 前面不接着字母、数字：很长的一串只从头看一次
_DIGITS = r"(?=[A-Za-z]*+\d)[A-Za-z0-9]++"
_GROUP = re.compile(rf"(?<![A-Za-z0-9])(?:[A-Z]{{1,4}}|{_DIGITS})")
_ASKED = re.compile(rf"(?<![A-Za-z0-9-])(?:{_DIGITS}|[A-Za-z]{{1,4}}(?![A-Za-z0-9]))(?:-(?:{_DIGITS}|[A-Za-z]{{1,4}}(?![A-Za-z0-9])))*+")
GROUPS, SHORTEST, LONGEST = 6, 6, 24         # 一个号码最多几组，连起来几个字到几个字


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _spans(text: str) -> list[tuple[str, int, int]]:
    """连续片段在 text（NFKC 以后的）里的起止：('cjk' 或 'word', 起, 止)。标点和空白是分隔。"""
    out: list[tuple[str, int, int]] = []
    kind, start = None, 0
    for i, ch in enumerate(text):
        k = "cjk" if _CJK.match(ch) else "word" if ch.isalnum() else None
        if k != kind:
            if kind:
                out.append((kind, start, i))
            kind, start = k, i
    if kind:
        out.append((kind, start, len(text)))
    return out


def runs(text: str) -> list[tuple[str, str]]:
    """把文字切成连续片段：('cjk', '电子客票') 或 ('word', 'ca1234')。"""
    text = unicodedata.normalize("NFKC", text)
    return [(kind, text[a:b].lower()) for kind, a, b in _spans(text)]


def _number(groups: list[str]) -> str | None:
    """几组连起来是不是一个号码：有数字，长短合适。"""
    s = "".join(groups).lower()
    return s if SHORTEST <= len(s) <= LONGEST and any(c.isdigit() for c in s) else None


def numbers(text: str) -> list[str]:
    """text 里分几组写的号码，各自连起来的样子。"""
    out, near, end, text = [], [], 0, unicodedata.normalize("NFKC", text)
    for kind, a, b in [*_spans(text), ("", len(text), len(text))]:
        part = _GROUP.fullmatch(text, a, b)
        if near and not (part and text[end:a] in (" ", "-")):
            out += [n for n in [_number(near)] if n and len(near) > 1]
            near = []
        if part:
            near, end = [*near, part[0]], b
    return out


def positioned_tokens(text: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    pos, near, end = 0, [], 0                       # near：号码里紧挨着的前几组（写法，位置）；end：最后一组到哪儿
    text = unicodedata.normalize("NFKC", text)
    for kind, a, b in _spans(text):
        run = text[a:b].lower()
        if kind == "word":
            pos += 1
            out.append((run[:MAX_WORD], pos))
            if _GROUP.fullmatch(text, a, b):
                near = [*(near if text[end:a] in (" ", "-") else []), (run, pos)][-GROUPS:]
                out += [(n, near[i][1]) for i in range(len(near) - 1) if (n := _number([x for x, _ in near[i:]]))]
                end = b
        else:
            for i, ch in enumerate(run):
                pos += 1
                out.append((ch, pos))
                if i + 1 < len(run):
                    out.append((run[i : i + 2], pos))
    return out


def _quote(lexeme: str) -> str:
    return "'" + lexeme.replace("\\", "\\\\").replace("'", "''") + "'"


def to_tsvector_literal(text: str) -> str:
    by_lexeme: dict[str, list[int]] = {}
    for lexeme, pos in positioned_tokens(text):
        if pos > MAX_POSITION:
            break
        lst = by_lexeme.setdefault(lexeme, [])
        if len(lst) < MAX_POSITIONS_PER_LEXEME:
            lst.append(pos)
    return " ".join(
        f"{_quote(lex)}:{','.join(map(str, poss))}" for lex, poss in sorted(by_lexeme.items())
    )


def segments(text: str) -> list[str]:
    if len(text) <= SEGMENT_CHARS:
        return [text]
    out, start = [], 0
    while start < len(text):
        out.append(text[start : start + SEGMENT_CHARS])
        start += SEGMENT_CHARS - SEGMENT_OVERLAP
    return out


def phrase_query(term: str) -> str | None:
    """一个查询词 → 要求各部分按原顺序紧挨着出现的 tsquery 片段。

    生成的是从左到右的一条链：L1 <d2> L2 <d3> L3 …，d 是相邻两个词的位置差。
    """
    chain: list[tuple[str, int]] = []      # (词, 与前一个词的位置差)
    prev_multi_cjk = False
    for kind, run in runs(term):
        # 多字中文片段的最后一个两字词停在倒数第二个字上，所以到下一片段要多隔 1
        gap = 2 if prev_multi_cjk else 1
        if kind == "word":
            chain.append((run[:MAX_WORD], gap))
            prev_multi_cjk = False
        elif len(run) == 1:
            chain.append((run, gap))
            prev_multi_cjk = False
        else:
            for i in range(len(run) - 1):
                chain.append((run[i : i + 2], gap if i == 0 else 1))
            prev_multi_cjk = True
    if not chain:
        return None
    q = _quote(chain[0][0])
    for lexeme, dist in chain[1:]:
        q += (" <-> " if dist == 1 else f" <{dist}> ") + _quote(lexeme)
    return q


def build_tsquery(q: str, synonyms: dict[str, list[str]] | None = None) -> str | None:
    """查询语法：空格 = 并且；| = 或者。例：`机票|航班 上海`。

    synonyms：某个词单独出现（没有写 |）时，自动加上它的同义词。
    分几组写的号码（`JD 0123 4567`、`KJT-26-11873`）：连起来的那个词在，它盖着的每一组就都算在。
    """
    synonyms = synonyms or {}
    groups: list[list[str]] = []
    parts: list[list[str]] = []           # 每一组要是号码的一截，它是哪几节；不是的是空的
    for group in q.split():
        alts = [a for a in group.split("|") if a]
        if len(alts) == 1 and normalize(alts[0]) in synonyms:
            alts = alts + synonyms[normalize(alts[0])]
        coded = [m[0].split("-") if (m := _ASKED.fullmatch(unicodedata.normalize("NFKC", a))) else [] for a in alts]
        phrases = [p for p in (phrase_query(a) for a in alts) if p]
        if phrases:
            groups.append(phrases + [_quote(n) for x in coded if len(x) > 1 and (n := _number(x))])
            parts.append(coded[0] if len(alts) == 1 else [])
    for i in range(len(groups)):
        for j in range(i + 2, min(len(groups), i + GROUPS) + 1):
            if not all(parts[i:j]):
                break
            if n := _number([x for p in parts[i:j] for x in p]):
                for g in groups[i:j]:
                    g.append(_quote(n))
    return " & ".join("(" + " | ".join(f"({p})" for p in g) + ")" for g in groups) if groups else None


def query_terms(q: str, synonyms: dict[str, list[str]] | None = None) -> list[str]:
    """查询里出现的全部原始词（含同义词），用来在正文里定位摘要。"""
    synonyms = synonyms or {}
    out: list[str] = []
    for group in q.split():
        alts = [a for a in group.split("|") if a]
        if len(alts) == 1 and normalize(alts[0]) in synonyms:
            alts = alts + synonyms[normalize(alts[0])]
        out.extend(alts)
    return out + numbers(q)
