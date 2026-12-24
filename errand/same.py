"""填的和网页上写的是不是一回事。check.py（核对页上的和填的一不一样）、kept.py（填过的格子变没变）都用它。只认字，不叫模型。

  same(a, b, name_a, name_b)   True 一样，False 不一样，None 看不出。name 是那一边的格子叫什么，只用来认没写出来的单位
  found(x)     一段字里的每个日期：在哪儿，有哪几种读法；dates(x) 只要读法
  one_day(a, b)  dates 认出的两个日期是不是同一天，也是三种答案
  day_in(value, line, asked)  填的整个是一个日期：依据那一句里有没有这一天
  pieces(line)   一句里说到的月、日各是哪几个：年月日拆成几格填的时候用
  same_phone(a, b)  两个电话是不是同一个号，也是三种答案

一样：去掉全半角、大小写、空白、分隔标点的差别以后逐字相等；或者只差在证明得了的写法上：
  日期、时刻   两边都只有一种读法，读出来是同一天、同一刻（2027-02-06 和 6 Feb 2027，14:30 和 下午 2:30）
  数和钱       按十进制比（1200 元和 ¥1,200.00），币种不能对不上；$ 当美元、元和 ¥ 当人民币。只有一边写了是哪种钱、多长时间（50 美元和 50，12 个月和 12）：
               没写的那一边，格子名里写着同一个单位才算一样，写着另一个的不一样，没写的看不出
  电话         国家码和后面那段都一样；没写国家码的那一边，写法看得出是哪国的才算（HOME）
  证件号、编号  去掉空格、连字符以后逐字一样；字母、开头的 0、末尾的 + 和 - 都算数（血型 A-、成绩 B+）
  多出来的     只能是 TITLES、COUNTRY、UNIT 这几张表里的：称呼、国家名、数个数的单位（2 和 2 人）；两边都写了的要是同一个
不一样：两边写的对不上（数、顺序、字母、名字不同）。
看不出：一个含着另一个（502 和 3 号楼 502，张三 和 张三丰）；一边有几种读法（03/04/2026，没写年的 2月6日）；一边打了星号；
  $ 和港币、元和日元这样可能是同一种钱的；一边没写国家码、看不出是哪国的电话；称呼不是同一个（Dr Li 和 Mr Li）；
  一边中文一边英文；同样几个词先后不同。要给他看两边各是什么，不能当成一样，也不能说填错了。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import date
from decimal import Decimal

HAN = "一-鿿"

# ───────────── 日期、时刻 ─────────────

MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MON = r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
DATE = re.compile(rf"(?<!\d)(?P<y>\d{{4}})\s*[-/.年]\s*(?P<m>\d{{1,2}})\s*[-/.月]\s*(?P<d>\d{{1,2}})(?!\d)\s*[日号]?"
                  rf"|(?<!\d)(?P<m2>\d{{1,2}})\s*月\s*(?P<d2>\d{{1,2}})\s*[日号]"
                  rf"|(?<!\d)(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?(?P<b3>{MON})\b\.?,?(?:\s*(?P<y3>\d{{4}}))?"
                  rf"|\b(?P<b4>{MON})\b\.?\s*(?P<d4>\d{{1,2}})(?!\d)(?:st|nd|rd|th)?\b,?(?:\s*(?P<y4>\d{{4}}))?"
                  rf"|(?<!\d)(?P<a5>\d{{1,2}})\s*(?P<s5>[-/.])\s*(?P<b5>\d{{1,2}})\s*(?P=s5)\s*(?P<y5>(?:19|20)\d{{2}})(?!\d)"
                  rf"|(?<![\d./-])(?P<a6>\d{{1,2}})(?P<s6>[-/.])(?P<b6>\d{{1,2}})(?P=s6)(?P<c6>\d{{2}})(?![\d./-])"
                  rf"|(?<!\d)(?P<y7>(?:19|20)\d{{2}})\s*(?:年\s*(?P<m7>\d{{1,2}})\s*月份?|[-/.](?P<n7>\d{{1,2}})(?![\d./-]))|\b(?P<b8>{MON})\b\.?,?\s*(?P<y8>(?:19|20)\d{{2}})(?!\d)", re.I)
WEEK = re.compile(rf"(?:周|星期|礼拜)(?P<z>[一二三四五六日天])|\b(?P<e>mon|tue|wed|thu|fri|sat|sun)(?:s|nes|rs|ur)?(?:day)?\b", re.I)
TIME = re.compile(r"(?P<z>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上)?\s*(?<![\d:.])(?P<h>\d{1,2})\s*(?::\s*(?P<m>\d{2})(?::(?P<s>\d{2}))?|[点时]\s*(?:(?P<m2>\d{1,2})\s*分?|(?P<half>半)|整)?)(?![\d:])\s*(?P<e>[ap]\.?m\b\.?)?"
                  r"|(?<![\d:.])(?P<h2>\d{1,2})\s*(?P<e2>[ap]\.?m\b\.?)", re.I)
BETWEEN = re.compile(r"\s*(?:从|自|from)?\s*(?:-|至|到|to|until|through)\s*(?:止|为止)?\s*", re.I)      # 两个日期、两个时刻中间：从哪天到哪天


def real(y: int | None, m: int, d: int | None) -> bool:
    try:
        date(2024 if y is None else y, m, 1 if d is None else d)      # 没写年的，2 月 29 日也算有；写了 0 日的不是日期
    except ValueError:
        return False
    return True


def read(m: re.Match) -> set[tuple[int | None, int, int | None]]:
    """一处日期的几种读法（年, 月, 日），没写的是 None。01/02/2027 日月、月日两种都算；没有这一天的读法不算。"""
    g = {k: int(v) if v and v.isdecimal() else v for k, v in m.groupdict().items()}
    if g["y"]:
        out = {(g["y"], g["m"], g["d"])}
    elif g["m2"]:
        out = {(None, g["m2"], g["d2"])}
    elif g["b3"] or g["b4"]:
        b, d, y = (g["b3"], g["d3"], g["y3"]) if g["b3"] else (g["b4"], g["d4"], g["y4"])
        out = {(y, MONTHS[b[:3].casefold()], d)}
    elif g["y5"]:
        out = {(g["y5"], g["b5"], g["a5"]), (g["y5"], g["a5"], g["b5"])}
    elif g["s6"]:                                               # 年只写两位：哪一个是年也说不准
        a, b, c = g["a6"], g["b6"], g["c6"]
        out = {(century + y, m, d) for century in (1900, 2000) for y, m, d in ((c, b, a), (c, a, b), (a, b, c))}
    else:
        out = {(g["y7"], g["m7"] or g["n7"], None) if g["y7"] else (g["y8"], MONTHS[g["b8"][:3].casefold()], None)}
    return {x for x in out if real(*x)}


def found(x: str) -> list[tuple[re.Match, set]]:
    return [(m, r) for m in DATE.finditer(x) if (r := read(m))]


def dates(x: str) -> list[set[tuple[int | None, int, int | None]]]:
    """字里的每个日期：几种读法。"""
    return [r for _, r in found(x)]


def one_day(a: set, b: set) -> bool | None:
    """两个日期（各是几种读法）是不是同一天。没写年、有几种读法、只写到月的：对得上也只是看不出。"""
    if not any(all(x is None or y is None or x == y for x, y in zip(p, q)) for p in a for q in b):
        return False
    return True if a == b and len(a) == 1 and all((y, d) != (None, None) for y, _, d in a) and all(y is not None for y, _, _ in a) else None


DAY_FIRST = re.compile(r"\bd{1,2}\s?[-/. ]\s?m{1,2}\s?[-/. ]\s?y{2,4}\b|日\s?[-/]\s?月\s?[-/]\s?年", re.I)       # 格子上写着日在前、月在前
MONTH_FIRST = re.compile(r"\bm{1,2}\s?[-/. ]\s?d{1,2}\s?[-/. ]\s?y{2,4}\b|月\s?[-/]\s?日\s?[-/]\s?年", re.I)


def day_in(value: str, line: str, asked: str = "") -> bool | None:
    """value 整个是一个日期：它写出来的几截（年、月、日），这一句里有没有哪个日期一截不差都有。value 不是一个日期：None。
    01/03/2027 有两种读法，格子上写着哪个在前（asked）的照它读；没写的，那一句里也得是这样写的才算。那一句里没写年、有几种读法的，看不出，不算。"""
    got = found(value)
    if len(got) != 1 or got[0][0][0].strip() != value.strip():
        return None
    m, mine = got[0]
    if m["y5"] and (first := DAY_FIRST.search(asked) and (m["b5"], m["a5"]) or MONTH_FIRST.search(asked) and (m["a5"], m["b5"])):
        mine = {r for r in mine if (r[1], r[2]) == (int(first[0]), int(first[1]))}
    numbers = lambda x: [int(n) for n in re.findall(r"\d+", x[0])]          # noqa: E731
    return any(mine == r and numbers(m) == numbers(x) if len(mine) != 1 else len(r) == 1 and all(p is None or p == q for p, q in zip(*mine, *r)) for x, r in found(line))


def pieces(line: str) -> dict[str, set[int]]:
    """一句里说到的月（m）、日（d）各是哪几个。有几种读法的日期（01/03/2027）分不出，两样都不算。"""
    got = dates(line)
    sure = lambda k: {x for r in got if len(v := {p[k] for p in r}) == 1 for x in v if x}          # noqa: E731
    return {"m": sure(1) | {int(x) for x in re.findall(r"(?<!\d)(\d{1,2})\s*月", line)} | {MONTHS[x[:3].casefold()] for x in re.findall(rf"\b(?:{MON})\b", line, re.I) if x != "may"},
            "d": sure(2) | {int(x) for x in re.findall(r"(?<!\d)(\d{1,2})\s*[日号](?![楼院馆线门桌房游内间元圆])", line)}}


def clock(m: re.Match) -> set[tuple[int, int, int]]:
    """一处时刻的几种读法（时, 分, 秒）。没写上午下午的 2:30 有两种；写成 02:30、14:30 的只有一种。"""
    g = m.groupdict()
    h, mark = int(g["h"] or g["h2"]), (g["e"] or g["e2"] or "")[:1].casefold() or g["z"]
    minute, second = 30 if g["half"] else int(g["m"] or g["m2"] or 0), int(g["s"] or 0)
    if mark in ("a", "p"):
        hours = {h % 12 + 12 * (mark == "p")} if h <= 12 else {h}
    elif mark == "中午":
        hours = {h if h >= 11 else h + 12}
    elif mark and h == 12:                                      # 上午 12 点、晚上 12 点：中午还是半夜说不准
        hours = {0, 12}
    elif mark:
        hours = {h + 12 if h < 12 and mark in ("下午", "傍晚", "晚上") else h}
    else:
        hours = {h} if h == 0 or h > 12 or (g["h"] or "").startswith("0") else {h, (h + 12) % 24}
    return {(x, minute, second) for x in hours if x < 24 and minute < 60 and second < 60}


# ───────────── 电话 ─────────────

PHONE = re.compile(r"(?<!\d)(?:\+|00)?\(?\d(?:[ .()-]{0,2}\d){6,14}(?!\d)")
CC = re.compile(r"1|7|2[07]|3[0-469]|4[013-9]|5[1-8]|6[0-6]|8[1246]|9[0-58]|\d{3}")      # 国家码（ITU E.164）：一位、两位的就这些，别的都是三位


HOME = [("86", re.compile(r"1[3-9]\d{9}")), ("44", re.compile(r"0(?!10)\d{9,10}"))]      # 没写国家码的，数字是这样的看得出是哪国的：中国的手机号，英国带 0 的
AREA = re.compile(r"\(?0\d{2,3}[\s)-]+\d{7,8}")                                            # 区号加七八位：中国的固定电话这样写，英国的也有人这样写，看不出


def phone(s: str) -> tuple[str | None, str, str, bool]:
    """一个电话读成（国家码，后面那段，全部的数字，国家码是不是写着的）：+44 (0)7700 900123、0044…、447700900123 是 44 和 7700900123，写着的；
    07700900123 是一样的两段，看出来的；看不出哪国的，国家码是 None。"""
    d = re.sub(r"\D", "", s)
    abroad, d = "+" in s or d.startswith("00"), d.removeprefix("00")
    if abroad or re.fullmatch(r"861[3-9]\d{9}|44[1-9]\d{9}", d):
        cc = CC.match(d)
        return (cc[0], d[cc.end():].removeprefix("0"), d, True) if cc else (None, d, d, False)
    return None if AREA.fullmatch(s) else next((k for k, p in HOME if p.fullmatch(d)), None), d.removeprefix("0"), d, False


def same_phone(a: str, b: str) -> bool | None:
    """是不是同一个号。后面那段一样、国家码不同的：两边的国家码都写着，或者是手机号，不是同一个；带 0 的，别的国家也这样写，看不出。"""
    if not PHONE.fullmatch(a) or not PHONE.fullmatch(b):
        return False
    (ca, ra, da, wa), (cb, rb, db, wb) = phone(a), phone(b)
    if ra != rb and da != db:
        return False
    if ca is None or cb is None or da == db and ca != cb:       # 13800138000 和 +1 380 013 8000：数字全一样
        return None
    if ca == cb:
        return ra == rb
    return None if not wa and da != ra or not wb and db != rb else False


# ───────────── 多出来也不算不一样的 ─────────────

TITLES = {"先生": ("mr", "男"), "女士": ("ms", "女"), "小姐": ("miss", "女"), "mr": ("mr", "男"), "mrs": ("mrs", "女"), "ms": ("ms", "女"), "miss": ("miss", "女"), "sir": ("sir", "男"), "madam": ("madam", "女"),
          "mx": ("mx", ""), "dr": ("dr", ""), "prof": ("prof", ""), "professor": ("prof", "")}      # 是哪一个称呼，说的是男是女
_T_EN = "|".join(sorted((t for t in TITLES if t.isascii()), key=len, reverse=True))
TITLE = re.compile(rf"^(?P<a>{_T_EN})\b\.?\s+(?=\S)|(?<=\S)[\s,(]+(?P<b>{_T_EN})\b\.?\)?$|(?<=[^\s(])[\s(]*(?P<c>先生|女士|小姐)\)?$")
COUNTRY = {"中国": r"中国|中华人民共和国|china|(?:the )?people's republic of china|prc|chn", "英国": r"英国|(?:the )?united kingdom|great britain|uk|u\.k\.|gbr", "美国": r"美国|(?:the )?united states(?: of america)?|usa|us|u\.s\.(?:a\.)?",
           "日本": r"日本|japan|jpn", "韩国": r"韩国|south korea|republic of korea|kor", "法国": r"法国|france|fra", "德国": r"德国|germany|deu", "意大利": r"意大利|italy|ita", "西班牙": r"西班牙|spain|esp",
           "荷兰": r"荷兰|(?:the )?netherlands|nld", "瑞士": r"瑞士|switzerland|che", "爱尔兰": r"爱尔兰|ireland|irl", "加拿大": r"加拿大|canada", "澳大利亚": r"澳大利亚|australia|aus", "新西兰": r"新西兰|new zealand|nzl",
           "新加坡": r"新加坡|singapore|sgp", "马来西亚": r"马来西亚|malaysia|mys", "泰国": r"泰国|thailand|tha", "印度": r"印度|india", "俄罗斯": r"俄罗斯|russia|rus"}
_C = "|".join(COUNTRY.values())
OF = re.compile(rf"^(?P<a>{_C})\s*,\s*(?=\S)|(?<=\S)\s*(?:,\s*(?P<b>{_C})|\(\s*(?P<c>{_C})\s*\))$")      # 国家名要用逗号、括号隔开：中国银行不是银行
# 每种写法可能是哪几种钱，平常当哪一种
MONEY = [(r"us\$|usd|美元|美金", {"USD"}, "USD"), (r"hk\$|hkd|港币|港元", {"HKD"}, "HKD"), (r"a\$|aud|澳元", {"AUD"}, "AUD"), (r"c\$|cad|加元", {"CAD"}, "CAD"), (r"\$", {"USD", "HKD", "AUD", "CAD", "SGD", "NZD", "TWD"}, "USD"),
         (r"£|gbp|英镑|pounds?(?: sterling)?", {"GBP"}, "GBP"), (r"€|eur|欧元|euros?", {"EUR"}, "EUR"), (r"jpy|日元|日圆|円", {"JPY"}, "JPY"), (r"[¥￥]", {"CNY", "JPY"}, "CNY"), (r"人民币|rmb|cny", {"CNY"}, "CNY"),
         (r"元|块钱?", {"CNY", "HKD", "TWD"}, "CNY")]
UNIT = [(r"天|日(?![元圆])|days?", "天"), (r"晚|nights?", "晚"), (r"个月|months?", "个月"), (r"月", "月"), (r"周|星期|weeks?", "周"), (r"年|years?", "年"), (r"岁|years? old", "岁"), (r"小时|hours?|hrs?", "小时"), (r"分钟|minutes?|mins?", "分钟"),
        (r"人|位|名|people|persons?", "人"), (r"次|times?", "次"), (r"个", "个"), (r"件|份|张|间|本|只", "件"), (r"号", "号"), (r"公斤|千克|kgs?", "kg"), (r"厘米|cm", "cm"), (r"公里|千米|km", "km"), (r"米|met(?:er|re)s?", "米")]
TIMES = {None: 1, "百": 100, "千": 1000, "万": 10_000, "亿": 100_000_000}
_M, _U = "|".join(p for p, *_ in MONEY), "|".join(p for p, _ in UNIT)
AMOUNT = re.compile(rf"(?P<c1>{_M})?\s*+(?P<c2>{_M})?\s*+(?P<n>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d{{1,3}}(?:\.\d{{3}})+,\d+|\d+(?:\.\d+)?)\s*+(?P<k>[百千万亿])?\s*+(?P<u>{_U})?\s*+(?P<c3>{_M})?整?\s*+\(?(?P<c4>{_M})?\)?")


def amount(x: str) -> tuple[set[Decimal], tuple[set[str], str | None] | None, str | None, str] | None:
    """整个是一个数：几种读法（1.200 是 1.2 还是 1200）、哪种钱（可能是哪几种，当哪一种）、什么单位、数原来的写法。不是的是 None。"""
    m = AMOUNT.fullmatch(x)
    if not m:
        return None
    n, money = m["n"], [next((k, usual) for p, k, usual in MONEY if re.fullmatch(p, c)) for c in (m["c1"], m["c2"], m["c3"], m["c4"]) if c]
    kind = set.intersection(*(k for k, _ in money)) if money else None
    if kind == set():
        return None
    usual = {next(iter(kind))} if kind and len(kind) == 1 else {u for _, u in money}
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+", n):
        values = {Decimal(n.replace(".", "").replace(",", "."))}
    else:
        values = {Decimal(n.replace(",", ""))} | ({Decimal(n.replace(".", ""))} if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", n) else set())
    return {v * TIMES[m["k"]] for v in values}, kind and (kind, usual.pop() if len(usual) == 1 else None), next(k for p, k in UNIT if re.fullmatch(p, m["u"])) if m["u"] else None, n


LONG = {"天": "天", "晚": "晚", "周": "周", "个月": "月", "月": "月", "年": "年", "小时": "小时", "分钟": "分钟"}                  # 说多长时间的
_W = re.compile("|".join(f"(?P<u{n}>(?<![a-z])(?:{p})(?![a-z]))" for n, (p, _) in enumerate(UNIT)))
NOT_UNIT = re.compile(r"日期|日本|年龄|年级|周末|单元|元旦")                                                    # 格子名里有这几个字，说的不是单位


def named(name: str) -> tuple[list[tuple[set[str], str | None]], set[str]]:
    """格子名里写着的：哪几种钱，多长时间的单位。"""
    x = NOT_UNIT.sub(" ", tidy(name))
    money = [next((k, usual) for p, k, usual in MONEY if re.fullmatch(p, m[0])) for m in re.finditer(rf"(?<![a-z])(?:{_M})(?![a-z])", x)]
    return money, {LONG[u] for m in _W.finditer(x) if (u := UNIT[int(m.lastgroup[1:])][1]) in LONG}


def filled_in(a: tuple, name_b: str) -> tuple | bool | None:
    """a 写了是哪种钱、多长时间，另一边没写：照另一边的格子名补上（钱，单位）。没写、写着几个的 None，写着另一个的 False。"""
    _, money, unit, _ = a
    moneys, units = named(name_b)
    if money:
        if not moneys or any(k != moneys[0] for k in moneys):
            return None
        return moneys[0] if moneys[0][0] & money[0] else False
    return None if len(units) != 1 else units == {LONG[unit]}


def same_amount(a: tuple, b: tuple, name_a: str, name_b: str) -> bool | None:
    (va, ma, ua, na), (vb, mb, ub, nb) = a, b
    if bool(ma) != bool(mb) and not (ub if ma else ua) or not (ma or mb) and bool(ua) != bool(ub) and (ua or ub) in LONG:      # 钱、时长，只有一边写了单位
        on_a = bool(ma or ua)
        got = filled_in(a, name_b) if on_a else filled_in(b, name_a)
        if not got:
            return None if got is None and va & vb else False
        if ma or mb:
            ma, mb = (ma, got) if on_a else (got, mb)
    if ma and mb and not ma[0] & mb[0]:
        return False
    if ua and ub and ua != ub or bool(ua) != bool(ub) and (ma or mb):      # 14 天和 2 周：单位不同，不换算；1200 元和 1200 张：一边是钱
        return None
    if not va & vb:
        return False
    if len(va) > 1 or len(vb) > 1 or ma and mb and (not ma[1] or ma[1] != mb[1]):      # $100 和 HK$100、1200 元和 1200 港币：可能是同一种钱
        return None
    if not (ma or mb or ua or ub):                              # 光是数：开头的 0、小数末尾的 0 可能有意思（编号 007，8.30 是八月三十）
        (ia, _, fa), (ib, _, fb) = na.replace(",", "").partition("."), nb.replace(",", "").partition(".")
        if ia != ib and max(len(ia), len(ib)) > 2 or fa != fb and int(ia) <= 31 and (fa + fb).strip("0"):
            return None
    return True


# ───────────── 逐字比 ─────────────

GAP = re.compile(r"(?:[\s、;。()\[\]{}<>《》【】「」『』“”\"|·•*]|(?<!\d),|,(?!\d)|(?<!\d):|:(?!\d)|(?!^)-(?!\s*(?:$|[,;、。()]|型|级))|(?<=[一-鿿])-|(?<=[一-鿿]\s)-|\.(?=\s|$))++")      # 分开用的：时刻里的冒号、数里的逗号和点、开头的负号、字母和数字末尾的 -（A-、B- 型）不算
MASK = re.compile(rf"(?<=[a-z0-9{HAN}])[*•●]+(?=[a-z0-9{HAN}])|[*•●]{{2,}}|(?<=\d)x{{3,}}|x{{3,}}(?=\d)")
NUMERAL = re.compile(r"[〇零一二三四五六七八九十两半百千万]")
ROOM = re.compile(r"flat|apt|unit|room|rm|no|floor|fl|bldg|blk|suite|ste|box|lot|house")                  # 后面跟的是第几号，断在哪里要紧
POSTCODE = re.compile(r"[a-z]{1,2}\d[a-z\d]?\d[a-z]{2}|[a-z]\d[a-z]\d[a-z]\d")


def tidy(x: str) -> str:
    x = re.sub(r"[‐-―−〜~～]", "-", re.sub(r"[‘’ʼ`]", "'", unicodedata.normalize("NFKC", x).casefold()))
    return re.sub(r"\s+", " ", re.sub(r"(?<=\d)t(?=\d{1,2}:\d)", " ", x)).strip()


def chars(x: str) -> tuple[str, dict[int, str]]:
    """只剩字，和在第几个字后面断开过（- 连字符，空的是别的）。汉字和别的字挨着的地方本来就分得开，不记。"""
    text, gaps, last = "", {}, 0
    for m in GAP.finditer(x):
        text, last = text + x[last:m.start()], m.end()
        gaps[len(text)] = "-" if "-" in m[0] else " "
    text += x[last:]
    han = lambda c: "一" <= c <= "鿿"          # noqa: E731
    return text, {i: k for i, k in gaps.items() if 0 < i < len(text) and han(text[i - 1]) == han(text[i])}


def coded(text: str) -> bool:
    """整个是一个证件号、编号、电话、邮编：里面的空格、连字符没有意思。房号这类短的不算（3-502 不是 3502）。"""
    runs = re.findall(r"[a-z]+", text)
    return bool(re.fullmatch(r"[a-z0-9]+", text)) and not any(ROOM.fullmatch(r) or len(r) > 4 for r in runs) and (len(text) >= 7 and len(re.findall(r"\d", text)) >= 5 or bool(POSTCODE.fullmatch(text)))


def joined(a: tuple[str, dict], b: tuple[str, dict], day: bool) -> bool | None:
    """字都一样，断开的地方不同：是不是一回事。day：里面有日期，不当编号看。"""
    (text, p), (_, q) = a, b
    loose = coded(text) and not day
    if p.keys() - q.keys() and q.keys() - p.keys():             # 两边断在不同的地方：王小、明 和 王、小明
        return None
    for i in p.keys() | q.keys():
        x, y = text[i - 1], text[i]
        if p.get(i) == q.get(i) or "一" <= x <= "鿿":
            continue
        if i in p and i in q:                                   # 都断开了，一边是连字符：Mary-Ann 和 Mary Ann；数中间的要是编号才行
            if x.isdecimal() and y.isdecimal() and not loose:
                return None
        elif not (loose and (not p or not q)):
            return None
    return True


def tokens(x: str) -> list[str]:
    return [t for p in GAP.split(x) for t in re.findall(rf"[{HAN}]+|[^{HAN}]+", p)]


def within(short: tuple[str, dict], long: tuple[str, dict]) -> bool:
    """一个整个在另一个里面，两头断在能断的地方：502 在 3号楼502 里；1号 不在 11号 里，1234567 不在 EA1234567 里。"""
    (s, _), (t, gaps) = short, long
    han = lambda c: "一" <= c <= "鿿"          # noqa: E731
    edge = lambda i: i in (0, len(t)) or i in gaps or han(t[i - 1]) or han(t[i]) or t[i - 1] in "/#" or t[i] in "/#" or t[i - 1].isalpha() and t[i].isalpha()      # noqa: E731
    return any(edge(m.start()) and edge(m.start() + len(s)) for m in re.finditer(f"(?={re.escape(s)})", t))


def part(ta: list[str], tb: list[str]) -> bool:
    """一边的词另一边都有，数的先后也一样：少写了几个词，或者只是词的先后不同。"""
    if Counter(ta) - Counter(tb):
        return False
    left = iter(t for t in tb if re.search(r"\d", t))
    return all(any(t == x for x in left) for t in ta if re.search(r"\d", t))


def around(a: str, b: str) -> bool | None:
    """日期、时刻拿走以后剩下的。"""
    a, b = (re.sub(r"\s+", "", "-" if BETWEEN.fullmatch(x) else x) for x in (a, b))
    if not GAP.sub("", a).strip("-") and not GAP.sub("", b).strip("-"):
        return True if ("-" in a) == ("-" in b) else None
    return same(a, b) if GAP.sub("", a) and GAP.sub("", b) else None


def every(got: list[bool | None]) -> bool | None:
    return False if False in got else None if None in got else True


def paired(a: list, b: list, one, rest: tuple[str, str]) -> bool | None:
    """两边的几个日期（时刻）按先后一个一个比，再比剩下的字。个数不同的：没有一个对得上是不一样，别的看不出。"""
    if len(a) != len(b):
        return False if not any(one(x, y) is not False for x in a for y in b) else None
    return every([*(one(x, y) for x, y in zip(a, b)), around(*rest)])


def weekday(x: str, days: list[set]) -> str:
    """日期旁边的星期几对得上的拿掉，对不上的留着。"""
    right = {date(*next(iter(d))).weekday() for d in days if len(d) == 1 and None not in next(iter(d))}
    return WEEK.sub(lambda m: "" if ("一二三四五六日天".index(m["z"]) % 7 if m["z"] and m["z"] != "天" else 6 if m["z"] else "montuewedthufrisatsun".index(m["e"][:3].casefold()) // 3) in right else m[0], x)


def same_date(a: str, b: str) -> bool | None:
    """两边都有日期的。一边有、另一边整个是 20270206、2/6、2月 这样的也比。都没有、比不了：False 以外的都交回去，用 LookupError 说。"""
    fa, fb = found(a), found(b)
    if not fa and not fb:
        raise LookupError
    if not fa or not fb:
        x, days = (a, fb) if not fa else (b, fa)
        if m := re.fullmatch(r"((?:19|20)\d{2})(\d{2})(\d{2})", x):
            got = {(int(m[1]), int(m[2]), int(m[3]))}
        elif m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", x):
            got = {(None, int(m[1]), int(m[2])), (None, int(m[2]), int(m[1]))}
        elif m := re.fullmatch(r"(\d{1,2}) ?月份?", x):
            got = {(None, int(m[1]), None)}
        else:
            raise LookupError
        if not (got := {g for g in got if real(*g)}):
            raise LookupError
        other = DATE.sub(" ", b if not fa else a)
        return paired([got], [r for _, r in days], one_day, ("", weekday(other, [r for _, r in days])))
    raw = lambda m: tuple(int(m[k]) if k != "s5" else m[k] for k in ("a5", "b5", "y5", "s5")) if m["y5"] else None      # noqa: E731
    one = lambda x, y: True if raw(x[0]) and raw(x[0]) == raw(y[0]) else one_day(x[1], y[1])      # noqa: E731  # 03/04/2026 和 3/4/2026：同一种写法
    return paired(fa, fb, one, (weekday(DATE.sub(" ", a), [r for _, r in fa]), weekday(DATE.sub(" ", b), [r for _, r in fb])))


def same_time(a: str, b: str) -> bool | None:
    ta, tb = [m for m in TIME.finditer(a) if clock(m)], [m for m in TIME.finditer(b) if clock(m)]
    if not ta or not tb:
        raise LookupError
    said = lambda m: (int(m["h"] or m["h2"]), int(m["m"] or m["m2"] or 0) + 30 * bool(m["half"]), int(m["s"] or 0), bool(m["z"] or m["e"] or m["e2"]))      # noqa: E731

    def one(x: re.Match, y: re.Match) -> bool | None:
        p, q = clock(x), clock(y)
        return False if not p & q else True if len(p) == len(q) == 1 or said(x) == said(y) and not said(x)[3] else None
    return paired(ta, tb, one, (TIME.sub(" ", a), TIME.sub(" ", b)))


def extras(x: str) -> tuple[str, set[tuple[str, str]], str | None]:
    """拿掉两头的称呼、国家名：（剩下的，哪几个称呼，哪国）。"""
    titles, country = set(), None
    while m := TITLE.search(x) or OF.search(x):
        word = m["a"] or m["b"] or m["c"]
        if word in TITLES:
            titles.add(TITLES[word])
        else:
            country = country or nation(word)
        x = (x[:m.start()] + x[m.end():]).strip()
    return x, titles, country


def nation(x: str) -> str | None:
    return next((k for k, p in COUNTRY.items() if re.fullmatch(p, x)), None)


def same(a: str, b: str, name_a: str = "", name_b: str = "") -> bool | None:
    """a 和 b 是不是一回事：True 一样，False 不一样，None 看不出。谁在前都一样。name_a、name_b：各是哪一格（格子名、组名）。"""
    a, b = tidy(a), tidy(b)
    if a == b:
        return True
    if MASK.search(a) or MASK.search(b):                        # 打了星号的：露出来的对不上是不一样，对得上也只是看不出
        if MASK.search(a) and MASK.search(b):
            return None
        hidden, plain = (a, b) if MASK.search(a) else (b, a)
        parts = (re.escape(chars(p)[0]) for p in MASK.split(hidden))
        return None if re.fullmatch(".*".join(parts), chars(plain)[0]) else False
    ca, cb = chars(a), chars(b)
    if not ca[0] or not cb[0]:
        return False if ca[0] or cb[0] else None
    if PHONE.fullmatch(a) and PHONE.fullmatch(b):
        one = same_phone(a, b)
        if "+" in a or "+" in b:
            return one
        if one is not False and ca[0] != cb[0]:
            return None                                         # 没写 + 的，开头多一个 0、多两位，也可能是另一个编号
    if ca[0] == cb[0] and joined(ca, cb, bool(found(a) or found(b))):
        return True
    if nation(a) and nation(b):
        return nation(a) == nation(b)
    (xa, ta, na), (xb, tb, nb) = extras(a), extras(b)
    if (xa, xb) != (a, b):
        if len({sex for _, sex in ta | tb} - {""}) > 1 or na and nb and na != nb:
            return False
        return every([True if ta == tb or not ta or not tb else None, same(xa, xb, name_a, name_b)])      # Dr Li 和 Mr Li：称呼不是同一个
    for how in (same_date, same_time):
        try:
            return how(a, b)
        except LookupError:
            pass
    if (ma := amount(a)) and (mb := amount(b)):
        return same_amount(ma, mb, name_a, name_b)
    return compare(a, b, ca, cb)


def compare(a: str, b: str, ca: tuple[str, dict], cb: tuple[str, dict]) -> bool | None:
    """没有哪种写法能证明一样的：是对不上，还是看不出。"""
    if ca[0] == cb[0] or within(ca, cb) or within(cb, ca):
        return None
    ta, tb = tokens(a), tokens(b)
    if part(ta, tb) or part(tb, ta):
        return None
    da, db = ([t for t in ts if re.search(r"\d", t)] for ts in (ta, tb))
    if da != db and da and db:
        cut = lambda ts: [n for t in ts for n in re.split(r"[.,:/]", t)]      # noqa: E731
        return None if cut(ta) == cut(tb) else False            # 8.30 和 8:30
    zh, en = (lambda s: bool(re.search(f"[{HAN}]", s))), (lambda s: bool(re.search(r"[a-z]", s)))
    if zh(a) and not en(a) and en(b) and not zh(b) or zh(b) and not en(b) and en(a) and not zh(a):
        return None                                             # 一边中文一边英文
    if bool(da) != bool(db) and NUMERAL.search(b if da else a):
        return None                                             # 两周 和 14 天
    return False
