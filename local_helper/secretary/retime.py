"""改一条提醒的时间：他说新时间的原话 + 那条提醒原来的时刻、重复的规则 → 新的时刻、新的规则（correct.py 调，
docs/秘书后台.md「它怎么学」）。模型只摘原话、判“只这一次还是以后都这样”，日子和钟点全在这里算；认时间照 when.py（JioNLP）。

一次性的（one）、只挪重复的这一次（once）、以后每次都改（every）、跳过某一次（skip）。都一样的几条：
  · 没说哪天的照原来那天，没说几点的照原来几点；只说了时段、原来就在这个时段里的，钟点不变（「周一晚上」：还是 21 点）。
  · 没说上午下午的钟点（「九点」）取离原来最近的那个：早上 8 点的改到早上 9 点，晚上 8 点的改到晚上 9 点；5 点以前的当下午。
    算出来和原来一样的：不动，问他。
    一次性的、说了是哪天的，照字面（「后天八点」是早上 8 点），原来在 18 点以后的才取最近的。
  · 「提前半小时」「晚一个小时」「往后挪一天」从原来的时刻算。

只挪这一次：先认是哪一次（_which）。话里的日子前面有「到」「成」的是要改到的那天，别的是原来的那一次（「下周二的提前到周一」）；
没说是哪一次的是下一次。规则不动，后面加两行：EXDATE（那一次不响）、RDATE（改到的那一次），以后照旧。
今天那次已经响过（「今天先推到晚上」）：只加一次，明天的不动。
以后每次都改：换规则里的钟点、周几、几号；到什么时候为止、隔几周照旧；整个重说了的（「每周一上午十点」）照新的说法。从原来的
下一次那一天（那一周、那个月）起用新的；那天的新时刻已经过了、原来的还没响：原来那次照旧响，之后照新的，一次都不漏。
说了从什么时候起的（「从下周开始」）：那以前的照旧。单独挪过、跳过的几次，只改钟点时都留着。
换不了的（每天的说改到周四、一周好几天的只说一个周几）、一句里好几个时刻、改到的时候已经过了：Unclear，不动，问他。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import jionlp
from dateutil.relativedelta import relativedelta
from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, rrule, rruleset, rrulestr

from . import ledger, when

NUM = "[0-9一二三四五六七八九十两]+"
WEEK = "(?:周|星期|礼拜)"
# 一天或一段日子。前面带「每」的是重复的说法，不算
DAY = re.compile(rf"大后天|今天|明天|后天|(?<!每)(?:这|本|下下?)个?{WEEK}(?!末)[一二三四五六日天]?|(?<!每){WEEK}[一二三四五六日天]"
                 rf"|(?:这|本|下)个?月(?:{NUM}[日号])?|{NUM}月{NUM}[日号]|(?<!每月){NUM}[日号]")
BARE = re.compile(rf"{WEEK}[一二三四五六日天]|{NUM}[日号]")          # 没说哪一周、哪个月的
LENGTH = rf"(?:半|{NUM})个?半?(?:小时|钟头|分钟|刻钟|天|星期|周)"
SHIFT = re.compile(rf"(?:(提前|提早|往前[推挪移提]|早)|推迟|推后|延后|延迟|往后[推挪移延]|晚)[了上个]?({LENGTH})(?!之?以?后)")
AFTER = re.compile(rf"({LENGTH})(?:之后|以后|后)")                   # 「半小时后再提醒」：从现在算
EVERY = re.compile(f"每|{when.WORKDAYS.pattern}")
SINCE = re.compile("以后|往后|从此|开始|起")                         # 有这些字的，说的日子是从哪天起，不是哪一次
FEW = re.compile("[这前后][几两三四五六]天|最近|这阵|这段|暂时")      # 跳过的是哪几天没说清
THIS = re.compile("这一?[次回]")
VAGUE = re.compile("(?:稍微?|再)?[早晚](?:一?[点些]|一?会)儿?")      # 「晚一点」：没说晚多少（JioNLP 会当成凌晨一点）
HALF = re.compile("早|上午|中午|下午|晚|凌晨|傍晚|夜")               # 说了上午下午的
REST = re.compile("[改推挪移放换]到|[改换]成|以后|往后|开始|[从起都就再吧了,]")
FILL = re.compile("那一?[次天]|这一?[次回]|[改推挪移放换延提]到|[改换]成|以后|往后|开始|[的到在从起都就再吧了,]")
OVER, SAME = "改到的时候已经过了", "本来就是这个时候"


class Unclear(Exception):
    """没说清，或者换不成：不动，问他。str 是原因。"""


@dataclass
class Day:
    """话里说到的一天或一段日子。to：前面有「到」「成」，是要改到的那天；bare：只说了周几、几号，没说哪一周、哪个月。"""
    a: date
    b: date
    to: bool
    bare: str | None                 # 周、号


def _days(s: str, now: datetime) -> list[Day]:
    base, out = now.replace(tzinfo=None, microsecond=0), []
    for m in DAY.finditer(s):
        bare = BARE.fullmatch(m[0]) and ("周" if re.match("周|星期|礼拜", m[0]) else "号")
        a, b = (datetime.fromisoformat(x).date() for x in jionlp.parse_time(m[0], time_base=base)["time"])
        if bare and b < base.date():                 # 过了的周几、几号：下周、下个月的
            a, b = (datetime.fromisoformat(x).date() for x in jionlp.parse_time(m[0], time_base=base, ret_future=True)["time"])
        out.append(Day(a, b, s[:m.start()].endswith(("到", "成", "至", "到了", "成了")), bare))
    return out


def _quoted(said: str, text: str) -> None:
    """摘出的字要是他的原话：整段是，或者里面的日子、时段和剩下的字各自是（「明天那次改到九点」摘成「明天九点」）。"""
    s, t = when.same(said), when.same(text)
    if s not in t and not all(x in t for x in re.split(f"({DAY.pattern}|{when.PERIOD.pattern})", s)):
        raise Unclear("摘出的时间不是他的原话")
    if VAGUE.fullmatch(s):
        raise Unclear("没说挪多少")
    if len(when.CLOCK.findall(s)) > 1:
        raise Unclear("说了好几个时刻")


def _offset(t: datetime) -> timedelta:
    return timedelta(hours=t.hour, minutes=t.minute)


def _clocks(s: str, near: datetime, clocks: dict, literal: bool = False) -> list[timedelta]:
    """s（去掉了日子的话）里的钟点，从那天零点算起：一个，或没说上午下午时的两个（合适的在前）。没说几点：原来的（near）。
    literal：没说上午下午的照字面。"""
    s, old = FILL.sub("", s), _offset(near)
    if not s:
        return [old]
    base = datetime.combine(near.date(), time())
    try:
        res = jionlp.parse_time(s, time_base=base)
    except ValueError:
        raise Unclear("没说清几点") from None
    at, rule, _ = when._point(res, base, clocks) if res["type"] == "time_point" else (None, "", None)
    if at is None or rule.startswith("只说了哪天"):
        raise Unclear("没说清几点")
    if rule.startswith("只说了时段"):
        a, b = (datetime.fromisoformat(x) for x in res["time"])
        return [old if a <= base + old <= b else at - base]
    if HALF.search(s) or not 1 <= at.hour <= 12:
        return [at - base]
    if at.hour == 12:
        if near.hour >= 20:
            raise Unclear("没说清是中午十二点还是半夜十二点")
        return [at - base]
    both = [x for x in (at - base, at - base + timedelta(hours=12)) if x >= timedelta(hours=5)]
    return both if literal and near.hour < 18 else sorted(both, key=lambda x: abs(x - old))


def _shift(said: str, text: str) -> timedelta | None:
    """「提前半小时」「晚两天」→ 往前往后挪多少。模型只摘了「半小时」的，看原话里它前面的字。"""
    s = when.same(said)
    m = SHIFT.search(s) or next((x for x in SHIFT.finditer(when.same(text)) if x[2] == s), None)
    if m is None:
        return None
    d = timedelta(**{f"{k}s": v for k, v in jionlp.parse_time(m[2])["time"].items()})
    return -d if m[1] else d


def _after(said: str, now: datetime) -> datetime | None:
    """「半小时后」→ 从现在算的时刻（不带时区）。"""
    m = AFTER.search(when.same(said))
    return m and now.replace(tzinfo=None, microsecond=0) + timedelta(
        **{f"{k}s": v for k, v in jionlp.parse_time(m[1])["time"].items()})


def _local(ms: int, now: datetime) -> datetime:
    return datetime.fromtimestamp(ms / 1000, now.tzinfo).replace(tzinfo=None, microsecond=0)


def _ms(t: datetime, now: datetime) -> int:
    return ledger.ms(t.replace(tzinfo=now.tzinfo))


def one(said: str, text: str, p: dict, now: datetime, clocks: dict) -> dict:
    """一次性的提醒 → 要改的几项。"""
    _quoted(said, text)
    base, old, days = now.replace(tzinfo=None, microsecond=0), _local(p["due_ms"], now), _days(when.same(said), now)
    if (d := _shift(said, text)) is not None:
        due = max(old, base) + d if d > timedelta() else old + d      # 响过以后说「晚一个小时」：从现在算
    elif (due := _after(said, now)) is None:
        day = days[0].a if days else max(old.date(), base.date())
        try:
            if len(days) > 1 or days and days[0].a != days[0].b:
                raise Unclear("说的是一段日子")
            found = _clocks(DAY.sub("", when.same(said)), old, clocks, literal=bool(days))
            due = next((t for x in found if (t := datetime.combine(day, time()) + x) > base), None)
        except Unclear:
            due = None
        if due is None:                              # 别的说法（「周五下班前」「月底」），或那天的这个钟点过了：照 when.py 的规矩
            w = when.parse(said, now, clocks)
            if w.due is None:
                raise Unclear(w.how["why"])
            due = w.due.replace(tzinfo=None)
    if due <= base:
        raise Unclear(OVER)
    if due == old:
        raise Unclear(SAME)
    return {"due_ms": _ms(due, now), "status": "active", "fired_ms": None}


# ───────────── 重复的 ─────────────

def _read(rule: str) -> tuple[rrule, set[datetime], set[datetime]]:
    """提醒里存的规则 → 规则本身、跳过的几次（EXDATE）、另加的几次（RDATE）。"""
    lines, out = rule.splitlines(), {"EXDATE": set(), "RDATE": set()}
    for x in lines[2:]:
        k, v = x.split(":")
        out[k] = {datetime.strptime(t, "%Y%m%dT%H%M%S") for t in v.split(",")}
    return rrulestr("\n".join(lines[:2])), out["EXDATE"], out["RDATE"]


def _write(r: rrule, ex: set[datetime], rd: set[datetime], base: datetime) -> str:
    return "\n".join([str(r), *(f"{k}:" + ",".join(f"{t:%Y%m%dT%H%M%S}" for t in sorted(v) if t > base)
                                for k, v in (("EXDATE", ex), ("RDATE", rd)) if any(t > base for t in v))])


def _all(r: rrule, ex: set[datetime], rd: set[datetime]) -> rruleset:
    out = rruleset()
    out.rrule(r)
    for t in ex:
        out.exdate(t)
    for t in rd:
        out.rdate(t)
    return out


class Series:
    """一条重复的提醒现在的样子：规则、跳过的、另加的、还没响的下一次（cur）。App 里推迟过、不在规则上的下一次也补成另加的一次。"""

    def __init__(self, p: dict, now: datetime):
        self.p, self.now, self.base = p, now, now.replace(tzinfo=None, microsecond=0)
        self.r, self.ex, self.rd = _read(p["repeat"]["rule"])
        self.cur = _local(p["due_ms"], now)
        if not self.between(self.cur, self.cur):
            self.ex |= set(self.between(self.base, self.cur))
            self.rd.add(self.cur)

    def between(self, a: datetime, b: datetime) -> list[datetime]:
        return _all(self.r, self.ex, self.rd).between(a, b, inc=True)

    def left(self, a: date, b: date) -> list[datetime]:
        """这几天里还没响的。"""
        return [t for t in self.between(datetime.combine(a, time()), datetime.combine(b, time.max)) if t > self.base or t == self.cur]

    def drop(self, t: datetime) -> None:
        self.rd.discard(t)
        self.ex.add(t)

    def saved(self, text: str | None = None) -> dict:
        """改完以后存进提醒的几项。下一次：到点了还没发的那次还在就还是它，不然是现在以后的第一次；一次都没有了：整条取消。"""
        s = _all(self.r, self.ex, self.rd)
        due = self.cur if self.cur <= self.base and s.between(self.cur, self.cur, inc=True) else s.after(self.base)
        if due is None:
            return {"status": "cancelled"}
        same = due == _local(self.p["due_ms"], self.now)
        return {"due_ms": self.p["due_ms"] if same else _ms(due, self.now),
                "repeat": {**self.p["repeat"], "text": text or self.p["repeat"]["text"], "rule": _write(self.r, self.ex, self.rd, self.base)}}


def skip(text: str, p: dict, now: datetime) -> tuple[dict, list[datetime]]:
    """跳过他说的那几天里的（没说哪天：下一次）→ 要改的几项、跳过的几次。"""
    t, s = when.same(text), Series(p, now)
    days = _days(t, now)
    if not days and FEW.search(t):
        raise Unclear("没说清是哪几天")
    if days and days[-1].to:                         # 「到周五都不用」：从今天（说了从哪天的，从那天）到那天
        days = [Day(days[0].a if len(days) > 1 else s.base.date(), days[-1].b, False, None)]
    gone = sorted({x for d in days for x in s.left(d.a, d.b)}) if days else [s.cur]
    if not gone:
        raise Unclear("那天没有还没响的")
    for x in gone:
        s.drop(x)
    return s.saved(), gone


def _which(s: Series, t: str, days: list[Day]) -> tuple[datetime | None, Day | None]:
    """只挪这一次：他说的是哪一次（今天那次已经响过：None）、要改到哪天（没说：None）。"""
    to, old, gone = next((d for d in days if d.to), None), None, False
    for d in days:
        if d.to:
            continue
        if left := s.left(d.a, d.b):
            old = old or left[0]
        else:                                        # 那几天没有还没响的：没有别的日子时，说的是要改到的那天（「例会这次周五开」）
            to = to or d
            gone = gone or bool(s.between(datetime.combine(d.a, time()), min(s.base, datetime.combine(d.b, time.max))))
    if old is None and not gone:
        old = s.cur
        if to and s.r._freq in (WEEKLY, MONTHLY) and not THIS.search(t):      # 「例会挪到下周五」：下周的那次
            a = to.a - timedelta(days=to.a.weekday()) if s.r._freq == WEEKLY else to.a.replace(day=1)
            b = a + timedelta(days=6) if s.r._freq == WEEKLY else a + relativedelta(months=1, days=-1)
            old = next(iter(s.left(a, b)), old)
    return old, to


def _target(to: Day | None, old: datetime | None, base: datetime) -> date:
    """改到哪天。只说了周几、几号的，是原来那一次的那一周、那个月；说了一周、一个月的，是那里面的同一个周几、几号。"""
    if to is None:
        return old.date()
    if old is None:
        return to.a
    if to.a != to.b:
        return to.a + timedelta(days=old.weekday()) if (to.b - to.a).days == 6 else to.a.replace(day=min(old.day, to.b.day))
    if not to.bare:
        return to.a
    day = old.date() + (timedelta(days=to.a.weekday() - old.weekday()) if to.bare == "周" else relativedelta(day=to.a.day))
    return to.a if day < base.date() else day


def once(said: str, text: str, p: dict, now: datetime, clocks: dict) -> tuple[dict, datetime]:
    """只挪这一次 → 要改的几项、改到的时刻。"""
    _quoted(said, text)
    t, s = when.same(text), Series(p, now)
    days, d, new = _days(t, now), _shift(said, text), _after(said, now)
    old, to = _which(s, t, days)
    if d is not None:
        if old is None and d < timedelta():
            raise Unclear(OVER)
        new = (old or s.base) + d
    elif new is not None:
        old = old if old and old.date() == new.date() else None      # 「半小时后再提醒」：今天的，不动明天的
    else:
        day = _target(to, old, s.base)
        near = old or datetime.combine(day, s.r._dtstart.time())
        found = [datetime.combine(day, time()) + x for x in
                 _clocks(DAY.sub("", when.same(said)), near, clocks)]
        new = next((x for x in found if x > s.base), None)
    if new is None or new <= s.base:
        raise Unclear(OVER)
    if new == old:
        raise Unclear(SAME)
    if old is not None:
        s.drop(old)
    s.ex.discard(new)
    s.rd.add(new)
    return s.saved(), new


def _new_rule(s: str, r: rrule, slot: datetime, now: datetime, clocks: dict, d: timedelta | None) -> rrule:
    """以后每次都改：s 是他说的新时间，r 是原来的规则，slot 是原来规则上的下一次 → 新的规则，从 slot 那天（那周、那个月）起。"""
    if r._freq in (HOURLY, MINUTELY, SECONDLY) and not EVERY.search(s):
        raise Unclear("它不是在固定的钟点提醒的")
    if d is not None:                                # 「都提前半小时」「都晚一天」
        start = slot + d
        k = (start.date() - slot.date()).days
        if k and (r._freq == DAILY and (r._byweekday or abs(d) >= timedelta(days=1))
                  or r._freq == MONTHLY and (r._bynmonthday or start.month != slot.month)):
            raise Unclear("这样挪日子就变了")
        many = r._freq == WEEKLY and len(r._byweekday) > 1
        return r.replace(dtstart=start, **({"byweekday": tuple(sorted((x + k) % 7 for x in r._byweekday))} if many else {}))
    if EVERY.search(s) or "周末" in s:               # 整个重说了：「每周一上午十点」；没说几点的照原来几点
        s = REST.sub("", s)
        m = re.search(f"{when.PERIOD.pattern}|{when.CLOCK.pattern}", s)
        if m or not re.search("小时|分钟|秒", s):
            at = _clocks(s[m.start():] if m else "", slot, clocks)[0]
            s = (s[:m.start()] if m else s) + f"{datetime.min + at:%H:%M}"
        w = when.repeating(s if EVERY.search(s) else "每个" + s, None, None, now, clocks)
        if w.due is None:
            raise Unclear(w.how["why"])
        new = rrulestr(w.repeat["rule"]).replace(until=r._until)
        if new._freq != r._freq or new._freq not in (DAILY, WEEKLY, MONTHLY):
            return new
        if new._freq == MONTHLY:
            return new if new._bynmonthday else _monthly(r.replace(interval=new._interval), slot, new._dtstart.day, _offset(new._dtstart))
        day = slot.date() + timedelta(days=min(new._byweekday) - slot.weekday() if new._freq == WEEKLY else 0)
        return new.replace(dtstart=datetime.combine(day, new._dtstart.time()))
    runs = [x for run in when.WEEKDAY_RUN.findall(s) for x in run if x in when.DAYS + "天"]
    number = re.search(f"({NUM})[日号]", s)
    day, kw = slot.date(), {}
    if runs:
        if r._freq != WEEKLY or len(r._byweekday) > 1:
            raise Unclear("它不是一周一次的，没说清改哪一天" if r._freq == WEEKLY else "它不是每周提醒的")
        want = sorted({when.DAYS.index(x.replace("天", "日")) for x in runs})
        day += timedelta(days=want[0] - slot.weekday())
        kw["byweekday"] = tuple(want) if len(want) > 1 else None
    elif number or "月底" in s or "最后一天" in s:
        if r._freq != MONTHLY:
            raise Unclear("它不是每月提醒的")
        if number:
            n = datetime.fromisoformat(jionlp.parse_time(f"1月{number[0]}", time_base=now.replace(tzinfo=None))["time"][0]).day
            return _monthly(r, slot, n, _clocks(DAY.sub("", s), slot, clocks)[0])
        kw["bymonthday"] = -1
        s = re.sub("(?:每?个?月)?(?:月底|最后一天)", "", s)
    at = _clocks(DAY.sub("", re.sub(rf"(?:{WEEK}[一二三四五六日天][、和及跟]?)+", "", s)), slot, clocks)[0]
    start = datetime.combine(day, time()) + at
    if start.date() != day and (r._freq != DAILY or r._byweekday):
        raise Unclear("这样挪日子就变了")
    return r.replace(dtstart=start, **kw)


def _monthly(r: rrule, slot: datetime, n: int, at: timedelta) -> rrule:
    """每月改到 n 号：从 slot 那个月起（那个月没有 n 号的往后找）。"""
    first = slot.replace(day=1, hour=0, minute=0)
    while (first + timedelta(days=n - 1)).month != first.month:
        first += relativedelta(months=1)
    return r.replace(dtstart=first + timedelta(days=n - 1) + at, bymonthday=None)


def every(said: str, text: str, p: dict, now: datetime, clocks: dict) -> dict:
    """以后每次都改 → 要改的几项。"""
    _quoted(said, text)
    s, base = Series(p, now), now.replace(tzinfo=None, microsecond=0)
    around = [x for x in (s.r.before(s.cur, inc=True), s.r.after(s.cur)) if x]
    slot = min(around, key=lambda x: (_period(s.r, x) != _period(s.r, s.cur), abs(x - s.cur)))      # 规则上的那一次
    words = when.same(said)
    r = _new_rule(words, s.r, slot, now, clocks, _shift(said, text))
    since = _since(when.same(text), now)
    if str(r) == str(s.r.replace(dtstart=slot)):
        raise Unclear(SAME)
    clock_only = (r._freq, r._byweekday, r._dtstart.date()) == (s.r._freq, s.r._byweekday, slot.date())
    if since and since > base.date():                # 那以前的照旧
        ex, rd = set(), set(s.left(min(s.cur, base).date(), since - timedelta(days=1)))
        r = r.replace(dtstart=r.after(datetime.combine(since, time()), inc=True))
    else:
        moved = {x: datetime.combine(x.date(), r._dtstart.time()) for x in s.ex}
        ex, rd = (set(moved.values()), {x for x in s.rd if x != s.cur}) if clock_only else (set(), set())
        if r._freq == s.r._freq in (DAILY, WEEKLY, MONTHLY) and (r._dtstart <= base or slot != s.cur):
            rd.add(s.cur)                            # 新的时刻已经过了，或者这一次单独挪过：这一次照旧
            if r._dtstart > base:
                ex.add(r._dtstart)
    s.r, s.ex, s.rd = r, ex, rd
    weekend = r._freq == WEEKLY and r._byweekday == (5, 6)
    return s.saved(when.describe(r, r._freq == DAILY and r._byweekday == (0, 1, 2, 3, 4), weekend, r._until))


def _period(r: rrule, t: datetime) -> tuple:
    return tuple(t.isocalendar()[:2]) if r._freq == WEEKLY else (t.year, t.month) if r._freq == MONTHLY else (t.date(),)


def _since(t: str, now: datetime) -> date | None:
    """「从下周开始」「明天起」→ 那一天（那一段的第一天）。"""
    m = re.search(rf"({DAY.pattern})(?:开始|起)", t)
    return _days(m[1], now)[0].a if m else None


def is_once(said: str, text: str, flagged: bool) -> bool:
    """只这一次还是以后都这样：模型判的，除非他说新时间的那几个字里带「每」（以后都这样），或者说了是哪一天的（只这一次）。"""
    s = when.same(said)
    if EVERY.search(s):
        return False
    return flagged or not SINCE.search(when.same(text)) and any(not BARE.fullmatch(x) for x in DAY.findall(s))


def back(p: dict, applied: dict, restore: dict, now: datetime) -> dict | None:
    """撤销重复的提醒改过的时间、规则（p：现在这一版）→ 改回去的几项。改完以后响过、照新规则推进到了下一次的，或者原来的下一次
    已经过了的：下一次照改回去的规则重算。改完以后又被改过：None。"""
    fired = p["fired_ms"] and when.next_time(p["repeat"], p["tz"], datetime.fromtimestamp(p["fired_ms"] / 1000, now.tzinfo))
    if (p["status"], p["repeat"]) != ("active", applied["repeat"]) or p["due_ms"] not in (applied["due_ms"], fired and ledger.ms(fired)):
        return None
    if p["due_ms"] == applied["due_ms"] and restore["due_ms"] > ledger.ms(now):
        return restore
    nxt = when.next_time(restore["repeat"], p["tz"], now)
    return {"repeat": restore["repeat"], **({"due_ms": ledger.ms(nxt)} if nxt else {})}
