"""切词：中文按“单字 + 相邻两字”，英文和数字按词。

入库和查询用同一套切法，结果直接写成 PostgreSQL 的 tsvector / tsquery，
不经过数据库自带的分词器，所以结果不随数据库的区域设置变化。

位置规则：一个英文/数字词占一个位置；一个汉字占一个位置，
单字和以它开头的两字词共用这个位置。例如“电子客票”：
    电(1) 电子(1) 子(2) 子客(2) 客(3) 客票(3) 票(4)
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


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def runs(text: str) -> list[tuple[str, str]]:
    """把文字切成连续片段：('cjk', '电子客票') 或 ('word', 'ca1234')。标点和空白是分隔。"""
    out: list[tuple[str, str]] = []
    kind, buf = None, []
    for ch in normalize(text):
        if _CJK.match(ch):
            k = "cjk"
        elif ch.isalnum():
            k = "word"
        else:
            k = None
        if k != kind and buf:
            out.append((kind, "".join(buf)))  # type: ignore[arg-type]
            buf = []
        kind = k
        if k:
            buf.append(ch)
    if buf:
        out.append((kind, "".join(buf)))  # type: ignore[arg-type]
    return out


def positioned_tokens(text: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    pos = 0
    for kind, run in runs(text):
        if kind == "word":
            pos += 1
            out.append((run[:MAX_WORD], pos))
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
    """
    synonyms = synonyms or {}
    groups: list[str] = []
    for group in q.split():
        alts = [a for a in group.split("|") if a]
        if len(alts) == 1 and normalize(alts[0]) in synonyms:
            alts = alts + synonyms[normalize(alts[0])]
        phrases = [p for p in (phrase_query(a) for a in alts) if p]
        if phrases:
            groups.append("(" + " | ".join(f"({p})" for p in phrases) + ")")
    return " & ".join(groups) if groups else None


def query_terms(q: str, synonyms: dict[str, list[str]] | None = None) -> list[str]:
    """查询里出现的全部原始词（含同义词），用来在正文里定位摘要。"""
    synonyms = synonyms or {}
    out: list[str] = []
    for group in q.split():
        alts = [a for a in group.split("|") if a]
        if len(alts) == 1 and normalize(alts[0]) in synonyms:
            alts = alts + synonyms[normalize(alts[0])]
        out.extend(alts)
    return out
