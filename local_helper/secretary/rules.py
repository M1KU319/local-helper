"""Existing user-authored settings, scoped calendar rules and proactive delivery limits.

Planning consumes structured preferences. Hand-written rules and existing
records still require provenance checks before governing proactive sends.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from functools import lru_cache
from itertools import accumulate
from typing import NamedTuple

from .. import sensitive
from ..vision import schema
from . import period, phrase
from .plain import clauses_at
from .when import span

KINDS = ("time", "morning", "afternoon", "evening", "hours", "daily", "lead", "followup")
CLOCKS = ("time", "morning", "afternoon", "evening")
RANGE = {"time": (0, 23), "morning": (5, 11), "afternoon": (12, 17), "evening": (17, 23)}   # 几点算得上这一种
WHAT = {"time": "没说几点的提醒", "morning": "只说了上午的提醒", "afternoon": "只说了下午的提醒", "evening": "只说了晚上的提醒"}
PART = {"上午": "morning", "下午": "afternoon", "晚上": "evening"}                     # 跟进的时段：模型的写法 → 程序的
PART_NAME = {v: k for k, v in PART.items()}
DEFAULT = {"time": "09:00", "morning": "09:00", "afternoon": "15:00", "evening": "20:00"}      # 没有习惯管着时定在几点
# 给模型的写法：kind 是 none 就不是这几样（不用 anyOf：本地模型的结构化输出认得简单的）
SCHEMA = schema(kind={"type": "string", "enum": ["none", *KINDS]}, at={"type": ["string", "null"]},
                part={"type": ["string", "null"]}, start={"type": ["integer", "null"]}, end={"type": ["integer", "null"]},
                n={"type": ["integer", "null"]})
ASK = ("- rule：这条做法是不是在定下面其中一样，是就写出来，不是就写 {\"kind\": \"none\"}，别的项写 null："
       "time（没说几点的提醒定在几点）、morning / afternoon / evening（只说了上午 / 下午 / 晚上的提醒定在几点），这四样 at 写他说的钟点"
       "（「早上 8 点」写 \"08:00\"），他没说具体几点就不是这四样；"
       "followup（你自己要回头问他的跟进——不是他让你提醒的——放在一天里什么时候问：说了钟点的 at 写钟点；"
       "只说了上午 / 下午 / 晚上的 at 写 null，part 写 \"上午\"、\"下午\" 或 \"晚上\"）、"
       "hours（主动给他发消息只在几点到几点，start、end 写钟点，如 8 和 22；只说了一头的，另一头写 null：「九点以后别找我」是晚上九点，end 写 21，「早上八点以前别找我」start 写 8）、daily（每天最多主动给他发几条，n 写条数）、"
       "lead（有截止的事提前多久提醒，n 写换成小时的数：「提前一天」写 24，「提前两小时」写 2）。\n")
NEITHER = "都不是"                                # 一句里的条件问过了，哪一种都不是、没看准（standing.py 的 terms）
ONLY_CLICKS = "发不发云端只认你点的，在 App「发不发云端」里改"
NONE = {"kind": "none", "at": None, "part": None, "start": None, "end": None, "n": None}


# ───────────── 读他那句话 ─────────────
# 一句话管着哪一样、定成多少，程序自己从头读到尾：整句合得上下面一种句式、每个字都用上了才算。时间的词交给 phrase.py 认。
# 多出一个字（「不要」「除非」）就合不上：不收，这条习惯只进提示词。模型只说它管的是哪一样，多少照这里读出来的。只管哪几天、哪一类事的，
# 先把那一截拆下来（_scoped），剩下的还要合得上。

LONGEST = 80                                     # 一句规矩不会比这长；长的不读
_LINE = rf"\A(?=.{{1,{LONGEST}}}\Z)"              # 先看长短：下面的式子几处重复连着，贴进来的一大段会算很久
_AH = ("(?:(?:以后|今后|往后|从(?:今天|现在|今)(?:开始|起|往?后)|记住|记着|记一下|帮我记一?下|我的习惯是|麻烦你?|请你?|你|算了|嗯|好的?|那|就|但是?|不过|可是)"
       "[,:、]?)*+")                               # 占住不放：「请你」也拆得成「请」「你」，一长串「请你，请你」每种拆法都试就算不完
_LAST = ("吧", "就好", "就行", "就可以", "即可", "好了", "了", "啊", "哈", "谢谢", "记住", *",.。!;~")
_END = f"(?:{'|'.join(map(re.escape, _LAST))})*"
_PUT = ("(?:,|都|全部?|统一|一律|默认|就|给我|帮我|要|请|你|时间)*"
        "(?:(?:定|放|设|排|安排|设定|设置|改|调|换)(?:在|到|成|为|作|做)?|按|照|在|是)?")
_THING = "(?:提醒|事情?|事儿)"
_TIMELESS = "没有?(?:说|讲|写|提到?|给|指定|说明|说清楚?)(?:是|在)?(?:具体|明确)?的?(?:几点钟?|时间|钟点)"
_FOLLOW = "(?:跟进(?:的?(?:事情?|事儿|问题|消息))?|要?回头(?:来|再|要)?问我?(?:进展|情况|结果)?的(?:事情?|事儿|问题)?)"
_TALK = ("(?:主动)?(?:来)?(?:找我|给我(?:主动)?(?:发|推送?)(?:消息|信息|通知|东西)?|(?:发|推送?)(?:消息|信息|通知)?(?:给我)?|打扰我?|打搅我?"
         "|联系我|烦我|吵我|跟我说话?|说话|来消息)")
_TALKS = "(?:主动(?:找我|给我发消息|发消息|说话|的?(?:消息|通知|推送))|消息|通知|找我|给我发消息|发消息)的?(?:时间|时段|钟点)?"
_NO = "(?:别再?|不要再?|不用再?|不许|不能|不可以|不准|不得|请勿|勿)"
_MAY = "(?:可以|能|才|再|都|就|,|你|请)*"
_ONLY, _WHILE, _CALL = "只(?:能|可以|许|准)?(?:在|有)?", "(?:之间|期间|这段时间|的时候|里|内)", "(?:提醒我?|叫我|通知我|算|说|来)"
_MOST = "(?:最多|至多|顶多|(?:不|别|不要|不能)(?:超过|多于))"
_DUE = "(?:有|带)?(?:截止|到期|期限|deadline|ddl)(?:的?(?:日期|时间|日|期限))?"
_POLITE = re.compile(r"[^\w?？]*+(?:谢谢你?|好的?|嗯|记住了?|记一下|记着)?+[^\w?？]*+")   # 单独成一句的客气话：记的时候不要它。带问号的不是
_CLOCKS = re.compile(rf"{_LINE}{_AH}(?:提醒里?)?(?:{_TIMELESS}|(?:只|光|仅)(?:说|讲|写|提)(?:了|到|是)*(?P<only>上午|下午|晚上)|(?P<of>上午|下午|晚上)(?=的提醒))"
                     rf"的?{_THING}?{_PUT}(?P<t>.+?){_CALL}?{_END}")
_FOLLOWS = re.compile(rf"{_LINE}{_AH}{_FOLLOW}{_PUT}(?P<t>.+?)(?:来|再)?(?:问一下我?|问我?|跟进|说|找我)?{_END}")
_HOURS = re.compile(rf"{_LINE}{_AH}(?:(?P<what>{_TALKS})(?:是|为|定在|放在|都|就|,|要)*)?(?:每天)?(?P<no>{_NO})?(?P<only>{_ONLY})?(?:在|从)?(?:每天)?"
                    rf"(?P<t>.+?){_WHILE}?{_MAY}(?P<not>{_NO})?{_MAY}(?P<talk>{_TALK})?{_END}")
_DAILY = re.compile(rf"{_LINE}{_AH}(?P<what>{_TALKS})?(?:,|都|就|你)*(?:每天|一天)(?:之?内|里)?(?P<a>{_TALK})?"
                    rf"{_MOST}(?:只|能|可以)*(?P<b>{_TALK})?(?P<n>{phrase.NUM})(?:次|条|回|遍)"
                    rf"(?P<msg>消息|信息|通知)?(?P<c>{_TALK})?{_END}")
# 「以后别主动找我」：一条都不主动说（daily 是 0）。没说「主动」「以后」的（「别找我」）多半只是说现在
_QUIET = re.compile(rf"{_LINE}{_AH}(?:都|就|,)*{_NO}(?:来|再)*{_TALK}了?{_END}")
_LEADS = re.compile(rf"{_LINE}{_AH}{_DUE}(?:的?(?P<what>事情?|事儿|东西|任务|提醒)?{_PUT}提[前早]|(?:之前|以前|前)的?)(?P<t>.+?)(?:就|再|来|,)*"
                    rf"(?:(?P<tell>提醒我?|告诉我|跟我说|通知我?|叫我|说)|定)?{_END}")     # 「提前三天定」：learn.py 起草的就这么写
_PARTS = {"上午": "morning", "早上": "morning", "早晨": "morning", "下午": "afternoon", "午后": "afternoon", "晚上": "evening"}
_ANY = datetime(2000, 1, 1)                      # phrase.py 要一个“现在”，这里认的都是钟点、多久，和哪一天没关系


def _words(t: str) -> list[phrase.Word]:
    """这一截拆成词，去掉有没有都一样的（的、在、就）。不认得的字是 ? 那一种，合不上下面要的样子。"""
    return [w for w in phrase.words(t, _ANY.date()) if w.kind != "-"]


def _hour(parts: list[str], c: phrase.Clock) -> tuple[int, int] | None:
    """时段、钟点 → （几点，几分），照提醒那边的认法（phrase.clock）：晚上 12 点是 24 点，晚上 1 点是 25 点。说不通、没说中午还是半夜的 12 点：None。"""
    try:
        at = phrase.clock(parts, c)
    except phrase.Unclear:
        return None
    s = int(at.total_seconds())
    return None if s % 60 else (s // 3600, s % 3600 // 60)


def _at(t: str, part: str | None, within: tuple[int, int] = (0, 23)) -> str | None:
    """这一截正好是一个钟点 → "08:30"。part：这句话前面说的时段（「晚上的提醒放在 9 点」），这一截里又说了就照这一截的。"""
    ws = _words(t)
    if phrase.kinds(ws) not in ("C", "PC"):
        return None
    got = _hour([w.said for w in ws[:-1]] or ([part] if part else []), ws[-1].v)
    return f"{got[0]:02d}:{got[1]:02d}" if got and within[0] <= got[0] <= within[1] else None


def _band(t: str) -> tuple[int, int] | None:
    """这一截正好是一段钟点（「晚上 10 点到早上 8 点」「8–22 点」「早上八点以前、晚上十点以后」）→ 从几点到几点（0–23，1–24）。
    上午下午要说得清：写了时段、写成 24 小时制的，或者跟着前一个的（「晚上 8 点到 12 点」）；说不清、不是整点：None。"""
    t = re.sub(rf"({phrase.NUM})(?=到{phrase.NUM}[点时])", r"\1点", re.sub("[-~–—至]+", "到", t))
    ws = _words(t)
    m = re.fullmatch("P?C(?:A?TP?CB?|AJ?P?CB|(BJ?)P?CA)", phrase.kinds(ws))
    if m is None:
        return None
    cs = [i for i, w in enumerate(ws) if w.kind == "C"]
    ends = [([ws[i - 1].said] if i and ws[i - 1].kind == "P" else [], ws[i].v) for i in cs]
    clear = [bool(p or c.half) for p, c in ends]
    whole = any(c.half == "24" and not p for p, c in ends)          # 「9 点到 21 点」：两头都是 24 小时制
    if not all(clear):
        if whole and not any(p for p, _ in ends):
            ends = [(p, replace(c, half="24")) for p, c in ends]
        elif clear[0] and ends[0][0]:                               # 「晚上 8 点到 12 点」
            ends[1] = (ends[0][0], ends[1][1])
        else:
            return None
    got = [_hour(p, c) for p, c in ends]
    if None in got or any(m for _, m in got) or not all(clear) and not whole and got[1] <= got[0]:
        return None
    a, b = [h for h, _ in got][::-1 if m[1] else 1]
    a, b = a % 24, b % 24 or 24
    return (a, b) if a != b % 24 else None


def _side(t: str, no: bool, only: bool, wait: bool) -> dict | None:
    """只说了一头的（「晚上九点以后」「8 点前」）→ 那一头：{"end": 21}、{"start": 8}。没说上午下午的，照平常的意思认：别在 6–11 点以后找他，是晚上；别在 5–11 点以前找他、
    9–11 点以后才找他，是早上；别的（12 点、1 点）说不清：None。别找他的不是整点的，往严里算（「九点半以后别找我」：21 点以后就不找）。
    可以找他的，只有「以前」这一头的，要有「只」；没说上午下午的，要有「再、才」（wait）：「九点以后可以找我了」多半是说晚上九点以后不用等了。"""
    ws = _words(t)
    if not (m := re.fullmatch("P?C([AB])", phrase.kinds(ws))) or (got := _hour([w.said for w in ws[:-2]], ws[-2].v)) is None:
        return None
    (h, rest), late, clear = got, (m[1] == "A") == no, len(ws) == 3 or ws[-2].v.half
    if not (no or m[1] == "A" or only and clear) or rest and not no:
        return None
    if not clear:
        if not (no or wait) or h not in (range(6, 12) if late else range(5, 12) if no else range(9, 12)):
            return None
        h += 12 * late
    h += bool(rest) and not late
    return {"end": h} if late and 12 <= h <= 24 else {"start": h} if not late and 4 <= h <= 12 else None


def _hours(m: re.Match) -> dict | None:
    """主动消息的时段；只说了一头的，只有那一头（_side）。说的是哪几个钟点别找他的：反过来，剩下的才是能找他的；那一段要盖住半夜（0 点到 5 点），不然剩下的里有半夜（「晚上 10 点到
    12 点别找我」），不是他的意思，不收。"""
    no = (m["no"] or "") + (m["not"] or "")
    if not (m["what"] or m["talk"]) or no and (m["only"] or m["no"] and m["not"]):
        return None
    if one := _side(m["t"], bool(no), bool(m["only"]), re.search("[再才]", m.string[m.end("t"):]) is not None):
        return {"kind": "hours", **one}
    if (got := _band(m["t"])) is None:
        return None
    a, b = got
    if not no:
        return {"kind": "hours", "start": a, "end": b}
    return {"kind": "hours", "start": b % 24, "end": a or 24} if all(within((a, b), h) for h in range(5)) else None


def _lead(t: str) -> int | None:
    """「一天」「两小时」→ 几小时。约数、几个月、不是整小时的：None。"""
    ws = _words(t)
    if phrase.kinds(ws) != "L":
        return None
    x = ws[0].v
    n, rest = divmod(x.days * 24 * 3600 + x.seconds, 3600)
    return n if not (x.about or x.years or x.months or rest) and 1 <= n <= 24 * 31 else None


def _whole(s: str) -> dict | None:
    """不带条件的一句（norm 过的）→ 它管着程序的哪一样、定成多少。"""
    if m := _CLOCKS.fullmatch(s):
        part = m["only"] or m["of"]
        kind = PART[part] if part else "time"
        at = _at(m["t"], part, RANGE[kind])
        return {"kind": kind, "at": at} if at else None
    if m := _FOLLOWS.fullmatch(s):
        if at := _at(m["t"], None):
            return {"kind": "followup", "at": at}
        ws = _words(m["t"])
        return {"kind": "followup", "part": _PARTS[ws[0].said]} if phrase.kinds(ws) == "P" and ws[0].said in _PARTS else None
    if _QUIET.fullmatch(s) and re.search("主动|以后|今后|往后|从今|从现在|每", s):
        return {"kind": "daily", "n": 0}
    if m := _DAILY.fullmatch(s):
        n = phrase.number(m["n"])
        return {"kind": "daily", "n": n} if any(m[k] for k in ("what", "a", "b", "msg", "c")) and n is not None and 1 <= n <= 20 else None
    if m := _LEADS.fullmatch(s):
        return {"kind": "lead", "n": n} if (m["what"] or m["tell"]) and (n := _lead(m["t"])) else None    # 「截止时间提前一天」说的是截止改了
    return _hours(m) if (m := _HOURS.fullmatch(s)) else None


# ───────────── 只管一部分的 ─────────────
# on：days 是星期几（0–6）；about 是哪一类事、什么情形，他的原话；but 是除了哪一类事、什么情形（{"about": …}，可以再带 days）。
# 「周末除外」直接算成剩下的那几天。一句里只认一处哪一类事（topic）。

ALL = frozenset(range(7))
_IF = "(?:,|只有|只要是?|凡是?|每次|如果是?|要是|碰到|碰上|遇到|关于)*+"                   # 「凡是学习的」：占住不放，只有这几个字的不是哪一类事
_ON = "(?:,|只有|只要是?|凡是?|每次|如果是?|要是|碰到|碰上|遇到|每逢|每到|逢|在|是)*+"     # 「只有周末」「每逢周三」。「到周五」是到那天为止（period.lasts），不是每个周五
_THEN = "(?:的话|的时候|的日子|那几天|那两天|那天)?(?:的|,)*(?:(?:提醒|事情?|事儿)里?,)?"      # 哪几天后面，说那条规矩以前
_ABOUT = re.compile(rf"{_LINE}{_IF}(?P<t>.+?)(?:之类|这一?类|方面)?(?:的话|的?提醒里?|的(?:事情?|事儿)里?)?(?:的|,)*")
_QUOTED = re.compile("「([^「」]{2,20})」")
_SOMETIME = re.compile("(?:时候?|期间|那几天|那两天|那天|日子)\\Z")                       # 说的是一种情形
# 有这些字的一截不是在说哪一类事：反着说、问着说、别人说的、叫它做什么、说的是一阵子、说的是「别的」「所有」
_NOT_ABOUT = re.compile("因为|由于|毕竟|省得|免得|别(?!墅)|不|没|勿|莫|[吗呢么嘛把让您你咱]|说(?!明)|告诉|觉得|要求|希望|建议|假如|假使|万一|除|只|也|都|全部|所有|任何|一切|其他|其它|其余|剩下|另外|还有|然后|顺便|记得|记住|最好|干脆|应该|可能|大概|"
                        r"尽量|反正|其实|现在|暂时|目前|最近|有时|偶尔|平时|平常|一般|通常|这|那(?!几天|两天|天)|上次|下次|刚才|刚刚|以后|今后|往后|提醒|跟进|截止|几点|时间|钟点|默认|定在|改成|每|麻烦|可以|(?:[给叫请想要问讲写帮替跟和]|算了|好的?)\Z|\A[和跟与及或、]")
_HEAD = re.compile(f"(?=(?:提醒里?)?(?:{_TIMELESS}|(?:只|光|仅)(?:说|讲|写|提)(?:了|到|是)*(?:上午|下午|晚上))|(?:上午|下午|晚上)的提醒|{_FOLLOW}|{_DUE})")      # 一条规矩从这儿说起
_SET = "(?:,|都|全部?|统一|一律|默认|就|才|给我|帮我|要|请|时间)*(?:定|放|设|排|安排|设定|设置|按|算)"
# 「周末学习的提醒都定在上午 11 点」：没提「没说几点的」。说了几点的本来就照说的，管的是同一样；说了是哪几天、哪一类才这么认
_LOOSE = re.compile(rf"{_LINE}(?P<x>.+?)(?:的?提醒|的(?:事情?|事儿))里?(?P<put>{_SET}.+)")
# 「没说几点的提醒，周末的定在 11 点」「没说几点的工作提醒定在 8 点」「有截止的事，交费的提前三天」：先说是哪一样，再说哪些
_AFTER = re.compile(rf"{_LINE}{_AH}(?P<head>(?:提醒里?)?(?:{_TIMELESS}|(?:只|光|仅)(?:说|讲|写|提)(?:了|到|是)*(?:上午|下午|晚上)))的?(?:{_THING}里?)?,?(?P<x>.+?)(?:{_THING})?(?P<put>{_SET}.+)")
_THEIR = re.compile(rf"{_LINE}{_AH}(?P<head>{_FOLLOW}|{_DUE}的?(?:事情?|事儿|东西|任务))里?,(?P<x>.+?的),?(?P<put>.+)")
_BUT = [re.compile(_LINE + x) for x in (
    rf"(?P<rest>.+?),(?:但是?|不过|就|只有)?(?P<x>[^,]+?)(?:除外|例外|不算){_END}",
    rf"(?P<rest>.+?),?(?:但是?|不过)?除了?(?P<x>[^,]+?)(?:以外|之外|外)?{_END}",
    rf"{_AH}除了?(?P<x>[^,]+?)(?:(?:以外|之外|外)(?:的|,)*|,)(?P<rest>.+)",
    rf"{_AH}(?P<x>[^,]+?)(?:(?:以外|之外)(?:的|,)*|(?:除外|例外|不算),)(?P<rest>.+)")]


def _days(s: str) -> tuple[frozenset[int], str] | None:
    """一截开头说的是星期几（「周六和周日」「每个工作日」）→（哪几天，后面剩下的）。开头不是的、说的是哪一天的（「今天」「下周三」「月底」）：None。"""
    got, end = set(), 0
    for w in phrase.each(s, _ANY.date()):
        if w.kind == "D" and all(d.bare == "周" and d.at for d in w.v):
            got |= {x for d in w.v for x in d.at}
        elif w.kind == "S" and w.said == "周末":
            got |= {5, 6}
        elif w.kind == "H":
            got |= {0, 1, 2, 3, 4}
        elif w.kind == "J" and got or w.kind == "V" and w.said in ("每", "每个") and not got:
            continue
        else:
            break
        end = w.b
    return (frozenset(got), s[end:]) if got else None


def _about(x: str) -> str | None:
    """一截说的是哪一类事、什么情形 → 他的原话（「学习的提醒」是「学习」，「出差的时候」照原样）。里面有说时间的字、不像在说哪一类事的，
    和前面接着说的（「周末和学习的」：两样有一样就算，记不下来）：None。"""
    t = m["t"] if (m := _ABOUT.fullmatch(x)) else ""
    timeless = {w.kind for w in phrase.words(t.strip("「」"), _ANY.date())} <= {"?", "-", "J", "F"}          # F：后面没有日子的「从」「自」（「自我提升」），说的不是从哪天起
    if q := _QUOTED.fullmatch(t):          # 写在「」里的：从哪儿到哪儿是写明了的，不用再认
        return q[1] if timeless else None
    if x.endswith(",") and m and not x[m.end("t"):].strip(",") and not _SOMETIME.search(t):          # 用逗号隔开的，要写明是哪一类：「周末休息，没说几点的……」的「休息」不是
        return None
    if not 2 <= len(t) <= 20 or not re.fullmatch(r"[\w、·&+/]+", t) or _NOT_ABOUT.search(t) or re.match("[我他她它]", t) and not _SOMETIME.search(t):
        return None
    return t if timeless else None


def _cond(x: str) -> dict | None:
    """一截条件 → on 的 days、about：「周末」「周末学习的」「学习的事，周末」「出差的时候」；只有「凡是」这样的字的，没有条件。每个字都要有着落。"""
    if re.fullmatch(_IF, x):
        return {}
    if got := _days(re.sub(rf"\A{_ON}", "", x)):
        days, rest = got
        rest = re.sub(rf"\A{_THEN}", "", rest + ",").removesuffix("," if not rest.endswith(",") else "")
        about = _about(rest) if rest else ""
    elif at := next((w.a for w in phrase.words(x, _ANY.date()) if w.kind in "DSH"), 0):
        (days, rest), about = _days(x[at:]) or (None, "x"), _about(x[:at])
        if days is None or re.sub(rf"\A{_THEN}", "", rest + ","):
            return None
    else:
        days, about = ALL, _about(x)
    return None if about is None else {**({"days": sorted(days)} if days != ALL else {}), **({"about": about} if about else {})}


def _minus(on: dict, x: dict) -> dict | None:
    """on 里除掉 x 说的。说了两处哪一类事的、一天都不剩的：None。"""
    if "about" in x:
        return None if "about" in on else {**on, "but": x}
    left = {*on.get("days", ALL)} - {*x["days"]}
    return {**on, "days": sorted(left)} if left else None


def _scoped(s: str) -> tuple[dict, dict, str] | None:
    """带着条件的一句（norm 过的）→（on，那条规矩，去掉条件剩下的那句）。"""
    for p in _BUT:
        if (m := p.fullmatch(s)) and (x := _cond(m["x"])):
            on, rule, rest = ({}, _whole(m["rest"]), m["rest"]) if _whole(m["rest"]) else _scoped(m["rest"]) or ({}, None, "")
            if rule and "but" not in on and (on := _minus(on, x)) is not None:
                return on, rule, rest
    t = re.sub(rf"\A{_AH}", "", s)
    if got := _days(re.sub(rf"\A{_ON}", "", t)):
        days, rest = got
        rest = re.sub(rf"\A{_THEN}", "", rest)
        if re.search("以后|今后|往后|从今|从现在|每|逢", s[:len(s) - len(rest)]):          # 「以后周末别找我」「每个周末都别找我」：说的是一直这样（_QUIET）
            rest = "以后" + rest
        if rule := _whole(rest):
            return {"days": sorted(days)} if days != ALL else {}, rule, rest
    ways = [(t[:m.start()], t[m.start():]) for m in _HEAD.finditer(t) if m.start()]
    ways += [(m["x"], "没说几点的提醒" + m["put"]) for m in [_LOOSE.fullmatch(t)] if m]
    ways += [(m["x"], f"{m['head']}的提醒{m['put']}") for m in [_AFTER.fullmatch(t)] if m] + [(m["x"], m["head"] + m["put"]) for m in [_THEIR.fullmatch(t)] if m]
    for x, rest in ways:
        rest = re.sub("才(?=[定放设排安按算])", "", rest) if t.startswith("只有") else rest
        if (on := _cond(x)) is not None and (rule := _whole(rest)):
            return on, rule, rest
    return None


@lru_cache(4096)
def _read(line: str) -> tuple[dict, dict, str] | None:
    """一句话 →（on，那条规矩，去掉条件剩下的那句）。每个字都要用得上。"""
    s = phrase.norm(period.unmarked(line))
    if len(s) > LONGEST:
        return None
    got = ({}, rule, s) if (rule := _whole(s)) else _scoped(re.sub("[()]", ",", s).replace("双休日", "周末"))
    return got if got and not (topic(got[0]) and got[1]["kind"] in ("hours", "daily")) else None


def dated(x: str) -> bool:
    """规矩旁边的几个字里说没说到哪几天、哪一天：说到了的，不当只是在说为什么。"""
    return any(w.kind in "DSHNM" for w in phrase.words(phrase.norm(x), _ANY.date()))


def read(line: str, terms: dict | None = None) -> dict | None:
    """一句话 → 它管着程序的哪一样、定成多少，只管一部分的带着 on（哪一类事照他写的字，空格、大小写不改）。整句每个字都有着落才算（末尾写着从哪天起、
    到哪天的，period.py，不看）；读不准的、不是这几样的：None。
    terms：这一句里哪几个字是条件、例外，问过本机模型（standing.py）。旁边还有别的话的一句（「没说几点的提醒都定在 8 点，我要接孩子」），条件、例外的每个字都在读得准的那一截里，
    别的才是在说为什么，照那一截办；有一处不在里面（「……，我出差那几天」）：None。没问过的也是 None：为什么和条件，程序不从字里猜。"""
    if (got := _read(line)) is None:
        x = terms and terms["kind"] != NEITHER and _among(line)
        if not x or any(phrase.flat(v) not in phrase.flat(x) for v in (terms["on"], terms["but"]) if v):
            return None
        return None if dated(period.unmarked(line).replace(x, "，", 1)) else read(x)
    on, rule, _ = copy.deepcopy(got)
    if about := topic(on):
        on.get("but", on)["about"] = written(about, line)
    return {**rule, **({"on": on} if on else {})}


_EDGES = " \t\r\n,.;!，。；！"


def runs(cs: list[str]) -> list[tuple[int, int, list[tuple[str, dict]]]]:
    """他的话切成的几小句（plain.clauses_at）里，挨着的几句合起来读得准的几截，先认长的：（从第几句，到第几句以前，定的几样：哪一截字、哪一样）。"""
    out, i, at = [], 0, [0, *accumulate(map(len, cs))]
    while i < len(cs):
        end = max(i + 1, bisect_right(at, at[i] + 2 * LONGEST) - 1)
        todo, ends = [(i, None)], set()                    # 从第 i 句起，一条接一条读得准的，能到第几句：只从读得准的那一条后面接着看，贴进来的一长串也很快
        for a, kind in todo:
            more = {(b, got["kind"]) for b in range(a + 1, end + 1) if (got := _one("".join(cs[a:b]).strip(_EDGES), kind))} - ends
            ends |= more
            todo += more
        got = next(((i, j, some) for j in sorted({b for b, _ in ends}, reverse=True) if (some := _several("".join(cs[i:j]).strip(_EDGES)))), None)
        out += [got] if got else []
        i = got[1] if got else i + 1
    return out


def _among(line: str) -> str | None:
    """一句里带着别的话的，读得准的那一截；整句都读得准的、没有这样一截的、有两样的：None。"""
    line = period.unmarked(line)
    some = [x for *_, xs in runs([line[slice(*k)] for k in clauses_at(line)]) for x, _ in xs] if _read(line) is None else []
    return some[0] if len(some) == 1 else None


def mixed(line: str) -> bool:
    """这一句里有程序读得准的规矩，还有别的话：是条件，还是在说为什么，要问一次（standing.py）。"""
    line = period.unmarked(line)
    return _read(line) is None and bool(runs([line[slice(*k)] for k in clauses_at(line)]))


def written(about: str, line: str) -> str:
    """norm 过的几个字 → 他在那一句里写的样子。"""
    m = re.search(r"\s*".join(map(re.escape, about)), unicodedata.normalize("NFKC", line), re.I)
    return m[0] if m else about


def topic(on: dict | None) -> str | None:
    """on 里说的哪一类事、什么情形（只管它的，或者除了它的）。"""
    return on and (on.get("about") or on.get("but", {}).get("about"))


def weekdays(on: dict | None) -> frozenset[int]:
    return frozenset((on or {}).get("days", ALL))


def _flat(on: dict | None) -> dict:
    """比是不是同一个范围用的：哪一类事不管空格、大小写。"""
    return {k: _flat(v) if k == "but" else phrase.norm(v) if k == "about" else v for k, v in (on or {}).items()}


def same(a: dict, b: dict) -> bool:
    """两样规矩是同一样、定成一样、管的范围也一样。"""
    return {**a, "on": _flat(a.get("on"))} == {**b, "on": _flat(b.get("on"))}


def _inside(a: dict, b: dict) -> bool:
    """a 管到的，b 都管得到（_flat 过的）。"""
    return weekdays(a) <= weekdays(b) and ("about" not in b or a.get("about") == b["about"]) and (
        "but" not in b or a.get("but") == b["but"] or not weekdays(a) & weekdays(b["but"]))


def narrower(a: dict | None, b: dict | None) -> bool:
    """a 比 b 说得更具体。两条谁也不在谁里面的（「周末」和「学习」），不算。"""
    a, b = _flat(a), _flat(b)
    return _inside(a, b) and not _inside(b, a)


def where(on: dict) -> str:
    """只管哪些，给人看：周末学习、周三和周五、出差的时候。"""
    days = sorted(on.get("days", []))
    run = len(days) > 2 and days[-1] - days[0] == len(days) - 1
    return ({(5, 6): "周末", (0, 1, 2, 3, 4): "工作日"}.get(tuple(days)) or (f"周{phrase.DAYS[days[0]]}到周{phrase.DAYS[days[-1]]}" if run else "、".join(f"周{phrase.DAYS[d]}" for d in days))
            ) + (x if not (x := on.get("about", "")) or _about(phrase.norm(x)) else f"「{x}」")


def front(on: dict | None, of: str) -> tuple[str, str]:
    """一句规矩前面、后面写的条件。of：哪一类事后面接的字。"""
    on = on or {}
    head = where(on)
    return head + ("，" if _SOMETIME.search(on.get("about", "")) else of if "about" in on else ""), f"，{where(on['but'])}除外" if "but" in on else ""


WEEKEND, WORKDAYS = frozenset({5, 6}), frozenset(range(5))


def scope(days: frozenset[int], about: str | None, but: dict | None = None) -> dict:
    """哪几天、哪一类事、除了哪些 → on。"""
    return {**({"days": sorted(days)} if days != ALL else {}), **({"about": about} if about else {}), **({"but": but} if but else {})}


def joined(a: dict | None, b: dict | None) -> dict | None:
    """只有哪几天不一样的两个范围合成一个；别的也不一样：None。"""
    x, y = ({k: v for k, v in _flat(z).items() if k != "days"} for z in (a, b))
    return scope(weekdays(a) | weekdays(b), (b or {}).get("about"), (b or {}).get("but")) if x == y else None


def inside(a: dict | None, b: dict | None) -> bool:
    """a 管到的，b 都管得到。"""
    return _inside(_flat(a), _flat(b))


def named(x: str) -> str | None:
    """说哪一类事、什么情形的几个字，读得成条件的（on 的 about，照他写的字）；读不成的：None。带着哪几天的，只要后面那一截。"""
    on = _cond(phrase.norm(x)) or {}
    return on.get("about") and written(on["about"], x)


def rest(on: dict) -> str:
    """一条只管一部分的规矩管不到的那些，给人看：别的事、平日的。"""
    days = weekdays(on)
    return "、".join([*(["别的事"] if topic(on) else []), *([] if days == ALL else ["平日的" if days == WEEKEND else "周末的" if days == WORKDAYS else "别的日子的"])])


def plain_left(on: dict | None, others: list[dict], kind: str) -> bool:
    """记下只管 on 那些的一条以后，还有没有哪一天、哪一类事照程序的默认。others：在用的别的习惯。"""
    mine, about = _flat(on), topic(on) if on and "but" not in on else None
    for d in range(7):
        for same_ in ((True, False) if about else (False,)):
            if d in weekdays(on) and (same_ or not about):
                continue
            fits = {e["id"]: YES if same_ and _flat(e["rule"].get("on")).get("about") == mine.get("about") else NO for e in topical(others, (kind,))}
            if Ways(others, fits)(kind, frozenset({d})).habit is None:
                return True
    return False


def inside_line(line: str) -> tuple[dict, dict, str] | None:
    """一句里程序读得准的那一样（_read）；旁边还有别的话的也是。"""
    return _read(line) or _read(_among(line) or "")


def forbids(line: str) -> bool:
    """不许在哪几个钟点找他的、只许在哪几个钟点找他的一句；旁边还有别的话的也是。"""
    got = inside_line(line)
    m = _HOURS.fullmatch(got[2]) if got and got[1]["kind"] == "hours" else None
    return m is not None and bool(m["no"] or m["not"] or m["only"])


def quiet(rule: dict | None) -> bool:
    """一条都不主动说的那一样（「以后别主动找我」「周末别主动找我」）。"""
    return rule is not None and rule["kind"] == "daily" and rule["n"] == 0


def barring_line(e: dict) -> bool:
    """记下的一条是不许找他的（哪几个钟点、哪几天、一直）。"""
    return quiet(e["rule"]) or forbids(e["line"])


# 不许的：「别、不要、不许……」，或者「不」后面跟着替他做的事（「不主动给房东发消息」）；「不用、不必」是用不着，不是不许。「别忘了、别漏了」是要做的事
_BAN = re.compile("(?<![特分级类区个识鉴派辨送离告性派])别(?![的人处名墅致扭针墨是]|忘|漏|落下|错过|弄丢|迟到)|(?<!要)不要(?!紧|忘|漏|落下|错过|弄丢|迟到|钱|求)|不许|不准|(?<!能)不能(?!忘|漏|少|没有)|不可以?(?![思能])|不得(?![不已了])|"
                  "禁止|严禁|切勿|请勿|勿(?=[动扰打发给提])|甭|(?:绝|再也)不(?:要|能|许|准)?|不再|"
                  "(?<![是要会能用必])不(?:主动|擅自|随便|私自)?(?:替|帮|跟|和|给|把|向|往|对(?=\\w)(?![不啊呀吧])|发|打|回复?|提(?!前|醒)|说|讲|写|用(?=[^再]*[字词表语文])|推荐|联系|透露|告诉|约|订|买|付|转发?|删|动|碰|打扰|催|谈|聊)|"
                  r"(?<![a-z])(?:never|don['’]?t|do not|must not|mustn['’]?t|no more|stop)(?![a-z])", re.I)


def bans(line: str) -> bool:
    """他要秘书照办的一句，是不许做的事（「以后别给房东打电话」）。这样的只有他自己说清楚不用守了才放开。认多了不要紧：换掉它以前多问他一句。"""
    line = period.unmarked(line)
    return _BAN.search(phrase.norm(line)) is not None or _BAN.search(line) is not None          # norm 去掉了空格，英文照原样看


def polite(clause: str) -> bool:
    """单独成一段的客气话。"""
    return _POLITE.fullmatch(clause) is not None


def temporary(e: dict) -> bool:
    """这一条到哪天就不是了，那天以后照平常的。说好了哪天由别的一条接着的（replaced_by，memory.swapped），不是。"""
    return period.spans(e["line"])[1] is not None and not e.get("replaced_by")


def _dates(e: dict) -> tuple[date, date]:
    start, over = period.spans(e["line"])
    return start or date.min, over or date.max


def _usual(line: str) -> bool:
    """平常的一条，后面说了除了哪些（「没说几点的……8 点，学习除外」「……，周末除外」）。"""
    s = phrase.norm(period.unmarked(line))
    return any((m := p.fullmatch(s)) and _cond(m["x"]) and _whole(m["rest"]) for p in _BUT)


def over(new: dict, old: dict) -> bool:
    """后写的一条（new：line、rule）换不换得掉以前的一条（old）：管的是同一样、管的范围（on）也一样；新说的是平常的，以前平常的那条带着「……除外」的也换（_usual）。主动消息的时段，
    以前那条说到的几头，后写的都说到了。他不许找他的（forbids、quiet），要一样的范围，后写的一整句都是规矩、旁边没有别的话，才换得掉。
    范围不一样的都留着：新说了平常的，例外照旧；新说了例外，平常的照旧（beside 告诉他）。有期限的（temporary）和没期限的谁也不换谁；两条都有期限的，后写的把以前那几天都盖住了才换。"""
    a, b = new["rule"], old["rule"]
    no = barring_line(old)
    if a["kind"] != b["kind"] or a["kind"] == "hours" and not {*b} - {"on"} <= {*a} or temporary(new) != temporary(old):
        return False
    if _flat(a.get("on")) != _flat(b.get("on")) and (no or a.get("on") or not _usual(old["line"])) or no and _read(new["line"]) is None:
        return False
    (start, end), (was, till) = _dates(new), _dates(old)
    return not temporary(new) or start <= max(was, period.today()) and end >= till


def told(text: str) -> list[tuple[str, dict]]:
    """他在对话里说的整段话里定的几样：[(哪一句，哪一样)]。整段都是这样的话才算（一句里用逗号连着说几样的也行，客气话不算）；还有一截读不出来的：说不准那一截是不是在
    加条件、反悔、转述别人的，一样都不算。同一样、同一个范围说了两个数的（「……8 点。算了，……9 点」）也不算。"""
    out: dict[str, tuple[str, dict]] = {}
    kind = None
    for s in re.split(r"(?<=[。!！；;?？])|\n", text):
        got = _several(s, kind)
        kind = got[-1][1]["kind"] if got else kind
        if not got and not polite(s) or any(out.setdefault(f"{r['kind']}{_flat(r.get('on'))}", (x, r))[1] != r for x, r in got):
            return []
    return [*out.values()]


def lasts(line: str, base: date) -> tuple[date | None, date, str] | None:
    """period.lasts：打头说了只到哪天的。整句就是一条规矩的（「周末上午九点以前别来找我」是每个周末），说的不是到哪天：None。"""
    return None if read(line) else period.lasts(line, base)


def stated(text: str, base: date) -> list[tuple[str, dict]]:
    """told；整段只说了一样、前面写着从哪天起、只到哪天的（period.begins、lasts；base：说这句话的那天），去掉那几个字再读：日子另记（remember.Hear._begun）。"""
    if got := told(text):
        return got
    rest = period.cut(text, base)
    till = lasts(rest, base)
    got = next(filter(None, (told(x) for x in (*([rest] if rest != text else []), *([till[2]] if till else [])))), [])
    return got if len(got) == 1 else []


def _one(x: str, kind: str | None) -> dict | None:
    """一条规矩。kind：前一小句定的是哪一样。「没说几点的提醒定在早上 8 点，周末的定在 11 点」：后一小句接着说同一样。"""
    m = kind in CLOCKS and re.fullmatch(rf"{_LINE}(?P<x>.+?的),?(?P<put>{_SET}.+)", phrase.norm(x))
    return read(x) or (read(f"{m['x']},{WHAT[kind]}{m['put']}") if m else None)


def _several(s: str, kind: str | None = None) -> list[tuple[str, dict]]:
    """挨着说的几条规矩（_one）：每个字都要在哪一条里。"""
    if one := _one(s, kind):
        return [(s, one)]
    for m in re.finditer("[,，]", s[:2 * LONGEST]):
        if (one := _one(s[:m.start()], kind)) and (rest := _several(s[m.end():], one["kind"])):
            return [(s[:m.start()], one), *rest]
    return []


def within(window: tuple[int, int], hour: int) -> bool:
    """这个钟点在不在时段里。(22, 2) 是晚上 10 点到第二天 2 点；(12, 12) 是哪个钟点都不行（window）。"""
    a, b = window
    return a <= hour < b if a <= b else hour >= a or hour < b


def window_text(window: tuple[int, int]) -> str:
    a, b = window
    return f"{a}–{b} 点" if a < b else f"{a} 点到第二天 {b} 点"


def check(raw, line: str, said: str | None = None, terms: dict | None = None, day: date | None = None) -> dict | None:
    """这条习惯管着程序的哪一样。模型说是哪一样（raw，也报了多少），程序照这句话自己读（read），两边一样才收；不是这几样、读不准、和模型的
    对不上：None（这条习惯只进提示词）。不许在哪几个钟点找他的（forbids）、不许主动找他的（quiet），程序读得出就收，不等模型也这么说。只管哪几天、哪一类事（on）是程序读的，模型不报。
    said：在对话里说的，他的原话——line 是模型摘的，他原话里也要是这个意思（stated，day 那天说的）。terms：问过了，那一句里哪几个字是条件、例外（read）。"""
    got = read(line, terms)
    if got is None or said is not None and not any(same(got, r) for _, r in stated(said, day or period.today())):
        return None
    if forbids(line) or quiet(got):
        return got
    return got if isinstance(raw, dict) and agrees(raw, got) else None


# 他要定的是这一样，那句话读不出来：告诉他怎么说。每个例子 read 都读得出
EXAMPLES = {"time": "没说几点的提醒定在早上 8 点", "morning": "只说了上午的提醒定在早上 9 点", "afternoon": "只说了下午的提醒定在下午 3 点", "evening": "只说了晚上的提醒定在晚上 8 点",
            "hours": "只在早上 9 点到晚上 9 点找我", "daily": "每天最多找我 3 次", "lead": "截止的事提前两天提醒我", "followup": "跟进的事晚上问我"}


def agrees(raw: dict, rule: dict) -> bool:
    """模型报的（raw）和程序读出来的（rule），是不是同一样、定成一样多。"""
    return raw.get("kind") == rule["kind"] and all(_given(raw, k) == v for k, v in rule.items() if k not in ("kind", "on"))


def unread(raw: dict, line: str, lost: list[str] = ()) -> str:
    """模型说这一句在定其中一样，程序没收（check）：在备注里告诉他怎么说；lost：是哪几个字没读准（unfound）。这一句读得出、和模型说的一样的，是他原话里还有别的：单独说就行；读不出的，给一个例子。"""
    if mixed(line):
        if (x := _among(line)) is None:
            return "还没照着办，先照旧：一句里说了几样，我没读准，要一样说一句"
        like = EXAMPLES[_read(x)[1]["kind"]]
        return (f"还没照着办，先照旧：「{x}」以外的那几个字说的是哪几天、哪一类事，我自己认不准。说成星期几、到几月几号我就照办，例如「周末{like}」「到一月十号为止，{like}」；"
                f"什么时候都这样的，单独说「{x}」")
    how = "单独说这一句就行" if check(raw, line) else f"{'要说全从几点到几点，' if raw['kind'] == 'hours' else ''}例如「{EXAMPLES[raw['kind']]}」"
    part = "" if check(raw, line) or not re.search("周|星期|礼拜|工作日|平日|除|例外|只有|时候|期间|那几天", line) else (
        "；只管哪几天的，把哪几天写在最前面，例如「周末只在早上 10 点到晚上 9 点找我」" if raw["kind"] in ("hours", "daily") else
        "；只管哪几天、哪一类事的写在最前面，例如「周末学习的提醒，没说几点的定在上午 11 点」")
    return f"还没照着办，{'、'.join(f'「{x}」' for x in lost) or '这句话'}我没读准，先照旧；{how}{part}"


def _given(raw: dict, k: str):
    """模型报的多少，写成程序的写法：「8:00」是 08:00，「晚上」是 evening，到 0 点是到 24 点。"""
    x = raw.get(k)
    if k == "at":
        return str(x).strip().zfill(5)
    return PART.get(x, x) if k == "part" else 24 if k == "end" and x == 0 else x


def known(rule: dict | None, line: str, terms: dict | None = None) -> dict | None:
    """总账里记着的 rule → 现在认得的：和现在照这一句读出来的一样才算。旧版留下的（「可以发给云端」）、读错了的（「不要定在早上 8 点」
    记成了 8 点）不算规矩，这条习惯当普通的一句。读记住的事时认这一次（ledger.memory_entry），用的地方不用再认。"""
    return rule if rule and rule == read(line, terms) else None


def describe(rule: dict) -> str:
    """“记下了”那一行写它管到了什么：以后没说几点的提醒定在 8:00；只管一部分的写在前面：以后周末学习的事，没说几点的提醒定在 11:00。"""
    kind = rule["kind"]
    head, tail = front(rule.get("on"), "的事，")
    if kind in CLOCKS:
        what = f"{WHAT[kind]}定在 {int(rule['at'][:2])}:{rule['at'][3:]}"
    elif kind == "hours":
        what = f"只在 {window_text((rule['start'], rule['end']))}主动找你" if {"start", "end"} <= {*rule} else f" {rule['end']} 点以后不主动找你" if "end" in rule else f" {rule['start']} 点以前不主动找你"
    elif kind == "lead":
        what = f"有截止的事提前 {span(rule['n'])}提醒你"
    elif kind == "followup":
        what = f"跟进的事定在 {int(rule['at'][:2])}:{rule['at'][3:]} 问你" if rule.get("at") else f"跟进的事放在{PART_NAME[rule['part']]}问你"
    elif kind == "daily":
        what = "不主动找你，也不响；你自己定的提醒照常" if quiet(rule) else f"每天最多主动找你 {rule['n']} 次"
    else:
        raise ValueError(kind)
    return f"以后{head}{what}{tail}"


def amount(rule: dict) -> str:
    """定成多少，短的：早上 8 点、提前 2 天、10–21 点、每天 1 次。"""
    if rule.get("at"):
        return spoken(rule["at"])
    return {"lead": lambda: f"提前 {span(rule['n'])}", "daily": lambda: f"每天 {rule['n']} 次", "followup": lambda: PART_NAME[rule["part"]],
            "hours": lambda: window_text((rule["start"], rule["end"])) if {"start", "end"} <= {*rule} else f"{rule['end']} 点以后不找你" if "end" in rule else f"{rule['start']} 点以前不找你"}[rule["kind"]]()


def beside(new: dict, others: Iterable[dict]) -> tuple[str, list[dict]]:
    """新记下的一条（new：line、rule）旁边，管着同一样、范围或者日子不同、还在用的几条，一句告诉他：「周末学习的还照上午 11 点」「别的还照早上 8 点」。连同说到的是哪几条；没有：空的。
    others：在用的别的习惯。主动消息的时段照 window：两条都管着的，照严的。不许主动找他的（quiet）和别的条数碰上：先照不许的。"""
    line, rule, out, told = new["line"], new.get("rule"), [], []
    for e in others:
        r = e.get("rule")
        if not rule or not r or r["kind"] != rule["kind"] or over(new, e) or not (
                _dates(e)[0] < _dates(new)[1] and _dates(new)[0] < _dates(e)[1]) or e.get("replaced_by") and e["replaced_by"] == new.get("id"):
            continue
        told.append(e)
        on, mine = r.get("on"), rule.get("on")
        inner, outer = narrower(on, mine), narrower(mine, on)
        if quiet(r) or quiet(rule) and not outer:
            out.append(f"「{e['line']}」还在，" + ("它说的那些日子还是一条都不主动说" if quiet(r) else "现在说的这条先算"))
        elif _flat(on) == _flat(mine) and temporary(new) and not temporary(e):
            out.append(f"过了那天还照{amount(r)}")
        elif period.unmarked(e["line"]) != e["line"]:
            out.append(f"「{e['line']}」还照旧")
        elif not weekdays(on) & weekdays(mine):
            out.append(f"{where(on)}{'' if _SOMETIME.search(on.get('about', '')) else '的'}还照{amount(r)}" if "but" not in on else f"「{e['line']}」还照旧")
        elif rule["kind"] == "hours" and not (outer and {*r} <= {*rule, "on"} or inner and {*rule} <= {*r, "on"} and not forbids(line)):
            out.append(f"「{e['line']}」还在，两条都管得到的时候照严的")
        elif on is None:
            out.append(f"别的还照{amount(r)}")
        elif inner and "but" not in on:
            out.append(f"{where(on)}{'' if _SOMETIME.search(on.get('about', '')) else '的'}还照{amount(r)}")
        else:
            out.append(f"「{e['line']}」还照旧" + ("" if inner or outer else "，两条都管得到的照刚说的这条"))
    return "，".join(out), told


def spoken(at: str) -> str:
    """"22:30" → 晚上 10 点半。"""
    h, m = int(at[:2]), int(at[3:])
    part = "凌晨" if h < 5 else "早上" if h < 9 else "上午" if h < 12 else "中午" if h == 12 else "下午" if h < 18 else "晚上"
    return f"{part} {h - 12 if h > 12 else h} 点" + ("" if not m else "半" if m == 30 else f" {m} 分")


def say(rule: dict) -> str:
    """一样写成一句习惯（read 读回来是同一样，连同只管哪些）：没说几点的提醒都定在上午 10 点；周末学习的提醒，没说几点的都定在上午 11 点。"""
    kind, on = rule["kind"], rule.get("on")
    head, tail = front(on, "的提醒，" if kind in CLOCKS else "的，")
    if kind == "lead":
        return f"{head}有截止的事提前 {span(rule['n'])}提醒{tail}"
    if kind == "followup":
        return f"{head}跟进的事都定在{spoken(rule['at'])}问我{tail}" if rule.get("at") else f"{head}跟进的事{PART_NAME[rule['part']]}问我{tail}"
    if kind == "daily":
        return f"{head}每天最多找我 {rule['n']} 次{tail}" if rule["n"] else f"以后{head}别主动找我{tail}"
    if kind == "hours":
        a, b = (spoken(f"{rule[k]:02d}:00") if k in rule else None for k in ("start", "end"))
        return f"{head}只在{a}到{b}找我{tail}" if a and b else f"{head}{a}以前别找我{tail}" if a else f"{head}{b}以后别找我{tail}"
    return f"{head}{WHAT[kind].removesuffix('提醒') if head.endswith('的提醒，') else WHAT[kind]}都定在{spoken(rule['at'])}{tail}"


def managed(line: str, rule: dict | None, hush: bool | None) -> str | None:
    """记住的一句管到了程序的哪一样，给人看：rule 那一样；说到“发不发出去”的（按词，或者本机模型看过：hush），写清楚那只认他点的。都没有是 None。"""
    return "；".join([*([describe(rule)] if rule else []), *([ONLY_CLICKS] if hush or sensitive.says_out(line) else [])]) or None


# ───────────── 照哪一条 ─────────────

def of(habits: list[dict]) -> dict[str, list[dict]]:
    """在用的习惯里管着这几样的：种类 → 那几条，先写的在前（memory.habits 排好的）。平常的一条、几条例外都在里面，照哪一条由 choose 定。"""
    out: dict[str, list[dict]] = {}
    for e in habits:
        if e.get("rule"):
            out.setdefault(e["rule"]["kind"], []).append(e)
    return out


class Way(NamedTuple):
    """这件事照哪条习惯（没有是 None，照程序的默认）。lost：也管这一样、没用上的几条，各是为什么。doubt：照着的这一条说了除外的，这件在不在除外里没看出来。
      narrower  照的那条说得更具体          later   一样具体，照后说的
      under     另有一条比它先算，照的又不是那一条
      other     这件不是它管的那一类         but     这件是它说了除外的
      unsure    看不出是不是那一类          unasked  没看过是不是那一类
      day       不在它说的那几天            some    重复的，不是每次都在它说的那几天
      soon      重复的，它还没开始          until   重复的，它到哪天就不是了（temporary）
      dated     照的那条有期限，它是平常的  quiet   他说了那天别主动找他
      also      一起管着的（主动消息的时段，window）
      late      截止提前几天的，那天已经过了，定在了前一天（when.py）
    open：没看出来的几条里，要是算那一类，定的就不一样了的（编号）：只有这几条值得告诉他。"""
    habit: dict | None
    lost: tuple[tuple[dict, str], ...] = ()
    doubt: str | None = None
    open: tuple[str, ...] = ()


YES, NO, UNSURE = "yes", "no", "unsure"          # 这件事是不是哪一条说的那一类（memory.fitted）


def _fits(on: dict, days: frozenset[int], said: str | None) -> tuple[str | None, str | None]:
    """（管不到这件事的原因，管得到是 None；说了除外、看不出在不在里面的）。days：这件事在星期几；said：它是不是 on 说的那一类。"""
    if not days & weekdays(on):
        return "day", None
    if not days <= weekdays(on):
        return "some", None
    if "about" in on:
        return {YES: None, NO: "other", UNSURE: "unsure"}.get(said, "unasked"), None
    if "but" in on and (out := days & weekdays(on["but"])):
        return ("but" if out == days else "some", None) if said == YES else (None, {NO: None, UNSURE: "unsure"}.get(said, "unasked"))
    return None, None


def _then(e: dict, day: date | frozenset[int]) -> str | None:
    """那天管不管得到，照这一句末尾写的日子（period.py）：管不到的原因。day：哪天；重复的（星期几的那几天）从现在起一直有，照现在在用的、不会到期的。"""
    start, over = _dates(e)
    if isinstance(day, date):
        return None if start <= day < over else "day"
    return "soon" if start > period.today() else "until" if temporary(e) else None


def _before(x: dict, e: dict) -> str | None:
    """两条都管得到的，x 为什么先算：说得更具体；范围一样，x 有期限、e 是平常的。不先算：None。"""
    a, b = (_flat(z["rule"].get("on")) for z in (x, e))
    return "narrower" if narrower(a, b) else "dated" if a == b and temporary(x) and not temporary(e) else None


def _amount(way: Way, kind: str) -> dict:
    """照这一条定成多少；没有照着的，程序的默认。"""
    return {k: v for k, v in way.habit["rule"].items() if k not in ("kind", "on")} if way.habit else {"at": DEFAULT[kind]} if kind in DEFAULT else {}


def choose(ways: list[dict], day: date | frozenset[int], fits: dict[str, str]) -> Way:
    """管着同一样的几条（of）里，这件事照哪一条（_choose），连同没看出来、又要紧的几条（open）。"""
    way, out = _choose(ways, day, fits), []
    for e, why in [*way.lost, *([(way.habit, way.doubt)] if way.doubt else [])]:
        if why in (UNSURE, "unasked"):
            yes = _choose(ways, day, {**fits, **{x["id"]: YES for x in ways if _flat({"about": topic(x["rule"].get("on")) or ""}) == _flat({"about": topic(e["rule"]["on"])})}})
            if (yes.habit is e) != (way.habit is e) and _amount(yes, e["rule"]["kind"]) != _amount(way, e["rule"]["kind"]):
                out.append(e["id"])
    return way._replace(open=tuple(out))


def _choose(ways: list[dict], day: date | frozenset[int], fits: dict[str, str]) -> Way:
    """那天管得到它的里面，没有哪一条在它前面的（_before）；剩下几条的，先照有期限的，再照后写的。"""
    ok, lost = [], []
    for e in ways:
        why, doubt = _then(e, day), None
        if why is None:
            why, doubt = _fits(e["rule"].get("on") or {}, frozenset({day.weekday()}) if isinstance(day, date) else day, fits.get(e["id"]))
        if why:
            lost.append((e, why))
        else:
            ok.append((e, doubt))
    if not ok:
        return Way(None, tuple(lost))
    no = [x for x in ok if quiet(x[0]["rule"])]
    best = no or [(e, d) for e, d in ok if not any(_before(x, e) for x, _ in ok)]
    top, doubt = max(enumerate(best), key=lambda x: (temporary(x[1][0]), x[0]))[1]
    lost += [(e, "quiet" if no and not quiet(e["rule"]) else _before(top, e) or ("under" if any(_before(x, e) for x, _ in ok) else None) or ("dated" if temporary(top) and not temporary(e) else "later"))
             for e, _ in ok if e is not top]
    return Way(top, tuple(lost), doubt)


class Ways:
    """在用的习惯定的几点、提前多久。fits：这件事是不是哪一条说的那一类（那条的编号 → yes、no、unsure），摘它的时候看的。"""

    def __init__(self, habits: list[dict], fits: dict[str, str] | None = None):
        self.habits, self.fits, self.ways = habits, fits or {}, of(habits)
        self.scoped = any(e["rule"].get("on") for es in self.ways.values() for e in es)      # 有没有只管一部分的

    def about(self, fits: dict[str, str] | None, at: int | None = None) -> Ways:
        """换成说这件事的。at：什么时候看的（毫秒）；那以后又改过的一条（wrote，memory.governing），看的不是现在这一句，不算看过。"""
        old = {e["id"] for e in self.habits if at is not None and e.get("wrote", 0) > at}
        return Ways(self.habits, {k: v for k, v in (fits or {}).items() if k not in old})

    def __call__(self, kind: str, day: date | frozenset[int]) -> Way:
        """kind 那一样，这一天照哪一条。重复的提醒给它落在星期几：每次都管得到的才照。"""
        return choose(self.ways.get(kind, []), day, self.fits)

def topical(habits: list[dict], kinds: Iterable[str]) -> list[dict]:
    """在用的习惯里，管着 kinds 这几样、只管哪一类事的几条：要看一件事是不是那一类（memory.TOPIC_ITEM）。"""
    return [e for e in habits if e.get("rule") and e["rule"]["kind"] in kinds and topic(e["rule"].get("on"))]


# 没照的一条，在「为什么」里怎么说。day 不说：那一句自己写着哪几天
ASIDE = {"narrower": "照的这条比「{line}」说得更具体", "under": "另有一条比「{line}」先算", "also": "「{line}」也一起管着", "later": "「{line}」一样具体，照后说的", "other": "不是「{topic}」，没照「{line}」",
         "but": "是「{topic}」，「{line}」说了除外", "unsure": "看不出算不算「{topic}」，没照「{line}」", "unasked": "没看过算不算「{topic}」，没照「{line}」",
         "some": "不是每次都管得到，没照「{line}」", "soon": "重复的没照「{line}」，它还没开始", "until": "重复的没照「{line}」，它到那天就不是了",
         "dated": "照的这条是这段日子的，「{line}」是平常的", "late": "按「{line}」提前的那天已经过了，定在前一天", "quiet": "你说了那天别主动找你，没照「{line}」"}
DOUBT = {"unsure": "看不出算不算「{topic}」，当它不算", "unasked": "没看过算不算「{topic}」，当它不算"}


def aside(lost: Iterable[tuple[dict, str]]) -> tuple[list[str], list[dict]]:
    """没照的几条，一条一句给他看的话，和话里引着的那几条。"""
    told = [(ASIDE[why].format(line=e["line"], topic=topic(e["rule"].get("on"))), e) for e, why in lost if why in ASIDE]
    return [x for x, _ in told], [e for _, e in told]


def undoubted(text: str, lines: Iterable[str]) -> str:
    """从说给他听的字里拿掉括号里 doubted 引着这几句的（那条习惯彻底删了，erase._scrub）。"""
    for x in lines:
        text = re.sub(rf"（看不出这件算不算「[^「」]*」，(?:按不算办|没照)「{re.escape(x)}」）", "", text)
    return text


def _window(habits: list[dict], default: tuple[int, int], day: date) -> tuple[tuple[int, int], Way]:
    """这一天主动消息的时段：（几点到几点，照的哪条习惯，几条一起管着的是后记的那条，别的在 lost 里；照默认的，habit 是 None）。
    只管哪几天的、说到的几头比平常那条先算；后说的不许找他的（forbids）说到了这一天，前面的例外松不开它，照严的。
    说全了两头的打底（几条都算的取严的），没有就是默认的。只说了一头的：打底的是默认的，照他说的；是说全了的一条的，取严的那个（「只在 8 点到 22 点找我」「九点以后别找我」：8–21 点）。
    对不上的（22 点到 2 点，「九点以后别找我」），没说的那一头用默认的；还对不上（12 点以前、12 点以后都别找）：哪个钟点都不行。"""
    every = of(habits).get("hours", [])
    fit = [e for e in every if not _then(e, day) and day.weekday() in weekdays(e["rule"].get("on"))]
    ways = [e for n, e in enumerate(fit) if not any(
        _before(x, e) and {*e["rule"]} <= {*x["rule"], "on"} and (m > n or not forbids(e["line"])) for m, x in enumerate(fit))]
    full = [e["rule"] for e in ways if {"start", "end"} <= {*e["rule"]}]
    starts, ends = ([e["rule"][k] for e in ways if k in e["rule"] and not {"start", "end"} <= {*e["rule"]}] for k in ("start", "end"))
    a, b = (full[-1]["start"], full[-1]["end"]) if full else default
    if len(full) > 1 and all(r["start"] < r["end"] for r in full):
        a, b = max(r["start"] for r in full), min(r["end"] for r in full)
        b = max(a, b)
    if starts or ends:
        a, b = max([*starts, *([a] if full or not starts else [])]), min([*ends, *([b] if full or not ends else [])])
        if a >= b:
            a, b = max(starts, default=default[0]), min(ends, default=default[1])
        b = max(a, b)
    return (a, b), Way(ways[-1] if ways else None, tuple(
        (e, "also" if any(e is x for x in ways) else next(w for x in fit if (w := _before(x, e))) if any(e is x for x in fit) else "day") for e in every if not ways or e is not ways[-1]))


def constraints(habits, kind, day):
    for entry in habits:
        rule = (entry.get("terms") or {}).get("preference")
        if rule and rule["kind"] == kind and not _then(entry, day):
            yield {**entry, "rule": rule}


def window(habits: list[dict], default: tuple[int, int], day: date) -> tuple[tuple[int, int], Way]:
    hours, way = _window(habits, default, day)
    for entry in constraints(habits, "hours", day):
        rule = entry["rule"]
        allow = (rule["start"], rule["end"])
        common = {h for h in range(24) if within(hours, h) and within(allow, h)}
        if len(common) == sum(within(hours, h) for h in range(24)):
            continue
        starts = [h for h in common if (h-1)%24 not in common]
        ends = [h+1 for h in common if (h+1)%24 not in common]
        if len(starts) > 1:
            # Disjoint windows cannot be represented by this scheduler. Fail closed.
            return (0, 0), Way(entry)
        hours, way = ((starts[0], ends[0]) if common else (0, 0)), Way(entry)
    return hours, way


def barring(way: Way, hour: int) -> Way:
    """这个钟点不说，是一起管着那天的几条（window）里的哪一条说的：照的换成它，别的算一起管着的。哪一条都没说（默认的规矩）：habit 是 None。"""
    both = [e for e in [way.habit, *(e for e, why in way.lost if why == "also")] if e]
    it = next((e for e in both if not within((e["rule"].get("start", 0), e["rule"].get("end", 24)), hour)), None)
    return Way(it, tuple([*((e, "also") for e in both if e is not it), *((e, why) for e, why in way.lost if why != "also")]))


def daily(habits: list[dict], default: int, day: date) -> tuple[int, Way]:
    """这一天最多主动说几条：（条数，照的哪条习惯；照默认的，habit 是 None）。0 是他说了别主动找他（quiet）：一条都不说，也不推送。"""
    way = Ways(habits)("daily", day)
    n = way.habit["rule"]["n"] if way.habit else default
    for entry in constraints(habits, "daily", day):
        if entry["rule"]["n"] < n:
            n, way = entry["rule"]["n"], Way(entry)
    return n, way
