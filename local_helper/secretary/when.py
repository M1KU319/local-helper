"""时间的说法 → 具体时刻。模型只把“说时间的那几个字”原样摘出来，换算全在这里（docs/秘书后台.md「主动」）。

原话先拆成词（phrase.py），每个字都要有着落：认得的词、或者有没有都一样的字（「的」「提醒我」）。有一个字没着落（「睡觉前」
「有空的时候」），或者几个词凑在一起说不通：没说清（due 是 None，how.why 说出是哪几个字），不拿剩下的一半去算。
在消息的时区里、按消息到达的时刻算：
  · 说了几点的照说的。没说上午下午的 1 到 5 点当下午；话里或者要提醒的事里有「起床」「早班」「看球」这类的，当凌晨（phrase.DAWN）。
    两样都写进 how.rule，回答里把钟点说全（assumed）。6 到 11 点照说的算，没说哪天、说的是今天，又已经过了的，挪到晚上。
  · 只说了时段的取这个时段的常用钟点：早上 8 点、上午 9 点、中午 12 点、下午 15 点、晚上 20 点（phrase.PARTS）；只说了哪天的取上午 9 点。
    有管着这几样的习惯（rules.py）：照习惯的钟点，how 里记下是哪一条（只记编号，不抄那一句：提醒不跟着习惯删）。习惯可以只管哪几天、哪一类事：先定哪一天，
    再看那天照哪一条（rules.Ways）；也管这一样、没照的几条和为什么记在 how.lost，这件事是不是哪一条说的那一类记在 how.fits（摘它的时候本机模型看的），以后改它还照这个。
  · 一个日子带几个钟点、几个日子带一个钟点（「周一和周三上午9点」）：各是一个时刻。
  · 多久以后（「3小时20分钟后」「两天三小时后」）：一段一段加，天、周、月按日历，小时、分钟按实际过去的时间（夏令时那天也对）。
    约数（「三四天后」）取小的，写进 how.rule。
  · 光说周几的，这一个过了就是下一个。几月几号、几号、节日没说哪一年、哪个月的：今年（这个月）的已经过了，刚过去的问他，离得远的
    才算明年（下个月）的（phrase._yearly、_monthly）。说了哪天又过了的、说的是过去的：没说清。一段日子（下周、下个月）没说哪天：没说清。
  · 说了提前多久的（「8点的会，提前半小时提醒我」「前一天晚上八点提醒我」，phrase.ahead）：那件事的时刻减去它（_ahead），how 里记下
    ahead、event。这时候截止不再另外提前。

截止（_deadline）：说的这个时间是要在它以前办完的事，提醒定在截止以前。认法：后面有「前」「之前」「之内」「截止」「为止」，前面有
「最晚」（phrase.Moment.late，how.deadline_by 记下是哪个字），或者摘提醒的模型说它是截止（deadline_by 是 model）。
  · 带钟点：提前 1 小时；离截止不到 2 小时，定在现在和截止的正中间。
  · 只说了时段（「今晚前」「最晚明天中午」）：截止取这个时段的开始（晚上 18 点、下午 13 点、中午 12 点），再照带钟点的算。
  · 只说了哪天（「周五前」「下周三之前」）：前一天，钟点照没说几点的。前一天已经过了：没说清。
  · 一段时长（「三天之内」「48 小时内」）：截止是现在加上这段时长。不到 48 小时的照带钟点的算，48 小时以上的照只说了哪天的算。
  · 一段日子（这周、下个月、周末）：「前」取第一天，别的（「这周之内」「本月截止」）取最后一天，再照只说了哪天的算。
  · 有「截止的事提前多久」的习惯（rules.py 的 lead）：带钟点的截止减它，减完已经过了取正中间；只说了哪天的，提前的天数向上取整、
    至少 1 天。
  · 重复的截止（「每周五下午三点前」「每月 5 号前」）：每次提前这么多，提前以后到了前一天的连日子一起往前挪（「每天凌晨零点半前」
    是每天 23:30，「每月 1 号前」是每月最后一天）。

重复的提醒（repeats）：换成一条 RFC 5545 的规则，下一次用 dateutil 的 rrule 算，不自己写日历。规则用当地的钟（不带时区）：夏令时前后
「每天 8 点」还是当地 8 点；拨快的那天没有的钟点往后挪一小时，拨回的那天有两个的只响头一个。没有 29、30、31 号的月份在最后一天响，
建的时候就告诉他。每天、工作日的要说几点；说多久的（「每 3 小时」）从现在起算。几个钟点、每月几个几号的，一个一条；几天里照的习惯不一样、
钟点就不一样的（「每周三和周六」，周末另有一条），一样的几天一条。

查资料、答问题用的过去的时刻（day_time 到 fix_dates）还用 JioNLP 的 parse_time（https://github.com/dongrixinyu/JioNLP）。
"""

from __future__ import annotations

import calendar as calendar_names
import contextlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, YEARLY, rrule, rruleset, rrulestr, weekday

from . import phrase
from .phrase import Unclear, jionlp

if TYPE_CHECKING:
    from .rules import Way, Ways


class _QuietJioNLP(logging.Filter):
    """JioNLP 认不出重复的说法时往根日志里写整段 traceback，里面有原话：不让它进日志。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/jionlp/" not in record.pathname


logging.getLogger().addFilter(_QuietJioNLP())

PARSER = "phrase-2"                    # 认时间的写法（phrase.py）改了就升
DAYS = phrase.DAYS
PAST = re.compile("刚才|刚刚|方才")

# 推断的跟进：模型只能从这几档里挑，具体时刻由这里算（几天后，几点）
BUCKETS = {"今晚": (0, 20), "明天上午": (1, 9), "明天晚上": (1, 20), "后天上午": (2, 9), "三天后": (3, 9), "一周后": (7, 9),
           "两周后": (14, 9), "一个月后": (30, 9)}


def day_name(t: date, now: date | None = None) -> str:
    """12 月 10 日（星期四）。给了 now、不是今年的，写出是哪一年：「2027 年 1 月 5 日（星期二）」。"""
    return (f"{t.year} 年 " if now and t.year != now.year else "") + f"{t.month} 月 {t.day} 日（星期{DAYS[t.weekday()]}）"


def day_time(t: datetime, now: date | None = None) -> str:
    """12 月 10 日（星期四）09:00。给他看的都给 now：不是今年的要写出是哪一年。"""
    return f"{day_name(t, now)}{t:%H:%M}"


ASKED = [(re.compile(a), b) for a, b in (                    # 认以前先换成 JioNLP 认得的写法
    ("昨晚上?", "昨天晚上"), ("今晚上?", "今天晚上"), ("明晚上?", "明天晚上"), ("(?<![以之])前晚上?", "前天晚上"), ("今早", "今天早上"), ("明早", "明天早上"),
    ("昨夜", "昨天半夜"), ("今夜", "今天夜里"), ("圣诞前?夜", "平安夜"),
    (r"((?:晚上|[半深午]夜|夜里|凌晨)的?)(?:十二|12|24)(?=点|:\d)", r"\g<1>0"), ("(?<![二三])十一(?=点)", "11"))]        # 「晚上 12:30」「凌晨十二点」它当中午；「九点半到十一点」当国庆
NIGHT = re.compile("晚|夜")
MIDNIGHT = re.compile("[半午]夜")
SEASON = re.compile("(?<!立)[春夏秋冬](?![节至分])")
THIS_WEEK = re.compile("(?:周|星期|礼拜)[一二三四五六日天末]")
LATE = timedelta(hours=4)          # 没说几点的「昨天晚上」算到第二天凌晨 4 点
SINCE = re.compile("[以之]后|以来|起(?![床来得])|开始|到现在|至今")
UNTIL = re.compile("[以之]?前")
OF = re.compile("的(?!时候|时|话|那)")                                             # 「三点的会」「5 号的机票」
HALF = re.compile("这?个?时候|这时|假期?|长假|期间|前后|左右|附近")                   # 「去年这个时候」「国庆假期」：只认出前半截
MORE = re.compile(r"[到至~—–-](?:\d|[零一二两三四五六七八九十月年周这]|星期|礼拜|[今明昨后]天|现在|早上|[晚中上下]午|晚上|凌晨|傍晚|半夜|[上下]个?[周月]|除夕|平安夜)")       # 「从 20 号到月底」：只认出「从 20 号」
FROM = re.compile("(?:^|[,。?!;]|直|从.{1,8}|除夕|平安夜|[月年][初中底末])[到至]$")          # 「除夕到元旦」：只认出「元旦」；「到昨天为止」不是昨天那一天
BEFORE = re.compile(r"(?:\d\s*年|\d\s*月|\d\s*[-/.]|公元)\s*$")                       # 「9999 年 12 月 31 日」「13 月 5 号」：前面那截不成日子，只认出后面的
AFTER = re.compile(r"[-/.]\d|(?<!\s)\s*+(?:\d{1,6}+\s*+(?:点|:\d)|[\d一二两三四五六七八九十]{1,6}+\s*+[号日](?!\s*+[楼线院馆店门机桌车房]))")        # 「昨天 25 点」「2026-12-32」：后面那截不成
VAGUE = re.compile(r"前[一二两三几\d]+[天周]$")                                    # 「前两天」：JioNLP 给的是别的几天
EVERY = re.compile("每[次周天个逢]|一般|通常|平时")
NUMBERED = re.compile(r"\d{1,2}[号日]|(?:\d{1,2}|[一二两三四五六七八九十]{1,3})(?:点.{0,3}|:\d\d)")     # 光是「2 号」「三点」「8 点半」
ASKS = re.compile("$|[,。.?!、:;的我你他她它咱有要去在和跟做干看忙见聊买吃写还都又呢吗]|交(?!换)|几点|什么|哪|谁|那天|当天")  # 后面是这些才是在问那时候
MEETS = re.compile("例会|组会|早会|晚会|会议|会(?![有不要去来])|.{0,3}课")
CLOCK = re.compile(r"(?:\d|[零一二两三四五六七八九十])(?:点|:\d\d)")
PART = re.compile("早|晨|上午|中午|正午|下午|午后|傍晚|晚|夜|凌晨")
IN_24 = re.compile(r"(?<!\d)(?:0\d?|1[3-9]|2\d)(?=点|:)|零点|十[三四五六七八九]点|二十[一二三四]?点")        # 「08:30」「15 点」：写的是 24 小时的
DONE = re.compile("了|过|在[干做看忙]")
DAY, HALF_DAY, SECOND = timedelta(days=1), timedelta(hours=12), timedelta(seconds=1)

RANGE = re.compile(r"^从?(.+?)(?:到|(?<![冬夏])至(?!今)|[~—–]+)(.+)")                 # 「A 到 B」
DASH = re.compile("^从?([^-]+)-([^-]+)")                                         # 「12 月 1-10 号」；「2026-12-01」有两道，不是
_NO = r"(?:\d{1,2}|[一二两三四五六七八九十]{1,3})"
DATED = re.compile(f"{_NO}[号日]")
FEAST = "|".join(sorted({*phrase.FIXED, *phrase.MOVING}, key=len, reverse=True))


def _cycle(x: str) -> timedelta | relativedelta | None:
    """x 没说全是哪一个的，隔多久就又有一个：「周三」一周，「3 号」一个月，「1 月 3 号」「圣诞节」一年，「凌晨两点」一天。
    说全了的（「上周三」「昨天」「这个月 3 号」「现在」）：None。"""
    x = x.removeprefix("从")
    if SINCE.search(x) or UNTIL.search(x):
        return None
    if THIS_WEEK.match(x):
        return 7 * DAY
    if re.match(f"{_NO}[号日]", x):
        return relativedelta(months=1)
    if re.match(rf"{_NO}月|\d{{1,2}}[-/]\d{{1,2}}(?![\d/-])|{FEAST}", x):
        return relativedelta(years=1)
    return DAY if (PART.search(x) or CLOCK.search(x)) and not re.search("天|号|日|周|星期|礼拜|月|年|节|旦", x) else None


def _read(x: str, base: datetime) -> tuple[datetime, datetime] | None:
    """一个说法（不是「A 到 B」）在 base 那时候说，是从什么时候到什么时候。JioNLP 认，补它认错的几处：周末是星期六、日两天（它只给星期日）；
    晚上、夜里的 0 到 5 点是第二天的（「昨晚一点」）；没说几点的，晚上算到第二天凌晨 4 点，半夜是那天 22 点到第二天 5 点。没有这一天的
    （「2 月 30 号」）、认不出的：None。"""
    try:
        start, end = jionlp.parse_time(x.replace("的", ""), time_base=base, strict=True)["time"]
    except (ValueError, TypeError):                 # 「31 周以前至 30/12 点」：它自己拿 '-inf' 和数比
        return None
    if "inf" in (start, end) or "-inf" in (start, end):
        return None
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if b.second == 59:
        b += SECOND
    if "周末" in x and b - a == DAY:
        a -= DAY
    if NIGHT.search(x):
        if CLOCK.search(x):
            late = DAY if a.hour <= 5 else HALF_DAY if a.hour == 17 and "夜" in x else timedelta()       # 「夜里五点」它给 17 点
            a, b = a + late, b + late
        elif MIDNIGHT.search(x):
            a = a.replace(hour=22, minute=0)
            b = a + timedelta(hours=7)
        elif b.time() == datetime.min.time():
            b += LATE
    return a, b


def _ends(x: str, base: datetime, head: str, a: datetime, b: datetime) -> datetime | None:
    """「A 到 B」到什么时候为止：A 的说法是 head，是 a 到 b；x 是 B 的说法。B 说全了是哪天的照它说的；只说周几、几号、几点的，是 A 往后最近的那一个：
    「上周三到周五」的周五是上周五，「30 号到 2 号」的 2 号是下个月的，「昨晚十点到两点」的两点是今天凌晨。两头是同一个周几、同一个号数的
    （「上周三到周三」），B 是下一个。"""
    cycle, whole = _cycle(x), b - a >= DAY
    again = b - a == DAY and any(rx.search(head) and rx.search(x) for rx in (THIS_WEEK, DATED))
    if whole and cycle == DAY:                      # 「上周到三点」：不知道是哪天的三点
        return None
    seen = b - SECOND if whole else a
    for k in (0,) if cycle is None else (-1, 0, 1) if cycle == DAY and CLOCK.search(x) else (0, 1):
        got = _read(x, base if cycle is None else seen + cycle * k)
        if got is None:                             # 那个月没有 31 号：不往后找
            return None
        end = got[0] if CLOCK.search(x) and got[1] - got[0] > timedelta(minutes=1) else got[1]        # 「到四点」是到四点整
        unsure = cycle == DAY and CLOCK.search(x) and not PART.search(x) and not IN_24.search(x)
        for e in (end, end + HALF_DAY) if unsure else (end,):
            if cycle is None or (e > b if again else e >= b if whole else e > a):
                return e
    return None


def asked_span(question: str, now: datetime, past: bool) -> tuple[datetime, datetime, str, tuple[datetime, datetime] | None] | None:
    """他问的话里说的那段时间（「昨天晚上」「上周三下午」「上个周末」「12 月 6 号」「上周一到周三」）→ 起、止、他的说法、中间不算的一段。
    话里没说、说了不止一段、只说了一段时长（「这两周」）、「上周五以前」、春夏秋冬、只认出半截（「去年这个时候」「国庆假期」「20 号到月底」）、
    说的是一样东西（「2 号楼」「三点的会」「周一的例会」）、算出来起不早于止的：None，照模型定的查。止可以在现在以后（「这周」「下周三」）。
    JioNLP 从话里找出说法，一个说法是哪段由 _read 算，「A 到 B」的止由 _ends 算。这里定没说全的（_cycle）是哪一个：问的是过去（past，定查
    什么的模型说的）取已经开始了的，问以后的取还没完的：周四问「周五我干嘛了」是上周五，问「周一有什么安排」是下周一；24 号问「28 号到 3 号我在哪」
    是上个月 28 号起。说几月几号的，今年的那天离现在 9 个月以上了，又没说「了」「过」的，算明年的。「最近三天」从那天零点算起；「上周五以后」到现在为止。
    钟点没说上午下午的（「昨天三点」）说不准是哪个：起是上午那段的开始，止是下午那段的结束，中间不算的一段是两段之间。
    now 带着他那里的时区（ZoneInfo）：起止按那一天那里的钟换算，夏天的一天冬天问也是那天的零点到零点。"""
    q = flat(question)
    for rx, to in ASKED:
        q = rx.sub(to, q)
    base = now.replace(tzinfo=None)
    found = [x for x in jionlp.ner.extract_time(q, time_base=base.replace(month=12, day=1), with_parsing=True) if x["type"] in ("time_point", "time_span")]
    if not found:                               # 只要它找出是哪几个字，是哪天由 _read 算：给它一个有 31 号的月，不然十一月里它不认「31 号」
        return None
    start, end = found[0]["offset"][0], found[-1]["offset"][1]
    if len(found) > 1 and not (len(found) == 2 and re.fullmatch("[到至~—–-]", q[found[0]["offset"][1]:found[1]["offset"][0]])):      # 「三点半到五点」它给两个
        return None
    end += q[end:].startswith("半") and q[end - 1] == "点"                # 「到十二点半」它只认出「到十二点」
    said, rest = q[start:end], q[end:]
    if UNTIL.match(rest) or OF.match(rest) or HALF.match(rest) or MORE.match(rest) or AFTER.match(rest) or BEFORE.search(q[:start]) or FROM.search(q[:start]):
        return None
    if VAGUE.search(said) or EVERY.search(q) or SEASON.search(said):
        return None
    if NUMBERED.fullmatch(said) and not ASKS.match(rest) and not SINCE.match(rest) or THIS_WEEK.match(said) and MEETS.match(rest):
        return None
    head, tail = said, ""
    if (len(found) == 2 or found[0]["type"] == "time_span") and (m := RANGE.fullmatch(said) or DASH.fullmatch(said)):
        head, tail = m[1], m[2]
        if re.search(rf"(?<![周期拜]){_NO}$", head) and (m := re.match(rf"{_NO}([月号日点])", tail)):         # 「1-10 号」「三到五点」
            head += m[1]
    tonight = re.match("今天(?:([半深午]夜|夜里)|晚上)", head)                        # 「今天半夜」问过去的、凌晨问「今晚我看了什么」：是昨天夜里的
    cycle = DAY if past and tonight and (tonight[1] or DONE.search(question)) else _cycle(head)
    unsure = CLOCK.search(said) and not PART.search(said) and not IN_24.search(said)

    def span(k: int) -> tuple[datetime, datetime] | None:
        """往后数第 k 个 cycle 的那一段。"""
        got = _read(head, base + cycle * k if k else base)
        b = got and (_ends(tail, base, head, *got) if tail else got[1])
        return (got[0], b) if b and got[0] < b else None
    if cycle == relativedelta(years=1) and past and not DONE.search(question) and (got := span(0)) and got[1] < base - timedelta(days=270):
        past = False
    today, later = datetime.combine(base, datetime.min.time()), HALF_DAY if unsure else timedelta()

    def his(a: datetime, b: datetime) -> bool:
        """问过去的，取开始了的：「周四到周六」「24 号到 26 号」从今天起、后面几天还没到的不是，是上一个。"""
        return a <= base and not (tail and a >= today and b > today + DAY) if past else b + later > base
    order = (0,) if cycle is None else (0, -1, -2) if past else (-1, 0, 1, 2) if head in phrase.MOVING and not tail else (0, 1, 2)       # 一月里说「大年三十」，它给的是明年的
    a, b = next((x for k in order if (x := span(k)) and (cycle is None or his(*x))), (None, None))
    if a is None:
        return None
    unsure = unsure and 1 <= a.hour <= 12
    if unsure and (b == base or b - a >= HALF_DAY or SINCE.search(said) or UNTIL.search(said) or SINCE.match(rest)):       # 「8 点以后」：说不准从哪个 8 点起
        return None
    if a < base and (m := SINCE.match(rest)):
        said, b = said + m[0], base
    if not tail and b == base and b - a >= DAY:         # 「最近三天」它从三天前的这个钟点算起：从那天零点算
        a = a.replace(hour=0, minute=0, second=0)
    gap = None
    if unsure:
        gap, b = (b, a + HALF_DAY), b + HALF_DAY
    a, b, *gap = (x.replace(tzinfo=now.tzinfo) for x in (a, b, *(gap or ())))
    return a, b, said, tuple(gap) or None


def days_ahead(a: datetime | None, b: datetime | None, now: datetime, most: int) -> list[date]:
    """a 到 b 里还没过完的每一天（今天也算）；没有 a、b、都过去了的、超过 most 天的：空的。夜里 5 点以前算前一天的（「今晚」到第二天 4 点，不算问了明天）。"""
    if a is None or b is None or b <= now:
        return []
    first = max(a.astimezone(now.tzinfo), now).date()
    last = max(first, (b.astimezone(now.tzinfo) - timedelta(hours=5, seconds=1)).date())
    return [first + timedelta(days=i) for i in range((last - first).days + 1)] if (last - first).days < most else []


def calendar(now: datetime) -> str:
    """上周、这周、下周的每一天是几号，写给本地模型看：它自己从「周日」算几号常差一天。"""
    monday = now - timedelta(days=now.weekday())
    return "；".join(f"{name}：" + "、".join(f"周{DAYS[i]} {monday + timedelta(days=7 * k + i):%m-%d}" for i in range(7))
                    for k, name in ((-1, "上周"), (0, "这周"), (1, "下周")))


_DATE = r"(?:(20\d\d)\s*[年-]\s*)?(?:(1[0-2]|[1-9])(\s*月\s*)(3[01]|[12]\d|[1-9])|(1[0-2]|0[1-9])-(3[01]|[012]\d))(?!\d)"
WEEKS = {"上": -1, "这": 0, "本": 0, "下": 1}
_DOW = r"([上这本下]?)((?:星期|周|礼拜))([一二三四五六日天])(?![一二三四五六日天0-9])"
# 「不是周一，是 12 月 4 日」说的是两天；日期后面自己写着星期几的，照它自己的改。
# 日期在前：「12 月 8 日（星期二）」「2026-12-08 周二」「12-08（昨天，周二）」「12 月 16 日（下周三）」；星期几在前：「周二（12 月 8 日）」「周二，也就是 12 月 8 日」
DATE_DOW = re.compile(r"(?<!\d)" + _DATE + r"(\s*+[日号]?+\s*+[（(，,]?+\s*+(?:(?:今|昨|前|明|后)天[，,、]?+\s*+)?+)" + _DOW)
DOW_DATE = re.compile(r"(?<!不是)(?<!不在)(?<!不是在)(?<![上这本下])" + _DOW + r"(?:\s*[（(]\s*|[，,]?\s*(?:也就是|就是|即)\s*|\s*是\s*)" + _DATE
                      + r"(?!\s*+[日号]?+\s*+[（(，,]?+\s*+(?:[今昨前明后]天[，,、]?+\s*+)?+(?:星期|周|礼拜))")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


SAID_DOW = re.compile(r"(?<![上下这本每逢个（(\d日])(?<!\d )(?<![周期拜][一二三四五六日天][到至])" + _DOW + r"(?!\s*+[）)]|\s*+[（(]?+\s*+\d{1,2}(?:-\d|\s*+月))")
ENGLISH_DOW = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SAID_ENGLISH = re.compile(rf"(?<!last )(?<!next )(?<!every )(?<![a-z])({'|'.join(ENGLISH_DOW)})(?![a-z]|,?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{'|'.join(MONTHS)})|(?:{'|'.join(MONTHS)})))", re.I)


def _weekdays(text: str, day: date) -> dict[str, date]:
    monday, out = day - timedelta(days=day.weekday()), {}
    for m in SAID_DOW.finditer(text):
        want = monday + timedelta(days=7 * WEEKS.get(m[1], 0) + DAYS.index(m[3].replace("天", "日")))
        if m[1] or want > day:
            out[m[0]] = want
    for m in SAID_ENGLISH.finditer(text):
        want = monday + timedelta(days=ENGLISH_DOW.index(m[1].lower()))
        if want > day:
            out[m[0]] = want
    return out


def said_weekdays(text: str, day: date) -> str:
    """day 那天的记录里说到的「周五」「下周二」「Friday」是几号，写成一句注：「周五是 12-04、下周二是 12-08」；没有就是空的。
    光说周几的，只注那一周里还没到的（周三说的周五）；已经过了的（周三说的周一）说不准是哪一周，不注。旁边写着日期的不注。"""
    return "、".join(f"{k}是 {v:%m-%d}" for k, v in _weekdays(text, day).items())


_MONTH = "|".join(f"{m[:3]}(?:{m[3:]})?" if len(m) > 3 else m for m in calendar_names.month_name[1:]).replace("Sep(?:tember)?", "Sept?(?:ember)?")
_D = r"(3[01]|[12]\d|0?[1-9])"
# 汉字写的几号、几月几号，先换成数字再认（_digits）
_HAN = "(?:三十一?|二?十[一二三四五六七八九]?|[一二三四五六七八九])"
_HAN_DAY = re.compile(rf"(?<![一二两三四五六七八九十百千零〇])(十[一二]?|[一二三四五六七八九])(?=\s*月\s*(?:{_HAN}|\d{{1,2}})\s*[号日])|(?<=月)\s*({_HAN})(?=\s*[号日])|(?<![\d一二两三四五六七八九十百千万零〇第.点])({_HAN})(?=\s*号)")
# 「14 号」后面是这些的，是第几号的东西；「29 号机场接人」「30 号门诊」是日子
_THING = r"\d|[楼院馆内厅]|线(?!上|下)|店(?!庆)|门(?!诊)|机(?!场|票)|桌(?!游)|车(?!票|检|险)|房(?!东|租|贷)|路(?!上)|街(?!上)|位(?!于)|元(?!旦)|会议室|教室|选手|电池|游|窗口|技师|球衣|文件|公交|台风(?![天登要来会过到])"
_PLACE = "[第路街巷弄道栋楼座]"
_ALONE = rf"(?<![\d月./–—~～-])(?<!\d[:：])(?<![月–—~～-]\s)(?<!{_PLACE})(?<!{_PLACE}[\s（(])"             # 「14 号」前面不是这些：是单独说的一天。「老宋：14 号来搬」「面试（30 号）」都是
# 写着的日子：（正则，年、月、日、一段里先写的那一天各是第几组；没有的是 0）
_NAMED = [(re.compile(rx, re.I), at) for rx, at in (
    (rf"{_ALONE}{_D}\s*[号日]\s*(?:[–—~～-]|至|到)\s*(1[0-2]|0?[1-9])\s*月\s*{_D}(?!\d)(?:\s*+[号日])?+", (0, 2, 3, 1)),
    (rf"(?:(20\d\d)\s*+年\s*+)?(?<!\d)(1[0-2]|0?[1-9])\s*+月\s*+(?:{_D}\s*+[日号]?+\s*+(?:[（(][^）)]{{0,4}}[）)])?+\s*+(?:[–—~～-]|至|到)\s*+)?{_D}(?!\d|\s*+月)(?:\s*+[号日])?+", (1, 2, 4, 3)),
    (rf"(?<!\d)(20\d\d)(?:-(?=\d\d-)|/)(1[0-2]|0?[1-9])[-/]{_D}(?!\d)", (1, 2, 3, 0)),
    (rf"(?<![\d/]){_D}/(1[0-2]|0?[1-9])/(20\d\d)(?!\d)", (3, 2, 1, 0)),
    (rf"(?<![\d:.£$])(?:{_D}(?:st|nd|rd|th)?\s*(?:[–—-]|to)\s*)?{_D}(?:st|nd|rd|th)?[ -](?:of )?({_MONTH})(?![a-z])\.?(?:,? (20\d\d))?", (4, 3, 2, 1)),
    (rf"(?<![a-z])({_MONTH})\.?[ -](?:{_D}(?:st|nd|rd|th)?\s*[–—-]\s*)?{_D}(?:st|nd|rd|th)?(?!\d|:\d)(?:,? (20\d\d))?", (4, 1, 3, 2)),
    (rf"(?<![\d/.£$€¥第a-z])(?<![a-z]-)(?!24/7(?!\d)){_D}/(1[0-2]|0?[1-9])(?![\d/%]|\.\d|\s*(?:[页步张集分人]|小时|pages?|[cm]m))", (0, 2, 1, 0)),
    (rf"(?<![\d/.£$€¥第a-z])(?<![a-z]-)(1[0-2]|0?[1-9])/{_D}(?![\d/%]|\.\d|\s*(?:[页步张集分人]|小时|pages?|[cm]m))", (0, 1, 2, 0)),
    (rf"{_ALONE}{_D}\s*(?:[号日]\s*(?:[–—~～-]|至|到)|(?:至|到)(?=\s*\d+\s*号))\s*{_D}\s*[号日](?!{_THING})", (0, 0, 2, 1)),
    (rf"{_ALONE}{_D}\s*[号日](?!{_THING}|\s*(?:[–—~～-]|至|到)\s*\d{{1,2}}(?!\d|\s*月))", (0, 0, 1, 0)),
    (rf"(?<![\d.:]){_D}(?:st|nd|rd|th)(?![a-z])(?! (?:of )?(?:{_MONTH})| (?:floor|century|place|birthday|anniversary))", (0, 0, 1, 0)))]
_SLASH = re.compile(r"^(\d+)/(\d+)")                                     # 「5/1」说不准哪个是月：两个数里有一个大于 12 的才认
# 「14 号」前面是这些的不是日子。「3 号楼到 14 号」「走到 14 号」：到的是一个地方；「文三路 14 号到 20 号」：前面那个没认成日子的，后面的也不是；
# 「门牌 26 号」「我住 26 号」「我排在 26 号」。「手术排在 26 号」「我是 26 号飞」是日子，「我是 26 号，他是 27 号」不是（_THAT_IS、_ENDS_HERE）
_NOT_A_DAY = re.compile(r"(?:[楼线院馆店门站路街巷弄道栋座号日\d]\s*[到至]|[走跑坐骑送寄爬]到|(?:门牌|座位|工号)号?(?:\s*+[是：:])?+|(?<!入)住|[我你他她]排在)\s*$")
_THAT_IS, _ENDS_HERE = re.compile(r"[我你他她]是\s*$"), re.compile(r"\s{0,3}(?:[，,。.；;、！!？?\n]|$)")
# 节日（phrase.py 的两张表；JioNLP 不认「清明节」，认「清明」）。后面是这些的不是说那一天：「圣诞树到了」「春节快乐」；「周五一起」里没有五一
_FEASTS = "|".join(sorted({*phrase.FIXED, *phrase.MOVING} - {"清明节"}, key=len, reverse=True))
FEAST_SAID = re.compile(rf"(?:(20\d\d)\s*年\s*的?|([去今明])年的?)?(?<![周期拜第\d一二三四五六七八九十])({_FEASTS})(?![个起次共定直下般样些]|快乐|树|老人|帽|歌|卡|礼|袜|装饰|市场|市集|季|月饼|粽|上河图|路|街|大道|广场)")
WEEKEND = re.compile("(?<![上下这本每逢个])(?:([上这本下])个?)?(?:周|星期|礼拜)末(?!愉快|快乐)")
_AWAY = {"大后天": 3, "后天": 2, "明天": 1, "明日": 1, "明早": 1, "明晚": 1, "tomorrow": 1}
AWAY = re.compile("(?<!大)后天|" + "|".join(k for k in _AWAY if k != "后天"), re.I)


def _on(y: int, mo: int, d: int) -> date | None:
    with contextlib.suppress(ValueError):
        return date(y, mo, d)
    return None


def _digits(text: str) -> tuple[str, list[int]]:
    """（汉字写的几月、几号换成数字的 text，它的每个字是 text 的第几个字来的）。"""
    out, at, end = [], [], 0
    for m in _HAN_DAY.finditer(text):
        i = m.lastindex
        n = str(phrase.number(m[i]))
        out += [text[end:m.start(i)], n]
        at += [*range(end, m.start(i)), *[m.start(i)] * len(n)]
        end = m.end(i)
    return "".join([*out, text[end:]]), [*at, *range(end, len(text) + 1)]


@cache
def _feast(name: str, year: int) -> date | None:
    """这个节日在 year 年是哪天（除夕、腊八节可能落在第二年年初）。"""
    if name in phrase.FIXED:
        return date(year, *phrase.FIXED[name])
    if name == "复活节":
        return phrase.easter(year)
    got = _read(f"{year}年{name}", datetime(year, 1, 1))
    return got and got[0].date()


def named_days(text: str, day: date, spoken: bool = False) -> list[tuple[str, date]]:
    """day 那天的记录里说到了哪几天：[（原文的写法, 哪一天）]。认「12 月 14 日」「14 号」「二十九号」「一月五号」「Mon 14 Dec」「the 14th」「2026-12-14」「14/12/2026」「30/12」，
    一段的（「23–26 Dec」「26 Dec – 28 Dec」「23 号到 31 号」）每一天都算；节日（「圣诞节那天」）；「下周末」（两天）和 said_weekdays 认的「下周三」「Friday」；
    spoken（聊天、口述，时间就是说的那一刻）：「明天」「后天」也算。没写年的取离 day 最近的那一年；只写了几号的取 day 以后（含当天）最早的那一个，一段的看它的最后一天。"""
    got, used, (plain, where) = [], set(), _digits(text)
    for rx, (y, mo, d, first) in _NAMED:
        for m in rx.finditer(plain):
            if not used.isdisjoint(range(*m.span())) or (s := _SLASH.fullmatch(m[0])) and max(map(int, s.groups())) <= 12:
                continue
            n, a = int(m[d]), int(m[first] or 0) if first else 0
            if not mo:
                before = plain[max(0, m.start() - 9):m.start()]
                if _NOT_A_DAY.search(before) or _THAT_IS.search(before) and _ENDS_HERE.match(plain, m.end()):
                    continue
                months = [day + relativedelta(day=1, months=k) for k in range(3)]
                on = next((x for q in months if (x := _on(q.year, q.month, n)) and x >= day), None)
            else:
                k = int(m[mo]) if m[mo].isdigit() else [x.lower() for x in MONTHS].index(m[mo][:3].lower()) + 1
                on = min((x for q in ([int(m[y])] if y and m[y] else (day.year - 1, day.year, day.year + 1)) if (x := _on(q, k, n))),
                         key=lambda x: abs(x - day), default=None)
                if a > n and m.start(mo) < m.start(first):           # 「12 月 28 日到 2 日」：到下个月
                    on = on and on + relativedelta(months=1)
                elif a > n and not re.search("[号日]", m[0]):         # 「5-3 Dec」：前一个数是什么认不出，只认后面那天。「23 号到 1 月 2 号」是从上个月起的
                    a = 0
            if on:
                used.update(range(*m.span()))
                since = next((x for q in (0, 1) if (x := _on((p := on - relativedelta(months=q)).year, p.month, a)) and x <= on), on) if a else on
                got += [(m.start(), m.end(), text[where[m.start()]:where[m.end()]].strip(), on - timedelta(days=i)) for i in range((on - since).days + 1)]
    got.sort(key=lambda x: x[:2])
    out = [(said, on) for _, _, said, on in got]
    for (_, end, said, a), (start, _, _, b) in zip(got, got[1:]):
        if 1 < (b - a).days <= 31 and re.fullmatch(r"(?<!\s)\s*+[日号]?+\s*+(?:[（(][^）)]{0,4}[）)])?+\s*+(?:[–—~～-]|至|到|to)\s*+(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*+\s*+)?+", plain[end:start], re.I):
            out += [(said, a + timedelta(days=i)) for i in range(1, (b - a).days)]
    for m in FEAST_SAID.finditer(text):
        y = int(m[1]) if m[1] else day.year + "去今明".index(m[2]) - 1 if m[2] else None
        some = [x for k in range(-2, 2) if (x := _feast(m[3], (y or day.year) + k)) and (y is None or k == 0 or x.year == y)]       # 「今年除夕」：12 月、1 月说的是同一天
        out += [(m[0], x) for x in sorted(some, key=lambda x: abs(x - day))[:1]]
    for m in WEEKEND.finditer(text):
        sat = day + timedelta(days=5 - day.weekday() + 7 * WEEKS.get(m[1], 0))
        out += [(m[0], x) for x in (sat, sat + timedelta(days=1)) if m[1] or x >= day]
    out += _weekdays(text, day).items()
    return out + [(m[0], day + timedelta(days=_AWAY[m[0].lower()])) for m in AWAY.finditer(text) if spoken]


def day_words(d: date) -> tuple[list[str], list[str]]:
    """全文检索里找说到 d 那天的记录用的词：（写着日子的，「周三」「Wednesday」「明天」这种要看是哪天说的）。搜到的再用 named_days 核。"""
    nth = {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10 if d.day not in (11, 12, 13) else 0, "th")
    en = [x for k in dict.fromkeys((str(d.day), f"{d.day:02}")) for mon in dict.fromkeys((f"{d:%b}", f"{d:%B}")) for x in (f"{k}-{mon}", f"{mon}-{k}")]
    han = [("" if n < 10 else "十" if n < 20 else f"{'一二三'[n // 10 - 1]}十") + ("一二三四五六七八九"[n % 10 - 1] if n % 10 else "") for n in (d.month, d.day)]
    short = [f"{a}/{b}" for m in dict.fromkeys((str(d.month), f"{d.month:02}")) for a, b in ((d.day, m), (m, d.day))] if d.day > 12 else []
    return ([*dict.fromkeys(f"{mo}月{x}" for mo in (str(d.month), f"{d.month:02}") for x in (str(d.day), f"{d.day:02}")), f"{d.day}号", f"{d.day}日", f"{d.day}{nth}", *en,
             f"{d:%Y-%m-%d}", f"{d.year}/{d.month}/{d.day}", f"{d:%d/%m/%Y}", f"{d.day}/{d.month}/{d.year}", f"{han[0]}月{han[1]}", f"{han[1]}号", *short,
             *(x for x in _FEASTS.split("|") if d in (_feast(x, d.year - 1), _feast(x, d.year))), *(a + b for a in "号日" for b in "到至")],              # 「23 号到 31 号」：中间那几天没写出来
            [*(["周末", "星期末", "礼拜末"] if d.weekday() > 4 else []), *(f"{w}{DAYS[d.weekday()]}" for w in ("周", "星期", "礼拜")), *(["周天", "星期天", "礼拜天"] if d.weekday() == 6 else []), ENGLISH_DOW[d.weekday()], *_AWAY])


def fix_dates(text: str, now: datetime, source: str) -> str:
    """回答里日期和星期几对不上的（「12 月 8 日（星期三）」「周日（12 月 14 日）」「12 月 16 日（下周二）」），照日历改对。哪个是对的看
    source（给模型看的资料）：日期是资料里原样写着的，改星期几；日期是它从资料里的「周日」算出来的，改日期（说了上周、下周的取那一周的，
    没说的取离它最近的那个星期几）。资料里日期旁边就写着星期几的不算数：程序写的，照抄错不了。日子正是那个星期几、资料里也有，说成了别的一周的
    （12 月 24 日说「这周三（12 月 16 日）」）：改哪一周；资料里注着「下周二是几号」的照注的改日期。没写年的取离现在最近的那一年；
    资料里有另一年的那天、正是这个星期几的，说的是那一年，不改。照资料里原样抄的（引的话里本来就写错了的）不改。
    「下周二」是资料里那天说的、后面注着是几号的（said_weekdays），不从今天算。"""
    base = now.replace(tzinfo=None)
    monday = datetime(base.year, base.month, base.day) - timedelta(days=base.weekday())
    loose, copied = DATE_DOW.sub(" ", source), flat(source)

    def days(year: str | None, mo: str, d: str) -> list[datetime]:
        """是哪一天：没写年的，去年、今年、明年的都算，离现在最近的在最前。"""
        out = []
        for y in [int(year)] if year else (base.year - 1, base.year, base.year + 1):
            with contextlib.suppress(ValueError):
                out.append(datetime(y, int(mo), int(d)))
        return sorted(out, key=lambda x: abs(x - base))

    def written(t: datetime, where: str = loose) -> bool:
        m = MONTHS[t.month - 1]
        return bool(re.search(rf"(?<!\d)(?:{t.month}\s*+月\s*+{t.day}(?!\d)|{t:%m-%d}(?!\d)|0?{t.day}(?:\s*+(?:st|nd|rd|th))?\s++{m}|{m}[a-z]{{0,9}}\s++0?{t.day}(?!\d))",
                              where, re.I))

    def right(m: re.Match, date_first: bool) -> str:
        g = m.groups()
        (year, mo, gap, d, mo2, d2), (which, name, w) = (g[:6], g[7:]) if date_first else (g[3:], g[:3])
        some, want = days(year, mo or mo2, d or d2), DAYS.index(w.replace("天", "日"))
        if not some or flat(m[0]) in copied or any(x.weekday() == want and f"{x:%Y-%m-%d}" in source for x in some):
            return m[0]
        t = some[0]
        if t.weekday() == want and (not which or (t - monday).days // 7 == WEEKS[which] or f"{which}{name}{w}是 {t:%m-%d}" in source):
            return m[0]
        that = monday + timedelta(days=7 * WEEKS[which] + want) if which else t + timedelta(days=(want - t.weekday() + 3) % 7 - 3)
        if t.weekday() == want and written(t, source):         # 星期几没错，错的是哪一周；资料里注着那天是几号的，错的是日期
            keep = f"是 {that:%m-%d}" not in source
        else:
            keep = date_first and (written(t) or not re.search(f"(?:星期|周|礼拜){w}", loose))
        if keep:
            week = {-1: "上", 0: "这", 1: "下"}.get((t - monday).days // 7, "") if which else ""
            old, new = which + name + w, week + name + DAYS[t.weekday()]
            return m[0][:-len(old)] + new if date_first else new + m[0][len(old):]
        t = that
        old, new = (f"{mo}{gap}{d}", f"{t.month}{gap}{t.day}") if mo else (f"{mo2}-{d2}", f"{t:%m-%d}")
        return m[0].replace(old, new, 1)
    return DOW_DATE.sub(lambda m: right(m, False), DATE_DOW.sub(lambda m: right(m, True), text))


def local_zone() -> str:
    """这台 Mac 的时区名（/etc/localtime 指向的 zoneinfo 文件）。"""
    return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]


def flat(s: str) -> str:
    """NFKC、去掉空白：比原话之前都先这样。"""
    return phrase.flat(s)


@dataclass
class When:
    due: datetime | None                     # 带时区；None：没说清。重复的：第一次
    how: dict = field(default_factory=dict)  # 怎么算的：规范以后的写法、用了哪条规则；没说清时 why
    repeat: dict | None = None               # 重复的：{"text": 显示用的一句, "rule": RRULE, "until_ms": 截止或 null}


class Rule(str):
    """怎么算的（how.rule），给人看的一句。filled：他没说、补上去的几样（what：哪一样，见 decisions.DEFAULTED、CUT；hm：当时定在几点；part：哪个时段；habit：照的哪一条习惯；
    by：提前多久），补的那一处写下，接起来还在，后面又往前挪了也不变。为什么这样定、怎样会变只看它，不去认这一句里的字。"""

    filled: tuple[dict, ...]

    def __new__(cls, text: str, *filled: dict) -> Rule:
        self = super().__new__(cls, text)
        self.filled = filled
        return self

    def __add__(self, more: str) -> Rule:
        return Rule(str(self) + str(more), *self.filled, *(more.filled if isinstance(more, Rule) else ()))

    def __radd__(self, first: str) -> Rule:
        return Rule(first + str(self), *self.filled)


NOTED = {phrase.AFTERNOON: "afternoon", phrase.EARLY: "dawn"}       # 没说上午下午的，当成了哪一半


def _halved(at: phrase.At) -> str:
    return Rule(f"；{at.note}", {"what": NOTED[at.note]}) if at.note else ""


def _told(rule: str) -> dict:
    """how 里的两项：给人看的一句，和补了哪几样。"""
    return {"rule": str(rule), "filled": [*(Rule("") + rule).filled]}


def put(t: datetime, now: datetime) -> datetime | None:
    """当地的钟（不带时区）→ 真正的时刻，要晚于 now（比的是实际的先后）；没有比 now 晚的：None。拨回一小时的那天，1 点半有两个：
    取还没到的那个；拨快一小时的那天没有 1 点半：是 2 点半。"""
    for fold in (0, 1):
        at = t.replace(tzinfo=now.tzinfo, fold=fold).timestamp()
        if at > int(now.timestamp()):
            return datetime.fromtimestamp(at, now.tzinfo)
    return None


def _habit(how: dict, way: Way | None, key: str = "habit") -> None:
    """照了哪条习惯、哪几条也管这一样却没照（rules.Way）：只记编号和为什么，不抄那一句。"""
    if way and way.habit:
        how[key] = {"id": way.habit["id"], **({"doubt": way.doubt} if way.doubt else {})}
    if way and way.lost:
        how["lost"] = [*how.get("lost", []), *({"id": e["id"], "why": why} for e, why in way.lost)]
    if way and way.open:
        how["open"] = [*how.get("open", []), *way.open]


def _ask(clocks: Ways | None, kind: str, day: date | frozenset[int]) -> Way | None:
    return clocks(kind, day) if clocks else None


def _looked(clocks: Ways | None) -> dict:
    """这件事是不是哪几条习惯说的那一类，看过的记进 how。"""
    return {"fits": clocks.fits} if clocks and clocks.fits else {}


def _clock(m: phrase.Moment, now: datetime, clocks: Ways | None, dawn: bool, day: date | frozenset[int], start: bool = False, up: bool = False
           ) -> tuple[phrase.At, str, Way | None]:
    """一天里的什么时候：说了几点的照说的（dawn、up 见 phrase.clock）；只说了时段的取这个时段的常用钟点（start：取这个时段的开始，截止用），没说几点的取上午 9 点，
    都先看那天（day；重复的是星期几的那几天）有没有管着它的习惯。返回时刻、用的规则、照的习惯。"""
    if m.clock:
        at = phrase.clock(list(m.parts), m.clock, dawn, now, up)
        return at, Rule("取开始的时刻") + _halved(at) + (Rule("；说的是一段时间：取开始", {"what": "range"}) if m.ranged else ""), None
    if m.parts:
        if m.parts[0] not in phrase.PARTS:
            raise Unclear(f"只说了「{m.parts[0]}」，没说几点")
        hour, first, _, key = phrase.PARTS[m.parts[0]]
        if start:
            return phrase.At(timedelta(hours=first)), "只说了时段", None
        way = key and _ask(clocks, key, day)
        if way and way.habit:
            at = way.habit["rule"]["at"]
            return phrase.At(timedelta(hours=int(at[:2]), minutes=int(at[3:]))), Rule(f"只说了时段：按你的习惯取 {at}", {"what": "part", "part": key, "hm": at, "habit": way.habit["id"]}), way
        return phrase.At(timedelta(hours=hour)), Rule("只说了时段：取这个时段的常用钟点", {"what": "part", "part": key, "hm": f"{hour:02d}:00"}), way or None
    if (way := _ask(clocks, "time", day)) and way.habit:
        at = way.habit["rule"]["at"]
        return phrase.At(timedelta(hours=int(at[:2]), minutes=int(at[3:]))), Rule(f"只说了哪天：按你的习惯取 {at}", {"what": "time", "hm": at, "habit": way.habit["id"]}), way
    return phrase.At(timedelta(hours=9)), Rule("只说了哪天：取上午 9 点", {"what": "time", "hm": "09:00"}), way


def _pick(m: phrase.Moment, clock: Callable[[date], tuple[phrase.At, str, Way | None]], now: datetime) -> tuple[datetime, str, Way | None]:
    """哪一天的这个时刻 → 真正的时刻、怎么定的、照的习惯。clock：那一天的什么时候（_clock）。没说哪天的取最近的一个；说了哪天又已经过了的：没说清（「今天六点」
    早上的过了，就是晚上的）；光说周几、几号的，这一个过了就是下一个。"""
    day, due, note = _day(m, clock, now)
    _, rule, way = clock(day)
    return due, rule + ("；" if rule and note else "") + note, way


def _day(m: phrase.Moment, clock: Callable[[date], tuple], now: datetime) -> tuple[date, datetime, str]:
    """（哪一天，那天的真正的时刻，补一句怎么取的）。"""
    today, midnight, half = now.date(), time(), timedelta(hours=12)

    def on(d: date, more: timedelta = timedelta()) -> datetime | None:
        return put(datetime.combine(d, midnight) + clock(d)[0].off + more, now)
    day = m.days[0] if m.days else None
    at = clock(day.options[0] if day and day.options else today)[0]
    if not m.days:
        if m.clock and m.clock.half == "now":
            raise Unclear("没说是哪天的这个时候")
        before = [today - timedelta(days=1)] if at.off >= timedelta(days=1) else []      # 过了半夜说「半夜 2 点」：就是今天凌晨
        for d in (*before, today):
            if t := on(d):
                return d, t, ""
        if at.noon:
            raise Unclear("没说清是中午 12 点还是半夜 12 点")
        if m.parts and not m.clock and now.hour < phrase.PARTS[m.parts[0]][2]:
            raise Unclear(f"现在就是{m.parts[0]}，没说几点")
        if at.evening and (t := on(today, half)):
            return today, t, Rule(phrase.TO_NIGHT, {"what": "to_night", "hm": f"{t:%H:%M}"})
        return (d := today + timedelta(days=1)), on(d), Rule("已经过了，按偏向未来再算：明天的", {"what": "next"})
    if at.off >= timedelta(days=1) and day.options and (
            at.deep and day.options[0] != today or day.options[0] == today and now.hour < 5):
        raise Unclear(f"「{m.said}」没说清是哪天的凌晨")
    for i, d in enumerate(day.options):
        if t := on(d):
            return d, t, Rule("已经过了，按偏向未来再算：下一个", {"what": "next"}) if i else ""
        if at.evening and not day.bare and d == today and (t := on(d, half)):       # 「今天六点」：今天只剩晚上的那个
            return d, t, Rule(phrase.TO_NIGHT, {"what": "to_night", "hm": f"{t:%H:%M}"})
        if day.bare and at.evening and d == today and on(d, half):
            raise Unclear("上午的已经过了，没说清是今天晚上还是下一个")
    raise Unclear(day.bad or "说的时刻已经过了")


def _later(m: phrase.Moment, now: datetime) -> datetime:
    """「3小时20分钟后」「两天三小时后」→ 时刻：天、周、月按日历加（钟点不变），小时、分钟按实际过去的时间加。"""
    t = now.replace(microsecond=0)
    if m.length.dated:
        t = (t.replace(tzinfo=None) + m.length.calendar()).replace(tzinfo=now.tzinfo)
    return datetime.fromtimestamp(t.timestamp() + m.length.seconds, now.tzinfo)


def _dated(m: phrase.Moment, now: datetime) -> phrase.Moment:
    """「三天后」「三天后下午3点」→ 换成那一天。"""
    day = (now.replace(tzinfo=None) + m.length.calendar()).date()
    return phrase.Moment([phrase.Day((day,))], parts=m.parts, clock=m.clock, ranged=m.ranged, late=m.late, said=m.said)


def _guessed(m: phrase.Moment) -> str:
    """多久是约数、按多少天算的：写进规则。"""
    return (Rule("；约数：取小的那个", {"what": "about"}) if m.length and m.length.about else "") + (
        Rule("；半个月按 15 天", {"what": "half_month"}) if m.length and m.length.half_month else "")


def _at(m: phrase.Moment, now: datetime, clocks: Ways | None, dawn: bool, up: bool = False) -> tuple[datetime, str, Way | None]:
    """一次性的、不是截止的一个时刻 → 时刻、规则、照的习惯。"""
    if m.within:
        raise Unclear(f"「{m.said}」是一段时间，没说是哪个时候")
    if m.span:
        raise Unclear(f"「{m.said}」是一段日子，没说是哪天")
    extra = _guessed(m)
    if m.length:
        if m.length.dated and not m.since:
            raise Unclear(f"「{m.said}」是一段时间，没说从什么时候算")
        if m.length.seconds:
            return _later(m, now), ("取开始的时刻" if m.since else "一段时长：从现在起算") + extra, None
        m = _dated(m, now)
    due, rule, way = _pick(m, lambda d: _clock(m, now, clocks, dawn, d, up=up), now)
    return due, rule + extra, way


def lasting(x: phrase.Length) -> str:
    """1 天、3 小时、30 分钟、1 小时 30 分钟。"""
    h, rest = divmod(x.seconds, 3600)
    return " ".join(f"{n} {unit}" for n, unit in ((x.years, "年"), (x.months, "个月"), (x.days, "天"), (h, "小时"), (rest // 60, "分钟"), (rest % 60, "秒")) if n)


def _ahead(m: phrase.Moment, lead: phrase.Ahead, now: datetime, clocks: Ways | None, dawn: bool, up: bool, how: dict) -> When:
    """说了提前多久的一次：先算那件事是什么时候（「8点的会」「周五前交」说的都是那一刻），再往前减。天、周按日历减，小时、分钟按实际
    过去的时间减；说了那天几点的（「前一天晚上八点」）是那个钟点。减完已经过了：没说清，不挪到别的时候。"""
    m = replace(m, late="", within=False)
    timed = bool(m.clock or m.length and m.length.seconds)
    if lead.length.seconds and not timed:
        raise Unclear(f"「{m.said}」没说是几点，不知道「{lead.said}」是什么时候")
    if m.span or m.length and not m.since:
        raise Unclear(f"「{m.said}」没说是哪一天，不知道「{lead.said}」是什么时候")
    if timed:
        event, rule, _ = _at(m, now, clocks, dawn, up)
        how["event"] = event.replace(tzinfo=None).isoformat()
    else:                                             # 只说了哪天：那天还没过完就算
        event, rule, _ = _pick(_dated(m, now) if m.length else m, lambda _: (phrase.At(timedelta(hours=23, minutes=59)), "只说了哪天", None), now)
        how["event"] = event.date().isoformat()
    day, way = event.replace(tzinfo=None) - lead.length.calendar(), None
    if lead.clock:
        at = phrase.clock(list(lead.parts), lead.clock, dawn, now)
        day, rule = datetime.combine(day.date(), time()) + at.off, rule + _halved(at)
    elif not timed:
        at, more, way = _clock(phrase.Moment([]), now, clocks, dawn, day.date())
        day, rule = datetime.combine(day.date(), time()) + at.off, rule + "；" + more
    due = put(day, now)
    if due is not None and lead.length.seconds:
        t = due.timestamp() - lead.length.seconds
        due = datetime.fromtimestamp(t, now.tzinfo) if t > int(now.timestamp()) else None
    if due is None:
        raise Unclear(f"「{lead.said}」已经过了")
    how |= {"ahead": lead.said, "ahead_by": lasting(lead.length), **_told(rule + f"；按他说的提前 {lasting(lead.length)}")}
    _habit(how, way)
    return When(due, how)


def _deadline(m: phrase.Moment, by: str, now: datetime, clocks: Ways | None, dawn: bool, how: dict) -> When:
    """截止 → 提醒的时刻（规矩见开头）。by：怎么认出是截止的（前、最晚、截止：他的字；model：摘提醒的模型说是）。"""
    how |= {"deadline_of": m.said, "deadline_by": by}
    end: datetime | None = None                       # 带钟点的截止；只说了哪天的是 day（二选一）。first 写进 rule 的头一截
    day: date | None = None
    first, tail = "", _guessed(m)
    if m.length and not m.since:
        if by == "前":
            raise Unclear("说的是过去的时刻")
        e = _later(m, now)
        if e.timestamp() - now.timestamp() < 48 * 3600 - 1:
            end = e
        else:
            day, first = e.date(), Rule("截止是一段时长：从现在算到那天；", {"what": "from_now"})
    elif m.span and m.span.end or m.span and m.span.window:
        day = m.span.b
    elif m.span:
        day, first = (m.span.a, Rule("截止是一段日子：取第一天；", {"what": "first_day"})) if by == "前" else (m.span.b, Rule("截止是一段日子：取最后一天；", {"what": "last_day"}))
    elif m.length and m.length.seconds:
        end = _later(m, now)
    else:
        if m.length:
            m = _dated(m, now)
        if m.clock or m.parts:
            at, rule, _ = _clock(m, now, clocks, dawn, now.date(), start=True)          # 哪一天都一样：不看习惯
            if m.parts and not m.clock:
                first = PART_BEGINS + "；"
                if not m.days and put(datetime.combine(now.date(), time()) + at.off, now) is None:
                    raise Unclear("截止的时刻已经过了")
            tail += Rule(rule.removeprefix("取开始的时刻"), *rule.filled) if m.clock else ""
            end, note, _ = _pick(m, lambda _: (at, "", None), now)
            tail += "；" + note if note else ""
        elif not m.days[0].options:
            raise Unclear(m.days[0].bad)
        else:
            day = m.days[0].options[0]
    way = _ask(clocks, "lead", end.date() if end is not None else day)
    lead = way.habit["rule"]["n"] if way and way.habit else None
    if end is not None:
        how["deadline"] = end.replace(tzinfo=None).isoformat()
        left = end.timestamp() - now.timestamp()
        if lead and left > lead * 3600:
            back, rule = lead * 3600, Rule(f"说的是截止时间：按你的习惯提前 {span(lead)}", {"what": "lead", "by": span(lead), "habit": way.habit["id"]})
        elif not lead and left >= 7199:
            back, rule = 3600, HOUR_BEFORE
        else:
            gone = f"按你的习惯提前 {span(lead)}已经过了" if lead else "离截止不到 2 小时"
            back, rule = left / 2, Rule(f"说的是截止时间：{gone}，定在现在和截止的正中间", {"what": "middle"})
        _habit(how, way and way._replace(habit=way.habit if lead and left > lead * 3600 else None), "lead_habit")
        how |= _told(first + rule + tail)
        return When(datetime.fromtimestamp(int(end.timestamp() - back), now.tzinfo), how)
    how["deadline"] = day.isoformat()
    days = max(1, -(-lead // 24)) if lead else 1

    def before(days: int) -> tuple[datetime | None, str, Way | None]:
        at, rule, clock = _clock(phrase.Moment([]), now, clocks, dawn, day - timedelta(days=days))
        return put(datetime.combine(day - timedelta(days=days), time()) + at.off, now), rule, clock
    due, rule, clock = before(days)
    late = due is None and days > 1                  # 按习惯提前的那天已经过了：还赶得上前一天
    if late:
        due, rule, clock = before(1)
    said = DAY_BEFORE if not lead else Rule(f"说的是截止的那天：按你的习惯提前 {days} 天已经过了，定在前一天", {"what": "lead_day", "by": "1 天"}) if late else _days_before(days, way.habit["id"])
    how |= _told(first + said + "；" + rule + tail)
    _habit(how, way._replace(habit=None, lost=((way.habit, "late"), *way.lost)) if late else way, "lead_habit")
    if due is None:
        raise Unclear("截止的前一天已经过了")
    _habit(how, clock)
    return When(due, how)


PART_BEGINS = Rule("截止只说了时段：取开始的时刻", {"what": "part_begins"})
HOUR_BEFORE = Rule("说的是截止时间：提前 1 小时", {"what": "lead", "by": "1 小时"})
DAY_BEFORE = Rule("说的是截止的那天：定在前一天", {"what": "lead_day", "by": "1 天"})


def _days_before(days: int, habit: str) -> Rule:
    return Rule(f"说的是截止的那天：按你的习惯提前 {days} 天", {"what": "lead_day", "by": f"{days} 天", "habit": habit})


def span(hours: int) -> str:
    """24 → 1 天，2 → 2 小时。"""
    return f"{hours // 24} 天" if hours % 24 == 0 else f"{hours} 小时"


def several(said: str, now: datetime, clocks: Ways | None = None, deadline: bool = False, about: str = "", ahead: phrase.Ahead | None = None) -> list[When]:
    """说时间的原话 → 一个个时刻（「明天下午3点和5点」是两个）；有一个没听懂就只有一个没说清的（due 是 None，how.why 是原因）。
    now：消息到达的时刻（带消息的时区）。clocks：管着默认钟点的习惯（rules.clocks；lead 是截止的事提前几小时）。deadline：摘提醒的
    模型说这是截止。about：要提醒的事（要早起、熬夜的事，没说上午下午的 1 到 5 点是凌晨；起床、早班这类的 6 到 11 点只能是早上的）。
    ahead：他说了比这个时刻早多久提醒（phrase.ahead）。带「每」的照重复的算（how.repeat）。"""
    text = phrase.norm(said)
    how: dict = {"said": said, "parsed_as": text, "parser": PARSER, **_looked(clocks)}
    dawn, up = bool(phrase.DAWN.search(text + about)), bool(phrase.UP.search(text + about))
    try:
        if PAST.fullmatch(text):
            raise Unclear("说的是过去的时刻")
        ws = phrase.known(phrase.words(text, now.date()))
        if any(w.kind in "VH" for w in ws):
            return [When(w.due, {**w.how, "repeat": True}, w.repeat) for w in repeats(said, None, None, now, clocks, deadline, about, ahead)]
        out, ones = [], phrase.split(ws)
        if ahead and len(ones) > 1:
            raise Unclear(f"说了好几个时刻，没说清「{ahead.said}」是比哪一个")
        for one in ones:
            m = phrase.moment(one)
            if ahead:
                out.append(_ahead(m, ahead, now, clocks, dawn, up, dict(how)))
                continue
            by = m.late or ("model" if deadline else "")
            if by:
                out.append(_deadline(m, by, now, clocks, dawn, dict(how)))
                continue
            due, rule, way = _at(m, now, clocks, dawn, up)
            h = {**how, **_told(rule)}
            _habit(h, way)
            out.append(When(due, h))
        return out
    except Unclear as e:
        return [When(None, {**how, "why": str(e)})]


def _single(ws: list[When]) -> When:
    return ws[0] if len(ws) == 1 else When(None, {**ws[0].how, "why": "说了好几个时刻"})


def parse(said: str, now: datetime, clocks: Ways | None = None, deadline: bool = False, about: str = "") -> When:
    """同 several，说的只能是一个时刻。"""
    return _single(several(said, now, clocks, deadline, about))


# ───────────── 重复的提醒 ─────────────

def same(s: str) -> str:
    """比是不是原话时用：flat，再把一样意思的简写写全（「每晚」「今晚」……），模型写成全称也算原话。"""
    return phrase.norm(s)


def verbatim(said: str, text: str) -> bool:
    """said 是不是 text 里的原话（按 same 比）。「明天早上8点和晚上8点」里摘出「明天晚上8点」也算：开头的日子和后面的各自是原话
    （上一轮说「下周」、这一轮补「周三」的「下周周三」也是），中间没隔着别的日子（「明天开会，后天下午3点」里没有「明天下午3点」；
    「周一和周三上午9点」隔着的「和周三」是连着说的）。"""
    s, t = same(said), same(text)
    if s in t:
        return True
    base = date(2000, 1, 1)
    for i in range(1, min(len(s), 40)):
        if s[:i] in t and s[i:] in t and phrase.kinds(phrase.words(s[:i], base)) in ("D", "S"):
            for a, _ in phrase.spots(s[:i], t)[:phrase.MOST]:
                b = t.find(s[i:], a + i)
                ws = phrase.words(t[a + i:b], base) if 0 <= b < a + 2000 else None
                if ws is not None and not any(w.kind in "DSVHL" and (k == 0 or ws[k - 1].kind != "J") for k, w in enumerate(ws)):
                    return True
    return False


def _until(said: str, now: datetime) -> datetime:
    """到什么时候为止的说法 → 最后一刻（当地的钟）：说了几点的到那时，说一天、一段日子的到那一天、那一段的最后一刻（「到元旦前」到它
    前一天的），说多久的从现在算。"""
    ws = phrase.known(phrase.words(phrase.norm(said), now.date()))
    ks = phrase.kinds(ws)
    m = re.fullmatch("[TX]?([DS])(P{0,2}C)?[ZBW]?|[TX]?(L)[ZW]?", ks)
    if m is None:
        raise phrase.puzzled(ws)
    if m[3]:
        length = ws[m.start(3)].v
        t = now.replace(tzinfo=None, microsecond=0) + length.calendar() + timedelta(seconds=length.seconds)
    else:
        at, w = ws[m.start(2):m.end(2)] if m[2] else [], ws[m.start(1)]
        day = phrase.last_day(w, ws[-1].kind == "B" and not at)
        t = _end(day, (tuple(x.said for x in at if x.kind == "P"), at[-1].v) if at else None, now)
    return t


def _end(day: date, at: tuple | None, now: datetime) -> datetime:
    if at is None:
        return datetime.combine(day, time(23, 59, 59))
    return datetime.combine(day, time()) + phrase.clock(list(at[0]), at[1], False, now).off


def describe(r: rrule, now: date | None = None) -> str:
    """显示用的一句：每天 08:00、每周一、三、五 07:00、工作日 18:00、每月 1 日 09:00、每 3 小时……，到 12 月 13 日为止（不是 now 那一年的
    写出哪一年）。"""
    start, n, hm = r._dtstart, r._interval, f"{r._dtstart:%H:%M}"
    if r._freq == MONTHLY:
        if r._bynweekday:
            (wd, k), = r._bynweekday
            day = f"{'最后一' if k < 0 else '第' + DAYS[k - 1]}个周{DAYS[wd]} {hm}"
        elif r._bynmonthday:
            k = -r._bynmonthday[0]
            day = f"最后一天 {hm}" if k == 1 else f"倒数第 {k} 天 {hm}"
        else:
            k = max(r._bymonthday)
            day = f" {k} 日 {hm}" + (f"（没有 {k} 日的月份在最后一天）" if r._bysetpos else "")
        text = ("每月" if n == 1 else f"每 {n} 个月的") + day
    elif r._freq == YEARLY:
        k = max(r._bymonthday)
        text = ("每年" if n == 1 else f"每 {n} 年的") + f" {r._bymonth[0]} 月 {k} 日 {hm}" + ("（没有 29 日的年份在 28 日）" if r._bysetpos else "")
    elif r._freq == WEEKLY:
        days = "、".join(DAYS[d] for d in sorted(r._byweekday))
        text = f"周末 {hm}" if r._byweekday == (5, 6) and n == 1 else (f"每周{days} " if n == 1 else f"每 {n} 周的周{days} ") + hm
    else:
        text = {DAILY: "工作日 " + hm if r._byweekday else ("每天 " if n == 1 else f"每 {n} 天 ") + hm,
                HOURLY: "每小时" if n == 1 else f"每 {n} 小时", MINUTELY: f"每 {n} 分钟", SECONDLY: f"每 {n} 秒"}[r._freq]
    if (u := r._until) is not None:
        text += "，到 " + (f"{u.year} 年 " if u.year != (now or start).year else "") + f"{u.month} 月 {u.day} 日" + (
            "" if f"{u:%H:%M}" == "23:59" else f" {u:%H:%M}") + "为止"
    return text


def repeat_obj(r: rrule, now: datetime) -> dict:
    """存进提醒的 repeat：显示用的一句、规则（DTSTART 和 RRULE 两行，当地的钟）、截止（毫秒，没有 null）。now 带提醒的时区。"""
    until = r._until and int(r._until.replace(tzinfo=now.tzinfo).timestamp() * 1000)
    return {"text": describe(r, now), "rule": str(r), "until_ms": until}


def month_rule(n: int, start: datetime, dom: int, until: datetime | None = None) -> rrule:
    """每 n 个月的几号（负的是倒数第几天）。没有 29、30、31 号的月份在最后一天响，不跳过那个月。"""
    kw = {"bymonthday": -1 if dom == 31 else dom} if dom <= 28 or dom == 31 else {"bymonthday": tuple(range(28, dom + 1)), "bysetpos": -1}
    return rrule(MONTHLY, interval=n, dtstart=start, until=until, **kw)


def _shifted(r: phrase.Repeat, dom: int | None, k: int) -> tuple[tuple[int, ...], int | None, tuple | None]:
    """规则上的日子挪 k 天（负的往前）：星期几各挪各的；每月的日子往前挪过了月初，是上个月末倒数第几天。"""
    if not k:
        return r.weekdays, dom, r.date
    if r.nth or dom is not None and dom > 28 or r.date == (2, 29):
        raise Unclear("这样的日子挪到前一天、后一天还不会算")
    if dom is not None:
        new = dom + k
        if dom > 0 and new < 1:
            new -= 1                                  # 「每月 1 号前」：每月最后一天（-1）
        elif dom < 0 and new >= 0:
            new += 1                                  # 每月最后一天的半夜 12 点：下个月 1 号
        if dom > 0 and new > 28:
            raise Unclear("这样的日子挪到后一天还不会算")
        dom = new
    on = r.date and (date(2001, *r.date) + timedelta(days=k))
    return tuple(sorted((d + k) % 7 for d in r.weekdays)), dom, on and (on.month, on.day)


def _rule(r: phrase.Repeat, start: datetime, dom: int | None, on: tuple | None, weekdays: tuple[int, ...], until: datetime | None) -> rrule:
    n, unit = r.every.n, r.every.unit
    if unit == "second":
        freq, k = (HOURLY, 3600) if n % 3600 == 0 else (MINUTELY, 60) if n % 60 == 0 else (SECONDLY, 1)
        return rrule(freq, interval=n // k, dtstart=start, until=until)
    if unit == "day":
        return rrule(DAILY, interval=n, dtstart=start, until=until)
    if unit == "week":
        if weekdays == (0, 1, 2, 3, 4) and n == 1:
            return rrule(DAILY, dtstart=start, until=until, byweekday=weekdays)
        return rrule(WEEKLY, interval=n, dtstart=start, until=until, byweekday=weekdays)
    if unit == "month":
        if r.nth:
            return rrule(MONTHLY, interval=n, dtstart=start, until=until, byweekday=weekday(r.nth.weekday, r.nth.n))
        return month_rule(n, start, dom, until)
    kw = {"bymonthday": (28, 29), "bysetpos": -1} if on == (2, 29) else {"bymonthday": on[1]}
    return rrule(YEARLY, interval=n, dtstart=start, until=until, bymonth=on[0], **kw)


def _repeating(r: phrase.Repeat, dom: int | None, at_said: tuple | None, until: datetime | None, now: datetime, clocks: Ways | None,
               deadline: bool, dawn: bool, how: dict, first_day: date | None = None, ahead: phrase.Ahead | None = None) -> When:
    """重复的一条：拆好的说法（dom：每月的哪一天，at_said：一天里的哪个时刻）→ 第一次的时刻和规则。每隔几天、几周、几个月的，没说从
    哪天起：头一次是还没到的最近一次，从它数起；first_day：同一句里别的钟点、别的日子先到，从那天数起（repeated）。ahead：每次比说的
    那个时候早多久提醒（「每天早上8点的课，提前10分钟」「每月1号交房租，前一天晚上8点」）。"""
    base = now.replace(tzinfo=None, microsecond=0)
    late, lead, first, way, before = r.late or r.within or deadline, None, "", None, None
    weekdays, on, days = r.weekdays, r.date, _days_of(r)
    if r.every.unit == "second":
        start = datetime.combine(r.start or base.date(), time()) + phrase.clock(list(r.start_at[0]), r.start_at[1], dawn, now).off if (
            r.start_at) else datetime.combine(r.start, time()) if r.start else base
        rule = "按小时、分钟重复：从现在起算" if start == base else "按小时、分钟重复：从说的那时起算"
    else:
        m = phrase.Moment([], parts=at_said[0] if at_said else (), clock=at_said[1] if at_said else None)
        if late and not ahead:                        # 提前多久照截止那天的
            before = _ask(clocks, "lead", days)
            lead = before.habit["rule"]["n"] if before and before.habit else None
        early = ahead.length.days if ahead else max(1, -(-lead // 24)) if lead else int(bool(late))      # 没说几点的，照提醒他的那天的
        at, rule, way = _clock(m, now, clocks, dawn, days if at_said else frozenset((d - early) % 7 for d in days), start=bool(late))
        off = at.off
        weekdays, dom, on = _shifted(r, dom, off.days)
        off -= timedelta(days=off.days)
        start = datetime.combine(r.start or base.date(), time()) + off
        if ahead:                                     # 照他说的往前挪；挪到了前一天的，连日子一起
            how |= {"ahead": ahead.said, "ahead_by": lasting(ahead.length), "event_every": describe(_rule(r, start, dom, on, weekdays, None), now)}
            if at_said is None or ahead.clock:
                how["event_every"] = how["event_every"].split(f" {start:%H:%M}")[0]
            if ahead.clock:
                way = None
                at = phrase.clock(list(ahead.parts), ahead.clock, dawn, now)
                off = at.off
                if off >= timedelta(days=1):
                    raise Unclear(f"「{ahead.said}」没说清是哪天的凌晨")
                start, rule = datetime.combine(start.date(), time()) + off, Rule("取开始的时刻") + _halved(at)
            moved = start - timedelta(days=ahead.length.days, seconds=ahead.length.seconds)
            r = replace(r, weekdays=weekdays, date=on)
            weekdays, dom, on = _shifted(r, dom, -(start.date() - moved.date()).days)
            start, rule = datetime.combine(start.date(), moved.time()), rule + f"；按他说的提前 {lasting(ahead.length)}"
        elif late:                                    # 每次往前挪；提前以后到了前一天的，连日子一起挪
            seen = _rule(r, start, dom, on, weekdays, None)
            if at_said is None:
                how["deadline_every"] = describe(seen).split(f" {start:%H:%M}")[0]
                back, hours = max(1, -(-lead // 24)) if lead else 1, 0
                first = _days_before(back, before.habit["id"]) if lead else DAY_BEFORE
            else:
                how["deadline_every"] = describe(seen)
                hours = lead or 1
                back = (start.date() - (start - timedelta(hours=hours)).date()).days
                first = Rule(f"说的是截止时间：按你的习惯提前 {span(hours)}", {"what": "lead", "by": span(hours), "habit": before.habit["id"]}) if lead else HOUR_BEFORE
                if at_said[1] is None:
                    first, rule = PART_BEGINS, first
            r = replace(r, weekdays=weekdays, date=on)
            weekdays, dom, on = _shifted(r, dom, -back)
            start = datetime.combine(start.date(), (start - timedelta(hours=hours)).time())
            rule = first + "；" + rule
    if r.until:
        day, at, window = r.until
        end = base + (datetime.combine(day, time()) - datetime.combine(base.date(), time())) if window else _end(day, at, now)
        if until is not None and until != end:
            raise Unclear("到什么时候为止说了两样")
        until = end
    if free := r.every.n > 1 and r.every.unit != "second" and not r.since:
        start = datetime.combine(first_day or start.date(), start.time())
    rr = _rule(replace(r, every=phrase.Every(1, r.every.unit)) if free and first_day is None else r, start, dom, on, weekdays, until)
    due = _next(rr, now, now)
    if due is None:
        raise Unclear("截止的时候已经过了")
    if r.every.unit != "second":                      # 规则从第一次响的那天写起
        rr = _rule(r, datetime.combine(due[1].date(), start.time()), dom, on, weekdays, until)
    how |= _told(rule + (Rule("；没有这一天的月份在最后一天", {"what": "month_end"}) if dom in (29, 30, 31) or on == (2, 29) else "") + (
        Rule(f"；没有第五个{phrase.DAYS[r.nth.weekday]}的月份不提醒", {"what": "no_fifth", "day": phrase.DAYS[r.nth.weekday]}) if r.nth and r.nth.n == 5 else ""))
    if r.after and r.start > base.date():
        how["from"] = r.start.isoformat()
    _habit(how, before, "lead_habit")
    _habit(how, way)
    return When(due[0], how, repeat_obj(rr, now))


def _days_of(r: phrase.Repeat) -> frozenset[int]:
    """重复的落在星期几。每天的、几号的、隔几天的：哪天都可能。"""
    return frozenset(r.weekdays or ([r.nth.weekday] if r.nth else range(7)))


def _apart(r: phrase.Repeat, alone: Callable[[phrase.Repeat], When]) -> list[phrase.Repeat]:
    """几天里照的习惯不一样、钟点（提前多久）就不一样的：一样的几天一条；算出来都一样的不拆。alone：算其中几天。每天的，拆开就是每周的那几天。"""
    if not (r.every.unit == "week" and len(r.weekdays) > 1 or r.every == phrase.Every(1, "day")):
        return [r]
    ways: dict[tuple, list[int]] = {}
    for d in sorted(_days_of(r)):
        with contextlib.suppress(Unclear):            # 到截止的时候轮不到这一天；别的缘故算不出的，整条也算不出，下面照样报
            w = alone(replace(r, every=phrase.Every(r.every.n, "week"), weekdays=(d,)))
            ways.setdefault((f"{w.due:%H:%M}", (d - w.due.weekday()) % 7, *(str(w.how.get(k)) for k in ("habit", "lead_habit"))), []).append(d)
    if not ways or len({x[:2] for x in ways}) == 1 and f"{alone(r).due:%H:%M}" == next(iter(ways))[0]:
        return [r]
    return [replace(r, every=phrase.Every(r.every.n, "week"), weekdays=tuple(ds)) for ds in ways.values()]


def repeats(repeat_said: str, when_said: str | None, until_said: str | None, now: datetime, clocks: Ways | None = None,
            deadline: bool = False, about: str = "", ahead: phrase.Ahead | None = None) -> list[When]:
    """重复的提醒：重复的说法、时刻、到什么时候为止（都是原话）→ 第一次的时刻和规则，几个钟点、每月几个几号的一个一条。now 带消息的
    时区；clocks、deadline、about、ahead 见 several。每次是个截止（以「前」结尾，或模型说是）：每次往前挪，规矩见开头。"""
    rep, at = phrase.norm(repeat_said), phrase.norm(when_said or "")
    text = rep if at in rep else at if rep in at else rep + at
    how: dict = {"said": [repeat_said, when_said, until_said], "parsed_as": text, "parser": PARSER, **_looked(clocks)}
    try:
        rs = phrase.repeat(phrase.known(phrase.words(text, now.date(), but=True)))
        until = _until(until_said, now) if until_said else None
        if until and any(not r.times and r.every.unit != "second" for r in rs) and "C" in phrase.kinds(phrase.words(phrase.norm(until_said), now.date())):
            raise Unclear(phrase.LAST)
        dawn = bool(phrase.DAWN.search(text + about))
        return repeated(rs, now, clocks, until, deadline, dawn, how, ahead)
    except Unclear as e:
        return [When(None, {**how, "why": str(e)})]


def repeated(rs: list[phrase.Repeat], now: datetime, clocks: Ways | None = None, until: datetime | None = None, deadline: bool = False,
             dawn: bool = False, how: dict | None = None, ahead: phrase.Ahead | None = None) -> list[When]:
    """拆好的重复的说法 → 一个钟点、每月一个几号一条，几天里照的习惯不一样的也分开（_apart）。「每两天早上8点和晚上8点」是同样的那几天：都从最先到的那一次数起。"""
    for r in rs:
        if ahead and (r.every.unit == "second" or ahead.length.months or ahead.length.years):
            raise Unclear(f"重复的提醒「{ahead.said}」还不会算")
        if not r.times and (r.every.unit == "day" or r.weekdays == (0, 1, 2, 3, 4) or ahead and ahead.length.seconds) and not (ahead and ahead.clock):
            raise Unclear("没说几点")
    all_ = [(x, dom, at) for r in rs for dom in (r.doms or (None,)) for at in (r.times or (None,)) for x in (
        _apart(r, lambda x: _repeating(x, dom, at, until, now, clocks, deadline, dawn, {}, ahead=ahead)) if clocks and clocks.scoped else [r])]
    out, first = [], {}
    for r, dom, at in all_:
        out.append(_repeating(r, dom, at, until, now, clocks, deadline, dawn, dict(how or {}), ahead=ahead))
        first[r.every] = min(first.get(r.every, date.max), out[-1].due.date())
    return [_repeating(*x, until, now, clocks, deadline, dawn, dict(how or {}), first[x[0].every], ahead) if len(all_) > 1 and x[0].every.n > 1 else w
            for x, w in zip(all_, out)]


def repeating(repeat_said: str, when_said: str | None, until_said: str | None, now: datetime,
              clocks: Ways | None = None, deadline: bool = False, about: str = "") -> When:
    """同 repeats，说的只能是一条。"""
    return _single(repeats(repeat_said, when_said, until_said, now, clocks, deadline, about))


def _next(r: rrule | rruleset, after: datetime, now: datetime) -> tuple[datetime, datetime] | None:
    """规则上晚于 after 的第一次：（真正的时刻，当地的钟）。一律比实际的先后：拨回一小时的那天，当地的钟会倒着走。按小时、分钟重复的
    （一小时以内一次），那天多出来的一小时里也照常响；每天、每周的，一天只响一次。"""
    one = r if isinstance(r, rrule) else r._rrule[0]
    often = one._freq in (HOURLY, MINUTELY, SECONDLY) and {HOURLY: 3600, MINUTELY: 60, SECONDLY: 1}[one._freq] * one._interval <= 3600
    late = []
    for t in r.xafter(after.astimezone(now.tzinfo).replace(tzinfo=None) - timedelta(hours=2), inc=True):
        for fold in ((0, 1) if often else (0,)):
            at = t.replace(tzinfo=now.tzinfo, fold=fold).timestamp()
            if at > after.timestamp():
                late.append((at, t))
        # 多出来的一小时里，后写的那一次可能先到：把两小时以内的看完，取最早的
        if late and t > late[0][1] + timedelta(hours=1):
            break
    if not late:
        return None
    at, t = min(late)
    return datetime.fromtimestamp(at, now.tzinfo), t


def next_time(repeat: dict, tz: str, after: datetime) -> datetime | None:
    """重复的提醒在 after（带时区）之后的下一次，一定比 after 晚；规则用完了（过了截止）None。"""
    got = _next(rrulestr(repeat["rule"]), after, after.astimezone(zone(tz)))
    return got and got[0]


def cli_repeat(spec: str, first: datetime, until: datetime | None) -> dict:
    """命令行 --repeat：daily、weekdays、weekly、monthly，或「数字 + s/m/h/d/w」（每隔多久）。从 first（带时区）那一次起。"""
    m = re.fullmatch(r"([0-9]{1,6})([smhdw])", spec)
    start, u = first.replace(tzinfo=None, microsecond=0), until and until.astimezone(first.tzinfo).replace(tzinfo=None)
    if m:
        freq = {"s": SECONDLY, "m": MINUTELY, "h": HOURLY, "d": DAILY, "w": WEEKLY}[m[2]]
        r = rrule(freq, interval=int(m[1]), dtstart=start, until=u)
    elif spec == "monthly":
        r = month_rule(1, start, start.day, u)
    elif spec in ("daily", "weekdays", "weekly"):
        r = rrule(WEEKLY if spec == "weekly" else DAILY, dtstart=start, until=u, byweekday=(0, 1, 2, 3, 4) if spec == "weekdays" else None)
    else:
        raise ValueError("--repeat 写成 daily、weekdays、weekly、monthly，或 30s、10m、2h、2d、1w")
    return repeat_obj(r, first)


def spoken(t: datetime) -> str:
    """下午 3 点、凌晨 1 点 30 分：钟点说全，一眼看得出是上午还是下午。"""
    part = next(k for h, k in ((6, "凌晨"), (9, "早上"), (12, "上午"), (13, "中午"), (18, "下午"), (24, "晚上")) if t.hour < h)
    return f"{part} {(t.hour - 1) % 12 + 1 if t.hour else 0} 点" + (f" {t.minute} 分" if t.minute else "")


def assumed(w: When) -> str:
    """这个时刻里有哪几处是程序替他定的、他没说清的：回他的时候要说出来。没有：空的。"""
    filled, out = {x["what"]: x for x in w.how["filled"]}, []
    if part := next((x for key, x in (("afternoon", "下午"), ("dawn", "凌晨"), ("to_night", "晚上")) if key in filled), None):
        out.append(f"他没说上午还是下午，按{part}算的，{spoken(w.due)}提醒")
    if by := w.how.get("ahead_by"):
        at = w.how.get("event_every") or (day_time if "T" in w.how["event"] else day_name)(datetime.fromisoformat(w.how["event"]), w.due)
        out.append(f"他说的事是{'' if at[0] == '每' else ' '}{at}，提前 {by}提醒")
    if "about" in filled:
        out.append("他说的是个约数，取了小的那个")
    if "range" in filled:
        out.append("他说的是一段时间，在开始的时候提醒")
    if "month_end" in filled:
        out.append("没有这一天的月份在最后一天提醒")
    if x := filled.get("no_fifth"):
        out.append(f"没有第五个周{x['day']}的月份不提醒")
    if first := w.how.get("from"):
        out.append(f"从 {day_name(date.fromisoformat(first), w.due)}那天开始")
    return "，".join(out)


def bucket(name: str, now: datetime, clocks: Ways | None = None) -> When:
    """推断的跟进：模型挑的档 → 时刻（在 now 的时区里）。离现在不到 30 分钟（比如 20 点以后说「今晚」）就换成明天上午。
    clocks：在用的习惯（rules.Ways）。那天有管着跟进什么时候问的，就取不早于上面那个时刻的第一个这个钟点：不往前挪（挑「明天晚上」是因为事情在
    明天下午，习惯是上午问：后天上午，不是明天上午）。那天的钟点已经过了、第二天又没有管着的：第二天的原来那个钟点（followup_habit.past）。"""
    days, hour = BUCKETS[name]
    due = (now + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    rule = f"{name}：{days} 天后 {hour} 点"
    if due <= now + timedelta(minutes=30):
        due, rule = bucket("明天上午", now).due, Rule(f"{rule}；离现在不到 30 分钟，换成明天上午", {"what": "soon"})
    how = {"said": name, **_told(rule), **_looked(clocks)}
    if clocks is None:
        return When(due, how)
    ways = []
    for day in (due, due + timedelta(days=1)):
        h, m, way, part = clocks.followup(day.date())
        ways.append(way)
        at = day if h is None else day.replace(hour=h, minute=m)
        if at >= due:
            break
    past = way.habit is None and ways[0].habit is not None
    if ways[0].habit:
        how.update(rule=f"{rule}；按你的习惯" + ("那天不在这时候问：挪到第二天" if past else f"取不早于它的第一个 {h:02d}:{m:02d}"), bucket_due=due.isoformat())
    _habit(how, ways[0] if past else way, "followup_habit")
    if past:
        how["followup_habit"]["past"] = True
    _habit(how, part, "part_habit")
    return When(at, how)


def zone(name: str) -> ZoneInfo:
    """IANA 时区名 → ZoneInfo；不认识抛 ValueError。"""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError) as e:      # ZoneInfoNotFoundError 是 KeyError；带 .. 之类的是 ValueError
        raise ValueError(f"不认识的时区：{name}") from e
