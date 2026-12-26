"""Conservative disclosure checks for known private values. Never classify a control or an instruction."""

from __future__ import annotations

import re
import unicodedata
UNIT, PLACE = "单位名", "住址"
# 地址里的一截：带「区」「路」「花园」这类尾字的一段，剩下三个字以上的一段（「枫林湾 3 幢」），英文的隔着逗号的一段
BIT_ZH = re.compile(r"[一-鿿]{2,}?(?:街道|社区|大街|大道|胡同|花园|花苑|小区|公寓|新村|家园|嘉园|大厦|广场|[区县市镇乡村路街巷弄苑里])|[一-鿿]{3,}")
BIT_EN = re.compile(r"[A-Za-z][A-Za-z'’.-]*(?: [A-Za-z][A-Za-z'’.-]*)*")
NO_BIT = re.compile(r".{0,8}(?:高新|开发|工业园|经济)区|(?:单元|号楼|号院|楼层|房间|邮编|门牌|地址|住址|公司).*|.{0,2}小区|(?:flat|unit|apartment|apt|floor|room|house|building|postcode|near|the)\b.*", re.I)

def flat(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s)).casefold()


def common(a: str, b: str, length: int) -> bool:
    """Exact overlap for bounded disclosure checks, independent of word meanings."""
    if len(a) > len(b):
        a, b = b, a
    if len(a) < length:
        return False
    fragments = {a[i:i + length] for i in range(len(a) - length + 1)}
    return any(b[i:i + length] in fragments for i in range(len(b) - length + 1))


def copied(text: str, lines: list[str], *, address: bool) -> bool:
    """Conservatively protect strings actually read, including untyped legacy records.

    Check alphabetic tokens and contiguous CJK sequences. URL parameters\n    have no control binding, so protect even shorter untyped fragments. An overlap
    can withhold a disclosure, never prove a grant or identify what a value means.
    """
    target = flat(text)
    if not target:
        return False
    for line in lines:
        source = unicodedata.normalize("NFKC", line).casefold()
        # A mail domain is shared infrastructure. Protect the complete address
        # and its local part, without classifying unrelated users of one domain.
        source = re.sub(r"@[a-z0-9.-]+", " ", source)
        if any(len(w) >= 4 and w in target for w in re.findall("[a-z]+", source)):
            return True
        if any(common(target, group, 2 if address else 3) for group in re.findall("[一-鿿]{2,}", flat(source))):
            return True
    return False


def bits(place: str) -> list[str]:
    """一个地址里城市以下的几截：「苏州市姑苏区平江路 88 号」是「姑苏区」「平江路」。城市和更大的、几号几幢几室不要。"""
    from local_helper import open_names, pseudonym      # 加载要三分之一秒，关卡每一步都起一次，只在查“关于我”那一步用
    v = unicodedata.normalize("NFKC", place)
    for a, b in reversed(pseudonym._cities(v)):
        v = v[:a] + "，" + v[b:]
    return [x for x in (m.strip() for p in (BIT_ZH, BIT_EN) for m in p.findall(v)) if len(flat(x)) > (1 if re.search(r"[一-鿿]", x) else 4)
            and not NO_BIT.fullmatch(x) and not open_names.place(x) and not pseudonym.public(x)]


def latin(v: str) -> list[str]:
    """英文表上的写法：头两个字的拼音（南舟灯具公司是「Nanzhou Lighting」，平江路是「Pingjiang Road」）。不到五个字母的、是城市的不要。"""
    from pypinyin import lazy_pinyin

    from local_helper import open_names
    m = re.match(r"[一-鿿]{2}", v)
    x = "".join(lazy_pinyin(m[0])) if m and not open_names.place(m[0]) else ""
    return [x] if len(x) > 4 else []


def marks(facts: list[dict]) -> dict[str, list[list[str]]]:
    """记着的事（line，values）→ 他的单位名（一个单位的几种写法一组）、住处的一截。按已存类型保守处理，不读原话判断工作关系。values 还没填的一条跳过。"""
    from local_helper import open_names, pseudonym
    units, homes, other = [], [], []
    for e in facts:
        for t, v in ((x["type"], x["value"]) for x in e["values"] or []):
            if t in ("公司", "机构"):
                names = [v, *(x for x in pseudonym._aliases(t, v) if not open_names.place(x))]
                units.append(list(dict.fromkeys(names + [y for x in names for y in latin(x)])))
            elif t in ("地址", "地点"):
                homes += [[x, *latin(x)] for x in bits(v)]
            elif flat(v):
                other.append([v])
    return {UNIT: units, PLACE: homes, "已标记资料": other}


def bears(text: str, marks: dict[str, list[list[str]]]) -> list[str]:
    t = flat(text)
    return [k for k, groups in marks.items() if any(any(flat(x) in t for x in xs) for xs in groups)]
