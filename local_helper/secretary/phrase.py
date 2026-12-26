"""说时间的话怎么认：一句话先拆成一个个词（日子、时段、钟点、多久、每隔多久……），再照固定的句式拼起来。换算成时刻、规则在
when.py，改提醒的时间在 retime.py。

规矩只有一条：每个字都要有着落。要么是下面认得的词，要么在 IDLE 里（的、在、就……，有没有它意思都一样）。剩下一个字不认得，
或者认得的词这样放在一起讲不通，就是没听懂：抛 Unclear，说出是哪几个字，不建也不改。只有整句对得上才算听懂，不从半句里猜。

春节、中秋这类跟着农历走的日子问 JioNLP（它有农历表），问回来的要落在那个节日该在的月份里才用。别的都在这里算。
"""

from __future__ import annotations

import contextlib
import io
import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Callable, Iterator

from dateutil.easter import easter
from dateutil.relativedelta import relativedelta

with contextlib.redirect_stdout(io.StringIO()):     # 它导入时往标准输出打一行公众号广告，不让它进日志
    import jionlp

DAYS = "一二三四五六日"


class Unclear(Exception):
    """没听懂、没说清、说的事做不成：不建、不改，问他。str 是原因。"""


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


MARK = re.compile("[,;。!?！？]|[:.](?![0-9a-z])")            # 一小句到这里为止（norm 过的，全角的逗号冒号已经成了半角）
STOPS = "。!?！？\n"                                         # 一整句到这里为止


_BULLET = re.compile("(?:[-*•·●○▪]|[①-⑳]|[(（][0-9]{1,2}[)）]|[0-9]{1,2}[.、)）．](?![0-9]))")      # 单子里一行前面的「1.」「-」


def _cut(text: str) -> tuple[str, list[tuple[int, str]], list[tuple[int, bool]]]:
    """cut 的两样，和每一行从哪儿起、前面是不是空了一行。"""
    t, ends, rows, blank = "", [], [], False
    lines = text.splitlines()
    for line in lines:
        if not (line := norm(_BULLET.sub("", line, count=1) if len(lines) > 1 and _BULLET.match(line := line.strip()) else line)):
            blank = True
            continue
        if t and t[-1] not in ",;。!?！？":
            ends.append((len(t), "\n"))
            t += ","
        rows.append((len(t), blank))
        ends += [(len(t) + m.start(), m[0]) for m in MARK.finditer(line)]
        t, blank = t + line, False
    return t, [*ends, (len(t), "")], rows


def cut(text: str) -> tuple[str, list[tuple[int, str]]]:
    """整段原话的 norm，和每一小句停在哪儿：（位置，那里的标点；换行的是 \\n，末尾的是空的）。换行在 norm 里写成逗号：一行说一件的不会
    连成一件；备忘里两段之间停了一下的（「明天」「下午三点去看牙」）还接得上。单子里每一行前面的「1.」「-」去掉。"""
    return _cut(text)[:2]


def lined(text: str) -> str:
    return cut(text)[0]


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


def month_end(s: Span) -> Day | None:
    """「月底」「下个月底」「3月底」：那个月的最后一天，和「每月底」「到月底」一样。「年底」有好几个星期，不算。"""
    return Day(() if s.bad else (s.b,), bad=s.bad) if s.end and (s.a.year, s.a.month) == (s.b.year, s.b.month) else None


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


def known(ws: list[Word]) -> list[Word]:
    """去掉有没有都一样的字；有不认得的：Unclear，说出是哪几个字。"""
    lost = [odd(w) or w.said for w in ws if w.kind == "?"]
    if lost:
        raise Unclear("没听懂" + "".join(f"「{x}」" for x in lost))
    if (gap := next((w.said for w in ws if w.said in ("隔天", "隔日")), None)) and not any("每" in w.said for w in ws):
        raise Unclear(f"「{gap}」是第二天，还是每两天一次，没说清")
    out: list[Word] = []
    for i, w in enumerate(ws):
        if w.kind == "Q" and "C" not in kinds(ws[i + 1:i + 2]):               # 「早晚各提醒我一次」：没说几点，早上一次、晚上一次
            out += [Word("P", w.a, w.b, "早上"), Word("J", w.a, w.b, "和"), Word("P", w.a, w.b, "晚上")]
        elif w.kind != "-" and not (out and (out[-1].kind, out[-1].said) == (w.kind, w.said) and w.kind == "P"):
            out.append(w)
    return out


def kinds(ws: list[Word]) -> str:
    return "".join(w.kind for w in ws)


def text_of(ws: list[Word]) -> str:
    return "".join(w.said for w in ws)


def puzzled(ws: list[Word]) -> Unclear:
    return Unclear(f"没听懂「{text_of(ws)}」合在一起是什么时候")


# ───────────── 钟点 ─────────────

# 时段 → 没说几点时取几点、从几点算起（截止用）、到几点为止、管着它的习惯（rules.py）。不在这里的（凌晨、半夜）没说几点就问
PARTS = {**{k: (8, 6, 11, None) for k in MORNING}, "上午": (9, 7, 12, "morning"), "中午": (12, 12, 14, None),
         "午后": (15, 13, 18, "afternoon"), "下午": (15, 13, 18, "afternoon"), "傍晚": (17, 17, 19, None),
         "晚上": (20, 18, 24, "evening"), "晚": (20, 18, 24, "evening")}
# 话里、要办的事里有这些字，没说上午下午的 1 到 5 点是凌晨：要早起、要熬夜的事
DAWN = re.compile("起床|叫醒|叫我起|闹钟|早班|赶早|早起|日出|看球|球赛|夜班|值夜|守夜|熬夜")
UP = re.compile("起床|叫醒|叫我起|早班|赶早|早起|日出")            # 早上才做的事：没说上午下午的 6 到 11 点也是早上的，过了就是明早
AFTERNOON, EARLY, TO_NIGHT = "没说上午下午：1 到 5 点当下午", "没说上午下午，是早起或熬夜的事：1 到 5 点当凌晨", "已经过了，没说上午：挪到晚上"


@dataclass(frozen=True)
class At:
    """一天里的时刻：从那天零点算起多久（24 小时以上是第二天凌晨）。evening：也可能说的是晚上的那个（没说上午下午的 6 到 11 点）。
    noon：没说中午还是半夜的 12 点。deep：「半夜 2 点」这种，说了是哪天的话，分不清是那天凌晨还是第二天凌晨。"""
    off: timedelta
    note: str = ""
    evening: bool = False
    noon: bool = False
    deep: bool = False


def clock(parts: list[str], c: Clock, dawn: bool, now: datetime, up: bool = False) -> At:
    """时段和钟点 → 一天里的时刻。说不通的（「早上 12 点」「中午 8 点」）：Unclear。dawn、up：话里、要办的事里有 DAWN、UP 那些字。"""
    said = "".join(parts) + (f"{c.h} 点" if c.half != "now" else "")
    if c.half == "now":
        if parts:
            raise Unclear(f"「{said}这个时候」说不通")
        return At(timedelta(hours=now.hour, minutes=now.minute))
    part, h, note = parts[0] if parts else "", c.h, ""
    late = part in ("晚上", "晚") or part in NIGHT                  # 「今晚 12 点」「今晚 1 点」是第二天凌晨的
    if parts[1:]:
        if parts[1:] != ["凌晨"] or not late:
            raise Unclear(f"「{said}」说不通")
        if h not in (0, 12, 24) and h > 6:
            raise Unclear(f"「{said}」说不通")
        return At(timedelta(hours=24 + h % 12, minutes=c.m, seconds=c.s))

    def at(hours: int, **kw) -> At:
        return At(timedelta(hours=hours, minutes=c.m, seconds=c.s), note, **kw)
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
        if part in ("", "中午", "下午", "午后", "上午"):
            return at(12, noon=not part)
        if part == "凌晨":
            return at(0)
        if late:
            return at(24, deep=part in NIGHT)
    elif not part:
        if h > 5:
            return at(h, evening=not up)
        note = EARLY if dawn else AFTERNOON
        return at(h if dawn else h + 12)
    elif part in MORNING or part == "上午" or part == "凌晨" and h <= 6 or part == "清晨" and 3 <= h <= 8:
        return at(h)
    elif part in ("下午", "午后") or part == "傍晚" and 4 <= h <= 8 or part == "中午" and h <= 2 or late and h >= (5 if part in ("晚上", "晚") else 7):
        return at(h + 12)
    elif part == "中午" and h == 11:
        return at(11)
    elif late and h <= (3 if part in ("晚上", "晚") else 4):
        return at(24 + h, deep=part in NIGHT)
    raise Unclear(f"「{said}」说不通")


# ───────────── 一次性的：一句拆成一个个时刻 ─────────────

@dataclass
class Moment:
    """一次性的一个时刻，拆好了还没换算。late：说的是截止（前、最晚、截止）；within：说的是一段时间以内；since：以后、过。"""
    days: list[Day]
    span: Span | None = None
    length: Length | None = None
    since: bool = False
    parts: tuple[str, ...] = ()
    clock: Clock | None = None
    ranged: bool = False
    late: str = ""
    within: bool = False
    said: str = ""


_ONE_TIME = re.compile("(X)?(?:(I?)(L)(A?)|([DS]?))(P{0,2})(C?)(T(P?)C)?(A?)([BWZ]?)$")


def moment(ws: list[Word]) -> Moment:
    """一截话（几个钟点、几天的已经拆开了）→ 一个时刻。句式对不上：Unclear。"""
    m = _ONE_TIME.match(kinds(ws))
    if m is None or not ws:
        raise puzzled(ws)
    pick = {k: [w for w in ws if w.kind == k] for k in "DSLPC"}
    out = Moment([d for w in pick["D"] for d in w.v], said=text_of(ws))
    tail = ws[-1]
    out.late = "最晚" if m[1] else "前" if m[11] == "B" else "截止" if m[11] == "Z" else ""
    out.within = m[11] == "W"
    n = len(m[6])
    out.parts, out.clock = tuple(w.said for w in pick["P"][:n]), pick["C"][0].v if m[7] else None
    out.ranged = bool(m[8])
    if m[8] and not m[7] or m[10] and not (m[7] and not m[11]) or n == 2 and not m[7]:
        raise puzzled(ws)
    if m[3]:
        out.length, out.since = pick["L"][0].v, bool(m[2] or m[4])
        if m[2] and m[4] or (n or m[7]) and (not m[4] or out.length.seconds) or out.late == "前" and out.since:
            raise puzzled(ws)
    if pick["S"]:
        out.span = pick["S"][0].v
        if (last := month_end(out.span)) and (n or m[7] or not (out.late or out.within)):
            out.span, out.days = None, [last]
        elif n or m[7]:
            raise Unclear(f"「{pick['S'][0].said}」是一段日子，没说是哪天")
    if len(out.days) > 1:
        raise puzzled(ws)
    if not (out.days or out.span or out.length or n or m[7]) or tail.kind == "X":
        raise puzzled(ws)
    return out


_SEGMENT = re.compile("(X?)([DS]{0,30}|I?LA?)(Q|P{0,3})(C?(?:TP?C)?A?)([BWZ]?)$")


def split(ws: list[Word]) -> list[list[Word]]:
    """「明天下午3点和5点」「今天和明天晚上8点」「早晚8点」→ 一个个时刻，每个都带全日子和时段。只有一个的原样一个。
    几天配一个钟点：每天都配上；一天几个钟点：每个都是那天的；后面没说上午下午的，照前面那个时段说得通、又在它后面，就照那个时段。"""
    segs: list[list[Word]] = [[]]
    for i, w in enumerate(ws):
        if w.kind == "J":
            # 「明天，晚上8点」：逗号只是停顿
            if w.said == "," and segs[-1] and i + 1 < len(ws) and (
                    segs[-1][-1].kind in "DSA" and ws[i + 1].kind in "PQCX" or segs[-1][-1].kind == "P" and ws[i + 1].kind == "C"):
                continue
            segs.append([])
        else:
            if w.kind == "D" and segs[-1] and segs[-1][-1].kind in "D":        # 「周六周日」
                segs.append([])
            segs[-1].append(w)
    if not all(segs):
        raise puzzled(ws)
    flat_segs: list[list[Word]] = []
    for seg in segs:                                          # 「明后天」「早晚」拆成两截
        days = [w for w in seg if w.kind == "D" and len(w.v) > 1]
        if days and len(days[0].v) > 1:
            w = days[0]
            if re.search(f"{WD}(?:到|至|-|~)|{W}{WD}.*{WD}", w.said):          # 「周一三五」「周一到周三」：一般说的是每周
                raise Unclear(f"「{w.said}」说的是好几天，没说是不是每周都要")
            for d in w.v[:-1]:
                flat_segs.append([Word("D", w.a, w.b, f"{d.options[0].month}月{d.options[0].day}日", (d,))])
            seg = [Word("D", w.a, w.b, f"{w.v[-1].options[0].month}月{w.v[-1].options[0].day}日", (w.v[-1],)) if x is w else x for x in seg]
        flat_segs.append(seg)
    out, days, group, had_time = [], [], [], False
    for seg in flat_segs:
        m = _SEGMENT.match(kinds(seg))
        if m is None:
            raise puzzled(ws)
        day, part, at, tail = seg[m.start(2):m.end(2)], seg[m.start(3):m.end(3)], seg[m.start(4):m.end(4)], seg[m.start(5):]
        head = seg[:m.end(1)]
        if day:
            if had_time:                                      # 前面那几天已经配过钟点了：这是另起的一天
                days, group, had_time = [], [], False
            days.append(day)
        if not part and not at:
            if tail or head:
                if len(flat_segs) > 1:
                    raise puzzled(ws)
            group.append(None)
            continue
        had_time = True
        for p in [[Word("P", w.a, w.b, x, None)] for w in part for x in ("早上", "晚上")] if m[3] == "Q" else [part]:
            if not at and any(g and g[1] for g in group) or at and any(g and not g[1] for g in group):
                raise Unclear(f"「{text_of(ws)}」里有的说了几点，有的没说")
            prev = next((g for g in reversed(group) if g), None)
            if not p and prev and prev[0] and _follows(prev[0], prev[1], at):
                p = prev[0]
            group.append((p, at))
            out += [head + d + p + at + tail for d in (days or [[]])]
    if group and group[-1] is None:                           # 只说了哪几天，后面没有钟点
        if any(g for g in group) or out:
            raise Unclear(f"「{text_of(ws)}」里有的说了几点，有的没说")
        out = [seg for seg in flat_segs]
    ends = {(s[0].kind == "X", s[-1].kind if s[-1].kind in "BWZ" else "") for s in out}
    if len(ends) > 1:
        raise puzzled(ws)
    return out


def days(ws: list[Word]) -> str:
    """说哪天的那几个字（「明天和后天早上八点」→「明天和后天」）。"""
    return text_of([w for w in ws if w.kind in "DSLIAJ"]).strip("和跟及与、,;")


def carry(before: str, said: str, base: date) -> str:
    """前面一件说了哪天（before：「明天下午三点」），后面一件只说了几点（said：「六点」）→ 后一件连着日子的说法（「明天下午六点」）。和一件事里
    连着说的两个钟点一样算（split）：没说上午下午的，照前面那个时段说得通、又在它后面，就照那个时段。"""
    ws = words(norm(before), base)
    for head in (text_of(ws), days(ws)):                        # 前面那件带着「前」、没说几点的：只接它的日子
        with contextlib.suppress(Unclear):
            got = [text_of(s) for s in split(known(words(f"{head}和{said}", base))) if any(w.kind in "PC" and w.a > len(head) for w in s)]
            if got:
                return "和".join(got)
    raise Unclear(f"「{days(ws)}」和「{said}」接不起来")


def half(said: str, base: date) -> str | None:
    """「明天六点」→「明天晚上六点」：第一个钟点没说上午下午，说成下午、晚上的。它前面有时段、写成 24 小时制的、是一段时间的（「六点到七点」）：None。"""
    t = norm(said)
    ws = words(t, base)
    k = next((k for k, w in enumerate(ws) if w.kind == "C"), None)
    if k is None or ws[k].v.half or not 1 <= ws[k].v.h <= 12 or k and ws[k - 1].kind in "PQT" or ws[k + 1:k + 2] and ws[k + 1].kind == "T":
        return None
    return f"{t[:ws[k].a]}{'下午' if ws[k].v.h < 6 else '晚上'}{t[ws[k].a:]}"


def _follows(part: list[Word], before: list[Word], at: list[Word]) -> bool:
    """「下午3点和5点」：5 点照「下午」说得通、在 3 点后面。"""
    now = datetime(2000, 1, 1)
    try:
        a, b = (clock([w.said for w in part], x[0].v, False, now).off for x in (before, at))
    except Unclear:
        return False
    return b > a


# ───────────── 重复的 ─────────────

@dataclass
class Repeat:
    """重复的说法里的一段，拆好了还没换算。weekdays、doms（几号；负的是倒数）、nth（第几个星期几）、date（几月几号）有一样。
    times：这几天里的几个时刻（时段，钟点）；start、start_at：从哪天、几点起，since：是他说的「从……开始」，每隔几天、几周的从那天
    数起（「这周每两天」只是不早于这周），after：说的是「……后」（「元旦后每天」）；until：到哪天（那段的最后一天）、几点为止、是不是从现在起算的一段（「接下来三天」）。"""
    every: Every
    weekdays: tuple[int, ...] = ()
    doms: tuple[int, ...] = ()
    nth: Nth | None = None
    date: tuple[int, int] | None = None
    times: tuple = ()
    start: date | None = None
    start_at: tuple | None = None
    since: bool = False
    after: bool = False
    until: tuple | None = None
    late: str = ""
    within: bool = False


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


def _first(w: Word) -> date:
    return _span(w).a if w.kind == "S" else _one_day(w)


def last_day(w: Word, before: bool = False) -> date:
    """到 w 为止的最后一天。before：说的是到它「前」（「到元旦前」「到下周前」）：前一天。「月底前」还是到月底。"""
    if w.kind == "S":
        s = _span(w)
        return s.a - timedelta(days=1) if before and not s.end and not s.window else s.b
    return _one_day(w) - timedelta(days=before)


def _hm(ws: list[Word]) -> tuple[tuple[str, ...], Clock] | None:
    c = [w.v for w in ws if w.kind == "C"]
    return (tuple(w.said for w in ws if w.kind == "P"), c[0]) if c else None


_BITS = [(k, re.compile(rx)) for k, rx in (
    ("except", "U((?:J?[DHS]){1,20})O?|((?:[DHS]J?){1,20})O"),
    ("start", "F([DS])(P{0,2}C?)G?(?!T)|([DS])(P{0,2}C?)[GA]|F?(P{0,2}C)G"),
    ("within", "F?([DS])T([DS])(P{0,2}C?)Z?"),
    ("until", "T([DS])(P{0,2}C?)[ZB]?|([DS])(P{0,2}C?)Z"),
    ("every", "V"), ("workdays", "H"), ("day", "D"), ("nth", "N"), ("last", "M"), ("span", "S"),
    ("both", "QC"), ("time", "P{0,2}CT(?=P?C)|P{0,2}C|P"), ("late", "[XB]"), ("in", "W"), ("due", "Z"), ("and", "J"), ("go", "[GA]"))]


@dataclass
class _Run:
    """重复的一句里挨着说的几天（days，连同它们的「每」），或挨着说的几个钟点。late：标着「前」「最晚」的几处；n：几处钟点。"""
    days: bool
    every: Every | None = None
    weekdays: list[int] = field(default_factory=list)
    doms: list[int] = field(default_factory=list)
    nth: Nth | None = None
    on: tuple | None = None
    times: list = field(default_factory=list)
    n: int = 0
    late: list[str] = field(default_factory=list)

    def bare(self) -> bool:
        """只有「每周」「每天」，没说哪几天。"""
        return self.days and self.every is not None and not (self.weekdays or self.doms or self.nth or self.on)


def repeat(ws: list[Word]) -> list[Repeat]:
    """重复的一句（去掉了没用的字）→ 拆好的几段。每个词都要放得进一格，放不进、一格里放了两次：Unclear。
    钟点跟着挨着它的那几天（_paired）：「每周六上午10点和周日下午2点」是两段；「每周一三五早上8点和晚上8点」是一段，每天两次。"""
    ks, i = kinds(ws), 0
    runs: list[_Run] = []
    skip: list[int] = []
    ahead: list[str] = []                                     # 「最晚」：说的是后面那一处
    out: dict = {"start": None, "start_at": None, "since": False, "after": False, "until": None, "within": False}

    def run(days: bool) -> _Run:
        if not runs or runs[-1].days != days:
            runs.append(_Run(days))
        runs[-1].late += ahead
        ahead.clear()
        return runs[-1]

    def put(key: str, v) -> None:
        if out[key] not in (None, "", False) and out[key] != v:
            raise puzzled(ws)
        out[key] = v
    while i < len(ks):
        each = re.search("V[DJ]*$", ks[:i])                  # 「每周五到月底」：周五是每周的哪天，不是从哪天起
        each = each and re.search("[每逢个]$", ws[each.start()].said)
        kind, m = next(((k, m) for k, rx in _BITS if not (each and k == "within") and (m := rx.match(ks, i))), (None, None))
        if m is None:
            raise puzzled(ws)
        bit = ws[i:m.end()]

        def of(g: int) -> list[Word]:
            return ws[m.start(g):m.end(g)] if m[g] is not None else []
        if kind == "except":
            for w in bit:
                if w.kind == "H":
                    skip += [0, 1, 2, 3, 4]
                elif w.kind == "S" and w.said == "周末":
                    skip += [5, 6]
                elif w.kind == "D" and all(d.bare == "周" for d in w.v):
                    skip += [d.at[0] for d in w.v]
                elif w.kind in "DS":
                    raise Unclear(f"除了「{w.said}」：只会除掉星期几，还不会除掉某一天")
        elif kind == "start":
            day, at = of(1) or of(3), of(2) or of(4) or of(5)
            if day:
                put("start", _first(day[0]))
                out["since"], out["after"] = True, bit[-1].kind == "A"
            if any(w.kind == "P" for w in at) and _hm(at) is None:
                raise puzzled(ws)
            if at:
                put("start_at", _hm(at))
        elif kind == "within":
            put("start", _first(of(1)[0]))
            out["since"] = True
            put("until", (last_day(of(2)[0]), _hm(of(3)), False))
        elif kind == "until":
            day, at = (of(1) or of(3))[0], of(2) or of(4)
            if at and _hm(at) is None:
                raise puzzled(ws)
            put("until", (last_day(day, bit[-1].kind == "B" and not at), _hm(at), False))
        elif kind == "every":
            to = run(True)
            if to.every not in (None, bit[0].v):
                raise puzzled(ws)
            to.every = bit[0].v
        elif kind == "workdays":
            run(True).weekdays += [0, 1, 2, 3, 4]
        elif kind == "span" and bit[0].said == "周末":
            run(True).weekdays += [5, 6]
        elif kind == "span" and bit[0].v.end and bit[0].said in ("月底", "月末") and any(r.every and r.every.unit == "month" for r in runs):
            run(True).doms.append(-1)
        elif kind == "span":                                  # 「这周每天」「月底前每天」：那一段里的
            s = _span(bit[0])
            if s.end:
                if ks[m.end():m.end() + 1] != "B":
                    raise puzzled(ws)
                m = re.compile("SB").match(ks, i)
            else:
                put("start", s.a)
                if ks[m.end():m.end() + 1] in ("B", "W"):
                    m = re.compile("S[BW]").match(ks, i)
            put("until", (s.b, None, bool(s.window)))
        elif kind == "day":
            to = run(True)
            for d in bit[0].v:
                if d.bad and not d.at:
                    raise Unclear(d.bad)
                if d.lunar:
                    raise Unclear(f"「{bit[0].said}」跟着农历走，每年不一样，还不会每年提醒")
                if d.bare == "周":
                    to.weekdays.append(d.at[0])
                elif d.bare == "号":
                    to.doms.append(d.at[0])
                elif d.bare == "年" and to.on in (None, d.at):
                    to.on = d.at
                else:
                    raise Unclear(f"「{bit[0].said}」是一天，和重复的说法合在一起没听懂")
        elif kind == "nth":
            to = run(True)
            if to.nth not in (None, bit[0].v):
                raise puzzled(ws)
            to.nth = bit[0].v
        elif kind == "last":
            run(True).doms.append(bit[0].v)
        elif kind == "both":
            to = run(False)
            to.times += [((p,), bit[1].v) for p in ("早上", "晚上")]
            to.n += 1
        elif kind == "time":
            if bit[-1].kind == "T":
                end = next((j for j in range(m.end(), len(ws)) if ws[j].kind == "C"), m.end() - 1)
                raise Unclear(f"「{text_of(ws[i:end + 1])}」是一段时间，没说在哪几个钟点提醒")
            p, c = tuple(w.said for w in bit if w.kind == "P"), next((w.v for w in bit if w.kind == "C"), None)
            to = run(False)
            if c and not p and to.times and to.times[-1][1] and to.times[-1][0] and _follows(
                    [Word("P", 0, 0, x) for x in to.times[-1][0]], [Word("C", 0, 0, "", to.times[-1][1])], [bit[-1]]):
                p = to.times[-1][0]
            to.times.append((p, c))
            to.n += 1
        elif kind == "late" and bit[0].kind == "X":
            ahead.append("最晚")
        elif kind in ("late", "due"):
            if not runs:
                raise puzzled(ws)
            runs[-1].late.append("前" if kind == "late" else "截止")
        elif kind == "in":
            put("within", True)
        elif kind == "and" and not (0 < i < len(ks) - 1):
            raise puzzled(ws)
        i = m.end()
    if ahead:
        raise puzzled(ws)
    pairs = _paired(runs, ws)
    if not any(d.every for d, _ in pairs) and not all(d.weekdays and not d.doms and not d.on for d, _ in pairs):
        raise Unclear("没认出多久重复一次")
    if len(pairs) > 1 and out["start_at"]:
        raise puzzled(ws)
    if any(d.every for d, _ in pairs) and not pairs[0][0].every:
        raise puzzled(ws)                                     # 「周一上午九点，每周三下午两点」：前一段没说是不是每周
    parts: list[Repeat] = []
    for d, t in pairs:                                        # 「每周六上午10点和周日下午2点」：后一段没说「每」的，和前一段一样是每周
        every = d.every or (parts[-1].every if parts else Every(1))
        parts.append(_settle(every, sorted(set(d.weekdays)), list(dict.fromkeys(d.doms)), d.nth, d.on, t.times,
                             sorted(set(skip)), {**out, "late": _late(d, t, ws)}, ws))
    if len({bool(p.late) for p in parts}) > 1:
        raise puzzled(ws)
    return parts


def _paired(runs: list[_Run], ws: list[Word]) -> list[tuple[_Run, _Run]]:
    """哪几个钟点是哪几天的：天在前、钟点在后（或者反过来）一对一对走，各成一段；只有一处天、一处钟点的，每天都配上每个钟点。
    落了单的（「每周一上午10点和周三」没说周三几点，「早上8点每周一和晚上8点」）：不猜，Unclear。"""
    said = [r for r in runs if r.every]
    if len(said) == 1 and said[0].bare() and len(runs) > 1:   # 「每周，周六10点、周日2点」「周一上午九点，每周」：是整句的「每」
        i = next(i for i, r in enumerate(runs) if r is said[0])
        rest = runs[:i] + runs[i + 1:]
        if 0 < i < len(rest) and rest[i - 1].days == rest[i].days:
            a, b = rest[i - 1], rest.pop(i)
            a.times, a.n, a.late = a.times + b.times, a.n + b.n, a.late + b.late
        first = next((r for r in rest if r.days), None)
        if first is None:
            rest.insert(0, said[0])
        else:
            first.every = said[0].every
            first.late += said[0].late
        runs = rest
    if not runs:
        return [(_Run(True), _Run(False))]
    if len(runs) == 1:
        return [(runs[0], _Run(False)) if runs[0].days else (_Run(True), runs[0])]
    if len(runs) % 2:
        raise Unclear(f"「{text_of(ws)}」里没说清哪几天是几点")
    return [(a, b) if a.days else (b, a) for a, b in zip(runs[::2], runs[1::2])]


def _late(d: _Run, t: _Run, ws: list[Word]) -> str:
    """这一段说的是不是截止。「每周五前上午9点」「早上8点和晚上8点前」：没说清哪一样是截止。"""
    marks = {*d.late, *t.late}
    if len(marks) > 1 or t.n and set(d.late) - {"最晚"} or t.late and len(t.late) < t.n:
        raise puzzled(ws)
    return next(iter(marks), "")


LAST = "没说清那个钟点是每次的，还是最后一天的"             # 「每周五到1月10号下午3点」


def _settle(every: Every, weekdays: list[int], doms: list[int], nth: Nth | None, on: tuple | None, times: list, skip: list[int],
            out: dict, ws: list[Word]) -> Repeat:
    """几格放在一起讲不讲得通：每周的要有周几，每月的要有几号，每天的不能又说周几（工作日除外）。"""
    unit, n = every.unit, every.n
    if sum(map(bool, (weekdays, doms, nth, on))) > 1:
        raise puzzled(ws)
    if not unit:
        unit = "week" if weekdays else "month" if doms or nth else "year" if on else ""
        if not unit:
            raise Unclear("没认出多久重复一次")
    if unit == "second":
        if n < 60:
            raise Unclear(f"「{text_of([w for w in ws if w.kind == 'V'])}」太密了，最短一分钟提醒一次")
        if weekdays or doms or nth or on or times or skip or out["late"] or out["within"]:
            raise puzzled(ws)
        return Repeat(Every(n, unit), **out)
    if unit == "day" and weekdays and n == 1 and weekdays in ([0, 1, 2, 3, 4], [5, 6]):
        unit = "week"                                         # 「工作日每天」「周末每天」
    if skip:
        if unit == "day" and n == 1:
            unit, weekdays = "week", list(range(7))
        if unit != "week" or n != 1:
            raise puzzled(ws)
        weekdays = [x for x in weekdays if x not in skip]
        if not weekdays:
            raise puzzled(ws)
    want = {"day": None, "week": (weekdays, "没说周几"), "month": (doms or nth, "没说几号"), "year": (on, "没说几月几号")}[unit]
    if want is not None and not want[0]:
        raise Unclear(want[1])
    if [bool(weekdays), bool(doms or nth), bool(on)] != [unit == "week", unit == "month", unit == "year"]:
        raise puzzled(ws)
    if out["start_at"]:                                       # 「明天早上8点起每天」：每次也是 8 点
        if times and out["start_at"] not in times:
            raise puzzled(ws)
        times = times or [out["start_at"]]
    if out["until"] and out["until"][1] and not times:
        raise Unclear(LAST)
    if len({bool(c) for _, c in times}) > 1:
        raise Unclear(f"「{text_of(ws)}」里有的说了几点，有的没说")
    return Repeat(Every(n, unit), tuple(weekdays), tuple(doms), nth, on, tuple(times), **out)


# ───────────── 对着原话看：少摘的接回来，没用上的说出来 ─────────────

TIME = "DHSNMPQCLIVABWXZFGTUO"
MOST = 50                # 同样的几个字在一段话里出现这么多处以上：不猜是哪一处
# 像在说时间、可是这里不会算的：看见就要有着落，不当成没说
_ENGLISH = ("tomorrow|tmrw?|tonight|today|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|(?:january|february|april|june|july|august|september|october|november|december)|"
            "(?:jan|feb|mar|march|apr|may|jun|jul|aug|sept?|oct|nov|dec)\\.?(?=[0-9])|next(?:week|month|year|time)|every(?:day|week|month|year|other|morning|night)|daily|weekly|monthly|"
            "until|except|weekdays?|weekends?|noon|midnight|[0-9]{1,3}(?:days?|weeks?|hours?|hrs?|minutes?|mins?|months?)")
ODD = re.compile(f"农历|阴历|旧历|大年初|正月|腊月|腊八|小年(?!轻)|双十[一二]|双1[12]|黑五|节假日|寒假|暑假|期间|那一?天|当天|第二天|次日|转天|翌日|[周週](?:[0-9]|$)|週|"
                 f"(?:星期|礼拜|禮拜)[0-9]|禮拜|{_ENGLISH}|(?:前|(?<!最)后|之内|以内|的?时候)$|每隔?{NUM}?个?(?:[天日周月年]|星期|礼拜|小时|钟头|分钟)?$|{NUM}[点點]$|{FEW.pattern}")
_HENCE = re.compile("(?:[那这][条个]|提醒)的?(?:以后|往后)$")          # 「打卡那条以后八点半就提醒」：说的是从今往后
# 时间旁边有没有都一样的字：去掉这些还有剩的，才是没听懂
_SOFT = re.compile("|".join(sorted((
    "请 帮我 帮忙 帮 麻烦 你 您 给我 给 我 让 叫 要 得 必须 需要 应该 是 有 还 也 再 都 会 能 可以 记得 一定 务必 那 那么 然后 接着 随后 最后 并且 以及 同时 另外 还有 对了 顺便 嗯 哦 啊 呢 吧 呀 哈 哎 好 好的 行 ok 那个 这个 "
    "先 就 只 想 说 嘱咐 吩咐 规定 通知 约 约了 约好 定 定在 定个 设 设个 设在 建个 加个 来个 弄个 个 到时候 等下 等会 等会儿 待会 待会儿 一会儿 回头 晚点 从此 以后 今后 一般 通常 平时 固定 设一个 定一个 建一个 加一个 来一个 弄一个 "
    "改到 改成 改 换到 换成 推到 从 到 在 的 了 之 和 跟 把 将 不过 但是 但 所以 因为 如果 每次 分别 各 我们 咱们 他们 "
    "please can could you at on by to around in and also the remindme remind me hi hey").split(), key=len, reverse=True)))
_WHO = re.compile("我?(?:妈妈?|爸爸?|老婆|老公|媳妇|孩子|儿子|女儿|宝宝|爷爷|奶奶|外公|外婆|姥姥|姥爷|哥哥?|姐姐?|弟弟?|妹妹?)|老板|领导|同事|客户|老师|医生|大夫|房东|朋友|同学|室友|邻居|师傅|"
                  "快递员?|客人|家里|公司|学校|医院|店里|他|她|大家|人家|[小老阿][\u4e00-\u9fff](?=$|[要会来去])|[\u4e00-\u9fff]{1,2}(?:总|哥|姐|经理|先生|女士|阿姨|叔叔?)")
# 钟点后面紧跟着、把它说得不准的：「两点多」「三点那会儿」「3點」
_MORE = re.compile("多|[点點](?!菜|名|餐|单|个)|来钟|[吧把八]点|那会|前后|过后|刚过|不到|差|[0-9]{1,3}(?![0-9号楼层个栋室人位元块])")
# 另一小句是接着说这一件的（「周六也要」「不行就30号」「晚上再提醒一次」），不是另一件事
LINK = re.compile("也(?:要|一样|提醒|叫|行|可以|得|是)|同样|一样|再(?:提醒|叫|来一|响|说一)|提醒|叫我|喊我|通知我|不行|不然|要不|或者|或是|要么|改[成到为在]|不对|除了|不算|"
                   "(?:不用|不要|别)(?:再|提醒|叫|了|$)|最好|尽量|优先|实在|截止|为止|前一天|头一天|提[前早]|推迟|延后")
_NOT_THEN = re.compile("(?:不用|不要|别|不必|不需要)(?:了|吧|啊|呢)*(?=,|$)|(?:不用|不要|别|不必|不需要)(?:再|来)?(?:提醒|叫|喊|通知|响)")
# 小句里自己说着一件事：去掉这些字还有两个字以上，或者是「有会」「有课」这种
OWN = re.compile("(?:(?:我们?|你|也|都|还|要|就|的|了|吧|呢|啊|呀|哦|嗯|那|再|又|是|得|行|好|可以|和|跟|对|不|别|在|去|最|更|吗){0,12}+(?:[^我你也都还要就的了吧呢啊呀哦嗯那再又是得行好和跟对不别在去最更吗])){2}|有(?:会|课|事|雨|雪|约|考)")
# 重复的：小句里有这些，又没用上的，不许丢
_LIMIT = re.compile("(?:不用|不要|不算|别|不需要|不必)(?:了|提醒|叫|响|我|$)|不包括|不含|除了|除外|以外|为止|结束|(?<![能别])停$|停了|只要|只提醒|不叫|不提醒|不响")
TIMES = re.compile("(?:[0-9]{1,3}|[二两三四五六七八九十百]{1,5}|几|多少)[次回遍]")
_UPTO = re.compile("(?:一直)?[吃喝背做练学跑写用持续提醒响]{0,2}(?:直到|到)(?!时|点|家|公司|学校|了)")
_LONGDAY = re.compile("(?:生日|休息|下雨|下雪|降温|过节|周年|纪念日|截止|到期|放假)$")
_REMIND = re.compile("提醒|叫(?:醒|一下)?我|喊(?:醒|一下)?我|通知(?:一下)?我|告诉我|(?:说|吱|喊|叫)一?声|别让我忘|闹钟|remind")


def odd(w: Word) -> str:
    """不认得的一截里像在说时间的那几个字（「睡觉前」「有空的时候」「过几天」「考试那天」「周5」「tomorrow」）；没有：空的。"""
    m = ODD.search(w.said) if w.kind == "?" and not _HENCE.search(w.said) else None
    return "" if m is None else w.said if m.end() == len(w.said) and not m[0].isascii() else m[0]


# 「那天人少」「不过那天我不在」：说的是前面说过的那一天。「那天的」「改到那天」不是
_THEN = re.compile("[^,]{0,6}?(那一?天|当天)(?!的|那|这)")


def own_day(t: str, a: int, b: int, name: list[tuple[int, int]], once: bool, stated: bool) -> list[tuple[int, int]]:
    """t[a:b] 这一小句里有着落的「那天」「当天」在哪儿：紧跟在这件事的名字（name：在 t 里的几处）后面、它又只有一次的（once），是它自己的
    那天；这一小句说的是缘由、又有一天可指（stated）的（「医生那天才有空」），是那一天。"""
    out = [m.span(1) for _, d in name if once and a <= d < b and (m := re.compile("的?(那一?天|当天)").match(t, d, b))]
    return out + ([m.span(1)] if stated and (m := _THEN.match(t, a, b)) and m.end() < b else [])


def commons(x: str, line: str) -> list[tuple[int, int]]:
    """x 里和 line 有两个字以上连着一样的几截。"""
    out, i = [], 0
    while i < len(x) - 1:
        k = 2
        if x[i:i + 2] not in line:
            i += 1
            continue
        while i + k < len(x) and x[i:i + k + 1] in line:
            k += 1
        out.append((i, i + k))
        i += k
    return out


def about(x: str, line: str, base: date) -> list[tuple[int, int]]:
    """x 里说到 line 这件事的几截：连着一样的字，光是说时间的、「提醒」这种不算。"""
    return [(a, b) for a, b in commons(x, line) if any(w.kind == "?" for w in words(x[a:b], base))]


# 打头的一句里有没有都一样的字；说的是几件事、一张单子
_HEAD = re.compile("remindmeofthese|我们|我|咱们|有|要|得|该|需要|想|打算|办|做|干|弄|处理|完成|设置|设|定|建|加|提醒|闹钟|叫|喊|记得|记着|别忘了|帮|给|请|麻烦|一下|的|这|那|好几|几|[0-9]{1,2}|"
                   "[一二两俩三仨四五六七八九十]|件|个|样|条|项|事情|事|东西|活|任务|安排|计划|日程|行程|待办|清单|单子|如下|下面|以下|一共|总共|就|是|还|共|都|到点|到时候|到时|了|呢|啊|吧|哈|,|:")
_COUNT = re.compile("(?:几|[0-9]|[一二两三四五六七八九十])[件个样条项]|俩|仨|安排|计划|日程|行程|待办|清单|单子|任务|如下|下面|以下|要[做办]的|(?:提醒|叫|喊)我|remindme")


class Talk:
    """他的一段话，拆好了：t（norm 过的）、ws（词）、一小句一小句（parts：起、止、第几句）。"""

    def __init__(self, text: str, base: date, but: bool = False):
        self.t, self.ends, rows = _cut(text)
        self.base, self.but, self.ws = base, but, words(self.t, base, but)
        self.starts = [w.a for w in self.ws]
        self.parts: list[tuple[int, int, int]] = []
        a = n = 0
        for i, c in self.ends:
            self.parts.append((a, i, n))
            a, n = i + 1, n + (c in STOPS and c != "")
        self.last = [b for _, b, _ in self.parts]
        self.heads: set[int] = set()
        self.alone: set[int] = set()
        self._lead(rows)

    def _lead(self, rows: list[tuple[int, bool]]) -> None:
        """打头的一句只说了哪天、有几件事、要做什么（「后天要办四件事：」「周六的安排」「明天」单独一行）：那天（heads：那个词在哪儿）管后面每一件，
        那几句当成和它同一句。写在同一行的，管到那几件说完（句号、换行）；自己占一行的，管下面一行一行，到又说了哪天、空了一行为止。
        只说了哪天、看不出是不是打头的（「什么时候交？明天。」「明天吧。」）：记进 alone，后面的一句只说了几点的，由 asked.following 去问。"""
        for w in [w for w in self.ws if w.kind in "DS"]:
            p = self.part(w.a)
            a, b, n = self.parts[p]
            first = next(i for i, c in enumerate(self.parts) if c[2] == n)      # 这一句（到句号）从哪一小句起
            if any(o is not w and o.kind in TIME for k in self.inside(a, b) for o in [self.ws[k]]) or _HEAD.sub("", self.t[a:w.a] + self.t[w.b:b]):
                continue
            q = p                                             # 打头的话说到哪一小句：「明天要做的，记得提醒我：」
            while q + 1 < len(self.parts) and self.ends[q][1] not in STOPS and not _HEAD.sub("", self.t[slice(*self.parts[q + 1][:2])]):
                q += 1
            alone = any(self.parts[q][1] < r <= self.parts[q][1] + 2 for r, _ in rows)
            if not (_COUNT.search(self.t[a:self.parts[q][1]]) or alone or self.ends[q][1] in (":", "：")
                    or self.t[a:b] == w.said and self.ends[p][1] in ("。", "!", "！") and not (first and self.ends[first - 1][1] in ("?", "？"))):       # 「明天。九点交表」
                self.alone.add(w.a)
                continue
            self.heads.add(w.a)
            if alone:
                begin = next((i for i, (r, _) in enumerate(rows) if r > self.parts[q][1]), len(rows))
                upto = next((r for r, blank in rows[begin:] if blank or any(self.ws[k].kind in "DSVH" for k in self.inside(r, next((x for x, _ in rows if x > r), len(self.t) + 1)))), len(self.t) + 1)
            else:
                later = [c for c in self.parts[q + 1:] if c[1] > c[0]]
                upto = max((d for _, d, m in later if m == later[0][2]), default=b) + 1
            self.parts = [(c, d, n if a <= c < upto else m) for c, d, m in self.parts]

    def places(self, s: str) -> list[tuple[int, int]]:
        """s 在话里的几处。太多处的不猜。"""
        got = spots(s, self.t)
        if len(got) > MOST:
            raise Unclear(f"「{s[:20]}」在他的话里不止一处，没说清是哪一处")
        return got

    def bare(self, said: str | None, each: bool = False) -> tuple[str, str]:
        """模型摘的时间 → （它另补的日子，原话里的那几个字）：「明天早上八点吃药，晚上八点遛狗」里摘的「明天晚上八点」是（「明天」，「晚上八点」）。
        each：补的「每周三」「工作日」也分出来。"""
        s, day = norm(said or ""), re.compile("[DS]|V?[DHNM]+|V" if each else "[DS]")
        k = 0 if s in self.t else next((i for i in range(min(len(s), 40) - 1, 0, -1) if s[:i] in self.t and s[i:] in self.t
                                        and day.fullmatch(kinds(words(s[:i], self.base)))), 0)
        return s[:k], s[k:]

    def mask(self, spans: list[tuple[int, int]]) -> bytearray:
        out = bytearray(len(self.t) + 1)
        for a, b in spans:
            out[a:b] = b"\1" * (b - a)
        return out

    def left(self, w: Word, done: bytearray) -> Word:
        """w 里还没算过（done）的字：「开会提前」的「提前」算过了，剩「开会」。"""
        return Word(w.kind, w.a, w.b, "".join(self.t[i] for i in range(w.a, w.b) if not done[i]), w.v)

    def hold(self, a: int, b: int) -> list[int]:
        """a 到 b 这几个字落在哪几个词上。"""
        i = bisect_right(self.starts, a) - 1
        return list(range(max(i, 0), bisect_left(self.starts, b)))

    def part(self, at: int) -> int:
        """at 那个字在第几小句。"""
        return min(bisect_left(self.last, at), len(self.parts) - 1)

    def inside(self, a: int, b: int) -> range:
        """a 到 b 里的词。"""
        return range(bisect_left(self.starts, a), bisect_left(self.starts, b))

    def taken(self, others: list[str]) -> list[tuple[int, int]]:
        """别的几件摘走的字在原话里的哪儿。模型补了日子、不连着的（「明天早上8点和晚上8点」里摘出「明天晚上8点」）：后面那一截的。"""
        out = []
        for s in (norm(o) for o in others if o):
            k = next((i for i in range(min(len(s), 40) - 1, 0, -1) if kinds(words(s[:i], self.base)) in ("D", "S") and s[:i] in self.t), 0)
            out += self.places(s) or (self.places(s[k:]) if k else [])
        return out


def talk(text: str | Talk, base: date, but: bool = False) -> Talk:
    return text if isinstance(text, Talk) else Talk(text, base, but)


def spots(s: str, t: str) -> list[tuple[int, int]]:
    out, i = [], t.find(s) if s else -1
    while i >= 0:
        out.append((i, i + len(s)))
        i = t.find(s, i + 1)
    return out


def _bridge(w: Word) -> bool:
    """说时间的话中间能隔着的：的、在、就、左右。「提醒我」不算：它后面的是另一件事。"""
    return w.kind == "-" and "提醒" not in w.said and "我" not in w.said


def _next(ws: list[Word], k: int) -> bool:
    """第 k 个词和说时间的话是不是连着的。隔着逗号的「那天人少」「周六我有事」是另说的一句。"""
    if k and ws[k - 1].said == ",":
        if _THEN.match(ws[k].said):
            return False
        i = next((i for i in range(k, len(ws)) if ws[i].kind not in TIME), len(ws))
        if i > k and i < len(ws) and ws[i].kind == "?" and re.match(f"我|{_WHO.pattern}", ws[i].said) and OWN.search(ws[i].said) and not (
                LINK.search(ws[i].said) or _REMIND.search(ws[i].said)):
            return False
    return ws[k].kind in TIME + "J" or _bridge(ws[k]) or bool(odd(ws[k]))


_MOVED = re.compile("[改挪推换调延移][到成为在]")


def _apart(ws: list[Word], k: int) -> bool:
    """第 k 个词是逗号，前后两小句一句在改以前的、一句是另外要提醒的（「看牙改到明天九点，十一点提醒我交表」）：两个时间各是各的。"""
    if ws[k].said != ",":
        return False
    a = next((i for i in range(k - 1, -1, -1) if ws[i].said == ","), -1)
    b = next((i for i in range(k + 1, len(ws)) if ws[i].said == ","), len(ws))
    left, right = text_of(ws[a + 1:k]), text_of(ws[k + 1:b])
    return bool(_MOVED.search(left) and _REMIND.search(right) and not _MOVED.search(right) or _REMIND.search(left) and not _MOVED.search(left) and _MOVED.search(right))


def _stretch(ws: list[Word], idx: list[int], free) -> tuple[int, int]:
    """idx 那几个词在原话里连着的一整截说时间的话（中间可以有「和」「的」、逗号）：第一个、最后一个词的位置。free(k)：没被别的一件摘走。"""
    i, j = idx[0], idx[-1]
    while i and _next(ws, i - 1) and free(i - 1) and not _apart(ws, i - 1):
        i -= 1
    while j + 1 < len(ws) and _next(ws, j + 1) and free(j + 1) and not _apart(ws, j + 1):
        j += 1
    while i < idx[0] and ws[i].kind in "JZWBOAG-":            # 两头落单的（「8点到公司」的「到」）：不是说时间的
        i += 1
    while j > idx[-1] and ws[j].kind in "JTFUIX-":
        j -= 1
    return i, j


def _free(x: Talk, taken: list[tuple[int, int]], mine: list[tuple[int, int]]):
    """这个词没被别的一件摘走，也不是要做的事里的（「开会的时候」）。"""
    gone, named = x.mask(taken), x.mask(mine)

    def free(k: int) -> bool:
        w = x.ws[k]
        return gone.find(1, w.a, w.b) < 0 and not (w.kind == "?" and named[w.b - 1] and named[w.a])
    return free


def _text(x: Talk, i: int, j: int, a: int, b: int, lo: int, hi: int) -> str:
    """i 到 j 这几个词的字。头一个、末一个是摘出的那几个字（a 到 b）自己带的不认得的字（「改到九点」）：从摘的地方起。"""
    ws = x.ws
    start = a if i == lo and ws[i].kind == "?" else ws[i].a
    end = b if j == hi and ws[j].kind == "?" else ws[j].b
    return x.t[start:end]


def whole(said: str, text: str | Talk, base: date, others: list[str] = (), what: str = "", spans: list[tuple[int, int]] = ()) -> str:
    """摘出的时间在原话里连着的一整截都接回来（「明天下午3点前」只摘了「3点」，「明天和后天」只摘了「明天」）：返回接全了的说法。
    前面没有日子、隔着「和」的，用前面那个的日子（「明天早上8点和晚上8点」）。这几个字在原话里不止一处、接出来又不一样：Unclear。
    others：别的几件摘走的字、spans（「提前半小时」），不算这一件的。what：要提醒的事，里面的「开会的时候」说的是事，不是什么时候提醒。
    said 不是整段原话（日子和钟点分开说的）：原样返回。"""
    x, s = talk(text, base), norm(said)
    ws, mine = x.ws, x.places(norm(what))
    taken = x.taken([o for o in others if o and norm(o) != s])
    free, early, found = _free(x, [*taken, *spans], mine), x.mask(spans), []
    for a, b in x.places(s):
        if any(p <= a and b <= q and (p, q) != (a, b) for p, q in taken):
            continue
        idx = x.hold(a, b)
        i, j = _stretch(ws, idx, free)
        got = _text(x, i, j, a, b, idx[0], idx[-1])
        if not any(w.kind in "DSLHV" for w in ws[i:j + 1]):   # 前面几个里说过哪天：用最近的那一段日子
            k = i
            while k and (ws[k - 1].kind in TIME + "J" or _bridge(ws[k - 1])) and not _apart(ws, k - 1) and not early[ws[k - 1].a]:
                k -= 1
            days = [n for n in range(k, i) if ws[n].kind in "DSL"]
            if days:
                z = days[-1]
                while z > k and ws[z - 1].kind == "J" and z > k + 1 and ws[z - 2].kind in "DS":
                    z -= 2                                    # 「今天和明天早上8点和晚上8点」：两天都要
                y = days[-1] + (ws[days[-1] + 1].kind == "A")
                got = text_of(ws[z:y + 1]) + got
        found.append(got)
    if len(set(found)) > 1:
        raise Unclear(f"「{said}」在他的话里不止一处，没说清是哪一处")
    return found[0] if found else s


def _soft(s: str, what: str = "") -> str:
    """不认得的一截去掉有没有都一样的字、人、和要做的事里也有的字以后，还剩的。"""
    if re.fullmatch("remindme(?:to.{0,80}?)?(?:at|by|on|around)?", s):       # 「remind me to call mom at 9am」
        return ""
    s = _SOFT.sub("", _WHO.sub("", s))
    return "" if all(c in what for c in s) else s


def missed(got: str, what: str, text: str | Talk, base: date, others: list[str] = (), spans: list[tuple[int, int]] = (), due: date | None = None,
           apart: list[str] = (), led: bool = False) -> str | None:
    """这一整句里还有没有说时间的字没着落（got：这一件用上的）：返回那几个字。要提醒的事里的（「交周五的报告」）、别的几件用掉的、
    spans（「提前半小时」算过了的）、说着别的一件事（apart）的那几小句不算。led：没说哪天，接着前面一件的日子，同说了哪天的。
      · 同一小句里的，都算；说了哪天的，「提醒我」后面的是要做的事，不算（「明天提醒我后天开会」）。
      · 别的小句里的：重复的都算，还要看有没有「不用」「结束」「七次」「吃到」；一次性的，自己说着另一件事的（「我后天要去北京」）
        不算，接着说这一件的（「周六也要」「不行就30号」）算。
      · 没说哪天、前面却说着将来的某一天（「明天有客人来，晚上8点提醒我买菜」）：分不清是哪天的晚上，返回那一天；
      · 说的就是算出来（due）的那一天的（「明天可能下雨，早上8点提醒我带伞」）、说着这一天的缘由的「那天人多」，不算。
      · 时间旁边有不认得的字，又不在要做的事里（「寒假每天」「名天下午3点」「明天散会提醒我」）：算。"""
    x = talk(text, base)
    repeated = x.but
    t, ws, mine_ws, what = x.t, x.ws, words(norm(got), base, repeated), norm(what)
    used = {w.said for w in mine_ws}
    # 要做的事里的字不算；摘出的事不是原话的（「把下周的菜买好」摘成「买下周的菜」），算一样的那几截
    mine = x.places(what) or about(x.t, what, base)
    dated, clocked = led or any(w.kind in "DSLNV" for w in mine_ws), any(w.kind in "CL" for w in mine_ws)
    core = next((w for w in mine_ws if w.kind in "CPLDSNVH"), None)
    if core is None:
        return None
    # 说着别的一件的那几小句，由那一件自己去看（没说哪天的还要往前看，照旧算）
    theirs = {p for p, (a, b, _) in enumerate(x.parts) if dated and any(about(t[a:b], norm(o), base) for o in apart) and not about(t[a:b], what, base)}
    homes = list(dict.fromkeys(x.part(a) for a, _ in x.places(core.said)))
    then = [s for p, (a, b, _) in enumerate(x.parts) if dated and p not in homes and not _REMIND.search(t, a, b) and not LINK.search(t, a, b) for s in own_day(t, a, b, [], False, True)]
    heads = [(w.a, w.b) for w in ws if w.a in x.heads and homes and all(x.parts[p][1] <= w.a for p in homes)]      # 打头的一句是给它后面几件说的
    done = x.mask([*mine, *x.taken(others), *spans, *heads, *(x.parts[p][:2] for p in theirs), *then])

    def loose(k: int) -> str:
        """这个词没着落：是哪几个字。"""
        w = ws[k]
        if done.find(0, w.a, w.b) < 0 or w.said in used or due and w.kind == "D" and len(w.v) == 1 and w.v[0].options[:1] == (due,):
            return ""
        if w.kind == "?":
            return odd(x.left(w, done))
        if w.kind in "DSNMP" and t[w.b:w.b + 1] == "的" and t[:w.a].endswith("把"):      # 「每周五前把下周的菜买好」：说的是哪些菜
            return ""
        return w.said if w.kind in "DSNMVHUCLP" else ""

    def beside(p: int, at: int) -> str:
        """说时间的那一截旁边不认得的字。"""
        a, b, _ = x.parts[p]
        inside = x.inside(a, b)
        idx = [k for k in inside if ws[k].kind in TIME and ws[k].said in used and done.find(0, ws[k].a, ws[k].b) >= 0]
        if not idx:
            return ""
        lo = next((k for k in reversed(range(inside[0], x.hold(at, at + 1)[0])) if _REMIND.search(ws[k].said)), inside[0] - 1) + 1
        first, last = min((k for k in idx if k >= lo), default=idx[0]), idx[-1]
        for k in range(lo, last):
            w = ws[k]
            if w.kind != "?" or w.said in used or done.find(0, w.a, w.b) < 0:      # 接进来了的：换算的时候说没听懂
                continue
            if k < first and dated and not repeated:
                if k == first - 1 and w.said[-1] in "上下大前后本这" and w.said != "最后":        # 「下下下周一」只认得「下下周一」
                    return w.said[-1] + ws[first].said
                continue
            if _soft(w.said, what):
                return w.said[:12]
        w = ws[last]
        tail = t[w.b:b]
        if w.kind in "CL":
            if (m := _MORE.match(tail)) and not done[w.b]:
                return m[0]
            return ""
        if (m := _REMIND.search(tail)) and not clocked and done.find(0, w.b, w.b + m.start()) >= 0:
            between = tail[:m.start()]
            if _soft(between, what) and not _LONGDAY.search(between) or re.search("到(?!时|点)", between):      # 「明天到公司提醒我」：不知道几点到
                return between[:12]
        return ""

    out = None
    for p in [p for p in homes if p not in theirs] or homes:
        a, b, n = x.parts[p]
        at = next(i for i, _ in x.places(core.said) if a <= i < b)
        stop = b
        if dated and not repeated:                            # 「提醒我」后面的是要做的事
            stop = min((w.a for k in x.inside(at, b) if (w := ws[k]).kind == "-" and not _bridge(w) and w.a > at), default=b)
        bad = next((s for k in x.inside(a, stop) if (s := loose(k))), "") or beside(p, at)
        if not bad and not dated:                             # 换行也往前看：备忘里停了一下的，日子可能在上一段
            begin = max((i + 1 for i, c in x.ends if i < a and c in "。!?！？" and c), default=0)
            bad = next((ws[k].said for k in reversed(x.inside(begin, at)) if done.find(0, ws[k].a, ws[k].b) >= 0 and (
                ws[k].kind == "D" and any(d.options and d.options[0] > base for d in ws[k].v) and loose(k) or ws[k].kind == "S" and ws[k].v.a > base)), "")
        for q, (c, d, m) in enumerate(x.parts):
            if bad:
                break
            if due and m == n and q != p and not repeated and _NOT_THEN.search(t, c, d) and any(
                    ws[k].kind == "D" and len(ws[k].v) == 1 and ws[k].v[0].options[:1] == (due,) for k in x.inside(c, d)):
                bad = t[c:d]                                  # 「下午4点提醒我接孩子，今天不用」：不要的就是那一天
            elif q != p and (m == n or re.search("[再也还]", t[c:d]) and _REMIND.search(t[c:d]) and not repeated):
                bad = _elsewhere(x, c, d, loose, repeated, then)
            if not bad and repeated and m == n:
                upto = None if q == p else _UPTO.match(t, c, d)
                hits = [*_LIMIT.finditer(t, c, d), *TIMES.finditer(t, c, d), *([upto] if upto else [])]
                bad = next((t[c:d] for h in hits if done.find(0, h.start(), h.end()) >= 0 and not (h[0] in ("别", "不要") and h.end() < d)
                            and not any(ws[k].said in used for k in x.hold(h.start(), h.end())) and done.find(1, c, d) < 0), "")
        if not bad:
            return None
        out = bad
    return out


def _elsewhere(x: Talk, a: int, b: int, loose, repeated: bool, then: list[tuple[int, int]]) -> str:
    """别的小句里没着落的说时间的字；它自己说着另一件事的：空的。then：有着落的「那天」。"""
    inside = x.inside(a, b)
    lost = [(k, s) for k in inside if (s := loose(k))]
    if not lost:
        return ""
    known = x.mask(then)
    own = OWN.search("".join(w.said for k in inside if (w := x.left(x.ws[k], known)).kind == "?" and not odd(w))) and not LINK.search(x.t, a, b)
    if not repeated and all(x.ws[k].kind == "S" and x.ws[k].v.b < x.base for k, _ in lost):      # 「上个月就忘了」
        return ""
    if not repeated:                                          # 「明天早上别叫我，后天8点叫我」：说的是另一天不要
        return "" if own or _NOT_THEN.search(x.t, a, b) else lost[0][1]
    past = all(x.ws[k].kind == "D" and all(d.options and not d.bare and d.options[0] <= x.base for d in x.ws[k].v) for k, _ in lost)
    return "" if own and past and re.search("了|刚|过", x.t[a:b]) else lost[0][1]


def gather(fields: list[str], text: str | Talk, base: date, others: list[str] = (), alone: bool = True, spans: list[tuple[int, int]] = ()) -> str:
    """重复的一件：摘出的几样（重复的说法、时刻）在原话里连着的一整截都算上，接成一句（「从下周一开始每天早上8点」只摘了「每天」和
    「早上8点」）。others：别的几件、到什么时候为止摘走的字，不算这里的。spans：「提前半小时」，也不算。不挨着的「除了周日」「周三不用」「到月底为止」「从下周开始」：这一句里只有这一件（alone）也算它的，不然不知道是说哪一件的：Unclear。摘出的有一样不是整段原话：空的。"""
    x = talk(text, base)
    ws = x.ws
    mine = [x.places(norm(f)) for f in fields]
    if not all(mine):
        return ""
    taken = [y for y in x.taken(others) if not any(a <= y[0] and y[1] <= b for m in mine for a, b in m)] + list(spans)
    free = _free(x, taken, [])
    keep: set[int] = set()
    for places in mine:
        good = [p for p in places if not any(a < p[1] and p[0] < b for a, b in taken)] or places
        # 同样的几个字有好几处：离别的几样最近的那一处
        a, b = min(good, key=lambda p: min((abs(p[0] - q[0]) for m in mine if m is not places for q in m), default=0))
        i, j = _stretch(ws, x.hold(a, b), free)
        keep |= set(range(i, j + 1))
    ks = kinds(ws)
    for m in _FAR.finditer(ks):
        there = set(range(m.start(), m.end()))
        if there <= keep or not all(free(k) for k in there):
            continue
        if not alone:
            raise Unclear(f"「{text_of(ws[m.start():m.end()])}」没说清是说哪一件的")
        keep |= there
    out, last = "", None
    for k in sorted(keep):
        out += ("," if last is not None and k != last + 1 and not out.endswith(",") else "") + ws[k].said
        last = k
    return out


_FAR = re.compile("U(?:J?[DHS]){1,20}O?|(?:[DHS]J?){1,20}-?O|F[DS]G?|[DS]G|T[DS]Z?|[DS]Z")


# ───────────── 「提前三小时叫我」「前一天晚上八点提醒我」─────────────

@dataclass(frozen=True)
class Ahead:
    """比说的那件事早多久提醒。clock 有的：那一天（早 length.days 天）的那个钟点（「前一天晚上八点」）。"""
    said: str
    length: Length
    parts: tuple[str, ...] = ()
    clock: Clock | None = None


_EARLIER = re.compile("提[前早](?:了|个)?|(?:前|头)(?=一天)")
_HOW_MUCH = re.compile("提[前早](?:一?[点些]|一?会儿?)?(?:再)?(?:提醒|叫|通知|喊|跟我说|告诉)")


def leads(x: Talk) -> list[tuple[int, int, int, int]]:
    """话里每一处「提前半小时」「前一天晚上八点」：（起，止，多久是第几个词，到第几个词为止）。"""
    out, ws = [], x.ws
    for m in _EARLIER.finditer(x.t):
        k = bisect_left(x.starts, m.end())
        if k == len(ws) or ws[k].a != m.end() or ws[k].kind != "L":
            continue
        j, b = k + 1, x.parts[x.part(m.start())][1]
        while j < len(ws) and ws[j].b <= b and (ws[j].kind in "PC" or ws[j].said == "的"):
            j += 1
        out.append((m.start(), ws[j - 1].b, k, j))
    return out


def early(what: str, x: Talk, mine: Callable[[int, int], bool] = lambda a, b: True) -> tuple[list[tuple[int, int, Ahead]], list[tuple[int, int]]]:
    """话里说早多久提醒的几处：这一件的（起，止，早多久），别的几件的（起，止）。只认紧挨着「提醒我」的，单说一小句的（「提前半小时就行」），和跟
    在那件事后面、小句到此为止的（「六点提醒我接孩子提前半小时」）；「提前两小时出门」说的是出门。mine：这一处是不是这一件的。「前一天提醒我」没说几点的：Unclear。"""
    t, ws, named = x.t, x.ws, x.mask(x.places(norm(what)))
    found: list[tuple[int, int, Ahead]] = []
    theirs: list[tuple[int, int]] = []
    for start, end, k, j in leads(x):
        if named[start] and named[ws[k].a - 1]:
            continue
        a, b, _ = x.parts[x.part(start)]
        after = re.sub("^(?:我|就|再|来|请|先|能|时|的时候|开始|准时|也|都|各|帮我|给我)+", "", t[end:b])
        near = _REMIND.match(after)
        since = max((i + 1 for i in range(a, start) if named[i]), default=a)       # 「六点提醒我接孩子提前半小时」：事说完了接着说的
        if not near and (_SOFT.sub("", after) or _SOFT.sub("", t[since:start])) and after not in ("就行", "就好", "就可以", "吧"):
            continue
        if not mine(start, end):
            theirs.append((start, end))
            continue
        parts, clock = tuple(w.said for w in ws[k + 1:j] if w.kind == "P"), next((w.v for w in ws[k + 1:j] if w.kind == "C"), None)
        length = ws[k].v
        if clock is None and (t[start] in "前头" or parts):
            raise Unclear(f"「{t[start:end]}」没说几点")
        if clock is not None and (length.seconds or length.months or length.years):
            raise Unclear(f"没听懂「{t[start:end]}」")
        found.append((start, end, Ahead(t[start:end], length, parts, clock)))
    return found, theirs


def ahead(said: str, what: str, text: str | Talk, base: date, mine: Callable[[int, int], bool] = lambda a, b: True,
          others: list[str] = ()) -> tuple[str, Ahead | None, list[tuple[int, int]]]:
    """「今晚8点的飞机，提前3小时叫我」→ 那件事是什么时候（今晚8点）、早多久提醒、话里说早多久的那几处（别的几件的也在里面）。没有：said 原样。
    说了提前没说多久的、说了好几个的：Unclear。mine：见 early。others：别的几件摘走的字。"""
    x = talk(text, base)
    t, ws, named = x.t, x.ws, x.mask(x.places(norm(what)))
    found, theirs = early(what, x, mine)
    if not found:
        if any(mine(*m.span()) for m in _HOW_MUCH.finditer(t) if not (named[m.start()] and named[m.end() - 1])):
            raise Unclear("没说提前多久")
        return said, None, theirs
    if len(found) > 1:
        raise Unclear("说了好几个提前多久")
    a, b, got = found[0]
    s = norm(said)
    left = s.replace(t[a:b], "").strip(",的")
    if s in t[a:b] or not left:                               # 只摘了「提前半小时」「晚上八点」：说的那件事是这一句里另外的那个时刻
        c, d = min((c for c, _, n in x.parts if n == x.parts[x.part(a)][2])), max((d for _, d, n in x.parts if n == x.parts[x.part(a)][2]))
        runs, k, gone = [], 0, x.mask([*x.taken([o for o in others if norm(o) not in s]), *theirs])
        idx = [i for i in x.inside(c, d) if ws[i].kind in "DSPCNLIAZBX" and not (a <= ws[i].a < b) and not named[ws[i].a] and not gone[ws[i].a]]
        while k < len(idx):
            i, j = _stretch(ws, [idx[k]], lambda n: not (a <= ws[n].a < b) and not gone[ws[n].a])
            runs.append(text_of(ws[i:j + 1]))
            k = next((n for n in range(k, len(idx)) if idx[n] > j), len(idx))
        if len(runs) != 1:
            raise Unclear(f"没说清「{t[a:b]}」是比哪个时候")
        left = runs[0]
    return left, got, [(a, b), *theirs]
