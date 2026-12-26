"""结构化偏好、适用范围和主动消息上限。旧禁令的防护单独保留在 bans。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

from .. import sensitive
from ..inference import schema
from . import period, phrase
from .when import span

KINDS = ("time", "morning", "afternoon", "evening", "hours", "daily", "lead", "followup")
CLOCKS = ("time", "morning", "afternoon", "evening")
RANGE = {"time": (0, 23), "morning": (5, 11), "afternoon": (12, 17), "evening": (17, 23)}   # 几点算得上这一种
WHAT = {"time": "没说几点的提醒", "morning": "只说了上午的提醒", "afternoon": "只说了下午的提醒", "evening": "只说了晚上的提醒"}
PART = {"上午": "morning", "下午": "afternoon", "晚上": "evening"}                     # 跟进的时段：模型的写法 → 程序的
PART_NAME = {v: k for k, v in PART.items()}
DEFAULT = {"time": "09:00", "morning": "09:00", "afternoon": "15:00", "evening": "20:00"}      # 没有习惯管着时定在几点
# 给模型的写法：kind 是 none 就不是这几样
SCHEMA = schema(kind={"type": "string", "enum": ["none", *KINDS]}, at={"type": ["string", "null"]},
                part={"type": ["string", "null"]}, start={"type": ["integer", "null"]}, end={"type": ["integer", "null"]},
                n={"type": ["integer", "null"]})
ONLY_CLICKS = "发不发云端只认你点的，在 App「发不发云端」里改"
NONE = {"kind": "none", "at": None, "part": None, "start": None, "end": None, "n": None}

ALL = frozenset(range(7))


def topic(on: dict | None) -> str | None:
    """on 里说的哪一类事、什么情形（只管它的，或者除了它的）。"""
    return on and (on.get("about") or on.get("but", {}).get("about"))


def weekdays(on: dict | None) -> frozenset[int]:
    return frozenset((on or {}).get("days", ALL))


def _flat(on: dict | None) -> dict:
    """比是不是同一个范围用的：哪一类事不管空格、大小写。"""
    return {k: _flat(v) if k == "but" else phrase.norm(v) if k == "about" else v for k, v in (on or {}).items()}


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
            ) + on.get("about", "")


def front(on: dict | None, of: str) -> tuple[str, str]:
    """一句规矩前面、后面写的条件。of：哪一类事后面接的字。"""
    on = on or {}
    head = where(on)
    return head + (of if "about" in on else ""), f"，{where(on['but'])}除外" if "but" in on else ""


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


def quiet(rule: dict | None) -> bool:
    """一条都不主动说的那一样（「以后别主动找我」「周末别主动找我」）。"""
    return rule is not None and rule["kind"] == "daily" and rule["n"] == 0


def barring_line(e: dict) -> bool:
    """记下的一条是不许找他的（哪几个钟点、哪几天、一直）。"""
    return (e.get("rule") or {}).get("kind") in ("hours", "daily")


# 仅用作无结构化标记的旧记录保护，不据此推算时段、数量，也不解除已有禁令。
_BAN = re.compile("(?<![特分级类区个识鉴派辨送离告性派])别(?![的人处名墅致扭针墨是]|忘|漏|落下|错过|弄丢|迟到)|(?<!要)不要(?!紧|忘|漏|落下|错过|弄丢|迟到|钱|求)|不许|不准|(?<!能)不能(?!忘|漏|少|没有)|不可以?(?![思能])|不得(?![不已了])|"
                  "禁止|严禁|切勿|请勿|勿(?=[动扰打发给提])|甭|(?:绝|再也)不(?:要|能|许|准)?|不再|"
                  "(?<![是要会能用必])不(?:主动|擅自|随便|私自)?(?:替|帮|跟|和|给|把|向|往|对(?=\\w)(?![不啊呀吧])|发|打|回复?|提(?!前|醒)|说|讲|写|用(?=[^再]*[字词表语文])|推荐|联系|透露|告诉|约|订|买|付|转发?|删|动|碰|打扰|催|谈|聊)|"
                  r"(?<![a-z])(?:never|don['’]?t|do not|must not|mustn['’]?t|no more|stop)(?![a-z])", re.I)


def bans(line: str) -> bool:
    """没有结构化标记的历史记录，保留原有禁令保护，不能据此获得授权。"""
    line = period.unmarked(line)
    return _BAN.search(phrase.norm(line)) is not None or _BAN.search(line) is not None          # norm 去掉了空格，英文照原样看


def temporary(e: dict) -> bool:
    """这一条到哪天就不是了，那天以后照平常的。说好了哪天由别的一条接着的（replaced_by，memory.swapped），不是。"""
    return period.spans(e["line"])[1] is not None and not e.get("replaced_by")


def _dates(e: dict) -> tuple[date, date]:
    start, over = period.spans(e["line"])
    return start or date.min, over or date.max


def over(new: dict, old: dict) -> bool:
    """同类型、同范围的普通偏好按版本交替。限额和禁令不得由一条新偏好自动解除。"""
    a, b = new["rule"], old["rule"]
    if barring_line(old):
        return False
    if a["kind"] != b["kind"] or _flat(a.get("on")) != _flat(b.get("on")) or temporary(new) != temporary(old):
        return False
    (start, end), (was, till) = _dates(new), _dates(old)
    return not temporary(new) or start <= max(was, period.today()) and end >= till


def within(window: tuple[int, int], hour: int) -> bool:
    """这个钟点在不在时段里。(22, 2) 是晚上 10 点到第二天 2 点；(12, 12) 是哪个钟点都不行（window）。"""
    a, b = window
    return a <= hour < b if a <= b else hour >= a or hour < b


def window_text(window: tuple[int, int]) -> str:
    a, b = window
    return f"{a}–{b} 点" if a < b else f"{a} 点到第二天 {b} 点"


def _scope_valid(on: dict, *, exception: bool = False) -> bool:
    if not isinstance(on, dict) or not on or on.keys() - {"days", "about", "but"}:
        return False
    if "days" in on:
        days = on["days"]
        if not (isinstance(days, list) and days and all(type(d) is int and d in ALL for d in days)
                and len(days) == len(set(days))):
            return False
    if "about" in on:
        return isinstance(on["about"], str) and bool(on["about"].strip()) and "but" not in on
    return not exception and ("but" not in on or _scope_valid(on["but"], exception=True))


def known(rule: dict | None) -> dict | None:
    """验证总账结构和工具支持的范围。未知权限、损坏字段和无法表达的范围不生效。"""
    if not isinstance(rule, dict) or (k := rule.get("kind")) not in KINDS:
        return None
    if "on" in rule and (not _scope_valid(rule["on"]) or k in ("hours", "daily") and topic(rule["on"])):
        return None
    fields = rule.keys() - {"kind", "on"}
    if k in CLOCKS or k == "followup" and fields == {"at"}:
        at = rule.get("at")
        valid = fields == {"at"} and isinstance(at, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at)
    elif k == "followup":
        valid = fields == {"part"} and isinstance(rule["part"], str) and rule["part"] in PART_NAME
    elif k == "hours":
        start, end = rule.get("start", 0), rule.get("end", 24)
        valid = (bool(fields) and fields <= {"start", "end"} and type(start) is int and type(end) is int
                 and 0 <= start < 24 and 0 < end <= 24 and start != end)
    else:
        n = rule.get("n")
        valid = fields == {"n"} and type(n) is int and (0 <= n <= 20 if k == "daily" else 1 <= n <= 24 * 31)
    return rule if valid else None


def check(raw: dict | None) -> dict | None:
    """将模型协议中的空字段、钟点和枚举转换为总账格式。拒绝额外字段。"""
    if not isinstance(raw, dict) or raw.keys() - {*NONE, "on"}:
        return None
    rule = {k: v for k, v in raw.items() if v is not None}
    if isinstance(at := rule.get("at"), str) and re.fullmatch(r"[0-9]:[0-5][0-9]", at):
        rule["at"] = "0" + at
    if isinstance(part := rule.get("part"), str):
        rule["part"] = PART.get(part, part)
    if type(rule.get("end")) is int and rule["end"] == 0:
        rule["end"] = 24
    return known(rule)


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
    rule, out, told = new.get("rule"), [], []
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
            out.append(f"{where(on)}的还照{amount(r)}" if "but" not in on else f"「{e['line']}」还照旧")
        elif rule["kind"] in ("hours", "daily"):
            out.append(f"「{e['line']}」还在，两条都管得到的时候照严的")
        elif on is None:
            out.append(f"别的还照{amount(r)}")
        elif inner and "but" not in on:
            out.append(f"{where(on)}的还照{amount(r)}")
        else:
            out.append(f"「{e['line']}」还照旧" + ("" if inner or outer else "，两条都管得到的照刚说的这条"))
    return "，".join(out), told


def spoken(at: str) -> str:
    """"22:30" → 晚上 10 点半。"""
    h, m = int(at[:2]), int(at[3:])
    part = "凌晨" if h < 5 else "早上" if h < 9 else "上午" if h < 12 else "中午" if h == 12 else "下午" if h < 18 else "晚上"
    return f"{part} {h - 12 if h > 12 else h} 点" + ("" if not m else "半" if m == 30 else f" {m} 分")


def say(rule: dict) -> str:
    """结构化规则的显示文字，例如没说几点的提醒都定在上午 10 点；周末学习的提醒，没说几点的都定在上午 11 点。"""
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


def applies(entry: dict, rule: dict, day: date) -> bool:
    """主动消息条款的日期和星期，执行和展示用同一判断。"""
    return not _then(entry, day) and day.weekday() in weekdays(rule.get("on"))


def _window(habits: list[dict], default: tuple[int, int], day: date) -> tuple[tuple[int, int], Way]:
    """各条适用的时窗取交集。仅一侧有明确上限时，另一侧照默认。"""
    every = of(habits).get("hours", [])
    fit = [e for e in every if applies(e, e["rule"], day)]
    if not fit:
        return default, Way(None, tuple((e, "day") for e in every))
    way = Way(fit[-1], tuple((e, "also" if e in fit else "day") for e in every if e is not fit[-1]))
    allow = set(range(24))
    for e in fit:
        r = e["rule"]
        allow &= {h for h in range(24) if within((r.get("start", 0), r.get("end", 24)), h)}
    if not any("start" in e["rule"] for e in fit):
        allow &= set(range(default[0], 24))
    if not any("end" in e["rule"] for e in fit):
        allow &= set(range(default[1]))
    return _bounds(allow), way


def _bounds(hours: set[int]) -> tuple[int, int]:
    """单个时窗不能表达不连续的交集。发生冲突时禁止发送。"""
    if len(hours) == 24:
        return (0, 24)
    starts = [h for h in hours if (h - 1) % 24 not in hours]
    ends = [h + 1 for h in hours if (h + 1) % 24 not in hours]
    return (starts[0], ends[0]) if len(starts) == 1 else (0, 0)


def constraint(entry: dict) -> dict | None:
    """Structured limits on new entries use a complete, unqualified window or quota."""
    rule = known((entry.get("terms") or {}).get("preference"))
    if rule and "on" not in rule and (rule["kind"] == "daily" or
                                      rule["kind"] == "hours" and {"start", "end"} <= rule.keys()):
        return rule
    return None


def constraints(habits, kind, day):
    for entry in habits:
        rule = constraint(entry)
        if rule and rule["kind"] == kind and applies(entry, rule, day):
            yield {**entry, "rule": rule}


def window(habits: list[dict], default: tuple[int, int], day: date) -> tuple[tuple[int, int], Way]:
    hours, way = _window(habits, default, day)
    for entry in constraints(habits, "hours", day):
        rule = entry["rule"]
        allow = (rule["start"], rule["end"])
        common = {h for h in range(24) if within(hours, h) and within(allow, h)}
        if len(common) == sum(within(hours, h) for h in range(24)):
            continue
        hours, way = _bounds(common), Way(entry)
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
    for entry in of(habits).get("daily", []):
        if applies(entry, entry["rule"], day) and entry["rule"]["n"] < n:
            n, way = entry["rule"]["n"], Way(entry)
    for entry in constraints(habits, "daily", day):
        if entry["rule"]["n"] < n:
            n, way = entry["rule"]["n"], Way(entry)
    return n, way
