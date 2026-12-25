"""程序认得的习惯（docs/秘书后台.md「它怎么学」）：程序自己定的默认值只有这几样，你的习惯能管到它们。

  time       没说几点的提醒定在几点（默认 9:00）
  morning    只说了上午的提醒定在几点（默认 9:00）
  afternoon  只说了下午的（默认 15:00）
  evening    只说了晚上的（默认 20:00）
  hours      主动消息只在几点到几点说（默认 9–21 点，.env 的 LOCAL_HELPER_PROACTIVE_HOURS）。只说了一头的（「九点以后别找我」）只记那一头
             （end），另一头照说全了的那条习惯，没有就照默认（window）
  daily      每天最多主动说几条（默认 3 条）
  lead       截止的事提前多久提醒（默认：带钟点的提前 1 小时，只说了哪天的提前 1 天；when.py）
  followup   推断的跟进在一天里什么时候问（默认：模型挑的档自带的钟点，when.BUCKETS）。记钟点（at）或时段（part：morning、
             afternoon、evening；时段换成钟点照上面 morning / afternoon / evening 的习惯，没有就 9、15、20 点）。
             跟进的时刻取不早于原来时刻的第一个这个钟点（when.bucket）
他的私事发不发云端不在这里：那只认他点的（consent.py），写成习惯也打不开，说到了只会停下来（memory.append）。

一条习惯记下时（你说的、亲手写的、学来的都一样），本地模型填 values 的那一步顺带看它是不是在定其中一样（remember.py、
memory.fill）。模型说的不算数，程序自己再把那句话读一遍（read）：整句每个字都用得上、是同一样、多少也一样，才记在这条习惯上（rule）；
不许在哪几个钟点找他的（forbids），程序读得出就收，不等模型也这么说；读不准的（反着说、加了条件、没说清上午下午）一律不收，照旧只进提示词。程序定这几样时先看在用的习惯：有就照它，决定记录的依据是 habit、
指到那一条；没有才用默认，依据照旧是 self。两条习惯定同一样：新的换掉旧的（over，memory.append）；只说了一头的换不掉说全了的，两条一起管着。
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime

from .. import sensitive
from ..vision import schema
from . import period, phrase
from .when import span

KINDS = ("time", "morning", "afternoon", "evening", "hours", "daily", "lead", "followup")
CLOCKS = ("time", "morning", "afternoon", "evening")
RANGE = {"time": (0, 23), "morning": (5, 11), "afternoon": (12, 17), "evening": (17, 23)}   # 几点算得上这一种
WHAT = {"time": "没说几点的提醒", "morning": "只说了上午的提醒", "afternoon": "只说了下午的提醒", "evening": "只说了晚上的提醒"}
PART = {"上午": "morning", "下午": "afternoon", "晚上": "evening"}                     # 跟进的时段：模型的写法 → 程序的
PART_NAME = {v: k for k, v in PART.items()}
PART_HOURS = {"morning": 9, "afternoon": 15, "evening": 20}                          # 时段没有习惯管着时定在几点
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
ONLY_CLICKS = "发不发云端只认你点的，在 App「发不发云端」里改"
NONE = {"kind": "none", "at": None, "part": None, "start": None, "end": None, "n": None}


# ───────────── 读他那句话 ─────────────
# 一句话管着哪一样、定成多少，程序自己从头读到尾：整句合得上下面一种句式、每个字都用上了才算。时间的词交给 phrase.py 认。
# 多出一个字（「不要」「周末」「除非」）就合不上：不收，这条习惯只进提示词。模型只说它管的是哪一样，多少照这里读出来的。

LONGEST = 80                                     # 一句规矩不会比这长；长的不读
_LINE = rf"\A(?=.{{1,{LONGEST}}}\Z)"              # 先看长短：下面的式子几处重复连着，贴进来的一大段会算很久
_AH = ("(?:(?:以后|今后|往后|从(?:今天|现在|今)(?:开始|起|往?后)|记住|记着|记一下|帮我记一?下|我的习惯是|麻烦你?|请你?|你|算了|嗯|好的?|那|就)"
       "[,:、]?)*+")                               # 占住不放：「请你」也拆得成「请」「你」，一长串「请你，请你」每种拆法都试就算不完
_END = "(?:吧|就好|就行|就可以|即可|好了|了|啊|哈|谢谢|记住|[,.。!;~])*"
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
_DUE = "(?:有|带)?(?:截止|到期|期限|deadline|ddl)(?:的?(?:日期|时间|日|期限))?"
_POLITE = re.compile(r"\W*+(?:谢谢你?|好的?|嗯|记住了?|记一下|记着)?+\W*+")   # 单独成一句的客气话，不影响别的
_CLOCKS = re.compile(rf"{_LINE}{_AH}(?:提醒里?)?(?:{_TIMELESS}|(?:只|光|仅)(?:说|讲|写|提)(?:了|到|是)*(?P<only>上午|下午|晚上)|(?P<of>上午|下午|晚上)(?=的提醒))"
                     rf"的?{_THING}?{_PUT}(?P<t>.+?)(?:提醒我?|叫我|通知我|算|说|来)?{_END}")
_FOLLOWS = re.compile(rf"{_LINE}{_AH}{_FOLLOW}{_PUT}(?P<t>.+?)(?:来|再)?(?:问一下我?|问我?|跟进|说|找我)?{_END}")
_HOURS = re.compile(rf"{_LINE}{_AH}(?:(?P<what>{_TALKS})(?:是|为|定在|放在|都|就|,|要)*)?(?:每天)?(?P<no>{_NO})?(?P<only>只(?:能|可以|许|准)?(?:在|有)?)?(?:在|从)?(?:每天)?"
                    rf"(?P<t>.+?)(?:之间|期间|这段时间|的时候|里|内)?{_MAY}(?P<not>{_NO})?{_MAY}(?P<talk>{_TALK})?{_END}")
_DAILY = re.compile(rf"{_LINE}{_AH}(?P<what>{_TALKS})?(?:,|都|就|你)*(?:每天|一天)(?:之?内|里)?(?P<a>{_TALK})?"
                    rf"(?:最多|至多|顶多|(?:不|别|不要|不能)(?:超过|多于))(?:只|能|可以)*(?P<b>{_TALK})?(?P<n>{phrase.NUM})(?:次|条|回|遍)"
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
    if c.half == "now":
        return None
    try:
        at = phrase.clock(parts, c, False, _ANY)
    except phrase.Unclear:
        return None
    s = int(at.off.total_seconds())
    return None if at.noon or s % 60 else (s // 3600, s % 3600 // 60)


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


def read(line: str) -> dict | None:
    """一句话 → 它管着程序的哪一样、定成多少。整句每个字都有着落才算（末尾写着从哪天起的，period.py，不看）；读不准的、不是这几样的：None。"""
    s = phrase.norm(period.unmarked(line))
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
    if _QUIET.fullmatch(s) and re.search("主动|以后|今后|往后|从今|从现在", s):
        return {"kind": "daily", "n": 0}
    if m := _DAILY.fullmatch(s):
        n = phrase.number(m["n"])
        return {"kind": "daily", "n": n} if any(m[k] for k in ("what", "a", "b", "msg", "c")) and n is not None and 1 <= n <= 20 else None
    if m := _LEADS.fullmatch(s):
        return {"kind": "lead", "n": n} if (m["what"] or m["tell"]) and (n := _lead(m["t"])) else None    # 「截止时间提前一天」说的是截止改了
    return _hours(m) if (m := _HOURS.fullmatch(s)) else None


def forbids(line: str) -> bool:
    """不许在哪几个钟点找他的、只许在哪几个钟点找他的一句。"""
    m = _HOURS.fullmatch(phrase.norm(period.unmarked(line))) if (read(line) or NONE)["kind"] == "hours" else None
    return m is not None and bool(m["no"] or m["not"] or m["only"])


def quiet(rule: dict | None) -> bool:
    """一条都不主动说的那一样（「以后别主动找我」）。"""
    return rule == {"kind": "daily", "n": 0}


def allows(line: str) -> bool:
    """说可以找他（「随时可以找我」）。反着说的、问着说的（「能不能晚点找我」）不算。"""
    s = phrase.norm(line)
    return all(re.search(x, s) for x in (_TALK, "可以|能|随时|都行|没关系|没事")) and not re.search("别|不|吗", s)


# 不许的：「别、不要、不许……」，或者「不」后面跟着替他做的事（「不主动给房东发消息」）；「不用、不必」是用不着，不是不许。「别忘了、别漏了」是要做的事
_BAN = re.compile("(?<![特分级类区个识鉴派辨送离告性派])别(?![的人处名墅致扭针墨是]|忘|漏|落下|错过|弄丢|迟到)|(?<!要)不要(?!紧|忘|漏|落下|错过|弄丢|迟到|钱|求)|不许|不准|(?<!能)不能(?!忘|漏|少|没有)|不可以?(?![思能])|不得(?![不已了])|"
                  "禁止|严禁|切勿|请勿|勿(?=[动扰打发给提])|甭|(?:绝|再也)不(?:要|能|许|准)?|不再|"
                  "(?<![是要会能用必])不(?:主动|擅自|随便|私自)?(?:替|帮|跟|和|给|把|向|往|对|发|打|回复?|提(?!前|醒)|说|讲|写|用(?=[^再]*[字词表语文])|推荐|联系|透露|告诉|约|订|买|付|转发?|删|动|碰|打扰|催|谈|聊)|"
                  r"(?<![a-z])(?:never|don['’]?t|do not|must not|mustn['’]?t|no more|stop)(?![a-z])", re.I)
_MAY_NOW = re.compile("(?:可以|能|准|允许|随便)(?:再|继续|照常|直接)?.{0,40}?(?:了|啦|没关系|没事|无所谓)|(?:不用|不必)(?:再|继续)?(?:避|忌|守|管|照).{0,12}|(?:取消|作废|解除|不算数?了|放开|不管用了).{0,6}|.{1,20}(?:取消|作废|解除|不算数?了|放开)(?:了|吧)?|"
                      r"you can .{1,60} (?:again|now)|it['’]?s (?:ok|okay|fine) to .{1,60} (?:again|now)", re.I)
_SOFT = re.compile("以后|今后|往后|从今天起|从现在起|从今往后|永远|千万|一律|绝对|再|都|也|主动|给我|我|了|请|你")
_ASKED_OR_NOT = re.compile("[?？吗嘛么]|能不能|可不可以|要不要|是不是|行不行|不可以|不能|不准|不许|别(?![人的处])")


def bans(line: str) -> bool:
    """他要秘书照办的一句，是不许做的事（「以后别给房东打电话」）。这样的只有他自己说清楚可以了才放开（standing.Reading.lifts）。认多了不要紧：换掉它以前多问他一句。"""
    line = period.unmarked(line)
    return _BAN.search(phrase.norm(line)) is not None or _BAN.search(line) is not None          # norm 去掉了空格，英文照原样看


def lifts(clause: str) -> bool:
    """他的一小句是不是像在说可以了（「可以给房东打电话了」「那条取消」）：问着说的、反着说的不是。只用来找地方、问他，放不放开不看它（standing.Reading.lifts）。"""
    return any(_MAY_NOW.search(x) for x in (phrase.norm(clause), clause)) and _ASKED_OR_NOT.search(clause) is None


def polite(clause: str) -> bool:
    """单独成一段的客气话。"""
    return _POLITE.fullmatch(clause) is not None


def covers(clause: str, line: str) -> bool:
    """一小句里有没有不许的那一句（line）里的每一个字（英文是每一个词）：「给房东打电话先说明来意」碰到了「别给房东打电话」。只用来看碰没碰到；放不放开看 frees。"""
    left, there = ({*re.findall(r"[a-z0-9]+|[^\W_a-z0-9]", x.lower())} for x in (_SOFT.sub("", _BAN.sub("", period.unmarked(line))), clause))
    return left <= there


_AGREED = re.compile("现在|又|可以|能|准|允许|继续|照常|直接|来|[啦吧呀的]|(?<![a-z])(?:you can|it['’]?s (?:ok|okay|fine) to|again|now|please)(?![a-z])", re.I)


_NOT = ("不要", "不许", "不准", "不能", "不可", "不可以", "不得", "不再")


_EVER = re.compile("以后|今后|往后|从今天起|从现在起|从今往后|永远|千万|一律|绝对|再|了|请|你")


def _core(line: str) -> str:
    """去掉「以后别」「可以……了」这些字，剩下的是哪一件事。「不写」「不给」只去掉「不」，那件事留着；「主动」「都」「给我」说的是宽窄，留着。"""
    x = _BAN.sub(lambda m: re.sub("^不(?:主动|擅自|随便|私自)?", "", m[0]) if m[0][0] == "不" and m[0] not in _NOT else "", period.unmarked(line))
    return re.sub(r"\W", "", _AGREED.sub("", _EVER.sub("", x))).lower()


def same_ban(a: str, b: str) -> bool:
    """两句不许的是同一件（「以后别给房东打电话」「不要再给房东打电话了」）。"""
    return bans(a) and bans(b) and bool(_core(a)) and _core(a) == _core(b)


def frees(clause: str, line: str) -> bool:
    """他的一小句说的是不许的那一条（line）可以了（lifts）：去掉「可以……了」「以后别」这些字，剩下的和那一条一字不差、先后一样。多了、少了、换了先后的都不算：
    「可以给房东的律师打电话了」「房东可以给我打电话了」「我妹可以给房东打电话了」说的是别的事。引着的、吃不准的（「可以给房东打电话了吧」）也不算。"""
    said, ban = (re.sub("主动|都|也", "", _core(x)) for x in (clause, line))
    return lifts(clause) and re.search("[「“\"'‘『]|吧", clause) is None and bool(said) and said == ban


def points(text: str) -> bool:
    """他这句话里有没有指着记下的一条（「给房东打电话那条不要了」「刚才记的取消」）：光说「不用了」「给房东打电话的事取消吧」的没有。"""
    return _THE_LINE.search(text) is not None


_THE_LINE = re.compile("[这那]一?[条句](?!提醒)|记[的下]|规矩|习惯|不算数|作废|解除")


def once(line: str) -> bool:
    """管得到程序的一句，说的可能只是这一次：「截止前一天提醒我」「跟进改到 9 点」「九点以后再找我」。不许的（forbids）、说清楚是哪一类事的（「没说几点的提醒」「截止的事」「跟进的事」「每天最多」），不会只是这一次。"""
    s, kind = phrase.norm(line), (read(line) or NONE)["kind"]
    if kind == "hours":
        return not forbids(line)
    return kind == "lead" and not _LEADS.fullmatch(s)["what"] or kind == "followup" and "的" not in s


def over(new: dict, old: dict) -> bool:
    """后写的一样（new）换不换得掉以前的（old）：管的是同一样；主动消息的时段，以前那条说到的几头，后写的都说到了。"""
    return new["kind"] == old["kind"] and (new["kind"] != "hours" or {*old} <= {*new})


def told(text: str) -> list[tuple[str, dict]]:
    """他在对话里说的整段话里定的几样：[(哪一句，哪一样)]。整段都是这样的话才算（一句里用逗号连着说几样的也行，客气话不算）；还有一截读不出来的：说不准那一截是不是在
    加条件、反悔、转述别人的，一样都不算。同一样说了两个数的（「……8 点。算了，……9 点」）也不算。"""
    out: dict[str, tuple[str, dict]] = {}
    for s in re.split(r"(?<=[。!！；;?？])|\n", text):
        got = _several(s)
        if not got and not ("?" not in s and "？" not in s and _POLITE.fullmatch(s)) or any(out.setdefault(r["kind"], (x, r))[1] != r for x, r in got):
            return []
    return [*out.values()]


def _several(s: str) -> list[tuple[str, dict]]:
    if one := read(s):
        return [(s, one)]
    for m in re.finditer("[,，]", s[:2 * LONGEST]):
        if (one := read(s[:m.start()])) and (rest := _several(s[m.end():])):
            return [(s[:m.start()], one), *rest]
    return []


def within(window: tuple[int, int], hour: int) -> bool:
    """这个钟点在不在时段里。(22, 2) 是晚上 10 点到第二天 2 点；(12, 12) 是哪个钟点都不行（window）。"""
    a, b = window
    return a <= hour < b if a <= b else hour >= a or hour < b


def window_text(window: tuple[int, int]) -> str:
    a, b = window
    return f"{a}–{b} 点" if a < b else f"{a} 点到第二天 {b} 点"


def check(raw, line: str, said: str | None = None) -> dict | None:
    """这条习惯管着程序的哪一样。模型说是哪一样（raw，也报了多少），程序照这句话自己读（read），两边一样才收；不是这几样、读不准、和模型的
    对不上：None（这条习惯只进提示词）。不许在哪几个钟点找他的（forbids）、不许主动找他的（quiet），程序读得出就收，不等模型也这么说。
    said：在对话里说的，他的原话——line 是模型摘的，他原话里也要是这个意思（told）。"""
    got = read(line)
    if got is None or said is not None and got not in [r for _, r in told(said)]:
        return None
    if forbids(line) or quiet(got):
        return got
    if not isinstance(raw, dict) or raw.get("kind") != got["kind"]:
        return None
    return got if all(_given(raw, k) == v for k, v in got.items() if k != "kind") else None


# 他要定的是这一样，那句话读不出来：告诉他怎么说。每个例子 read 都读得出
EXAMPLES = {"time": "没说几点的提醒定在早上 8 点", "morning": "只说了上午的提醒定在早上 9 点", "afternoon": "只说了下午的提醒定在下午 3 点", "evening": "只说了晚上的提醒定在晚上 8 点",
            "hours": "只在早上 9 点到晚上 9 点找我", "daily": "每天最多找我 3 次", "lead": "截止的事提前两天提醒我", "followup": "跟进的事晚上问我"}


def unread(raw: dict, line: str) -> str:
    """模型说这一句在定其中一样，程序没收（check）：在备注里告诉他怎么说。这一句读得出、和模型说的一样的，是他原话里还有别的：单独说就行；读不出的，给一个例子。"""
    how = "单独说这一句就行" if check(raw, line) else f"{'要说全从几点到几点，' if raw['kind'] == 'hours' else ''}例如「{EXAMPLES[raw['kind']]}」"
    return f"像是要改我自己定的几点、几条，可这句话我没读准，先照旧；{how}"


def _given(raw: dict, k: str):
    """模型报的多少，写成程序的写法：「8:00」是 08:00，「晚上」是 evening，到 0 点是到 24 点。"""
    x = raw.get(k)
    if k == "at":
        return str(x).strip().zfill(5)
    return PART.get(x, x) if k == "part" else 24 if k == "end" and x == 0 else x


def known(rule: dict | None, line: str) -> dict | None:
    """总账里记着的 rule → 现在认得的：和现在照这一句读出来的一样才算。旧版留下的（「可以发给云端」）、读错了的（「不要定在早上 8 点」
    记成了 8 点）不算规矩，这条习惯当普通的一句。读记住的事时认这一次（ledger.memory_entry），用的地方不用再认。"""
    return rule if rule and rule == read(line) else None


def describe(rule: dict) -> str:
    """“记下了”那一行写它管到了什么：以后没说几点的提醒定在 8:00。"""
    kind = rule["kind"]
    if kind in CLOCKS:
        return f"以后{WHAT[kind]}定在 {int(rule['at'][:2])}:{rule['at'][3:]}"
    if kind == "hours":
        return f"以后只在 {window_text((rule['start'], rule['end']))}主动找你" if len(rule) == 3 else f"以后 {rule['end']} 点以后不主动找你" if "end" in rule else f"以后 {rule['start']} 点以前不主动找你"
    if kind == "lead":
        return f"以后有截止的事提前 {span(rule['n'])}提醒你"
    if kind == "followup":
        return (f"以后跟进的事定在 {int(rule['at'][:2])}:{rule['at'][3:]} 问你" if rule.get("at")
                else f"以后跟进的事放在{PART_NAME[rule['part']]}问你")
    if quiet(rule):
        return "以后不主动找你，也不响；你自己定的提醒照常"
    if kind == "daily":
        return f"以后每天最多主动找你 {rule['n']} 次"
    raise ValueError(kind)


def spoken(at: str) -> str:
    """"22:30" → 晚上 10 点半。"""
    h, m = int(at[:2]), int(at[3:])
    part = "凌晨" if h < 5 else "早上" if h < 9 else "上午" if h < 12 else "中午" if h == 12 else "下午" if h < 18 else "晚上"
    return f"{part} {h - 12 if h > 12 else h} 点" + ("" if not m else "半" if m == 30 else f" {m} 分")


def say(rule: dict) -> str:
    """定几点、提前多久的一样写成一句习惯（read 读回来是同一样）：没说几点的提醒都定在上午 10 点。"""
    kind = rule["kind"]
    if kind == "lead":
        return f"有截止的事提前 {span(rule['n'])}提醒"
    return f"跟进的事都定在{spoken(rule['at'])}问我" if kind == "followup" else f"{WHAT[kind]}都定在{spoken(rule['at'])}"


def managed(line: str, rule: dict | None, hush: bool | None) -> str | None:
    """记住的一句管到了程序的哪一样，给人看：rule 那一样；说到“发不发出去”的（按词，或者本机模型看过：hush），写清楚那只认他点的。都没有是 None。"""
    return "；".join([*([describe(rule)] if rule else []), *([ONLY_CLICKS] if hush or sensitive.says_out(line) else [])]) or None


def of(habits: list[dict]) -> dict[str, dict]:
    """在用的习惯里管着这几样的：种类 → 那一条。同一种只有一条在用（memory.append 让后写的换掉先写的）；以前留下两条的，取后记的那条。"""
    out: dict[str, dict] = {}
    for e in sorted(habits, key=lambda e: (e["changed_ms"], int(e["id"][1:]))):
        if e.get("rule"):
            out[e["rule"]["kind"]] = e
    return out


def clocks(habits: list[dict]) -> dict[str, tuple[int, int, dict]]:
    """when.parse 用的：种类 → （几点，几分，那条习惯）；lead 是（提前几小时，0，那条习惯）。"""
    got = of(habits)
    return {**{k: (int(e["rule"]["at"][:2]), int(e["rule"]["at"][3:]), e) for k, e in got.items() if k in CLOCKS},
            **({"lead": (got["lead"]["rule"]["n"], 0, got["lead"])} if "lead" in got else {})}


def followup(habits: list[dict]) -> tuple[int, int, dict, dict | None] | None:
    """推断的跟进在一天里什么时候问：（几点，几分，那条习惯，时段的钟点照的习惯）；没有这条习惯是 None。
    只说了时段的：照“只说了上午 / 下午 / 晚上的提醒定在几点”的习惯，没有就 9、15、20 点（PART_HOURS）。"""
    got = of(habits)
    e = got.get("followup")
    if e is None:
        return None
    r = e["rule"]
    if r.get("at"):
        return int(r["at"][:2]), int(r["at"][3:]), e, None
    if p := got.get(r["part"]):
        return int(p["rule"]["at"][:2]), int(p["rule"]["at"][3:]), e, p
    return PART_HOURS[r["part"]], 0, e, None


def window(habits: list[dict], default: tuple[int, int]) -> tuple[tuple[int, int], dict | None]:
    """主动消息的时段：（几点到几点，管着它的习惯，几条一起管着的是后记的那条；默认的是 None）。
    说全了两头的一条打底，没有就是默认的。只说了一头的：打底的是默认的，照他说的；是说全了的一条的，取严的那个（「只在 8 点到 22 点找我」「九点以后别找我」：8–21 点）。
    对不上的（22 点到 2 点，「九点以后别找我」），没说的那一头用默认的；还对不上（12 点以前、12 点以后都别找）：哪个钟点都不行。"""
    ways = sorted((e for e in habits if (e.get("rule") or {}).get("kind") == "hours"), key=lambda e: (e["changed_ms"], int(e["id"][1:])))
    full = next((e["rule"] for e in reversed(ways) if len(e["rule"]) == 3), None)
    starts, ends = ([e["rule"][k] for e in ways if len(e["rule"]) == 2 and k in e["rule"]] for k in ("start", "end"))
    a, b = (full["start"], full["end"]) if full else default
    if starts or ends:
        a, b = max([*starts, *([a] if full or not starts else [])]), min([*ends, *([b] if full or not ends else [])])
        if a >= b:
            a, b = max(starts, default=default[0]), min(ends, default=default[1])
        b = max(a, b)
    return (a, b), ways[-1] if ways else None


def daily(habits: list[dict], default: int) -> tuple[int, dict | None]:
    """每天最多主动说几条：（条数，管着它的习惯；默认的是 None）。0 是他说了别主动找他（quiet）：一条都不说，也不推送。"""
    e = of(habits).get("daily")
    return (e["rule"]["n"], e) if e else (default, None)
