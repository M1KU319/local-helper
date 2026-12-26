"""手写偏好、已有规则和有效期中的时间词。提醒执行使用结构化时刻和重复规则。"""

from __future__ import annotations

import contextlib
import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Iterator

from dateutil.easter import easter
from dateutil.relativedelta import relativedelta

with contextlib.redirect_stdout(io.StringIO()):     # 它导入时往标准输出打一行公众号广告，不让它进日志
    import jionlp

DAYS = "一二三四五六日"


class Unclear(Exception):
    """手写偏好的时间不明确。"""


def flat(s: str) -> str:
    """NFKC、去掉空白：比是不是原话、认时间以前都先这样。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


# 一样意思的几种写法写成一种：模型把「今晚」写成「今天晚上」、把「每晚」写成「每天晚上」，也算原话
_SAME = [(re.compile(a), b) for a, b in (
    ("^remindmeof(?:these|the?following)(?:things?|tasks?)?tomorrow(?=[:,.]|$)", "明天remindmeofthese"), ("^tomorrow(?=:|$)", "明天"),
    ("今儿个?", "今天"), ("明儿个?", "明天"), ("后儿个?", "后天"),
    ("([今明])晚上?(?![饭宴餐])", r"\1天晚上"), ("([今明])早(?:上|晨)?(?![饭餐])", r"\1天早上"), ("今夜", "今天夜里"),
    ("(?<![今明后昨前每几两冬夏春秋白阴晴雨])天天(?!气)", "每天"), ("每日", "每天"), ("每一(?=[天周])", "每"), ("每个?晚上?(?![饭宴餐])", "每天晚上"),
    ("每个?早(?:上|晨)?(?![饭餐晚])", "每天早上"), ("每个月", "每月"), ("每个?(?:星期|礼拜)|每个周", "每周"))]


def norm(s: str) -> str:
    s = flat(s).lower()
    for a, b in _SAME:
        s = a.sub(b, s)
    return s


# ───────────── 数 ─────────────

CN = "零〇一二两三四五六七八九十百"
NUM = f"(?:[0-9]{{1,3}}|[{CN}]{{1,5}})"
_ONE = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}


def number(s: str) -> int | None:
    """「二十五」「105」「一百零二」→ 数；「三四」「一三五」这种连着写的不是一个数：None。"""
    if s.isascii():
        return int(s) if s.isdigit() else None
    if len(s) == 1 and s in _ONE:
        return _ONE[s]
    m = re.fullmatch("(?:([一二两三四五六七八九])百)?(?:(?:([一二三四五六七八九])?(十))?([一二三四五六七八九])?|[零〇]([一二三四五六七八九]))", s)
    if not s or m is None or (m[1] and m[4] and not m[3]):          # 「一百二」是一百二十：不猜
        return None
    return 100 * _ONE.get(m[1], 0) + (10 * _ONE.get(m[2], 1) if m[3] else 0) + _ONE.get(m[4] or m[5], 0)


# ───────────── 词的意思 ─────────────

@dataclass(frozen=True)
class Day:
    """一天。options：可能是哪几天，早的在前：没说哪一周的「周五」，这一个过了就是下一个。bare：周、号、年，是哪一种没说全的；空的是说准
    了的（「明天」「下周三」）。at：重复的规则里用的（星期几，几号，几月几号）。lunar：跟着农历走的，每年不一样。bad：没有这一天
    （「2 月 30 号」）、已经过了不知道是不是说下一个（_gone），用到的时候才报。"""
    options: tuple[date, ...]
    bare: str = ""
    at: tuple = ()
    lunar: bool = False
    bad: str = ""


@dataclass(frozen=True)
class Span:
    """一段日子，两头都算。end：说的是这一段的末尾（「月底」）。window：从现在起算的一段（「接下来三天」）有几天。"""
    a: date
    b: date
    end: bool = False
    window: int = 0
    bad: str = ""                       # 今年的已经过了，不知道是不是说明年的（_gone）


@dataclass(frozen=True)
class Clock:
    """钟点。half：am、pm；24：写成 24 小时制的，不用猜上午下午；now：「这个时候」。"""
    h: int
    m: int = 0
    s: int = 0
    half: str = ""


@dataclass(frozen=True)
class Length:
    """多久。days 这一类按日历加（钟点不变），seconds 按实际过去的时间加。about：说的是约数，取了小的那个。"""
    years: int = 0
    months: int = 0
    days: int = 0
    seconds: int = 0
    about: bool = False
    half_month: bool = False

    @property
    def dated(self) -> bool:
        return bool(self.years or self.months or self.days)

    def calendar(self) -> relativedelta:
        return relativedelta(years=self.years, months=self.months, days=self.days)


@dataclass(frozen=True)
class Every:
    """每隔多久。unit：day、week、month、year、second；空的看后面说的是周几、几号还是几月几号（「每逢周一」）。"""
    n: int
    unit: str = ""


@dataclass(frozen=True)
class Nth:
    """每个月的第几个星期几，-1 是最后一个。"""
    n: int
    weekday: int


@dataclass(frozen=True)
class Word:
    """一个词。kind（一个字母，拼起来好用正则对句式）：
      D 日子（v 是几天，一个 tuple） H 工作日 S 一段日子 N 第几个星期几 M 一个月里倒数的第几天
      P 时段 Q 早晚 C 钟点 L 多久 I 过、再过 V 每 J 和、逗号
      A 以后 B 以前 W 以内 Z 截止、为止 X 最晚 F 从 G 开始、起 T 到 U 除了 O 除外
      - 有没有都一样的字 ? 不认得的字"""
    kind: str
    a: int
    b: int
    said: str
    v: object = None


# ───────────── 拆词 ─────────────

W, WD = "(?:周|星期|礼拜)", "[一二三四五六日天]"
THAT = "(?:的?(?:那一?天|当天|这一?天))?"                  # 「圣诞节那天」
WHICH = {"上上": -2, "上": -1, "这": 0, "本": 0, "": 0, "下": 1, "下下": 2}
REL = {"大前天": -3, "前天": -2, "昨天": -1, "昨日": -1, "今天": 0, "今日": 0, "明天": 1, "明日": 1, "后天": 2, "大后天": 3}
PAIRS = {"今明两天": (0, 1), "今明": (0, 1), "明后天": (1, 2), "明后两天": (1, 2), "今明后三天": (0, 1, 2)}
FIXED = {"元旦": (1, 1), "情人节": (2, 14), "妇女节": (3, 8), "愚人节": (4, 1), "五一": (5, 1), "劳动节": (5, 1), "儿童节": (6, 1),
         "六一": (6, 1), "建军节": (8, 1), "教师节": (9, 10), "国庆节": (10, 1), "国庆": (10, 1), "万圣节": (10, 31),
         "平安夜": (12, 24), "圣诞节": (12, 25), "圣诞": (12, 25), "跨年夜": (12, 31)}
# 每年不一样的节日 → 该落在哪几个月
MOVING = {"除夕": (1, 2), "大年三十": (1, 2), "春节": (1, 2), "大年初一": (1, 2), "元宵节": (2, 3), "清明节": (4,), "清明": (4,),
          "端午节": (5, 6), "端午": (5, 6), "母亲节": (5,), "父亲节": (6,), "七夕": (7, 8), "中秋节": (9, 10), "中秋": (9, 10),
          "重阳节": (9, 10, 11), "感恩节": (11,), "冬至": (12,), "腊八节": (12, 1), "复活节": (3, 4)}
MORNING, NIGHT = ("早上", "早晨", "清早", "大清早", "一大早", "一早", "早"), ("半夜", "深夜", "午夜", "夜里", "夜间", "夜晚")
UNIT = {"秒": 1, "秒钟": 1, "分": 60, "分钟": 60, "小时": 3600, "钟头": 3600}
IDLE = ("的时候", "时候", "准时", "准点", "左右", "大概", "大约", "差不多", "提醒我", "提醒", "叫我", "通知我", "一次", "一下", "的", "在", "就",
        "再", "都", "请", "吧", "各")

_HOUR = "(?:[01]?[0-9]|2[0-4]|十[一二三四五六七八九]?|二十[一二三四]?|[零〇一二两三四五六七八九])"
_MIN = "(?:[0-5]?[0-9]|[二三四五]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
_AMPM = r"(?:([ap])\.?m\.?)"
_UNIT = "(?:秒钟?|分钟?|个?小时|个?钟头)"
_PIECE = rf"(?:[0-9]{{1,3}}\.[0-9]{{1,3}}个?小时|半个?(?:小时|钟头)|半分钟|{NUM}个半(?:小时|钟头)|{NUM}(?:小时|个小时|个?钟头)半|{NUM}刻钟|{NUM}{_UNIT})"
_LONG = rf"(?:半个月|半年|{NUM}年半|{NUM}个月|{NUM}年|{NUM}个?{W}|{NUM}[天日])"
# 「零」也是数字：后面还有一段的才算连着的字，只留一种切法，不然「零五秒」重复几十遍就算不完
_LEN = re.compile(rf"(?:{_LONG}(?:[零又](?={_LONG}|{_PIECE}))?+){{0,4}}(?:{_PIECE}(?:[零又](?={_PIECE}))?+){{0,3}}(?<![零又])")
_NEAR = "([一二两三四五六七八九])([二三四五六七八九])"
_BIG = rf"(?:分钟|秒钟|个?小时|个?钟头|天|个?{W}|个月|年)"
_ABOUT = re.compile(rf"(?:([一二三四五]?十)?{_NEAR}|{_NEAR}(十)|({NUM})(?:到|至|-|~|、)({NUM})|({NUM})来)({_BIG})")


def _on(y: int, m: int, d: int) -> Day | date:
    try:
        return date(y, m, d)
    except ValueError:
        return Day((), bad=f"{m} 月没有 {d} 号")


def _day(x: Day | date, **kw) -> Day:
    return x if isinstance(x, Day) else Day((x,), **kw)


def _gone(last: date | None, after: date | None, base: date) -> str:
    """今年那一次（last）已经过了，离它比离下一次（after）近的：多半说的是刚过去的那一天，或者记错了，不悄悄挪到明年。返回要问的话。"""
    if last is None or last.year != base.year or last > base or after and (base - last) >= (after - base):
        return ""
    return f"{last.month} 月 {last.day} 号" + ("就是今天，说的时刻已经过了" if last == base else "已经过了") + "，是说明年的吗"


def _yearly(m: int, d: int, base: date) -> Day:
    """没说哪一年的几月几号：今年的；今年的已经过了，离明年那次近的是明年的（12 月说「3 月 5 号」），离过去那次近的问他（_gone）。那一年
    没有（2 月 29 号）：说出来，不往后找。"""
    if not 1 <= m <= 12 or not 1 <= d <= (29 if m == 2 else 30 if m in (4, 6, 9, 11) else 31):
        return Day((), bad=f"{m} 月没有 {d} 号")
    this, later = (_on(k, m, d) for k in (base.year, base.year + 1))
    if isinstance(this, Day) and (m, d) >= (base.month, base.day):
        return Day((), "年", (m, d), bad=f"{base.year} 年 {m} 月没有 {d} 号")
    if isinstance(this, date):
        if this > base:
            return Day((this,), "年", (m, d))
        if bad := _gone(this, later if isinstance(later, date) else None, base):
            return Day((this,) if this == base else (), "年", (m, d), bad=bad)
    if isinstance(later, Day):
        return Day((), "年", (m, d), bad=f"{base.year + 1} 年 {m} 月没有 {d} 号")
    return Day((later,), "年", (m, d))


JUST = 3                 # 只说几号的，过了这么多天以内的问是哪个月，更早的是下个月


def _monthly(d: int, base: date) -> Day:
    """没说哪个月的几号：这个月的，过了就是下个月的；就是今天（那个时刻过了）、刚过去三天以内的，问他。那个月没有这一天的：说出来，
    不往后找。"""
    if not 1 <= d <= 31:
        return Day((), bad=f"没有 {d} 号")
    this, later = (_on(m.year, m.month, d) for m in (base, base.replace(day=1) + relativedelta(months=1)))
    if isinstance(this, Day):
        return Day((), "号", (d,), bad=this.bad)
    if this > base:
        return Day((this,), "号", (d,))
    if (base - this).days <= JUST:
        return Day((this,) if this == base else (), "号", (d,),
                   bad=f"{d} 号" + ("就是今天，说的时刻已经过了" if this == base else "已经过了") + "，是说下个月的吗")
    return Day((), "号", (d,), bad=later.bad) if isinstance(later, Day) else Day((later,), "号", (d,))


def _moving(name: str, base: date) -> Day:
    out = []
    for y in (base.year, base.year + 1):
        if name == "复活节":
            t = easter(y)
        else:
            try:
                got = jionlp.parse_time(f"{y}年{name}", time_base=datetime.combine(base, time()))["time"][0]
                t = datetime.fromisoformat(got).date()
            except (ValueError, TypeError, KeyError, IndexError):
                return Day((), bad=f"没算出{name}是哪天")
        if t.month not in MOVING[name] or t.year not in (y, y + 1):
            return Day((), bad=f"没算出{name}是哪天")
        out.append(t)
    if bad := _gone(out[0], out[1], base):
        return Day((base,) if out[0] == base else (), "年", lunar=True, bad=f"{name} {bad}")
    return Day((next(x for x in out if x > base),), "年", lunar=True)


def _week(which: str | None, wd: int, base: date) -> Day:
    monday = base - timedelta(days=base.weekday())
    if which:
        return Day((monday + timedelta(days=7 * WHICH[which] + wd),))
    day = monday + timedelta(days=wd + (0 if wd >= base.weekday() else 7))
    return Day((day, day + timedelta(days=7)), "周", (wd,))


def _wd(c: str) -> int:
    return DAYS.index("日" if c == "天" else c)


def _run(m: re.Match, base: date) -> list[Day]:
    """「周一三五」「周一到周五」「周六日」。"""
    first = _wd(m[2])
    if m["to"]:
        last = _wd(m["to"])
        got = list(range(first, last + 1)) if last > first else []
    else:
        got = sorted({first, *(_wd(c) for c in re.findall(WD, m["more"]))})
    return [_week(m[1], wd, base) for wd in got]


def _month(which: str | None, base: date) -> date:
    return base.replace(day=1) + relativedelta(months=WHICH[which or ""])


def _last(first: date) -> date:
    return first + relativedelta(months=1, days=-1)


def _dom(m: re.Match, base: date) -> list[Day] | None:
    n = number(m[2])
    if n is None:
        return None
    if m[1] is None:
        return [_monthly(n, base)]
    first = _month(m[1], base)
    return [_day(_on(first.year, first.month, n))]


def _md(m: re.Match, base: date) -> list[Day] | None:
    mo, d = number(m[2]), number(m[3])
    if mo is None or d is None:
        return None
    if m[1] is None:
        return [_yearly(mo, d, base)]
    y = {"今年": base.year, "明年": base.year + 1, "后年": base.year + 2}.get(m[1]) or int(m[1][:4])
    return [_day(_on(y, mo, d) if 1 <= mo <= 12 else Day((), bad=f"没有 {mo} 月"))]


def _whole_week(m: re.Match, base: date) -> Span:
    a = base - timedelta(days=base.weekday()) + timedelta(days=7 * WHICH[m[1] or ""])
    return Span(a + timedelta(days=5) if m[2] else a, a + timedelta(days=6))


def _whole_month(m: re.Match, base: date) -> Span:
    a = _month(m[1], base)
    return Span(a, _last(a), end=bool(m[2]))


def _named_month(m: re.Match, base: date) -> Span | None:
    mo = number(m[2])
    if mo is None or not 1 <= mo <= 12:
        return None
    a, bad = date(base.year + {"明年": 1}.get(m[1], 0), mo, 1), ""
    if m[1] is None and _last(a) < base:
        after = a.replace(year=a.year + 1)
        bad = f"{mo} 月已经过了，是说明年的吗" if _gone(_last(a), after, base) else ""
        a = after
    return Span(a, _last(a), end=bool(m[3]), bad=bad)


def _year(m: re.Match, base: date) -> Span:
    y = base.year + (1 if m[1] == "明" else 0)
    return Span(date(y, 1, 1), date(y, 12, 31), end=bool(m[2]))


def _nth(m: re.Match, base: date) -> Nth | list[Day] | None:
    n = -1 if m[2].startswith("最后") else number(m[2].strip("第个"))
    if n is None or n == 0 or n > 5:
        return None
    if m[1] is None:
        return Nth(n, _wd(m[3]))
    first = _month(m[1], base)
    days = [first + timedelta(days=i) for i in range((_last(first) - first).days + 1)]
    days = [x for x in days if x.weekday() == _wd(m[3])]
    return [Day((days[n if n < 0 else n - 1],))] if n <= len(days) else [Day((), bad=f"{first.month} 月没有{m[2]}周{DAYS[_wd(m[3])]}")]


def _clock(m: re.Match, base: date) -> Clock | None:
    h, half = number(m["h"]), {"a": "am", "p": "pm"}.get(m["ap"], "")
    if h is None or h > 24:
        return None
    n = 30 if m["half"] else 15 * number(m["ke"]) if m["ke"] else number(m["min"] or m["min2"] or m["min3"] or "0")
    if n is None or n > 59 or h == 24 and n:
        return None
    return Clock(h, n, 0, "24" if h == 0 or h > 12 else half)


def _digital(m: re.Match, base: date) -> Clock | None:
    h, half = int(m[1]), {"a": "am", "p": "pm"}.get(m[4], "")
    if h == 24 and (int(m[2]) or int(m[3] or 0)):
        return None
    return Clock(h, int(m[2]), int(m[3] or 0), "24" if h == 0 or h > 12 or (m[1][0] == "0" and not half) else half)


def _length(s: str) -> Length | None:
    """「3小时20分钟」「两天三小时」：大的在前，一种单位只说一次。"""
    parts, rank = {"years": 0, "months": 0, "days": 0, "seconds": 0}, 99
    half_month = False
    for x in re.findall(rf"{_LONG}|{_PIECE}", s):
        if x == "半个月":
            unit, n, half_month = "半月", 15, True
        elif x == "半年":
            unit, n = "月", 6
        elif g := re.fullmatch(rf"({NUM})年半", x):
            unit, n = "月", (number(g[1]) or 0) * 12 + 6 if number(g[1]) else None
        elif g := re.fullmatch(r"([0-9]{1,3}\.[0-9]{1,3})个?小时", x):
            unit, n = "小时", float(g[1]) * 3600
        elif x in ("半分钟",):
            unit, n = "秒", 30
        elif re.fullmatch("半个?(?:小时|钟头)", x):
            unit, n = "分", 1800
        elif g := re.fullmatch(rf"({NUM})(?:个半(?:小时|钟头)|(?:小时|个小时|个?钟头)半)", x):
            unit, n = "小时", number(g[1]) and number(g[1]) * 3600 + 1800
        elif g := re.fullmatch(rf"({NUM})刻钟", x):
            unit, n = "分", number(g[1]) and number(g[1]) * 900
        else:
            g = re.fullmatch(rf"({NUM})(.+)", x)
            unit, k = g[2].removeprefix("个"), number(g[1])
            n = k if k is None or unit in ("天", "日", "年", "月", "周", "星期", "礼拜") else k * UNIT[unit]
        order = {"年": 9, "月": 8, "半月": 7, "周": 6, "星期": 6, "礼拜": 6, "天": 5, "日": 5, "小时": 4, "钟头": 4, "分": 3, "分钟": 3,
                 "秒": 2, "秒钟": 2}[unit]
        if n is None or order >= rank:
            return None
        rank = order
        key = {9: "years", 8: "months", 7: "days", 6: "days", 5: "days"}.get(order, "seconds")
        parts[key] += int(n * 7 if order == 6 else n)
    return Length(**parts, half_month=half_month) if any(parts.values()) else None


def _about(m: re.Match, base: date) -> Length | None:
    """「四五分钟」「十四五分钟」「三四十分钟」「两到三天」「十来分钟」：取小的那个。"""
    tens, a, b, c, d, by10, lo, hi, about, unit = m.groups()
    if a:
        n, up = number(a), number(b)
        n, up = (n, up) if tens is None else (number(tens) + n, number(tens) + up)
    elif c:
        n, up = 10 * number(c), 10 * number(d)
        by10 = 10
    elif lo:
        n, up = number(lo), number(hi)
    else:
        n, up = number(about), None
    if n is None or lo and (up is None or up <= n) or (a or c) and up != n + (by10 or 1):
        return None
    unit = unit.removeprefix("个")
    if unit in UNIT:
        return Length(seconds=n * UNIT[unit], about=True)
    return Length(**{"年": {"years": n}, "月": {"months": n}, "天": {"days": n}}.get(unit, {"days": 7 * n}), about=True)


def _every(m: re.Match, base: date) -> Every | None:
    """「每天」「每两周」「每隔一天」（隔一天提醒一天，是每 2 天）「每隔两天」（每 2 天，照日常的说法）「每一个半小时」。"""
    gap, x = m[1] != "每", m[2]
    if x in ("天", "日", "周", "星期", "礼拜", "月", "年", "小时", "钟头", "分钟", "秒", "秒钟"):
        n, gap = 1, gap
    else:
        if (length := _length(x)) is None or length.half_month:
            return None
        if length.seconds:
            return None if length.dated else Every(length.seconds, "second")
        whole = [(k, v) for k, v in (("year", length.years), ("month", length.months), ("day", length.days)) if v]
        if len(whole) != 1:
            return None
        (unit, n), = whole
        if unit == "day" and re.search(f"{W}$", x):
            unit, n = "week", n // 7
        return Every(2 if gap and n == 1 else n, unit)
    if x in UNIT:
        return Every(UNIT[x], "second")
    unit = {"天": "day", "日": "day", "月": "month", "年": "year"}.get(x, "week")
    return Every(2 if gap else 1, unit)


def _next_days(m: re.Match, base: date) -> Span | None:
    length = _length(m[1])
    if length is None or length.seconds or length.years or length.months:
        return None
    return Span(base, base + timedelta(days=length.days), window=length.days)


FEW = re.compile("过几天|[这那前]几天|[这那]两天")          # 说的是几天，没说是哪几天
_PLACE = "(?!线|楼|店|馆|门|院|机|桌|车|房|内|之内|以内|后(?!天)|之后|以后)"
_WEEKS = "(?:(上上|下下|上|下|这|本)一?个?)"
RULES = [(k, re.compile(rx), fn) for k, rx, fn in (
    # 没说准多早多晚、多久的：整个当不认得，不让里面的「一点」当成钟点、「两天」当成两天
    ("?", r"(?:稍微?|再)?[早晚](?:[一1]?[点些](?![半钟0-9一二三四五六七八九十])|一?会)儿?", None),
    ("?", rf"过一?两天|{FEW.pattern}|半天|{NUM}[多几]个?(?:分钟|小时|钟头|天|{W}|月|年)?", None),
    # 日子
    ("D", "(" + "|".join(sorted(REL, key=len, reverse=True)) + ")" + THAT, lambda m, b: [Day((b + timedelta(days=REL[m[1]]),))]),
    ("D", "(" + "|".join(sorted(PAIRS, key=len, reverse=True)) + ")", lambda m, b: [Day((b + timedelta(days=i),)) for i in PAIRS[m[1]]]),
    ("D", rf"{_WEEKS}?(?:{W}的?(?={W}))?{W}({WD})(?!次){THAT}", lambda m, b: [_week(m[1], _wd(m[2]), b)]),
    ("D", rf"{_WEEKS}?(?:{W}的?(?={W}))?{W}({WD})(?:(?:到|至|-|~){W}?(?P<to>{WD})(?!次)|(?P<more>(?:[、,和跟及与]?[一二三四五六日](?![点时十百刻次天号个分小秒周年月程报记志常期历语本料金官环险]|日[后内之以])){{1,14}}))", _run),
    ("D", rf"(?:([0-9]{{4}}年|今年|明年|后年)的?)?({NUM})月(?:份的?)?({NUM})[日号]{THAT}", _md),
    ("D", r"([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})", _md),
    ("D", rf"(?:(上上|下下|上|下|这|本)个?月的?)?({NUM})[号日]{_PLACE}{THAT}", _dom),
    ("D", rf"(上上|下下|上|下|这|本)个?月的?最后一天", lambda m, b: [Day((_last(_month(m[1], b)),))]),
    ("D", "(今|明)年的?最后一天", lambda m, b: [Day((date(b.year + (m[1] == "明"), 12, 31),))]),
    ("D", "(" + "|".join(sorted(FIXED, key=len, reverse=True)) + ")" + THAT, lambda m, b: [_yearly(*FIXED[m[1]], b)]),
    ("D", "(" + "|".join(sorted(MOVING, key=len, reverse=True)) + ")" + THAT, lambda m, b: [_moving(m[1], b)]),
    ("H", rf"工作日|平日|{W}一(?:到|至|-|~){W}?五", None),
    # 一段日子
    ("S", rf"{_WEEKS}?{W}(末)", _whole_week),
    ("S", rf"{_WEEKS}{W}(?!{WD})()", _whole_week),
    ("S", r"(?:(上上|下下|上|下|这|本)一?个?)?月([底末])", _whole_month),
    ("S", rf"(上上|下下|上|下|这|本)一?个?月(?![底末初])()", _whole_month),
    ("S", rf"(?:(今年|明年)的?)?({NUM})月(?:份(?![底末])|([底末])|(?![底末初]))", _named_month),
    ("S", "(今|明)年年?(底)", _year), ("S", "()年(底)", _year), ("S", "(今|明)年()(?!年?底)", _year),
    ("S", rf"(?:接下来|未来|往后|今后)的?这?({_LONG})", _next_days),
    # 一个月里的第几个、倒数第几天
    ("N", rf"(?:(上上|下下|上|下|这|本)个?月的?)?(第{NUM}个?|最后一?个){W}({WD})(?!次)", _nth),
    ("M", "最后一天", lambda m, b: -1), ("M", f"倒数第({NUM})天", lambda m, b: -number(m[1]) if number(m[1]) else None),
    # 时段、钟点
    ("Q", "早晚(?!会|要|得|有|能|是|出|被|点)各?", None),
    ("P", f"凌晨|清晨|大清早|一大早|清早|一早|早晨|早上|上午|中午|午后|下午|傍晚|晚上|夜里|夜间|夜晚|半夜|深夜|午夜|[早晚](?=[0-9{CN}])", None),
    ("C", rf"(?P<h>{_HOUR})(?:点钟?|时(?![候间不]))(?:整|(?P<half>半)|(?P<ke>[一二三123])刻|[过零〇]?(?P<min>{_MIN})分(?!钟)|[零〇]?(?P<min2>[0-5][0-9]"
          rf"|[二三四五]?十[一二三四五六七八九]?)(?![0-9一二三四五六七八九]|分钟|[号个位楼层栋室])|[零〇](?P<min3>[1-9一二三四五六七八九]))?(?:{_AMPM.replace('([ap])', '(?P<ap>[ap])')})?", _clock),
    ("C", rf"([01]?[0-9]|2[0-4]):([0-5][0-9])(?::([0-5][0-9]))?{_AMPM}?(?![0-9])", _digital),
    ("C", rf"(1[0-2]|0?[1-9]){_AMPM}", lambda m, b: Clock(int(m[1]), half=m[2] + "m")),
    ("C", "正午", lambda m, b: Clock(12, half="pm")),
    ("C", "这个?(?:时候|点儿?|钟点)|同一个?(?:时间|时候|钟点)|同样的?时间", lambda m, b: Clock(0, half="now")),
    # 多久、每隔多久
    ("L", _LEN.pattern, lambda m, b: _length(m[0])), ("L", _ABOUT.pattern, _about), ("I", rf"(?:再过|再等|过|等)(?=半|[0-9{CN}])", None),
    ("V", rf"(每隔|每|隔)个?(天|日|{W}(?!{WD}(?!次)|末)|月(?![底末])|年|小时|钟头|分钟|秒钟?|{_LEN.pattern})", _every),
    ("V", rf"每?逢|每个?(?={W}(?:{WD}(?!次)|末)|工作日|平日)", lambda m, b: Every(1)),
    ("V", "每个?(?=月[底末])", lambda m, b: Every(1, "month")), ("V", f"隔(?={W}{WD})", lambda m, b: Every(2, "week")),
    # 连着说的字
    ("A", "之后|以后|过后|后", None), ("B", "之前|以前|前", None), ("W", "之内|以内|内(?!容)", None),
    ("X", "最晚|最迟|至迟|不晚于|不迟于|赶在|截止到|截至到?", None), ("Z", "截止|为止", None),
    ("F", "从|自", None), ("G", "开始|起(?![床来飞身夜])", None), ("T", "(?<![改推挪移延拖定排换调提放])(?<!提[前早])(?<!推[迟后])(?<!延[后迟期])(?<![往向][前后])(?:直到|到|至)", None), ("U", "除了|除(?!夕)", None), ("O", "之外|以外|除外|外", None),
    ("J", "还有|以及|然后|和|跟|及|与|、|,|;", None),
    ("-", "|".join(IDLE), None),
    # 像钟点、像几号可不是的（「25 点」「32 号」「三四点」）：整个当不认得
    ("?", rf"[0-9]{{1,4}}:[0-9]{{1,4}}|{NUM}[点号日]", None))]


# 重复的说法里挨着日子的「不用」「不算」：同「除了」。别处的（「明天不用提醒」）不是
BUT = [("O", re.compile("(?:都|就)?(?:不用|不算|不要|不叫|别叫|不响|不提醒|别提醒|不需要)(?:提醒|叫)?(?:我|了|的){0,2}"), None),
       ("U", re.compile("不包括|不包含|不含|不算上"), None)]


def words(s: str, base: date, but: bool = False) -> list[Word]:
    """s（norm 过的）从左到右拆成词，每一处取认得的最长的。不认得的字连成一截（后面的「前」「的时候」也接上：「睡觉前」）。
    but：说的是重复的，「周三不用」也认（BUT）。"""
    return [*_split(s, base, but)]


@lru_cache(64)                                               # 同一句话前后要拆二十来遍，两万字的拆一遍要 0.2 秒
def _split(s: str, base: date, but: bool) -> list[Word]:
    return [*each(s, base, but)]


def each(s: str, base: date, but: bool = False) -> Iterator[Word]:
    """words 的词，一个一个给：只看开头几个的（rules._days），后面的不用拆。"""
    last: Word | None = None                                 # 不认得的一截，后面的可能还接得上
    i, rules = 0, RULES + BUT if but else RULES
    while i < len(s):
        best = None
        for kind, rx, fn in rules:
            m = rx.match(s, i)
            if m is None or m.end() == i or best and m.end() <= best.b:
                continue
            v = fn(m, base) if fn else None
            if fn is None or v is not None and v != []:
                best = Word("D", i, m.end(), m[0], tuple(v)) if isinstance(v, list) else Word(kind, i, m.end(), m[0], v)      # 「下个月第一个周一」是一天
        best = best or Word("?", i, i + 1, s[i])
        hence = best.said in ("以后", "往后") and s[best.b:best.b + 1] in ("每", "都")      # 「房租以后每月一号交」：从今往后，不是「交完房租以后」
        if last and (best.kind in ("?", "A", "B", "W") and not hence or best.said in ("的时候", "时候")):
            best = Word("?", last.a, best.b, s[last.a:best.b])
        elif last:
            yield last
        last = best if best.kind == "?" else None
        if last is None:
            yield best
        i = best.b
    if last:
        yield last


def kinds(ws: list[Word]) -> str:
    return "".join(w.kind for w in ws)


def clock(parts: list[str], c: Clock) -> timedelta:
    """手写习惯中的时段、钟点相对午夜的偏移。没有时段的 12 点含义不确定。"""
    said = "".join(parts) + f"{c.h} 点"
    if c.half == "now":
        raise Unclear("手写习惯需要固定钟点")
    part, h = parts[0] if parts else "", c.h
    late = part in ("晚上", "晚") or part in NIGHT                  # 「今晚 12 点」「今晚 1 点」是第二天凌晨的
    if parts[1:]:
        if parts[1:] != ["凌晨"] or not late:
            raise Unclear(f"「{said}」说不通")
        if h not in (0, 12, 24) and h > 6:
            raise Unclear(f"「{said}」说不通")
        return timedelta(hours=24 + h % 12, minutes=c.m, seconds=c.s)

    def at(hours: int) -> timedelta:
        return timedelta(hours=hours, minutes=c.m, seconds=c.s)

    if c.half in ("am", "pm"):
        h = h % 12 + (12 if c.half == "pm" else 0)
    if c.half:                                                      # 上午下午是说准了的：只看和时段合不合
        ok = {"": range(25), "凌晨": range(7), "清晨": range(3, 9), "上午": range(6, 13), "中午": range(11, 15), "午后": range(12, 19),
              "下午": range(12, 20), "傍晚": range(16, 21), "晚上": (*range(17, 25), 0), "晚": (*range(17, 25), 0)}.get(
            part, range(4, 12) if part in MORNING else (*range(21, 25), 0))
        if h not in ok:
            raise Unclear(f"「{said}」说不通")
        return at(24) if h == 24 or h == 0 and late else at(h)
    if h == 12:
        if not part:
            raise Unclear("12 点没有时段")
        if part in ("中午", "下午", "午后", "上午"):
            return at(12)
        if part == "凌晨":
            return at(0)
        if late:
            return at(24)
    elif not part:
        return at(h if h > 5 else h + 12)
    elif part in MORNING or part == "上午" or part == "凌晨" and h <= 6 or part == "清晨" and 3 <= h <= 8:
        return at(h)
    elif part in ("下午", "午后") or part == "傍晚" and 4 <= h <= 8 or part == "中午" and h <= 2 or late and h >= (5 if part in ("晚上", "晚") else 7):
        return at(h + 12)
    elif part == "中午" and h == 11:
        return at(11)
    elif late and h <= (3 if part in ("晚上", "晚") else 4):
        return at(24 + h)
    raise Unclear(f"「{said}」说不通")


def _one_day(w: Word) -> date:
    """说准了的一天，或没说全的那一种里最近的一天。"""
    d = w.v[0]
    if len(w.v) > 1 or not d.options:
        raise Unclear(d.bad or f"「{w.said}」说的是好几天")
    return d.options[0]


def _span(w: Word) -> Span:
    if w.v.bad:
        raise Unclear(w.v.bad)
    return w.v


def last_day(w: Word, before: bool = False) -> date:
    """到 w 为止的最后一天。before：说的是到它「前」（「到元旦前」「到下周前」）：前一天。「月底前」还是到月底。"""
    if w.kind == "S":
        s = _span(w)
        return s.a - timedelta(days=1) if before and not s.end and not s.window else s.b
    return _one_day(w) - timedelta(days=before)
