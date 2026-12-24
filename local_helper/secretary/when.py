"""时间的说法 → 具体时刻。模型只把“说时间的那几个字”原样摘出来，换算全在这里（docs/秘书后台.md「主动」）。

用 JioNLP 的 parse_time（https://github.com/dongrixinyu/JioNLP）。和 dateparser 比过：「明天上午9点」「后天下午三点半」「下周三」
「今晚8点」这类中文说法 dateparser 一个也认不出，JioNLP 都认得。JioNLP 给的是一段时间（起、止），这里取一个时刻：
  · 先规范化：NFKC、去掉空白（「明天上午 9 点」带空格它会认成整个上午）；「今晚、明晚、今早、明早」写全（它把「今晚」当成一整天）。
  · 整天（00:00–23:59）：那天上午 9 点。
  · 早上、上午、中午、下午、晚上这类时段：8 点、9 点、12 点、15 点、20 点。
  · 有管着这几样的习惯（rules.py：没说几点的、只说了上午 / 下午 / 晚上的）：照习惯的钟点，how 里记下 habit。
  · 别的取开始的时刻（「10分钟后」「下午三点半」）；只说了一段时长（「10分钟」）：从现在起算。
  · 超过一天的一段（下周、下个月）：没说清。
  · 算出来已经过了：没说哪天、12 点以前、没说早上上午的钟点挪到晚上（14 点说「8点」是 20 点）；说了今天（今晚）的：没说清；
    别的按 JioNLP 偏向未来的解析再算一次（「3号」到下个月，「星期三」到下周）；还是过了：没说清。
  · 说的是过去（「两小时前」「十分钟前」「三天前」「刚才」）：没说清。
按消息到达的时刻、在消息的时区里算。

截止（_deadline）：说的这个时间是要在它以前办完的事，提醒定在截止以前。两种都算：when 以「前 / 之前 / 以前」结尾、前面那截认得成
时刻或日子（「周五下午三点前」「月底前」）；或者摘提醒的模型说它是截止（deadline: true，「最晚周五下午三点」「周五截止」
「三点之内」，后面的「之内 / 以内 / 内 / 截止 / 为止」去掉再认）。「开会前」「睡前」认不出，不算截止，照旧。
  · 带钟点：提前 1 小时；离截止不到 2 小时，定在现在和截止的正中间。
  · 只说了时段（「今晚前」「周五下午前」「最晚明天中午」）：截止取 JioNLP 给的那一段的开始（今晚 18 点、下午 13 点、中午 12 点），
    再照带钟点的算。
  · 只说了哪天（「周五前」「下周三之前」；「月底前」取那一段的最后一天）：当成说的是前一天、没说几点（上午 9 点，或照习惯）。
    前一天已经过了：没说清。
  · 一段时长（模型说是截止的「三天之内」「一周内」「48 小时内」「一个月内」）：截止是现在加上这段时长。不到 48 小时的照带钟点的算，
    48 小时以上的照只说了哪天的算（截止那天是落在的那一天）。
  · 超过一天的一段日子（这周、下周、这个月、下个月、周末、今年）：以「前」结尾的（「下周前」「周末前」）截止取这一段的第一天，
    模型说是截止的（「这周之内」「本月截止」「最晚这周」）取最后一天，再照只说了哪天的算。JioNLP 把「周末」认成星期日，
    这里当成星期六、日两天。
  · 有「截止的事提前多久」的习惯（rules.py 的 lead）：带钟点的截止减它，减完已经过了取正中间；只说了哪天的，提前的天数向上取整、
    至少 1 天。
  · 截止已经过了：没说清。
  · 重复的截止（「每周五下午三点前」「每月 5 号前」，repeating）：带钟点的每次提前 1 小时（或照 lead 习惯），提前以后到了前一天的
    连日子一起往前挪（「每天凌晨零点半前」是每天 23:30）；只说了哪天的每次提前 1 天（或照 lead 习惯，向上取整、至少 1 天），
    钟点照“没说几点”的。往前挪日子：星期几各往前挪，每月的日子挪过了月初就是上个月末（「每月 1 号前」是每月最后一天）。

模型摘时间时丢了前面紧挨着的日子（「明天早上8点和晚上8点都提醒我」摘成「早上8点和晚上8点」）：一次性的提醒、摘出的时间里没有日子、
原话里它前面紧挨着一个日子（DATE_PREFIX：今天、明天、后天、大后天、周几、星期几、几月几号、几号），就把这个日子接回去再算
（asked.judge，how 里记下 date_from_text）。中间只隔着一个时段词（早上、上午、中午、下午、晚上、凌晨、傍晚）的，日子连这个词
一起接回去（「明晚8点」摘成「8点」：接成「明天晚上8点」）。隔着别的字、标点的不接；这几个字在原话里不止一处的不接。

重复的提醒（repeating）：重复的说法（「每天」「每周一」「每个月」「工作日」「每隔两天」）和时刻连起来交给 JioNLP，它给周期
（每 1 天、每 7 天、每 1 个月、每 3 小时……）和一个样板时刻；这里换成一条 RFC 5545 的规则，下一次用 dateutil 的 rrule 算，
不自己写日历。规则用当地的钟（不带时区）：夏令时前后「每天 8 点」还是当地 8 点。JioNLP 认不全的补三样：工作日（周一到周五）、
周末（周六周日）、一句里好几个星期几（「每周一三五」）。截止（「这周」「月底」「12月20日」）取那一段的最后一刻。
没说几点的（「每天提醒我」）、认不出重复的（「经常」「时不时」）、认不出截止的：没说清。
"""

from __future__ import annotations

import calendar as calendar_names
import contextlib
import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, YEARLY, rrule, rrulestr

with contextlib.redirect_stdout(io.StringIO()):     # 它导入时往标准输出打一行公众号广告，不让它进日志
    import jionlp


class _QuietJioNLP(logging.Filter):
    """JioNLP 认不出重复的说法时往根日志里写整段 traceback，里面有原话：不让它进日志。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/jionlp/" not in record.pathname


logging.getLogger().addFilter(_QuietJioNLP())

PARSER = f"jionlp {jionlp.__version__}"
DAYS = "一二三四五六日"
SHORT = {"今晚": "今天晚上", "明晚": "明天晚上", "今早": "今天早上", "明早": "明天早上"}
PARTS = {(6, 9): 8, (7, 11): 9, (12, 13): 12, (13, 17): 15, (18, 23): 20}   # 时段（JioNLP 给的起止钟点）→ 取几点
PART_RULE = {(7, 11): "morning", (13, 17): "afternoon", (18, 23): "evening"}   # 习惯管得到的时段（rules.py）
MORNING = re.compile("早上|上午|凌晨|早晨|清晨|早")
DAY = re.compile("今天|明天|后天|昨天|号|日|周|星期|礼拜|月|年|节|旦")
DEADLINE = re.compile(r"(.+?)(?:之前|以前|前)")                     # 截止：「周五下午三点前」「下周三之前」
WITHIN = re.compile(r"(.+?)(?:之内|以内|内|截止|为止)")              # 模型说是截止时：「三点之内」「周五截止」
PAST = re.compile("刚才|刚刚|方才")
LATEST = re.compile("^(?:最晚|最迟|不晚于|不迟于|赶在)")              # JioNLP 把「最晚周五下午」的“晚”认成晚上
MONTH_END = re.compile(r"(?<![0-9本这下上个])月[底末]")                # 只说「月底」：JioNLP 要「这个月底」

# 推断的跟进：模型只能从这几档里挑，具体时刻由这里算（几天后，几点）
BUCKETS = {"今晚": (0, 20), "明天上午": (1, 9), "明天晚上": (1, 20), "后天上午": (2, 9), "三天后": (3, 9), "一周后": (7, 9),
           "两周后": (14, 9), "一个月后": (30, 9)}


def day_time(t: datetime) -> str:
    """12 月 10 日（星期四）09:00"""
    return f"{t.month} 月 {t.day} 日（星期{DAYS[t.weekday()]}）{t:%H:%M}"


ASKED = {"昨晚": "昨天晚上", "昨夜": "昨天晚上", "前晚": "前天晚上", **SHORT}
NIGHT = re.compile("晚|夜")
THIS_WEEK = re.compile("(?:周|星期|礼拜)[一二三四五六日天末]")
LATE = timedelta(hours=4)          # 「昨天晚上」算到第二天凌晨 4 点
SINCE = re.compile("[以之]后|以来|起|开始|到现在|至今")
UNTIL = re.compile("[以之]?前")
OF = re.compile("的(?!时候|时|话|那)")                                             # 「三点的会」「5 号的机票」
HALF = re.compile("这?个?时候|这时|假期?|长假|期间|前后|左右|附近")                   # 「去年这个时候」「国庆假期」：只认出前半截
BEFORE = re.compile(r"(?:\d\s*年|\d\s*月|\d\s*[-/.]|公元)\s*$")                       # 「9999 年 12 月 31 日」「13 月 5 号」：前面那截不成日子，只认出后面的
AFTER = re.compile(r"[-/.]\d|\s*\d+\s*(?:点|:\d)|\s*[\d一二两三四五六七八九十]+\s*[号日](?!\s*[楼线院馆店门机桌车房])")        # 「昨天 25 点」「2026-12-32」：后面那截不成
VAGUE = re.compile(r"前[一二两三几\d]+[天周]$")                                    # 「前两天」：JioNLP 给的是别的几天
EVERY = re.compile("每[次周天个逢]|一般|通常|平时")
NUMBERED = re.compile(r"\d{1,2}[号日]|(?:\d{1,2}|[一二两三四五六七八九十]{1,3})(?:点.{0,3}|:\d\d)")     # 光是「2 号」「三点」「8 点半」
ASKS = re.compile("$|[,。.?!、:;的我你他她它咱有要去在和跟做干看忙见聊买吃写还都又呢吗]|交(?!换)|几点|什么|哪|谁|那天|当天")  # 后面是这些才是在问那时候
MEETS = re.compile("例会|组会|早会|晚会|会议|会(?![有不要去来])|.{0,3}课")
CLOCK = re.compile(r"(?:\d|[一二两三四五六七八九十])(?:点|:\d\d)")
PART = re.compile("早|晨|上午|中午|正午|下午|午后|傍晚|晚|夜|凌晨")
IN_24 = re.compile(r"(?<!\d)(?:0\d|1[3-9]|2\d)(?=点|:)|十[三四五六七八九]点|二十[一二三四]?点")        # 「08:30」「15 点」：写的是 24 小时的
HALF_DAY = timedelta(hours=12)


def asked_span(question: str, now: datetime, past: bool) -> tuple[datetime, datetime, str, tuple[datetime, datetime] | None] | None:
    """他问的话里说的那段时间（「昨天晚上」「上周三下午」「上个周末」「12 月 6 号」「下周三」）→ 起、止、他的说法、中间不算的一段。
    话里没说、说了不止一段、只说了一段时长（「这两周」）、「上周五以前」、只认出半截（「去年这个时候」「国庆假期」）、说的是一样东西
    （「2 号楼」「三点的会」「周一的例会」）：None，照模型定的查。JioNLP 认，这里补几处：晚上算到第二天
    凌晨 4 点；「最近三天」从那天零点算起；周末是星期六、日两天（它只给星期日）；「上周五以后」到现在为止；光说「周五」「周末」它给还没到的那个，past（定查什么
    的模型说问的是过去）时挪到上一个；「1 月 8 号」没说哪年，它给今年的：离现在 9 个月以上了，是明年的（问的是那天做了什么，还是今年的）。止可以在现在以后（「这周」「下周三」）。
    钟点没说上午下午的（「昨天三点」）说不准是哪个：起是上午那段的开始，止是下午那段的结束，中间不算的一段是两段之间；没说哪天的是今天的两个，
    都还没到而问的是过去的是昨天的，都过了而问的是以后的是明天的。
    now 带着他那里的时区（ZoneInfo）：起止按那一天那里的钟换算，夏天的一天冬天问也是那天的零点到零点。"""
    q = flat(question)
    for a, b in ASKED.items():
        q = q.replace(a, b)
    base = now.replace(tzinfo=None)
    found = [x for x in jionlp.ner.extract_time(q, time_base=base, with_parsing=True) if x["type"] in ("time_point", "time_span")]
    if len(found) != 1:
        return None
    said, (start, end) = found[0]["text"], found[0]["detail"]["time"]
    rest = q[found[0]["offset"][1]:]
    if UNTIL.match(rest) or OF.match(rest) or HALF.match(rest) or VAGUE.search(said) or EVERY.search(q) or BEFORE.search(q[:found[0]["offset"][0]]) or AFTER.match(rest):
        return None
    if NUMBERED.fullmatch(said) and not ASKS.match(rest) and not SINCE.match(rest) or THIS_WEEK.match(said) and MEETS.match(rest):
        return None
    if start in (None, "inf", "-inf") or end in (None, "inf", "-inf"):
        return None
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if b.second == 59:
        b += timedelta(seconds=1)
    if a > base and past and THIS_WEEK.match(said):
        a, b = a - timedelta(days=7), b - timedelta(days=7)
    if "周末" in said and b - a == timedelta(days=1):
        a -= timedelta(days=1)
    if NIGHT.search(said) and b.time() == datetime.min.time():
        b += LATE
    if b < base - timedelta(days=270) and "年" not in said and not (past and re.search("了|过|在[干做看忙]", question)):
        a, b = a + relativedelta(years=1), b + relativedelta(years=1)
    either = CLOCK.search(said) and not PART.search(said) and not IN_24.search(said) and 1 <= a.hour <= 12
    if either and (b == base or b - a >= HALF_DAY or SINCE.search(said) or UNTIL.search(said) or SINCE.match(rest)):       # 「8 点以后」：说不准从哪个 8 点起
        return None
    if a < base and (m := SINCE.match(rest)):
        said, b = said + m[0], base
    if b == base and b - a >= timedelta(days=1):         # 「最近三天」它从三天前的这个钟点算起：从那天零点算
        a = a.replace(hour=0, minute=0, second=0)
    gap = None
    if either:
        if not re.search("天|号|日|周|星期|礼拜|月|年|节|旦", said):
            day = timedelta(days=-1 if past and a > base else 1 if not past and b + HALF_DAY <= base else 0)
            a, b = a + day, b + day
        gap, b = (b, a + HALF_DAY), b + HALF_DAY
    a, b, *gap = (x.replace(tzinfo=now.tzinfo) for x in (a, b, *(gap or ())))
    return a, b, said, tuple(gap) or None


def days_ahead(a: datetime | None, b: datetime | None, now: datetime, most: int) -> list[date]:
    """a 到 b 里还没过完的每一天（今天也算）；没有 a、b、都过去了的、超过 most 天的：空的。"""
    if a is None or b is None or b <= now:
        return []
    first, last = max(a.astimezone(now.tzinfo), now).date(), (b.astimezone(now.tzinfo) - timedelta(seconds=1)).date()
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
DATE_DOW = re.compile(r"(?<!\d)" + _DATE + r"(\s*[日号]?\s*[（(，,]?\s*(?:(?:今|昨|前|明|后)天[，,、]?\s*)?)" + _DOW)
DOW_DATE = re.compile(r"(?<!不是)(?<!不在)(?<!不是在)(?<![上这本下])" + _DOW + r"(?:\s*[（(]\s*|[，,]?\s*(?:也就是|就是|即)\s*|\s*是\s*)" + _DATE
                      + r"(?!\s*[日号]?\s*[（(，,]?\s*(?:[今昨前明后]天[，,、]?\s*)?(?:星期|周|礼拜))")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


SAID_DOW = re.compile(r"(?<![上下这本每逢个（(\d日])(?<!\d )(?<![周期拜][一二三四五六日天][到至])" + _DOW + r"(?!\s*[）)]|\s*[（(]?\s*\d{1,2}(?:-\d|\s*月))")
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
# 写着的日子：（正则，年、月、日、一段里先写的那一天各是第几组；没有的是 0）
_NAMED = [(re.compile(rx, re.I), at) for rx, at in (
    (rf"(?:(20\d\d)\s*年\s*)?(?<!\d)(1[0-2]|0?[1-9])\s*月\s*(?:{_D}\s*[日号]?\s*(?:[（(][^）)]{{0,4}}[）)])?\s*(?:[–—~～-]|至|到)\s*)?{_D}(?!\d|\s*月)", (1, 2, 4, 3)),
    (rf"(?<!\d)(20\d\d)-(1[0-2]|0[1-9])-{_D}(?!\d)", (1, 2, 3, 0)),
    (rf"(?<![\d/]){_D}/(1[0-2]|0?[1-9])/(20\d\d)(?!\d)", (3, 2, 1, 0)),
    (rf"(?<![\d:.£$])(?:{_D}(?:st|nd|rd|th)?\s*(?:[–—-]|to)\s*)?{_D}(?:st|nd|rd|th)?[ -](?:of )?({_MONTH})(?![a-z])\.?(?:,? (20\d\d))?", (4, 3, 2, 1)),
    (rf"(?<![a-z])({_MONTH})\.?[ -](?:{_D}(?:st|nd|rd|th)?\s*[–—-]\s*)?{_D}(?:st|nd|rd|th)?(?!\d|:\d)(?:,? (20\d\d))?", (4, 1, 3, 2)),
    (rf"(?<![\d月./:：第路街巷弄道栋楼座（(–—~～至到-])(?<![月第路街巷弄道栋楼座–—~～至到-]\s){_D}\s*[号日](?![\d楼线院馆店门机桌车房内]|\s*(?:[–—~～-]|至|到)\s*\d)", (0, 0, 1, 0)),
    (rf"(?<![\d.:]){_D}(?:st|nd|rd|th)(?![a-z])(?! (?:of )?(?:{_MONTH})| (?:floor|century|place|birthday|anniversary))", (0, 0, 1, 0)))]
_AWAY = {"大后天": 3, "后天": 2, "明天": 1, "明日": 1, "明早": 1, "明晚": 1, "tomorrow": 1}
AWAY = re.compile("(?<!大)后天|" + "|".join(k for k in _AWAY if k != "后天"), re.I)


def _on(y: int, mo: int, d: int) -> date | None:
    with contextlib.suppress(ValueError):
        return date(y, mo, d)
    return None


def named_days(text: str, day: date, spoken: bool = False) -> list[tuple[str, date]]:
    """day 那天的记录里说到了哪几天：[（原文的写法, 哪一天）]。认「12 月 14 日」「14 号」「Mon 14 Dec」「the 14th」「2026-12-14」「14/12/2026」，
    一段的（「23–26 Dec」「26 Dec – 28 Dec」）每一天都算，和 said_weekdays 认的「下周三」「Friday」；spoken（聊天、口述，时间就是说的那一刻）：
    「明天」「后天」也算。没写年的取离 day 最近的那一年；只写了几号的取 day 以后（含当天）最早的那一个。"""
    got = []
    for rx, (y, mo, d, first) in _NAMED:
        for m in rx.finditer(text):
            n = int(m[d])
            if not mo:
                months = [day + relativedelta(day=1, months=k) for k in range(3)]
                on = next((x for q in months if (x := _on(q.year, q.month, n)) and x >= day), None)
            else:
                k = int(m[mo]) if m[mo].isdigit() else [x.lower() for x in MONTHS].index(m[mo][:3].lower()) + 1
                on = min((x for q in ([int(m[y])] if m[y] else (day.year - 1, day.year, day.year + 1)) if (x := _on(q, k, n))),
                         key=lambda x: abs(x - day), default=None)
            if on:
                a = first and m[first] and int(m[first]) < n and int(m[first])
                got += [(m.start(), m.end(), m[0].strip(), on - timedelta(days=i)) for i in range(n - a + 1 if a else 1)]
    got.sort(key=lambda x: x[:2])
    out = [(said, on) for _, _, said, on in got]
    for (_, end, said, a), (start, _, _, b) in zip(got, got[1:]):
        if 1 < (b - a).days <= 31 and re.fullmatch(r"\s*[日号]?\s*(?:[（(][^）)]{0,4}[）)])?\s*(?:[–—~～-]|至|到|to)\s*(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\s*)?", text[end:start], re.I):
            out += [(said, a + timedelta(days=i)) for i in range(1, (b - a).days)]
    out += _weekdays(text, day).items()
    return out + [(m[0], day + timedelta(days=_AWAY[m[0].lower()])) for m in AWAY.finditer(text) if spoken]


def day_words(d: date) -> tuple[list[str], list[str]]:
    """全文检索里找说到 d 那天的记录用的词：（写着日子的，「周三」「Wednesday」「明天」这种要看是哪天说的）。搜到的再用 named_days 核。"""
    nth = {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10 if d.day not in (11, 12, 13) else 0, "th")
    en = [x for k in dict.fromkeys((str(d.day), f"{d.day:02}")) for mon in dict.fromkeys((f"{d:%b}", f"{d:%B}")) for x in (f"{k}-{mon}", f"{mon}-{k}")]
    return ([*dict.fromkeys(f"{mo}月{x}" for mo in (str(d.month), f"{d.month:02}") for x in (str(d.day), f"{d.day:02}")), f"{d.day}号", f"{d.day}日", f"{d.day}{nth}", *en,
             f"{d:%Y-%m-%d}", f"{d:%d/%m/%Y}", f"{d.day}/{d.month}/{d.year}"],
            [*(f"{w}{DAYS[d.weekday()]}" for w in ("周", "星期", "礼拜")), *(["周天", "星期天", "礼拜天"] if d.weekday() == 6 else []), ENGLISH_DOW[d.weekday()], *_AWAY])


def fix_dates(text: str, now: datetime, source: str) -> str:
    """回答里日期和星期几对不上的（「12 月 8 日（星期三）」「周日（12 月 14 日）」「12 月 16 日（下周二）」），照日历改对。哪个是对的看
    source（给模型看的资料）：日期是资料里原样写着的，改星期几；日期是它从资料里的「周日」算出来的，改日期（说了上周、下周的取那一周的，
    没说的取离它最近的那个星期几）。资料里日期旁边就写着星期几的不算数：程序写的，照抄错不了。没写年的取离现在最近的那一年；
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

    def written(t: datetime) -> bool:
        m = MONTHS[t.month - 1]
        return bool(re.search(rf"(?<!\d)(?:{t.month}\s*月\s*{t.day}(?!\d)|{t:%m-%d}(?!\d)|0?{t.day}\s*(?:st|nd|rd|th)?\s+{m}|{m}[a-z]*\s+0?{t.day}(?!\d))",
                              loose, re.I))

    def right(m: re.Match, date_first: bool) -> str:
        g = m.groups()
        (year, mo, gap, d, mo2, d2), (which, name, w) = (g[:6], g[7:]) if date_first else (g[3:], g[:3])
        some, want = days(year, mo or mo2, d or d2), DAYS.index(w.replace("天", "日"))
        if not some or flat(m[0]) in copied or any(x.weekday() == want and f"{x:%Y-%m-%d}" in source for x in some):
            return m[0]
        t = some[0]
        if t.weekday() == want and (not which or (t - monday).days // 7 == WEEKS[which] or f"{which}{name}{w}是 {t:%m-%d}" in source):
            return m[0]
        if date_first and (written(t) or not re.search(f"(?:星期|周|礼拜){w}", loose)):
            week = {-1: "上", 0: "这", 1: "下"}.get((t - monday).days // 7, "") if which else ""
            return m[0][:-len(which + name + w)] + week + name + DAYS[t.weekday()]
        t = monday + timedelta(days=7 * WEEKS[which] + want) if which else t + timedelta(days=(want - t.weekday() + 3) % 7 - 3)
        old, new = (f"{mo}{gap}{d}", f"{t.month}{gap}{t.day}") if mo else (f"{mo2}-{d2}", f"{t:%m-%d}")
        return m[0].replace(old, new, 1)
    return DOW_DATE.sub(lambda m: right(m, False), DATE_DOW.sub(lambda m: right(m, True), text))


def local_zone() -> str:
    """这台 Mac 的时区名（/etc/localtime 指向的 zoneinfo 文件）。"""
    return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]


def flat(s: str) -> str:
    """NFKC、去掉空白：比原话、交给 JioNLP 之前都先这样。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


@dataclass
class When:
    due: datetime | None                     # 带时区；None：没说清。重复的：第一次
    how: dict = field(default_factory=dict)  # 怎么算的：交给 JioNLP 的写法、它的结果、用了哪条规则；没说清时 why
    repeat: dict | None = None               # 重复的：{"text": 显示用的一句, "rule": RRULE, "until_ms": 截止或 null}


def _point(res: dict, base: datetime, clocks: dict | None = None) -> tuple[datetime | None, str, dict | None]:
    """JioNLP 的一个结果 → 一个时刻（不带时区，和 base 同一个钟）、用的规则、照的习惯（rules.clocks；没照是 None）。"""
    kind, t = res["type"], res["time"]
    if kind == "time_delta":
        if set(t) - {"week", "day", "hour", "minute", "second"}:
            return None, "说的是一段时长，不是时刻", None
        return base + timedelta(**{f"{k}s": v for k, v in t.items()}), "一段时长：从现在起算", None
    if kind == "time_period":
        if not t.get("point"):
            return None, "重复的说法里没有时刻", None
        t = t["point"]["time"]
    start, end = t
    if start in (None, "inf", "-inf"):
        return None, "没有开始的时刻", None
    s = datetime.fromisoformat(start)
    e = None if end == "inf" else datetime.fromisoformat(end)
    if e is not None and e - s > timedelta(days=1):
        return None, "说的是超过一天的一段时间", None
    rule = None
    if s.time() == datetime.min.time() and (e is None or (e.date() == s.date() and e.hour == 23 and e.minute == 59)):
        rule = "time"
        if rule not in (clocks or {}):
            return s.replace(hour=9), "只说了哪天：取上午 9 点", None
    elif e is not None and (s.hour, e.hour) in PARTS and e - s >= timedelta(hours=1, minutes=50):
        rule = PART_RULE.get((s.hour, e.hour))
        if rule not in (clocks or {}):
            return s.replace(hour=PARTS[(s.hour, e.hour)], minute=0, second=0), "只说了时段：取这个时段的常用钟点", None
    if rule is None:
        return s, "取开始的时刻", None
    h, m, habit = clocks[rule]
    what = "只说了哪天" if rule == "time" else "只说了时段"
    return s.replace(hour=h, minute=m, second=0), f"{what}：按你的习惯取 {h:02d}:{m:02d}", habit


def _habit(how: dict, habit: dict | None) -> None:
    if habit is not None:
        how["habit"] = {"id": habit["id"], "line": habit["line"]}


def _deadline(core: str, by: str, text: str, said: str, now: datetime, clocks: dict | None) -> When | None:
    """截止 → 提醒的时刻（规矩见开头）。core：去掉「前」「之内」这类字以后的那截；by：怎么认出是截止的（「前」：以「前」结尾；
    model：摘提醒的模型说是）。core 认不成时刻、时段、日子、一段时长或一段日子：不算截止，返回 None，照普通的说法算。
    以「前」结尾、core 是一段时长（「两小时前」「三天前」）：说的是过去，没说清。"""
    core = MONTH_END.sub("这个月底", LATEST.sub("", core))
    d = parse(core, now)
    res, rule = d.how.get("result"), d.how.get("rule", "")
    base = now.replace(tzinfo=None, microsecond=0)
    how: dict = {"said": said, "parsed_as": text, "parser": PARSER, "deadline_of": core, "deadline_by": by, "result": res}
    delta = res is not None and res["type"] == "time_delta"
    if delta and by == "前":
        return When(None, {**how, "rule": "说的是过去的时刻", "why": "说的是过去的时刻"})
    if d.how.get("repeat"):                           # 「每天晚上十点前」整个写进了 when：交给重复的那一套（judge 再调 repeating）
        return d
    t = res["time"] if res and res["type"] in ("time_point", "time_span") and res["time"][0] not in (None, "inf", "-inf") \
        and res["time"][1] not in (None, "inf") else None
    end, day, first = None, None, ""                  # 带钟点的截止、只说了哪天的截止（二选一），写进 rule 的头一截
    if t and "底" in core:                            # 「月底前」「年底之前」：最后一天
        day = datetime.fromisoformat(t[1]).date()
    elif t and ("周末" in core or datetime.fromisoformat(t[1]) - datetime.fromisoformat(t[0]) > timedelta(days=1)):
        a, b = datetime.fromisoformat(t[0]).date(), datetime.fromisoformat(t[1]).date()
        a = b - timedelta(days=1) if "周末" in core else a          # JioNLP 的「周末」只有星期日
        day, first = (a, "截止是一段日子：取第一天；") if by == "前" else (b, "截止是一段日子：取最后一天；")
    elif delta:
        u = res["time"]
        if set(u) - {"year", "month", "week", "day", "hour", "minute", "second"} or any(
                u.get(k, 0) != int(u.get(k, 0)) for k in ("year", "month")):
            return None                               # 「半个月」：认不出
        e = base + relativedelta(**{f"{k}s": int(v) if k in ("year", "month") else v for k, v in u.items()})
        if e - base < timedelta(hours=48):
            end = e
        else:
            day, first = e.date(), "截止是一段时长：从现在算到那天；"
    elif rule.startswith("取开始的时刻"):
        if d.due is None:
            return When(None, {**how, "rule": "截止的时刻已经过了", "why": "截止的时刻已经过了"})
        end = d.due.replace(tzinfo=None)
    elif rule.startswith("只说了时段"):              # 截止取这个时段的开始（偏向未来再算过的取再算的那一段）
        if d.due is None:
            return When(None, {**how, "rule": "截止的时刻已经过了", "why": "截止的时刻已经过了"})
        end, first = datetime.fromisoformat((d.how.get("result_future") or res)["time"][0]), "截止只说了时段：取开始的时刻；"
        if end <= base:
            return When(None, {**how, "rule": "截止的时刻已经过了", "why": "截止的时刻已经过了"})
    elif rule.startswith("只说了哪天"):
        day = datetime.fromisoformat(res["time"][0]).date()
        if day < base.date() and d.due is not None:
            day = d.due.date()                        # 星期三说「周一前」：下周一（偏向未来再算的那次）
    else:
        return None
    lead = (clocks or {}).get("lead")
    if end is not None:
        how["deadline"] = end.isoformat()
        mid = base + (end - base) / 2
        if lead and end - timedelta(hours=lead[0]) > base:
            due, how["rule"] = end - timedelta(hours=lead[0]), f"{first}说的是截止时间：按你的习惯提前 {span(lead[0])}"
            how["lead_habit"] = {"id": lead[2]["id"], "line": lead[2]["line"]}
        elif not lead and end - base >= timedelta(hours=2):
            due, how["rule"] = end - timedelta(hours=1), f"{first}说的是截止时间：提前 1 小时"
        else:
            gone = f"按你的习惯提前 {span(lead[0])}已经过了" if lead else "离截止不到 2 小时"
            due, how["rule"] = mid.replace(microsecond=0), f"{first}说的是截止时间：{gone}，定在现在和截止的正中间"
        return When(due.replace(tzinfo=now.tzinfo), how)
    how["deadline"] = day.isoformat()
    days = max(1, -(-lead[0] // 24)) if lead else 1
    h, m, habit = (clocks or {}).get("time") or (9, 0, None)
    due = datetime.combine(day - timedelta(days=days), datetime.min.time()).replace(hour=h, minute=m)
    first += f"说的是截止的那天：按你的习惯提前 {days} 天" if lead else "说的是截止的那天：定在前一天"
    how["rule"] = first + ("；只说了哪天：取上午 9 点" if habit is None else f"；只说了哪天：按你的习惯取 {h:02d}:{m:02d}")
    if lead:
        how["lead_habit"] = {"id": lead[2]["id"], "line": lead[2]["line"]}
    if due <= base:
        return When(None, {**how, "why": "截止的前一天已经过了"})
    _habit(how, habit)
    return When(due.replace(tzinfo=now.tzinfo), how)


def span(hours: int) -> str:
    """24 → 1 天，2 → 2 小时。"""
    return f"{hours // 24} 天" if hours % 24 == 0 else f"{hours} 小时"


def parse(said: str, now: datetime, clocks: dict | None = None, deadline: bool = False) -> When:
    """said：说时间的原话；now：消息到达的时刻（带消息的时区）。clocks：管着默认钟点的习惯（rules.clocks；
    lead 是截止的事提前几小时）。deadline：摘提醒的模型说这是截止。截止的规矩见开头。"""
    text = flat(said)
    for k, v in SHORT.items():
        text = text.replace(k, v)
    how: dict = {"said": said, "parsed_as": text, "parser": PARSER}
    if PAST.fullmatch(text):
        return When(None, {**how, "rule": "说的是过去的时刻", "why": "说的是过去的时刻"})
    if m := DEADLINE.fullmatch(text):
        if (w := _deadline(m[1], "前", text, said, now, clocks)) is not None:
            return w
    elif deadline and (w := _deadline((WITHIN.fullmatch(text) or [None, text])[1], "model", text, said, now, clocks)):
        return w
    base = now.replace(tzinfo=None, microsecond=0)

    def run(future: bool) -> tuple[datetime | None, str, dict | None, dict | None]:
        try:
            res = jionlp.parse_time(text, time_base=base, ret_future=future)
        except ValueError as e:              # JioNLP 认不出就抛 ValueError
            return None, f"认不出：{e}"[:200], None, None
        due, rule, habit = _point(res, base, clocks)
        return due, rule, {"type": res["type"], "time": res["time"]}, habit

    due, rule, res, habit = run(False)
    how.update(result=res, rule=rule)
    if due is not None and due <= base:
        if not DAY.search(text) and due.hour < 12 and not MORNING.search(text) and due + timedelta(hours=12) > base:
            due, how["rule"] = due + timedelta(hours=12), rule + "；已经过了，没说哪天、没说上午：挪到晚上"
        elif "今天" in text:                  # 说了今天（今晚）又已经过了：不往后挪（JioNLP 偏向未来时会挪到明天）
            due, how["why"] = None, "说的时刻已经过了"
        else:
            due, rule, res, habit = run(True)
            how.update(result_future=res, rule=f"{how['rule']}；已经过了，按偏向未来再算：{rule}")
            if due is not None and due <= base:
                due, how["why"] = None, "说的时刻已经过了"
    if due is None:
        how.setdefault("why", how["rule"])
        return When(None, how)
    if res and res["type"] == "time_period":
        how["repeat"] = True
    _habit(how, habit)
    return When(due.replace(tzinfo=now.tzinfo), how)


# ───────────── 重复的提醒 ─────────────

REPEAT_SHORT = {"每晚": "每天晚上", "每早": "每天早上", "天天": "每天", "每日": "每天", "每个月": "每月", "每个星期": "每周",
                "每星期": "每周", "每礼拜": "每周", "每个周": "每周", "每个工作日": "工作日", "每个周末": "周末"}


def same(s: str) -> str:
    """比是不是原话时用：flat，再把一样意思的简写写全（「每晚」「今晚」……），模型写成全称也算原话。"""
    s = flat(s)
    for k, v in {**SHORT, **REPEAT_SHORT}.items():
        s = s.replace(k, v)
    return s


DATE_PREFIX = re.compile(r"(?:今天|明天|后天|大后天|下?周[一二三四五六日天]|星期[一二三四五六日天]|[0-9]+月[0-9]+[日号]|[0-9]+[日号])")
CLOCK = re.compile(r"[0-9一二三四五六七八九十两]+点|[0-9]+:[0-9]{2}")
PERIOD = re.compile("早上|上午|中午|下午|晚上|凌晨|傍晚")     # 日子和摘出的时间中间只隔着它，也接回去


def verbatim(said: str, text: str) -> bool:
    """said 是不是 text 里的原话（按 same 比）。「明天早上8点和晚上8点」里摘出「明天晚上8点」也算：
    开头的日子和后面的时刻各自是原话。"""
    s, t = same(said), same(text)
    if s in t:
        return True
    m = DATE_PREFIX.match(s)
    return bool(m) and m.group(0) in t and s[m.end():] in t


def date_before(said: str, text: str) -> str | None:
    """摘出的时间里没有日子、原话里它前面紧挨着一个日子：返回那个日子（模型摘的时候丢了），不然 None。日子和它中间只隔着
    一个时段词（PERIOD）的，连这个词一起返回（「明晚8点」摘成「8点」：返回「明天晚上」）。
    重复的说法（带「每」）不接；这几个字在原话里不止一处的不接（不知道是哪一处）。"""
    s, t = same(said), same(text)
    if DAY.search(s) or "每" in s or t.count(s) != 1:
        return None
    m = re.search(f"({DATE_PREFIX.pattern})({PERIOD.pattern})?{re.escape(s)}", t)
    return m and m[1] + (m[2] or "")


def split_times(said: str) -> list[str]:
    """一句里的几个时刻拆开：「早晚8点」→ 早上8点、晚上8点；「早上7点和晚上10点」「上午9点、下午3点」→ 各一个，
    开头说了哪天的，后面几个也带上（「明天早上8点和晚上8点」）。只有一个时刻的原样一个。"""
    s = flat(said)
    if m := re.fullmatch(r"(.*?)早晚各?(.*)", s):
        return [f"{m[1]}早上{m[2]}", f"{m[1]}晚上{m[2]}"]
    parts = [p for p in re.split(r"[和、跟及与,，]|还有", s) if p]
    if len(parts) < 2 or not all(CLOCK.search(p) for p in parts):
        return [said]
    day = DATE_PREFIX.match(parts[0])
    return [parts[0], *(p if DAY.search(p) or not day else day.group(0) + p for p in parts[1:])]
WORKDAYS = re.compile("工作日|(?:周|星期|礼拜)一到(?:周|星期|礼拜)?五")
WEEKDAY_RUN = re.compile(r"(?:周|星期|礼拜)([一二三四五六日天](?:[、，,和及与]?[一二三四五六日天])*)")
FREQ = {"second": SECONDLY, "minute": MINUTELY, "hour": HOURLY, "day": DAILY, "month": MONTHLY, "year": YEARLY}


def _until(said: str, base: datetime) -> datetime | None:
    """截止的说法 → 那一段的最后一刻（不带时区）。认不出 None。"""
    text = re.sub(r"^(?:到|直到)|(?:为止|之前|以前|前)$", "", flat(said))
    if text.endswith("月底") and not text.startswith(("本", "这", "下", "上")) and len(text) == 2:
        text = "本月底"
    try:
        res = jionlp.parse_time(text, time_base=base)
    except ValueError:
        return None
    if res["type"] == "time_delta":
        return _point(res, base)[0]
    if res["type"] not in ("time_point", "time_span") or res["time"][1] in (None, "inf"):
        return None
    return datetime.fromisoformat(res["time"][1])


def describe(r: rrule, workdays: bool, weekend: bool, until: datetime | None) -> str:
    """显示用的一句：每天 08:00、每周一、三、五 07:00、工作日 18:00、每月 1 日 09:00、每 3 小时……，到 12 月 13 日为止。"""
    start, n, hm = r._dtstart, r._interval, f"{r._dtstart:%H:%M}"
    days = "、".join(DAYS[d] for d in sorted(r._byweekday or [start.weekday()]))
    text = {
        DAILY: "工作日 " + hm if workdays else ("每天 " if n == 1 else f"每 {n} 天 ") + hm,
        WEEKLY: "周末 " + hm if weekend else (f"每周{days} " if n == 1 else f"每 {n} 周的周{days} ") + hm,
        MONTHLY: ("每月" if n == 1 else f"每 {n} 个月的") + (
            f" {start.day} 日 {hm}" if not r._bynmonthday else "最后一天 " + hm if r._bynmonthday == (-1,)
            else f"倒数第 {-r._bynmonthday[0]} 天 {hm}"),
        YEARLY: f"每年 {start.month} 月 {start.day} 日 {hm}",
        HOURLY: "每小时" if n == 1 else f"每 {n} 小时",
        MINUTELY: f"每 {n} 分钟",
        SECONDLY: f"每 {n} 秒",
    }[r._freq]
    if until is not None:
        text += f"，到 {until.month} 月 {until.day} 日" + ("" if f"{until:%H:%M}" == "23:59" else f" {until:%H:%M}") + "为止"
    return text


def repeat_obj(r: rrule, tz, text: str) -> dict:
    """存进提醒的 repeat：显示用的一句、规则（DTSTART 和 RRULE 两行，当地的钟）、截止（毫秒，没有 null）。"""
    until = r._until and int(r._until.replace(tzinfo=tz).timestamp() * 1000)
    return {"text": text, "rule": str(r), "until_ms": until}


def repeating(repeat_said: str, when_said: str | None, until_said: str | None, now: datetime,
              clocks: dict | None = None, deadline: bool = False) -> When:
    """重复的提醒：重复的说法、时刻、截止（都是原话）→ 第一次的时刻和规则。now 带消息的时区。clocks、deadline 见 parse。
    每次是个截止（以「前」结尾，或模型说是）：每次往前挪，规矩见开头。"""
    base = now.replace(tzinfo=None, microsecond=0)
    rep, at = flat(repeat_said), flat(when_said or "")
    for k, v in REPEAT_SHORT.items():
        rep, at = rep.replace(k, v), at.replace(k, v)
    k = next((k for k in range(min(len(rep), len(at)), 0, -1) if rep.endswith(at[:k])), 0)
    text = rep if at in rep else at if rep in at else rep + at[k:]      # 「每天晚上」+「晚上10点」：叠着的只留一份
    cut = DEADLINE.fullmatch(text) or (WITHIN.fullmatch(text) if deadline else None)
    due_by = bool(cut) or deadline                   # 每次是个截止
    if due_by:
        text = LATEST.sub("", cut[1] if cut else text)
    workdays, weekend = bool(WORKDAYS.search(text)), "周末" in text
    days = sorted({DAYS.index(c if c != "天" else "日") for run in WEEKDAY_RUN.findall(text) for c in run if c in DAYS + "天"})
    query = WORKDAYS.sub("", text)
    if workdays:
        query = "每天" + query.removeprefix("每天")
    how: dict = {"said": [repeat_said, when_said, until_said], "parsed_as": query, "parser": PARSER}

    def unclear(why: str) -> When:
        return When(None, {**how, "why": why})
    try:
        res = jionlp.parse_time(query, time_base=base)
    except ValueError:
        return unclear("没认出多久重复一次")
    how["result"] = {"type": res["type"], "time": res["time"]}
    if res["type"] != "time_period" or len(res["time"]["delta"]) != 1:
        return unclear("没认出多久重复一次")
    (unit, n), point = next(iter(res["time"]["delta"].items())), res["time"]["point"]
    if unit not in FREQ or n != int(n) or n < 1:
        return unclear("没认出多久重复一次")
    freq, n = FREQ[unit], int(n)
    if freq == DAILY and n % 7 == 0 and (days or weekend):
        freq, n = WEEKLY, n // 7
    habit = None
    if point is None:
        if freq not in (SECONDLY, MINUTELY, HOURLY):
            return unclear("没说几点")
        start, rule = base, "按小时、分钟重复：从现在起算"
    else:
        start, rule, habit = _point({"type": "time_point", "time": point["time"]}, base, clocks)
        if start is None:
            return unclear("没说清从哪天、几点")
    byweekday = (0, 1, 2, 3, 4) if workdays else (5, 6) if weekend else tuple(days) if len(days) > 1 else None
    if byweekday:                                    # 哪几天由规则定：从今天这个钟点起（JioNLP 的样板日子可能在第一天之后）
        start = base.replace(hour=start.hour, minute=start.minute, second=start.second)
    if workdays:
        freq, n = DAILY, 1
    bymonthday = None
    if due_by and point is not None:
        lead = (clocks or {}).get("lead")

        def back_days(back: int) -> None:            # 规则往前挪几天：星期几各往前挪，每月的日子挪过了月初是上个月末（负数）
            nonlocal byweekday, bymonthday, freq, workdays, weekend
            if byweekday and back:                   # 工作日、周末挪过以后不再是工作日、周末：写成每周的那几天
                byweekday = tuple(sorted((d - back) % 7 for d in byweekday))
                freq, workdays, weekend = WEEKLY, False, False
            if freq == MONTHLY and start.day - back < 1:
                bymonthday = start.day - back - 1    # 「每月 1 号前」：每月最后一天（-1）
        if rule.startswith("只说了哪天"):            # 每次提前几天，钟点照“没说几点”的（_point 已经定了）
            how["deadline_every"] = describe(rrule(freq, interval=n, dtstart=start, byweekday=byweekday), workdays, weekend,
                                             None).rsplit(" ", 1)[0]
            back = max(1, -(-lead[0] // 24)) if lead else 1
            back_days(back)
            start -= timedelta(days=back)
            first = f"说的是截止的那天：按你的习惯提前 {back} 天" if lead else "说的是截止的那天：定在前一天"
        else:
            if rule.startswith("只说了时段"):        # 截止取这个时段的开始（「每天晚上前」：18 点）
                s = datetime.fromisoformat(point["time"][0])
                start, habit = start.replace(hour=s.hour, minute=s.minute, second=0), None
            how["deadline_every"] = describe(rrule(freq, interval=n, dtstart=start, byweekday=byweekday), workdays, weekend, None)
            hours = lead[0] if lead else 1
            moved = start - timedelta(hours=hours)
            back_days((start.date() - moved.date()).days)   # 提前以后到了前一天：连日子一起挪（「每天凌晨零点半前」是每天 23:30）
            start = moved
            first = f"说的是截止时间：按你的习惯提前 {span(hours)}" if lead else "说的是截止时间：提前 1 小时"
            if rule.startswith("只说了时段"):
                first, rule = "截止只说了时段：取开始的时刻", first
        rule = f"{first}；{rule}"
        if lead:
            how["lead_habit"] = {"id": lead[2]["id"], "line": lead[2]["line"]}
    until = None
    if until_said:
        until = _until(until_said, base)
        if until is None:
            return unclear("没认出到什么时候为止")
    r = rrule(freq, interval=n, dtstart=start, until=until, byweekday=byweekday, bymonthday=bymonthday)
    first = r.after(base)
    if first is None:
        return unclear("截止的时候已经过了")
    how["rule"] = rule
    _habit(how, habit)
    text = describe(r, workdays, weekend, until)
    return When(first.replace(tzinfo=now.tzinfo), how, repeat_obj(r, now.tzinfo, text))


def next_time(repeat: dict, tz: str, after: datetime) -> datetime | None:
    """重复的提醒在 after（带时区）之后的下一次；规则用完了（过了截止）None。"""
    z = zone(tz)
    n = rrulestr(repeat["rule"]).after(after.astimezone(z).replace(tzinfo=None))
    return n and n.replace(tzinfo=z)


def cli_repeat(spec: str, first: datetime, until: datetime | None) -> dict:
    """命令行 --repeat：daily、weekdays、weekly、monthly，或「数字 + s/m/h/d/w」（每隔多久）。从 first（带时区）那一次起。"""
    m = re.fullmatch(r"([0-9]+)([smhdw])", spec)
    start, u = first.replace(tzinfo=None, microsecond=0), until and until.astimezone(first.tzinfo).replace(tzinfo=None)
    if m:
        freq = {"s": SECONDLY, "m": MINUTELY, "h": HOURLY, "d": DAILY, "w": WEEKLY}[m[2]]
        r = rrule(freq, interval=int(m[1]), dtstart=start, until=u)
    elif spec in ("daily", "weekdays", "weekly", "monthly"):
        r = rrule({"daily": DAILY, "weekdays": DAILY, "weekly": WEEKLY, "monthly": MONTHLY}[spec], dtstart=start, until=u,
                  byweekday=(0, 1, 2, 3, 4) if spec == "weekdays" else None)
    else:
        raise ValueError("--repeat 写成 daily、weekdays、weekly、monthly，或 30s、10m、2h、2d、1w")
    return repeat_obj(r, first.tzinfo, describe(r, spec == "weekdays", False, u))


def bucket(name: str, now: datetime, ask: tuple[int, int, dict, dict | None] | None = None) -> When:
    """推断的跟进：模型挑的档 → 时刻（在 now 的时区里）。离现在不到 30 分钟（比如 20 点以后说「今晚」）就换成明天上午。
    ask：管着跟进在一天里什么时候问的习惯（rules.followup：几点，几分，那条习惯，时段的钟点照的习惯）。有就取不早于上面
    那个时刻的第一个这个钟点：不往前挪（挑「明天晚上」是因为事情在明天下午，习惯是上午问：后天上午，不是明天上午）。"""
    days, hour = BUCKETS[name]
    due = (now + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    rule = f"{name}：{days} 天后 {hour} 点"
    if due <= now + timedelta(minutes=30):
        due, rule = bucket("明天上午", now).due, f"{rule}；离现在不到 30 分钟，换成明天上午"
    how = {"said": name, "rule": rule}
    if ask:
        h, m, habit, part = ask
        at = due.replace(hour=h, minute=m)
        if at < due:
            at += timedelta(days=1)
        how.update(rule=f"{rule}；按你的习惯取不早于它的第一个 {h:02d}:{m:02d}", bucket_due=due.isoformat(),
                   followup_habit={"id": habit["id"], "line": habit["line"]},
                   **({"part_habit": {"id": part["id"], "line": part["line"]}} if part else {}))
        due = at
    return When(due, how)


def zone(name: str) -> ZoneInfo:
    """IANA 时区名 → ZoneInfo；不认识抛 ValueError。"""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError) as e:      # ZoneInfoNotFoundError 是 KeyError；带 .. 之类的是 ValueError
        raise ValueError(f"不认识的时区：{name}") from e
