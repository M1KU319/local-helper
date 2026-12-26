"""改一条提醒的时间：他说的原话 + 那条提醒原来的时刻、重复的规则 → 新的时刻、新的规则（correct.py 调，docs/秘书后台.md「它怎么学」）。
模型只摘原话：新时间的那几个字、说的是哪几天哪一次的那几个字；日子和钟点全在这里算，认话照 phrase.py：每个字都要有着落，
有一个字没听懂就不动、问他（Unclear）。

一次性的（one）、只挪重复的这一次（once）、以后每次都改（every）、跳过某几次（skip）、在 App 里推迟（postpone）。都一样的几条：
  · 没说哪天的照原来那天，没说几点的照原来几点；只说了时段、原来就在这个时段里的，钟点不变（「周一晚上」：还是 21 点）。
    原来那几点他也没说过、是程序照那天的习惯定的（rules.py），换到的那天照另一条习惯的：照那一条（「复习」周三 9 点，改到周六，周末学习的定在 11 点：11 点）。
    算不算那一类，照建它的时候看的（how.fits），不再问。
  · 没说上午下午的 6 到 12 点（「九点」）取离原来最近的那个：早上 8 点的改到早上 9 点，晚上 8 点的改到晚上 9 点。1 到 5 点当下午；
    要早起、熬夜的事，或者原来就在凌晨的，当凌晨。算出来和原来一样的：不动，问他。
    一次性的、说了是哪天的，照字面（「后天八点」是早上 8 点），原来在 18 点以后的才取最近的。
  · 「提前半小时」「晚一个小时」「往后挪一天」从原来的时刻算。
  · 他说了往前还是往后挪的（「提前到周三」「推迟到周五」，模型多半只摘「周三」「周五」，_way 看原话），算出来的要合得上：反了、
    还是原来那一刻（_agree），不动，问他。只说了周几、几号的，取往那头数最近的（「周一的提前到周日」是前一天），已经过了的问他；
    往后挪，那一周（那个月）的那天却比原来早、又还没过的（星期三说「推到周五」，原来是这周六），也问他：是它，还是下一个（_sure）。

只挪这一次、跳过某几次：是哪几天只照模型摘出的那几个字（which）算，话里别处的日子不算（「后天有客人，明天的练琴改到九点」）。没说是
哪一次的是下一次。那天根本没有这一次、说的是好几次却只给了一个新时间：不动，问他。规则不动，后面加两行：EXDATE（那一次不响）、
RDATE（改到的那一次），以后照旧。今天那次已经响过（「今天先推到晚上」）：只加一次，明天的不动。
以后每次都改：换规则里的钟点、周几、几号；到什么时候为止、隔几周照旧；整个重说了的（「每周一上午十点」）照新的说法。从原来的
下一次那一天（那一周、那个月）起用新的；那天的新时刻已经过了、原来的还没响：原来那次照旧响，之后照新的，一次都不漏。
说了从什么时候起的（「从下周开始」）：那以前的照旧。单独挪过、跳过的几次，只改钟点时都留着。
换不了的（每天的说改到周四、一周好几天的只说一个周几）、一句里好几个时刻、改到的时候已经过了：不动，问他。

手机断网攒着的话几个小时后才到：now 是他说这话的时刻，日子、钟点、「这一次」都对着它算（then：那时候这条提醒的样子）；real 是现在，
算出来的那一次到现在已经响过、过去了，改到的时候已经过了的（Past）：不动，也不去改别的那一次。平常 then 就是现在的样子，real 就是 now。
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from dateutil.relativedelta import relativedelta
from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, YEARLY, rrule, rruleset, rrulestr

from . import ledger, phrase, plain, when
from .phrase import Clock, Unclear, Word
from .rules import Ways
from .when import day_time

OVER, SAME = "改到的时候已经过了", "本来就是这个时候"


class Scope(Unclear):
    """是只这一次，还是以后都这样，没说清。which：他说到的是哪一天，原话；没说到的是 None。"""

    def __init__(self, why: str, which: str | None = None):
        super().__init__(why)
        self.which = which


class Past(Unclear):
    """听懂了，可是到现在已经过去了（他说完过了一阵才看到）。"""


# 往前、往后挪的说法：WAY 是在哪儿说都算的；CLOSE 是别处另有意思的（「刚才提到的」「晚点到家」），紧挨着新时间才算
WAY = re.compile("(?P<early>提[前早]|[往向]前)|(?P<late>推[迟后]|延[后迟期]|[往向]后(?=[推挪移延调拖排放到]))")
CLOSE = re.compile(f"(?:{WAY.pattern}|(?P<early2>提(?=到)|(?<![从最])早(?=到|一?[点些会]))|(?P<late2>[推延拖](?=到)|(?<![从最])晚(?=到|一?[点些会])))"
                   "[推挪移延调拖]?(?:一?[点些下会]儿?)?[了吧,]*(?:[改推挪移换放调]?[到在成])?")
# 说新时间时开头的「改到」「推到」「提前到」「换成」、中间的「那次」「再」：有没有都一样
_TO = "(?:提[前早]|推[迟后]|延[后迟期]|[往向][前后]|[早晚])(?:一?[点些下]儿?)?[了,]*[改推挪移放换延提调拖]?到|[改推挪移放换延提调拖]到|[改换]成"
TO = re.compile(f"^(?:以后|往后(?![推挪移延])|从此)?(?:都|就|再|先)?(?:{_TO}|改为|到|成)?|(?<=[天次回一二三四五六日号])(?:{_TO})")
ONE = re.compile("那一?[次回]|这一?[次回]")
NEXT = re.compile("(?:就|只)?(?:下|这)一?[次回]|刚才那一?[次回]")
ALWAYS = re.compile("(?:以后|往后|今后|从此)?的?(?:每一?[天次回])?的?(?:都|全部)?")
SHIFT = re.compile("(?:(提前|提早|往前[推挪移提]?|早)|推迟|推后|延后|延迟|推(?!到)|往后[推挪移延]?|晚)[了上个]?(.+)")
VAGUE = re.compile("(?:稍微?|再)?[早晚](?:一?[点些]|一?会)儿?")


def _words(s: str, now: datetime) -> list[Word]:
    return phrase.known(phrase.words(s, now.date()))


def _clean(said: str) -> str:
    return TO.sub("", ONE.sub("", phrase.norm(said)))


def _quoted(said: str, text: str) -> None:
    """摘出的字要是他的原话（when.verbatim）：整段是，或者前面的日子、后面的钟点各自是、中间没隔着别的日子（「明天那次改到九点」摘成
    「明天九点」）。"""
    if not when.verbatim(said, text):
        raise Unclear("摘出的时间不是他的原话")
    if VAGUE.fullmatch(phrase.norm(said)):
        raise Unclear("没说挪多少")


def _way(said: str, text: str, what: str, now: datetime) -> tuple[int, int]:
    """他说的是往前挪（-1）还是往后挪（1），没说是 0 → 改出来的要合得上哪一头（_agree）、照哪一头选日子（_bare）。
    紧挨着新时间的那个说了算（「上次推迟了，这次提前到周三」）。没有紧挨着的，原话里哪儿说了都要合得上（「提前交吧，改到周三」），
    可说的不一定是这件事（「老师要提早走，改到周日」），不拿它选日子。提醒的名字里的不算（「提前交材料那条改到周五」）。
    两头都说了：Unclear。"""
    s, t, name = phrase.norm(said), phrase.lined(text), phrase.norm(what)

    def sign(m: re.Match) -> int:
        return -1 if m["early"] or m.groupdict().get("early2") else 1
    ways = {sign(m) for m in CLOSE.finditer(t) if (ws := phrase.words(t[m.end():], now.date())) and ws[0].kind != "?" and ws[0].said in s}
    far = {sign(m) for m in WAY.finditer(t) if not any(
        len(x) > len(m[0]) and x in name for x in (t[m.start():m.end() + 1], t[max(m.start() - 1, 0):m.end()]))}
    if len(ways or far) > 1:
        raise Unclear("又说往前又说往后")
    return next(iter(ways or far), 0), next(iter(ways), 0)


def _agree(way: int, new: datetime, old: datetime) -> None:
    """改出来的要往他说的那头。"""
    if way and (new <= old if way > 0 else new >= old):
        raise Unclear(f"他说的是往{'后' if way > 0 else '前'}挪，算出来是 {day_time(new, old)}，"
                      f"{'和原来一样' if new == old else '比原来早' if way > 0 else '比原来晚'}")


def own(text: str, when: str) -> str:
    """同一条提醒还有一处要改的（「改到周五，提前半小时提醒我」）：那一处（when）的「提前」拿掉，不算到这一处头上。"""
    m = WAY.match(when)
    return text.replace(when, when[m.end():]) if m else re.sub(f"(?:{WAY.pattern})\\s*(?={re.escape(when)})", "", text)


# ───────────── 钟点、挪多少 ─────────────

def _offset(t: datetime) -> timedelta:
    return timedelta(hours=t.hour, minutes=t.minute, seconds=t.second)


def _clocks(ws: list[Word], near: datetime, now: datetime, clocks: Ways, p: dict, day: date | frozenset[int], literal: bool = False) -> list[timedelta]:
    """说钟点的几个词 → 从那天零点算起多久：一个，或没说上午下午时的两个（合适的在前）。没说几点：原来的（near）；原来那几点是程序替他定的，照换到的那天（day；
    以后每次都改的，是星期几的那几天）的习惯。literal：没说上午下午的 6 到 11 点照字面。"""
    old, parts = _offset(near), [w.said for w in ws if w.kind == "P"]
    c = next((w.v for w in ws if w.kind == "C"), None)
    if not ws and "只说了哪天：" in ((p.get("how") or {}).get("rule") or ""):
        was, new = (when._clock(phrase.Moment([]), now, clocks, False, d)[0].off for d in (near.date(), day))
        return [new if was == old else old]
    if not ws or any(w.kind == "C" and w.said.startswith("同") for w in ws):      # 「挪到周二同一时间」
        return [old]
    if c is None:
        at, _, _ = when._clock(phrase.Moment([], parts=tuple(parts)), now, clocks, False, day)
        first, last = phrase.PARTS[parts[0]][1:3]
        return [old if timedelta(hours=first) <= old < timedelta(hours=last) else at.off]
    dawn = bool(phrase.DAWN.search(p["text"])) or near.hour < 6
    at = phrase.clock(parts, c, dawn, now)
    if at.noon and near.hour >= 20:
        raise Unclear("没说清是中午 12 点还是半夜 12 点")
    if not at.evening:
        return [at.off]
    both = [at.off, at.off + timedelta(hours=12)]
    return both if literal and near.hour < 18 else sorted(both, key=lambda x: abs(x - old))


def shift(said: str, text: str, now: datetime) -> tuple[int, phrase.Length] | None:
    """「提前半小时」「晚两天」→ 往前（-1）还是往后（1）、挪多少。模型只摘了「半小时」的，看原话里它前面的字。"""
    s, t = phrase.norm(said), phrase.lined(text)

    def read(x: str) -> tuple[int, phrase.Length] | None:
        if (m := SHIFT.fullmatch(x)) is None:
            return None
        ws = phrase.words(m[2], now.date())
        return (-1 if m[1] else 1, ws[0].v) if len(ws) == 1 and ws[0].kind == "L" else None
    if got := read(_clean(s)):
        return got
    ws = phrase.words(s, now.date())
    if len(ws) != 1 or ws[0].kind != "L":
        return None
    for a, b in phrase.spots(s, t):
        if (m := re.search("(?:提前|提早|往前[推挪移提]?|早|推迟|推后|延后|延迟|往后[推挪移延]?|晚)[了上个]?$", t[:a])) and not re.match("之?以?后", t[b:]):
            return read(m[0] + s)
    return None


def _add(t: datetime, by: tuple[int, phrase.Length], now: datetime) -> datetime:
    """当地的钟挪一段：天、周、月按日历，小时、分钟按实际过去的时间。"""
    sign, n = by
    day = t + n.calendar() if sign > 0 else t - n.calendar()
    at = day.replace(tzinfo=now.tzinfo).timestamp() + sign * n.seconds
    return datetime.fromtimestamp(at, now.tzinfo).replace(tzinfo=None)


def _local(ms: int, now: datetime) -> datetime:
    return datetime.fromtimestamp(ms / 1000, now.tzinfo).replace(tzinfo=None, microsecond=0)


def _ms(t: datetime, now: datetime) -> int:
    """当地的钟 → 毫秒，要比现在晚（拨回一小时的那天有两个的，取还没到的）。"""
    return ledger.ms(when.put(t, now) or t.replace(tzinfo=now.tzinfo))


def _said(said: str, now: datetime) -> list[Word]:
    """说新时间的几个词。「改成明天，下午三点」的逗号只是停顿。"""
    return [w for w in _words(_clean(said), now) if w.said != ","]


def _new(said: str, now: datetime) -> tuple[list[Word], list[Word]]:
    """说新时间的话 → 说哪天的词、说几点的词。别的句式（几天配几个钟点、一段时间、「每」）：Unclear。"""
    ws = _said(said, now)
    if sum(w.kind == "C" for w in ws) > 1:
        raise Unclear("说了好几个时刻")
    m = re.fullmatch("(D|S|LA|IL)?(P{0,2}C?)", phrase.kinds(ws))
    if m is None or not ws:
        raise phrase.puzzled(ws) if ws else Unclear("没说改到什么时候")
    day = ws[:m.end(1)] if m[1] else []
    if m[1] == "S" and (last := phrase.month_end(ws[0].v)):      # 「改到月底」：最后一天
        day = [Word("D", ws[0].a, ws[0].b, ws[0].said, (last,))]
    return day, ws[m.start(2):]


def one(said: str, text: str, p: dict, now: datetime, clocks: Ways, real: datetime | None = None) -> dict:
    """一次性的提醒 → 要改的几项。"""
    _quoted(said, text)
    way, pick = _way(said, text, p["text"], now)
    due = _moved(said, text, p, now, clocks, way, pick)
    _agree(way, _local(due, now), _local(p["due_ms"], now))
    if real and due <= ledger.ms(real):
        raise Past(f"改到的 {day_time(_local(due, now), real)} 已经过了")
    return {"due_ms": due, "status": "active", "fired_ms": None}


def _moved(said: str, text: str, p: dict, now: datetime, clocks: Ways, way: int, pick: int) -> int:
    base, old = now.replace(tzinfo=None, microsecond=0), _local(p["due_ms"], now)
    if (by := shift(said, text, now)) is not None:
        due = _add(max(old, base) if by[0] > 0 else old, by, now)     # 响过以后说「晚一个小时」：从现在算
    elif re.search("[BWZX]", phrase.kinds(phrase.words(_clean(said), now.date()))):      # 「周五下午三点前」：照截止的规矩
        w = when.parse(_clean(said), now, clocks, about=p["text"])
        if w.due is None:
            raise Unclear(w.how["why"])
        if any(x.kind in "DSLN" for x in phrase.words(_clean(said), now.date())):
            return ledger.ms(w.due)
        due = datetime.combine(max(old.date(), base.date()), w.due.time())       # 没说哪天：还是它那一天
    else:
        day, at = _new(said, now)
        length = next((w.v for w in day if w.kind == "L"), None)
        if length and length.seconds:                                 # 「半小时后再提醒」：从现在算
            if at:
                raise phrase.puzzled(day + at)
            return ledger.ms(when._later(phrase.Moment([], length=length, since=True), now))
        if day and day[0].kind == "S":
            raise Unclear(f"「{day[0].said}」是一段日子，没说是哪天")
        if day and day[0].kind == "D" and len(day[0].v) > 1:
            raise Unclear(f"「{day[0].said}」说的是好几天")
        days = [(base + length.calendar()).date()] if length else [max(old.date(), base.date())] if not day else (
            [_bare(day[0].v[0], old.date(), pick, base.date())] if pick and day[0].v[0].bare in ("周", "号") and old > base
            else list(day[0].v[0].options))
        if day and not days:
            raise Unclear(day[0].v[0].bad)
        due = next((t for d in days for x in _clocks(at, old, now, clocks, p, d, literal=bool(day)) if (t := datetime.combine(d, time()) + x) > base), None)
        if due is None:
            raise Unclear(day and day[0].kind == "D" and day[0].v[0].bad or OVER)
    if due <= base:
        raise Unclear(OVER)
    if due == old and not way:
        raise Unclear(SAME)
    return _ms(due, now)


def _sure(near: date, far: date, way: int, today: date) -> None:
    """他说的那天在他说的另一头（near），要取往他说的那头的下一个（far）。往后挪、near 却还没过（today：他说话那天）的：是他记错了
    原来是哪天，还是说下一个，两种都说得通，不替他选。"""
    if way > 0 and near >= today:
        a, b = (when.day_name(x, today) for x in (near, far))
        raise Unclear(f"{a}比原来早，不知道是它，还是 {b}")


def _weekday(wd: int, old: date, way: int, today: date) -> date:
    """那一周的周几；在他说的另一头的，往他说的那头挪一周（_sure）。"""
    near = old + timedelta(days=wd - old.weekday())
    if (near - old).days * way >= 0:
        return near
    far = near + timedelta(days=7 * way)
    _sure(near, far, way, today)
    return far


def _bare(d: phrase.Day, old: date, way: int, today: date) -> date:
    """只说了周几、几号：原来那一次的那一周、那个月里的那天；他说了往哪头挪、那天却在另一头的，取往他说的那头数最近的（_sure）。"""
    n = d.at[0]
    if d.bare == "周":
        return _weekday(n, old, way, today)
    first, other = old.replace(day=1), (n - old.day) * way < 0
    got = first + relativedelta(months=way if other else 0, day=n)
    if got.day != n:
        raise Unclear(f"{got.month} 月没有 {n} 号")
    if other:
        _sure(first + relativedelta(day=n), got, way, today)
    return got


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
    """一条重复的提醒现在的样子：规则、跳过的、另加的、还没响的下一次（cur）。"""

    def __init__(self, p: dict, now: datetime):
        self.p, self.now, self.base = p, now, now.replace(tzinfo=None, microsecond=0)
        self.r, self.ex, self.rd = _read(p["repeat"]["rule"])
        self.cur, self.open = _local(p["due_ms"], now), (p["fired_ms"] or 0) < p["due_ms"]      # open：它还没响过
        self.ex |= {t for t in self.between(self.base, self.cur) if self.base < t < self.cur}      # 下一次以前的：跳过了的
        if not self.between(self.cur, self.cur):              # 夏令时那天没有的钟点（1 点半响在 2 点半）：不在规则上，单独记一次
            self.rd.add(self.cur)

    def between(self, a: datetime, b: datetime) -> list[datetime]:
        return _all(self.r, self.ex, self.rd).between(a, b, inc=True)

    def left(self, a: datetime, b: datetime) -> list[datetime]:
        """a 到 b 里还没响的。"""
        return [t for t in self.between(a, b) if t > self.base or t == self.cur and self.open]

    def rung(self, a: datetime, b: datetime) -> bool:
        """a 到 b 里有没有已经响过的。"""
        last = self.p["fired_ms"] and _local(self.p["fired_ms"], self.now)
        return bool(last and a <= last <= b or a <= self.base and any(t != self.cur for t in self.between(a, min(self.base, b))))

    def drop(self, t: datetime) -> None:
        self.rd.discard(t)
        self.ex.add(t)

    def add(self, t: datetime) -> None:
        self.ex.discard(t)
        self.rd.add(t)

    def saved(self, text: str | None = None) -> dict:
        """改完以后存进提醒的几项。下一次：到点了还没发的那次还在就还是它，不然是现在以后的第一次；一次都没有了：整条取消。"""
        s = _all(self.r, self.ex, self.rd)
        due = self.cur if self.open and self.cur <= self.base and s.between(self.cur, self.cur, inc=True) else s.after(self.base)
        if due is None:
            return {"status": "cancelled"}
        same = due == _local(self.p["due_ms"], self.now)
        return {"due_ms": self.p["due_ms"] if same else _ms(due, self.now), "repeat": self.repeat(text)}

    def repeat(self, text: str | None = None) -> dict:
        return {**self.p["repeat"], "text": text or self.p["repeat"]["text"], "rule": _write(self.r, self.ex, self.rd, self.base)}


def _spans(which: str, text: str, s: Series, others: list[str] = ()) -> list[tuple[datetime, datetime, str]]:
    """他说的是哪几天（which，模型摘的原话）→ 一段一段的（起，止，他的说法）。没听懂、说的不是哪几天：Unclear。"""
    now, base = s.now, s.base
    if phrase.norm(which) not in phrase.lined(text):
        raise Unclear("摘出的日子不是他的原话")
    name = set(phrase.norm(s.p["text"]))                      # 「明天的药」的「药」是说这条提醒的，不是没听懂
    ws = phrase.words(ONE.sub("", phrase.norm(which)), now.date())
    said = phrase.text_of([w for w in ws if w.kind != "?" or not set(w.said) <= name]).strip("的,")
    ways = [m[0] for m in WAY.finditer(phrase.lined(text))]   # 「周一的跑步提前半小时」的「提前」是说怎么挪的，不是说哪几天的
    said = phrase.gather([said], text, now.date(), [*others, *ways], alone=False) or said       # 只摘了「周五」，他说的是「除了周五」：接全
    try:
        return _days(_words(said, now), s)
    except Unclear as e:
        raise Unclear(f"没说清是哪几天：{e}") from None


def _days(ws: list[Word], s: Series) -> list[tuple[datetime, datetime, str]]:
    now, base, ks = s.now, s.base, phrase.kinds(ws)

    def day(w: Word) -> list[tuple[datetime, datetime, str]]:
        if w.kind == "S":
            a, b = datetime.combine(w.v.a, time()), datetime.combine(w.v.b, time.max)
            if w.v.end:
                raise Unclear(f"没说清「{w.said}」是哪几天")
            return [(base, base + timedelta(days=w.v.window), w.said)] if w.v.window else [(a, b, w.said)]
        out = []
        for d in w.v:
            if not d.options:
                raise Unclear(d.bad)
            out.append((datetime.combine(d.options[0], time()), datetime.combine(d.options[0], time.max), w.said))
        return out
    out, gone, i = [], [], 0
    while i < len(ws):
        if m := re.compile("U([DS](?:J[DS])*)O?").match("".join("," if w.said == "," else w.kind for w in ws), i):
            gone += [x for w in ws[m.start(1):m.end(1)] if w.kind != "J" for x in day(w)]
        elif m := re.compile("(?:F?([DS]))?T([DS])Z?").match(ks, i):          # 「到周五都不用」：从现在（说了从哪天的，从那天）到那天
            a = day(ws[m.start(1)])[0][0] if m[1] else base
            out.append((a, day(ws[m.start(2)])[-1][1], phrase.text_of(ws[i:m.end()])))
        elif m := re.compile("([DS])(P{1,2}C?|C)").match(ks, i):              # 「明天早上8点那次」：那天那个钟点的
            (a, _, _), = day(ws[i])[:1] if len(day(ws[i])) == 1 else [(None, None, None)]
            if a is None or ws[i].kind == "S":
                raise phrase.puzzled(ws)
            bits = ws[m.start(2):m.end(2)]
            parts, c = [w.said for w in bits if w.kind == "P"], next((w.v for w in bits if w.kind == "C"), None)
            if c:
                at = phrase.clock(parts, c, bool(phrase.DAWN.search(s.p["text"])), now)
                hits = [a + x for x in ((at.off, at.off + timedelta(hours=12)) if at.evening else (at.off,)) if s.left(a + x, a + x)]
                a = b = hits[0] if hits else a + at.off
            elif parts[0] in phrase.PARTS:
                _, first, last, _ = phrase.PARTS[parts[0]]
                a, b = a + timedelta(hours=first), a + timedelta(hours=last, seconds=-1)
            else:
                raise phrase.puzzled(ws)
            out.append((a, b, phrase.text_of(ws[i:m.end()])))
        elif m := re.compile("[DS]").match(ks, i):
            out += day(ws[i])
        elif m := re.compile("J").match(ks, i):
            if i in (0, len(ws) - 1):
                raise phrase.puzzled(ws)
        else:
            raise phrase.puzzled(ws)
        i = m.end()
    if gone:                                                  # 「除了周五，这周的都不用」：把周五挖掉
        if not out:
            raise phrase.puzzled(ws)
        cut = []
        for a, b, x in out:
            for ga, gb, _ in sorted(gone):
                if a <= ga <= b:
                    if ga > a:
                        cut.append((a, ga - timedelta(seconds=1), x))
                    a = gb + timedelta(microseconds=1)
            if a <= b:
                cut.append((a, b, x))
        out = cut
    return out


def _named(text: str, now: datetime, said: str | None = None) -> list[Word]:
    """话里说到的哪一天、哪一段日子（「明天」「下周三」「周五」「3 号」，也有说不准的「这两天」）。「每周五」「从下周开始」不算，说新时间的
    那几个字（said）里的不算。"""
    ws, used = phrase.words(phrase.lined(text), now.date()), {w.said for w in phrase.words(phrase.norm(said or ""), now.date())}
    ks = phrase.kinds(ws)
    off = {i for m in re.finditer("V(?:J?[DSNMH])+|F?[DS]P{0,2}C?[GA]", ks) for i in range(m.start(), m.end())}
    return [w for i, w in enumerate(ws) if (w.kind in "DSN" and i not in off or w.kind == "?" and phrase.FEW.search(w.said)) and w.said not in used]


def _next(which: str | None, text: str, s: Series, said: str | None = None) -> bool:
    """「这次」「下次」「那次」：下一次。模型说是只这一次、又没摘出是哪一次的（which 空的）：话里要有「这次」（改时间的还可以是
    「先」「再」：「半小时后再提醒我」），不然不知道他说的是哪几天（「放假期间不用提醒」）。话里说了日子、下一次又不在那几天里
    （「明天有客人，这次不用了」，下一次是今晚）：Unclear。"""
    if which is not None and not (NEXT.fullmatch(phrase.norm(which)) or ONE.fullmatch(phrase.norm(which))):
        return False
    named = _named(text, s.now, said)
    days = [x for w in named if w.kind in "DS" for x in _days([w], s)]
    if which is None and not re.search("[这那下]一?[次回]|刚才|刚刚" + ("|[再先就只]" if said else ""), text) or len(days) < len(named) or (
            days and not any(a <= s.cur <= b for a, b, _ in days)):
        raise Unclear("没说清是哪一次")
    return True


def skip(which: str | None, text: str, p: dict, now: datetime, then: dict | None = None,
         real: datetime | None = None) -> tuple[dict, list[datetime]]:
    """跳过他说的那几天里的（which 空的、「这次」：下一次）→ 要改的几项、跳过的几次。"""
    s, today = Series(then or p, now), Series(p, real or now)
    if _next(which, text, s):
        gone = [s.cur]
    else:
        gone = []
        for a, b, said in _spans(which, text, s):
            hit = s.left(a, b)
            if not hit and not s.rung(a, b):                  # 那天根本没有：不动。今天那次已经响过、别的几天还有的，算说清了
                raise Unclear(f"「{said}」没有要提醒的")
            gone += hit
        gone = sorted(set(gone))
        if not gone:
            raise Unclear("那天没有还没响的")
    left = [x for x in gone if today.left(x, x)]
    if not left:
        raise Past(f"说的是 {'、'.join(day_time(x, today.now) for x in gone)} 那次，已经过去了")
    for x in left:
        today.drop(x)
    return today.saved(), left


def _old(which: str | None, text: str, s: Series, said: str) -> datetime | None:
    """只挪这一次：他说的是哪一次；今天那次已经响过的：None（只加一次，别的不动）。"""
    if _next(which, text, s, said):
        return s.cur
    spans = _spans(which, text, s, [said])
    hits = sorted({t for a, b, _ in spans for t in s.left(a, b)})
    if len(hits) > 1:
        raise Unclear(f"「{which}」有好几次，没说清是哪一次")
    if hits:
        return hits[0]
    if any(s.rung(a, b) for a, b, _ in spans):
        return None
    raise Unclear(f"「{which}」没有要提醒的")


def _target(day: list[Word], old: datetime | None, base: datetime, way: int) -> date:
    """改到哪天。只说了周几、几号的，是原来那一次的那一周、那个月（_bare）；说了一周、一个月的，是那里面的同一个周几、几号。"""
    if not day:
        return (old or base).date()
    w = day[0]
    if w.kind == "S":
        if old is None or w.v.end or w.v.window:
            raise Unclear(f"「{w.said}」是一段日子，没说是哪天")
        if (w.v.b - w.v.a).days == 6:
            return w.v.a + timedelta(days=old.weekday())
        if w.v.a.day == 1 and (w.v.b + timedelta(days=1)).day == 1 and (w.v.b - w.v.a).days < 31:
            return w.v.a.replace(day=min(old.day, w.v.b.day))
        raise Unclear(f"「{w.said}」是一段日子，没说是哪天")
    if len(w.v) > 1:
        raise Unclear(f"「{w.said}」说的是好几天")
    d = w.v[0]
    if old is not None and d.bare in ("周", "号"):
        near = _bare(d, old.date(), way, base.date())
        if near >= base.date() or way:
            return near
    if not d.options:
        raise Unclear(d.bad)
    return d.options[0]


def rehoured(text: str, p: dict, change: dict, now: datetime) -> bool:
    """改了时间的一条，钟点是照换到的那天的习惯换的（_clocks）：他整句话里没说几点、没说挪多久，钟点却变了。"""
    return "due_ms" in change and not any(w.kind in "PCL" for w in phrase.words(phrase.lined(text), now.date())) and (
        _local(change["due_ms"], now).time() != _local(p["due_ms"], now).time())


def once(said: str, which: str | None, text: str, p: dict, now: datetime, clocks: Ways, then: dict | None = None,
         real: datetime | None = None) -> tuple[dict, datetime]:
    """只挪这一次（which：哪一次的原话，空的是下一次）→ 要改的几项、改到的时刻。"""
    _quoted(said, text)
    s, today = Series(then or p, now), Series(p, real or now)
    old = _old(which, text, s, said)
    if old is not None and not today.left(old, old):
        raise Past(f"说的是 {day_time(old, today.now)} 那次，已经过去了")
    (way, pick), was = _way(said, text, p["text"], now), old
    if old is None and way < 0:                               # 今天那次响过了，往前挪不了
        raise Unclear(OVER)
    if (by := shift(said, text, now)) is not None:
        new = _add(old or s.base, by, now)
    else:
        day, at = _new(said, now)
        length = next((w.v for w in day if w.kind == "L"), None)
        if length and length.seconds:
            if at:
                raise phrase.puzzled(day + at)
            new = _local(ledger.ms(when._later(phrase.Moment([], length=length, since=True), now)), now)
            old = old if old and old.date() == new.date() else None   # 「半小时后再提醒」：今天的，不动明天的
        else:
            d = (s.base + length.calendar()).date() if length else _target(day, old, s.base, pick)
            near = old or datetime.combine(d, s.r._dtstart.time())
            new = next((t for x in _clocks(at, near, now, clocks, p, d) if (t := datetime.combine(d, time()) + x) > s.base), None)
    if new is None or new <= s.base or old is None and which and any(b - a > timedelta(days=1) and not a <= new <= b for a, b, _ in _spans(which, text, s, [said])):
        raise Unclear(OVER)                                   # 「这周例会改到周三」，这周的开过了、周三也过去了：说的不是下周三
    if was is not None:
        _agree(way, new, was)
    if new == old:
        raise Unclear(SAME)
    if new <= today.base:
        raise Past(f"改到的 {day_time(new, today.now)} 已经过了")
    if old is not None:
        today.drop(old)
    today.add(new)
    return today.saved(), new


def _restated(ws: list[Word], r: rrule, slot: datetime, now: datetime, clocks: Ways, p: dict, way: int, today: date) -> rrule:
    """整个重说了：「每周一上午十点」；没说几点的照原来几点，没说到什么时候的照原来的。"""
    got, *more = phrase.repeat(ws)
    if got.late or got.within or got.start or got.start_at:
        raise phrase.puzzled(ws)
    if more or len(got.times) > 1 or len(got.doms) > 1:
        raise Unclear("说了好几个时刻")
    if got.every.unit != "second":
        parts, c = got.times[0] if got.times else ((), None)
        bits = [Word("P", 0, 0, x) for x in parts] + ([Word("C", 0, 0, "", c)] if c else [])
        at = _clocks(bits, slot, now, clocks, p, when._days_of(got))[0]
        if at >= timedelta(days=1):
            raise Unclear("半夜的钟点还不会这样改")
        got.times = (((), Clock(at.seconds // 3600, at.seconds % 3600 // 60, at.seconds % 60, "24")),)
    w = when.repeated([got], now, clocks)
    if w[0].due is None:
        raise Unclear(w[0].how["why"])
    new = rrulestr(w[0].repeat["rule"])
    new = new.replace(until=new._until or r._until)
    if new._freq != r._freq or new._freq not in (DAILY, WEEKLY, MONTHLY) or r._byweekday and new._freq == DAILY != bool(new._byweekday):
        return new
    if new._freq == MONTHLY:                                  # 从原来下一次的那个月起
        return _from_month(new, slot, new._dtstart.time(), way, today)
    day = _weekday(min(new._byweekday), slot.date(), way if len(new._byweekday) == 1 else 0, today) if new._freq == WEEKLY else slot.date()
    return new.replace(dtstart=datetime.combine(day, new._dtstart.time()))


def _from_month(r: rrule, slot: datetime, at: time, way: int, today: date) -> rrule:
    """每月的规则从原来下一次（slot）的那个月写起；他说了往哪头挪、那个月的却在另一头的，从往那头的下一个月写起（_sure）。"""
    def first(k: int) -> datetime:
        month = datetime.combine(slot.date().replace(day=1) + relativedelta(months=k), at)
        return r.replace(dtstart=month, until=None).after(month, inc=True)
    start = first(0)
    if (start.date() - slot.date()).days * way < 0:
        near, start = start, first(way)
        _sure(near.date(), start.date(), way, today)
    return r.replace(dtstart=start)


def _new_rule(said: str, text: str, r: rrule, slot: datetime, now: datetime, clocks: Ways, p: dict, way: int, today: date) -> rrule:
    """以后每次都改：said 是他说的新时间，r 是原来的规则，slot 是原来规则上的下一次 → 新的规则，从 slot 那天（那周、那个月）起。
    today：他说话那天；说了从什么时候起的，是那一天（那以前的照旧，不用问是哪一个）。"""
    fixed = r._freq not in (HOURLY, MINUTELY, SECONDLY)
    if (by := shift(said, text, now)) is not None:           # 「都提前半小时」「都晚一天」
        if not fixed:
            raise Unclear("它不是在固定的钟点提醒的")
        start = _add(slot, by, now)
        k = (start.date() - slot.date()).days
        if by[1].months or by[1].years or k and (
                r._freq == DAILY and (r._byweekday or abs(k) >= 1 and by[1].days) or r._freq == YEARLY
                or r._freq == MONTHLY and (r._bynmonthday or r._bynweekday or r._bysetpos or start.month != slot.month or start.day > 28)):
            raise Unclear("这样挪日子就变了")
        kw = {"byweekday": tuple(sorted((x + k) % 7 for x in r._byweekday))} if r._freq == WEEKLY else (
            {"bymonthday": start.day} if k and r._freq == MONTHLY else {})
        return r.replace(dtstart=start, **kw)
    ws = _said(said, now)
    if sum(w.kind == "C" for w in ws) > 1:
        raise Unclear("说了好几个时刻")
    if any(w.kind in "VH" or w.said == "周末" for w in ws):
        return _restated(ws, r, slot, now, clocks, p, way, today)
    if not fixed:
        raise Unclear("它不是在固定的钟点提醒的")
    m = re.fullmatch("((?:D(?:J?D)*)|S|M)?(P{0,2}C?)", phrase.kinds(ws))
    if m is None or not ws:
        raise phrase.puzzled(ws) if ws else Unclear("没说改到什么时候")
    day = ws[:m.end(1)] if m[1] else []
    days = [d for w in day if w.kind == "D" for d in w.v]
    weekly = days and all(d.bare == "周" for d in days)
    at = _clocks(ws[m.start(2):], slot, now, clocks, p, frozenset(
        [d.at[0] for d in days] if weekly else range(7) if day or not r._byweekday else r._byweekday))[0]
    if at >= timedelta(days=1):
        raise Unclear("半夜的钟点还不会这样改")
    if not day:
        return r.replace(dtstart=datetime.combine(slot.date(), time()) + at)
    if weekly:
        if r._freq != WEEKLY or len(r._byweekday) > 1:
            raise Unclear("它不是一周一次的，没说清改哪一天" if r._freq == WEEKLY else "它不是每周提醒的")
        want = sorted({d.at[0] for d in days})
        first = _weekday(want[0], slot.date(), way if len(want) == 1 else 0, today)
        return r.replace(dtstart=datetime.combine(first, time()) + at, byweekday=tuple(want))
    dom = days[0].at[0] if len(days) == 1 and days[0].bare == "号" and days[0].at else day[0].v if day[0].kind == "M" else (
        -1 if day[0].kind == "S" and day[0].said in ("月底", "月末") else None)
    if dom is None:
        raise phrase.puzzled(ws)
    if r._freq != MONTHLY:
        raise Unclear("它不是每月提醒的")
    first = datetime.combine(slot.date().replace(day=1), time()) + at
    return _from_month(when.month_rule(r._interval, first, dom).replace(until=r._until), slot, first.time(), way, today)


def _shape(r: rrule) -> tuple:
    """规则说的是哪些日子（不管钟点、从哪天写起）。"""
    return r._freq, r._interval, r._byweekday, r._bynweekday, r._bymonth, r._bymonthday, r._bynmonthday, r._bysetpos


def every(said: str, text: str, p: dict, now: datetime, clocks: Ways, real: datetime | None = None) -> dict:
    """以后每次都改 → 要改的几项。"""
    _quoted(said, text)
    s = Series(p, real or now)
    base = s.base
    around = [x for x in (s.r.before(s.cur, inc=True), s.r.after(s.cur)) if x]
    slot = min(around, key=lambda x: (_period(s.r, x) != _period(s.r, s.cur), abs(x - s.cur)))      # 规则上的那一次
    way, pick = _way(said, text, p["text"], now)
    since = _since(phrase.lined(text), now)
    r = _new_rule(said, text, s.r, slot, now, clocks, p, pick, max(now.date(), since or now.date()))
    _agree(way, r._dtstart, slot)
    if (_shape(r), r._dtstart, r._until) == (_shape(s.r), slot, s.r._until):
        raise Unclear(SAME)
    clock_only = (_shape(r), r._dtstart.date()) == (_shape(s.r), slot.date())
    if since and since > base.date():                         # 那以前的照旧
        before = datetime.combine(since, time()) - timedelta(seconds=1)
        ex, rd = set(), set(s.left(datetime.combine(min(s.cur, base).date(), time()), before))
        r = r.replace(dtstart=r.after(before, inc=True))
    else:
        moved = {x: datetime.combine(x.date(), r._dtstart.time()) for x in s.ex}
        ex, rd = (set(moved.values()), {x for x in s.rd if x != s.cur}) if clock_only else (set(), set())
        if r._freq == s.r._freq in (DAILY, WEEKLY, MONTHLY) and (r._dtstart <= base or slot != s.cur):
            rd.add(s.cur)                                     # 新的时刻已经过了，或者这一次单独挪过：这一次照旧
            if r._dtstart > base:
                ex.add(r._dtstart)
    s.r, s.ex, s.rd = r, ex - rd, rd                          # 单独挪过的那次正好在新的时刻上：照响
    out = s.saved(when.describe(r, now))
    if "status" in out:
        raise Past("照新说的，已经没有下一次了")
    return out


def _period(r: rrule, t: datetime) -> tuple:
    return tuple(t.isocalendar()[:2]) if r._freq == WEEKLY else (t.year, t.month) if r._freq == MONTHLY else (t.date(),)


def _since(t: str, now: datetime) -> date | None:
    """「从下周开始」「明天起」→ 那一天（那一段的第一天）。"""
    ws = phrase.words(t, now.date())
    m = re.search("F?([DS])P{0,2}C?[GA]", phrase.kinds(ws))
    return phrase._first(ws[m.start(1)]) if m else None


# 听着像只是这一次、这一阵的字（FOR_NOW），说的是哪一阵、几次的字（SOME）。没有「以后」「每次」一起说的，不当成以后都这样
FOR_NOW = re.compile("先(?!生)|再|临时|暂时|这么一回|就一[次回]|[吃喝练学背做跑打交洗去写看]过|已经|等会|待会|一会儿|现在|单独|最近|在(?:开会|忙|外面|路上)|有事|没空")
SOME = re.compile("[几两二三四五六七八九十0-9]{1,5}[次回]|停(?:[几一两二三四五六七0-9]|一?阵)|节假日|假期|放假|出差|生病|感冒")
FOR_GOOD = re.compile("(?:以后|往后|今后)(?![推挪移延]|的?(?:以后|到时候?)?再[说看讲定议想])|从此|每[次天周月年回]|一直|固定|永远|再也|长期|彻底")


def is_once(said: str | None, which: str | None, text: str, flagged: bool, now: datetime, name: str = "") -> bool:
    """改时间、取消（said 空的）是只这一次，还是以后都这样：说新时间的那几个字里带「每」的是以后都这样；说了是哪一次的、新时间里说准了
    是哪一天的是只这一次；别的照模型判的。模型说是以后都这样，话里却说到了某一天、某一次，又没有「以后」「从下周开始」：
    Scope，不替他把整条改了、取消了；话里有「先」「临时」「吃过了」这类字（FOR_NOW，name：提醒的名字里的不算）、又没说以后都这样的也是。
    「出差」「停几天」（SOME）、「以后周末都不用」这种只去掉每周的哪几天的，说不出是哪几次：Unclear。"""
    ws, t = phrase.words(phrase.norm(said or ""), now.date()), phrase.lined(text)
    if any(w.kind in "VH" for w in ws):
        return False
    if which and re.search("(?:以后|往后|今后|从此|每)(?:的|每|个|到|逢|凡是|只要|是|一){0,4}" + re.escape(phrase.norm(which)), t) and not ALWAYS.fullmatch(phrase.norm(which)):
        raise Unclear(f"说的是以后每到「{which}」，还不会只改每周的哪几天")
    if flagged or which and not ALWAYS.fullmatch(phrase.norm(which)):
        return True
    since = _since(phrase.lined(text), now)
    if said is None and since is not None and since > now.date():      # 「从下周开始不用提醒了」：这周的还要，不能整条取消
        raise Unclear("说的是从哪天起不用，那以前的还要")
    if since is not None or FOR_GOOD.search(t):
        if plain.just_once(text, False):
            raise Unclear("又说就这一次，又说以后，没说清哪一条、哪一次")
        return False
    if plain.just_once(text, False):
        return True
    if any(not d.bare for w in ws if w.kind == "D" for d in w.v):
        return True
    why = "没说清是只那一次，还是以后都这样"
    if named := _named(text, now, said):
        days = phrase.text_of(named)
        if f"到{days}" in t or f"至{days}" in t:                 # 「取消到一月」：一月算不算在里面，两种说法对不上
            raise Unclear(why)
        if days not in t or any(w.kind == "?" or (w.v.b if w.kind == "S" else max((x for d in w.v for x in d.options), default=date.min)) < now.date() for w in named):
            raise Unclear(why)                                # 说到好几处日子，没说是哪几天，那天过去了：不知道他说的是哪一次
        raise Scope(why, days)
    if "期间" in text:
        raise Unclear(why)
    if m := re.search("[这那下]一?[次回]", text):
        raise Scope(why, m[0])
    bare = t.replace(phrase.norm(name) or "\n", "")
    if m := SOME.search(bare):
        raise Unclear(f"他说了「{m[0]}」，没说清是哪几次")
    if m := FOR_NOW.search(bare):
        raise Scope(f"他说了「{m[0]}」，没说清是只这一次，还是以后都这样")
    return False


def sure(e: Scope, p: dict, now: datetime) -> str | None:
    """只这一次，还是以后都这样，没说清（e）：两种说法都要改的是哪一次，交给 once、skip 的 which；他没说到哪天的，是下一次。
    可今天的又响过了：说的可能就是响过的那次，两种说法对不上，还是问他（e）。"""
    if e.which is None and Series(p, now).rung(datetime.combine(now.date(), time()), now.replace(tzinfo=None)):
        raise e
    return e.which or "下次"


# ───────────── 话里别的说时间的字 ─────────────

# 时段是几点到几点（从那天零点算，24 以上是第二天凌晨）：放宽了的，只用来看对不对得上
_PART = {"早": (4, 12), "清晨": (3, 10), "上午": (5, 13), "中午": (11, 15), "午后": (12, 19), "下午": (12, 20), "傍晚": (16, 21), "晚": (17, 30),
         "夜": (18, 30), "凌晨": (0, 7), "午夜": (22, 30), "深夜": (20, 30)}


def fits(w: Word, p: dict, now: datetime) -> bool:
    """他拿来说是哪一条的这个日子、时段、钟点（「周三的会」「下午三点那个」），和提醒 p 对不对得上。说了提前多久、截止的，那件事自己的时刻
    也算。跟进是程序自己挑的时候，他说的多半是那件事的日子，不拿这个比。"""
    if p["origin"] == "inferred":
        return True
    how, due = p.get("how") or {}, _local(p["due_ms"], now)
    whens = [due, *(datetime.fromisoformat(how[k]) for k in ("event", "deadline") if how.get(k))]
    timed = [t for t, k in zip(whens, ("due", *(k for k in ("event", "deadline") if how.get(k)))) if k == "due" or "T" in how[k]]
    each = [how[k] for k in ("event_every", "deadline_every") if how.get(k)]       # 「每周一 09:00」
    r = _read(p["repeat"]["rule"])[0] if p.get("repeat") else None
    # 重复的：刚过去的几次也算（「今天的推到晚上」），是哪一次由 is_once、skip 去看
    days = [t.date() for t in whens] if r is None else [due.date(), *(t.date() for t in r.replace(dtstart=min(r._dtstart, due - timedelta(days=8))).between(
        due - timedelta(days=8), due + timedelta(days=400)))]

    def on(d: phrase.Day) -> bool:
        if d.bare == "周":
            return any(x.weekday() == d.at[0] for x in days) or any(x.startswith("每周") and phrase.DAYS[d.at[0]] in x.split(" ")[0] for x in each)
        if d.bare == "号":
            return any(x.day == d.at[0] for x in days) or any(f" {d.at[0]} 日" in x for x in each)
        return any((x.month, x.day) == d.at for x in days) if d.at else any(o in days for o in d.options[:1])
    if w.kind == "D":
        return all(on(d) for d in w.v)
    if w.kind == "S":
        return any(w.v.a <= x <= w.v.b for x in days)
    if w.kind == "H":
        return all(x.weekday() < 5 for x in days)
    if w.kind == "N":
        return any(x.weekday() == w.v.weekday and (w.v.n == (x.day - 1) // 7 + 1 or w.v.n < 0 and (x + timedelta(days=7)).month != x.month) for x in days)
    if w.kind == "M":
        return any((x + timedelta(days=-w.v)).day == 1 for x in days)
    if w.kind == "V":
        unit = {DAILY: "day", WEEKLY: "week", MONTHLY: "month", YEARLY: "year"}.get(r._freq, "second") if r else None
        k = {HOURLY: 3600, MINUTELY: 60}.get(r._freq, 1) if r else 1
        return r is not None and w.v.unit in ("", unit) and w.v.n == r._interval * k
    minutes = [t.hour * 60 + t.minute for t in timed] + [int(x[-5:-3]) * 60 + int(x[-2:]) for x in each if ":" in x[-5:]]
    if w.kind == "C":
        if w.v.half == "now":
            return False
        want = {(w.v.h % 12 + 12 * k) * 60 + w.v.m for k in ((0,) if w.v.half == "am" else (1,) if w.v.half == "pm" else (0, 1))} if w.v.half != "24" else {w.v.h % 24 * 60 + w.v.m}
        return any(x in want for x in minutes)
    if w.kind == "P":
        a, b = next((v for k, v in _PART.items() if k in w.said and (k != "夜" or w.said not in ("午夜", "深夜"))), (0, 0))
        return any(a * 60 <= x < b * 60 or a * 60 <= x + 1440 < b * 60 for x in minutes)
    return False


def displayed(answer: str, ps: list[dict], now: datetime) -> list[str]:
    """这段回答里真写着哪几条提醒（ps：这一轮给它看过的），编号。一句（一行）里有它的内容，又有它自己的那一天（重复的：它响的哪一天都行）、那个钟点，才算。
    回答里有一个钟点没有着落（那一句没写内容、没写是哪天，写的是别的时候，写着内容的几条都对得上）：没读全，一条都不算。只读出一半的，会把几条当成一条。
    只认写出来的字：没认出来的，他没点名的时候多问他一句。"""
    out: set[str] = set()
    day, closed = [], False                                  # 一个钟点前面最近说的是哪天：上面一行写着的也算（「都在 12 月 29 日：」，下面一行一条）
    names = sorted({phrase.norm(p["text"]) for p in ps}, key=len, reverse=True)
    for s in map(phrase.norm, re.split(f"[{phrase.STOPS}]", answer)):
        here = [p for p in ps if phrase.norm(p["text"]) in s]
        base = now.astimezone(when.zone(here[0]["tz"])) if here else now
        for x in names:
            s = s.replace(x, "#")
        part, closed = [], True
        for w in phrase.words(s, base.date()):
            if w.kind in "VHS" or w.kind == "D" and not all(d.bare in ("周", "号") for d in w.v) or w.kind in "DNM" and closed:
                day, part, closed = [w], [], False
            elif w.kind in "DNM":
                day.append(w)
            elif w.kind == "P":
                part = [w]
            elif w.kind == "C":
                like = [p for p in here for t in (p["due_ms"], p["fired_ms"]) if t and _written(day, [*part, w], {**p, "due_ms": t, "origin": "asked", "how": {}}, base)]
                fit = {p["reminder_id"] for p in like if p["status"] == "active"} or {p["reminder_id"] for p in like}          # 同名同时、早先取消了的那条，不和还在等的混
                if len(fit) != 1:
                    return []
                out |= fit
                part, closed = [], True
    return list(dict.fromkeys(p["reminder_id"] for p in ps if p["reminder_id"] in out))


def _written(day: list[Word], clock: list[Word], p: dict, now: datetime) -> bool:
    """写着的这一天（「每周六」「12 月 28 日（星期一）」）、这个钟点，是不是正好 p 的。重复的：往后它响的哪一天都算（「明天 07:30 吃药」，下一次是今天）。"""
    now = now.astimezone(when.zone(p["tz"]))
    due = _local(p["due_ms"], now).date()
    if not all(fits(w, {**p, "repeat": None}, now) for w in clock):
        return False
    if any(w.kind in "VHNM" for w in day):
        return bool(p.get("repeat")) and all(fits(w, p, now) for w in day)
    days = [d for w in day if w.kind == "D" for d in w.v]
    full = [d.options for d in days if d.bare != "周"] or [d.options for d in days]          # 「12 月 28 日（星期一）」：星期几只用来核对
    r, skipped, added = _read(p["repeat"]["rule"]) if p.get("repeat") else (None, set(), set())

    def rings(x: date) -> bool:
        a = datetime.combine(x, time.min)
        return x == due or r is not None and x > due and any(t not in skipped for t in [*r.between(a, a + timedelta(hours=23, minutes=59), inc=True), *(t for t in added if t.date() == x)])
    return any(rings(x) for x in (full[0] if full else ()) if all(x in o for o in full) and all(d.bare != "周" or d.at[0] == x.weekday() for d in days))


def used(ch: dict, found: list[dict]) -> list[str]:
    """这一轮别的几处改动用掉的几句。同一条的另一处「提前半小时」，own 拿掉了「提前」：剩下的「半小时」也是它的。"""
    out = [phrase.norm(c[k]) for c in found if c is not ch for k in ("when", "what", "which", "reason") if c[k]]
    return [*out, *(x[m.end():] for x in out if (m := WAY.match(x)))]


def told(text: str, p: dict, ch: dict, now: datetime, found: list[dict] = (), others: list[str] = ()) -> tuple[list[Word], list[Word]]:
    """他这句话里除了新时间（ch 的 when）还有哪些说时间的字：（拿来说是哪一条、哪一次的，说着这一条或接着说它的小句里的；哪一次的
    （which）算在里面；剩下几小句里没着落的）。提醒的名字里的、说原因的、别的几处改动用掉的、自己说着另一件事的（「后天有客人」）不算。
    found：这一轮的几处改动；others：别的几条提醒的内容。"""
    x, name = phrase.Talk(text, now.date()), phrase.norm(p["text"])
    # 「从下周开始」：那以后用新的（every）
    since = [(x.ws[m.start()].a, x.ws[m.end() - 1].b) for m in re.finditer("F?[DS]P{0,2}C?[GA]", phrase.kinds(x.ws))] if p.get("repeat") else []
    new = phrase.words(phrase.norm(ch["when"] or ""), now.date())
    fresh = {w.said for w in new}
    verb = plain.STRONG[ch["action"]]
    # 有着落的「那天」：这一条自己的那天（只有一次的），刚说的新日子
    once, dated = not p.get("repeat"), any(w.kind in "DSNM" for w in new)
    then = [s for a, b, _ in x.parts for s in phrase.own_day(x.t, a, b, [(a + c, a + d) for c, d in phrase.commons(x.t[a:b], name)], once, (once or dated) and (
        plain.gone(x.t[a:b], ch["action"]) or not verb.search(x.t, a, b) and not phrase.LINK.search(x.t, a, b) and not any(w in x.t[a:b] for w in fresh)))]
    done = x.mask([*x.places(name), *x.places(phrase.norm(ch["reason"] or "")), *since, *(y for u in used(ch, found) for y in x.places(u)),
                   *(phrase.commons(x.t, phrase.norm(ch["what"])) if ch["what"] else []), *then])
    mine, rest, last = [], [], True
    for a, b, _ in x.parts:
        said = x.t[a:b]
        if plain.was(said, ch["action"]):                     # 「之前也取消过一次」：说的是以前的事
            continue
        words = []
        for k in x.inside(a, b):
            if done.find(0, x.ws[k].a, x.ws[k].b) < 0:
                continue
            w = x.left(x.ws[k], done)
            if w.kind == "?":                                 # 「吃药以后提前半小时」的「以后」说的是每次，is_once 去看
                w = Word("?", w.a, w.b, re.sub("以后|往后|今后|从此|之后", "", w.said))
            # 改内容的：不认得的字是内容（「买鸡蛋的时候带瓶酱油」）
            if w.kind in "DSNMVHUCLPXZBW":
                words.append(w)
            elif w.kind == "?" and ch["action"] != "reword" and (s := phrase.odd(w)):
                words.append(Word("?", w.a, w.b, s))
        about = plain.mentions(said, name)
        act = about or bool(verb.search(said)) or any(w.said in fresh for w in words)
        # 「提醒我交电费」：另外要提醒的一件，不是说这一条的
        new = not about and (m := plain.REMIND.search(said)) and phrase.OWN.search(said, m.end())
        if new or not act and any(plain.mentions(said, o) for o in others):
            act = last = False
        elif act:
            last = True
        left = [w for w in words if w.said not in fresh]
        if act:
            mine += left
        elif left and last and (phrase.LINK.search(said) or not phrase.OWN.search("".join(w.said for k in x.inside(a, b) if (w := x.ws[k]).kind == "?"))):
            rest += left
    return mine, rest


def stray(text: str, p: dict, ch: dict, now: datetime, found: list[dict] = (), others: list[str] = ()) -> None:
    """说时间的字都要有着落：不是新时间、不是哪一次（which），又和这条提醒原来的日子钟点对不上的，Unclear，说出是哪几个字。"""
    mine, rest = told(text, p, ch, now, found, others)
    which = {w.said for w in phrase.words(phrase.norm(ch["which"] or ""), now.date())} if p.get("repeat") else set()
    if w := next((w for w in mine if w.said not in which and not fits(w, p, now)), None):
        raise Unclear(f"他说的「{w.said}」和这条提醒对不上" if w.kind in "DSNMVHPC" else f"这一句里还说了「{w.said}」，没用上")
    if w := next((w for w in rest if w.said not in which), None):
        raise Unclear(f"这一句里还说了「{w.said}」，没用上")


def waiting(p: dict) -> bool:
    """最近一次响了、还没标完成。"""
    return bool(p["fired_ms"]) and p["fired_ms"] > (p.get("done_ms") or 0)


def postpone(p: dict, due_ms: int, now: datetime) -> dict:
    """在 App 里把重复的提醒推迟到 due_ms → 要改的几项。影响的只有那一次，别的次数一次不少、一次不多：
      · 响了还没标完成的那一次：到时候另响一次，原来排着的都照响。
      · 没有响了还没标的：挪的是还没响的下一次，原来那一次不再响。
      · 刚推迟过、那以后还没响过（fired_ms 空着）：换成新的时刻，不是再加一次（两台设备各点了一次）。
    同一个请求又来一遍（due_ms 就是 snoozed_ms）：什么都不变，返回空的，响过了也不再响一遍。"""
    if p.get("snoozed_ms") == due_ms:
        return {}
    s, new = Series(p, now), _local(due_ms, now)
    last = p.get("snoozed_ms") and _local(p["snoozed_ms"], now)
    if p["fired_ms"] is None and last in s.rd:
        s.rd.discard(last)
    elif not waiting(p):
        s.drop(s.cur)
    s.add(new)
    due = due_ms if new <= s.base else s.saved()["due_ms"]
    return {"due_ms": due_ms if due // 1000 == due_ms // 1000 else due, "repeat": s.repeat(), "status": "active", "fired_ms": None,
            "snoozed_ms": due_ms}


def skip_next(p: dict, now: datetime) -> dict:
    """在 App 里跳过下一次 → 要改的几项；后面没有了就标完成。"""
    s = Series(p, now)
    s.drop(s.cur)
    change = s.saved()
    return {**change, "status": "done"} if change.get("status") == "cancelled" else change


def pressed(p: dict, want: dict, now: datetime) -> dict:
    """在 App 里点的（want：server.do_reminder 认过的那几种写法）→ 提醒要改的几项。同一个请求来两遍、两台设备各点一次，和点一次一样：
    已经是那个样子的、那一次已经不是下一次的，返回空的。整条取消了的重复提醒不会因为推迟又回来。"""
    active = p["status"] == "active"
    if "skip" in want:                               # 响过、还没标完成的那一次不是它：不替他标
        return {**skip_next(p, now), "skipped_ms": p["due_ms"]} if active and p["due_ms"] == want["due_ms"] else {}
    if want == {"status": "done"} and p.get("repeat") and (active or p.get("done_by") == "repeat_end"):      # 最后一次响完就是 done 了
        return {"done_ms": ledger.ms(now)} if waiting(p) else {}
    if "due_ms" not in want:
        return want if active else {}
    if p["status"] == "cancelled" and p.get("repeat"):
        return {}
    change = postpone(p, want["due_ms"], now) if p.get("repeat") else {} if p["due_ms"] == want["due_ms"] else {
        "due_ms": want["due_ms"], "status": "active", "fired_ms": None}
    return {**change, "done_by": None} if change and p.get("done_by") else change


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
