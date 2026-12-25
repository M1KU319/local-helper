"""记住的一句从哪天起才是这样、从哪天起不是了（docs/秘书后台.md「它记住什么」）。日子写在那一句末尾，他在文件里、App 里看得见，改了也算数：
  钢琴课每周四（2027 年 9 月 1 日起）          那天以前还不是这样；习惯那天才开始照办
  钢琴课每周三（2027 年 9 月 1 日起不是了）    到那天就是以前的事（ledger.memory_entry 算成被换掉了）
他话里说的从哪天起（「九月起改成周四」「从下周一开始」）由程序认（begins），日子怎么算照 phrase.py；定几点、几条的习惯（rules.py），打头说的只到哪天（「到一月十号为止……」「这周……」）也认（lasts）。只说打算的（「下个月搬去伦敦」）不算：没说从此就这样了。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import NamedTuple

from . import phrase
from .plain import agrees

_MARK = re.compile(r"(?<!\s)\s*+（\s*([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日起(不是了)?\s*）\s*$")


def today() -> date:
    return datetime.now().astimezone().date()


def day_text(d: date) -> str:
    return f"{d.year} 年 {d.month} 月 {d.day} 日"


def unmarked(line: str) -> str:
    while (short := _MARK.sub("", line)) != line:
        line = short
    return line


def spans(line: str) -> tuple[date | None, date | None]:
    """（从哪天起才是这样，从哪天起不是了）。没写、写的没有这一天：None。"""
    start = over = None
    while m := _MARK.search(line):
        try:
            day = date(int(m[1]), int(m[2]), int(m[3]))
            start, over = (start, day) if m[4] else (day, over)
        except ValueError:
            pass
        line = line[:m.start()]
    return start, over


def mark(line: str, start: date | None, over: date | None = None) -> str:
    """这一句后面写上从哪天起、从哪天起不是了；以前写着的换掉。"""
    return unmarked(line) + (f"（{day_text(start)}起）" if start else "") + (f"（{day_text(over)}起不是了）" if over else "")


def within(a: str, b: str) -> bool:
    """a 那一句管的日子都在 b 那一句的里面，还没过完。"""
    (start, end), (first, last) = spans(a), spans(b)
    return (first or date.min) <= (start or date.min) and (end or date.max) <= (last or date.max) and (end is None or end > today())


def past(line: str) -> bool:
    """说了只到哪天的，那天已经过了。"""
    over = spans(line)[1]
    return over is not None and over <= today()


def later(line: str) -> date | None:
    """以后的哪天起才是这样；现在就是这样了的：None。"""
    start, _ = spans(line)
    return start if start is not None and start > today() else None


def coming(line: str) -> bool:
    """还没到时候：以后的哪天起才是这样。"""
    return later(line) is not None


def was(line: str, told: date, ended: date) -> str:
    """换掉了的一句是从什么时候到什么时候的：以前的：2026 年 3 月 2 日记下，2026 年 12 月 25 日改掉。改掉的那天是他说起的那天；他说准了从哪天起的，写「起不是了」。"""
    start, over = spans(line)
    return f"以前的：{f'{day_text(start)}起' if start else f'{day_text(told)}记下'}，{f'{day_text(over)}起不是了' if over else f'{day_text(ended)}改掉'}"


class Begin(NamedTuple):
    """他说的从哪天起。day：哪天，在他说这句话的那天以后。why 不为空的：说不准是哪天，要问他；day 是多半指的那天，没有是 None。said：他说这个的那几个字（norm 过的）。"""
    day: date | None
    said: str = ""
    why: str = ""


VAGUE = "没说准是哪一天"
_NEXT = re.compile("明年|后年|下一?年")
_DONE, _STILL = re.compile("已经|早就|今年|去年|前年|前阵子|[改换搬]过了"), re.compile("一直|到现在|至今")          # 说的是过去的那一次；从那时到现在
_EXACT = re.compile("[下明后本这周]|20[0-9][0-9]")                # 日子里有这些字的，说准了是哪一次；「三月」可能是过去的
_SOMETIME = re.compile("(?:学期|学年|暑假|寒假|开学|放假|过完年|年后|节后|入职|毕业|退休|出院|回国|结婚|到期|满月|生完|考完|做完|搬完)(?:了|的)?(?:以?后)?$")


def _day(w: phrase.Word, base: date) -> tuple[date | None, str]:
    """一个日子、一段日子的头一天（「月底」是最后一天），和要问他什么。今年的过了、没说是明年的：明年的那天，问他是不是。"""
    def first(x: phrase.Word) -> date | None:
        v = x.v[0] if x.kind == "D" else x.v
        return (v.options or (None,))[0] if x.kind == "D" else v.b if v.end else v.a
    bad = (w.v[0] if w.kind == "D" else w.v).bad
    if not bad or first(w) == base:
        return first(w), ""
    later = phrase.words("明年" + w.said, base)[0]
    return first(later) if later.kind in "DS" else None, bad


def begins(clause: str, base: date) -> Begin | None:
    """他的一小句里说的从哪天起（「九月起」「从下周一」「三天后开始」；base：说这句话的那天）。没说、就是那天、是过去的：None。日子就是改成的那个值（「从周三改到周四」）、
    说不是那天的（「不是九月起」），不算。"""
    s = phrase.norm(clause)
    ws = [w for w in phrase.words(s, base) if w.kind != "-"]
    for i, w in enumerate(ws):
        prev, nxt = ws[i - 1] if i else None, ws[i + 1] if i + 1 < len(ws) else None
        if nxt and re.search("[^的就都也]", s[w.b:nxt.a]):              # 「周末的提醒以后都推迟」：以后说的不是周末以后
            nxt = None
        if w.kind == "G" and prev and prev.kind == "?" and _SOMETIME.search(prev.said):      # 「下学期起」「开学以后开始」
            return Begin(None, w.said, VAGUE)
        if w.kind == "L" and nxt and nxt.kind == "A" and w.v.dated:                          # 「三天后」「两个月以后」
            return Begin(None, s[w.a:nxt.b], VAGUE) if w.v.about or w.v.half_month else Begin(base + w.v.calendar(), s[w.a:nxt.b])
        if w.kind not in "DS" or w.kind == "D" and len(w.v) > 1 or prev and (prev.kind in "TBUV" or re.search("不(?:是|从)?$", prev.said)):
            continue
        said, from_ = nxt is not None and nxt.kind in "GA", prev is not None and prev.kind == "F"
        if from_ and i > 1 and re.search("不(?:是)?$", ws[i - 2].said):
            continue
        if not said and (not from_ or any(x.kind == w.kind for x in ws[i + 1:])):             # 「从 1 号改到 3 号」：原来的值
            continue
        day, why = _day(w, base)
        maybe = not _EXACT.search(w.said) and not _NEXT.search(s)
        if (why or maybe) and _STILL.search(s) or why and _DONE.search(s) or day is not None and day <= base:
            return None
        why = why or ("没说准是已经这样了，还是到那天才开始" if maybe and _DONE.search(s) else "")
        return Begin(day, s[prev.a if from_ else w.a:nxt.b if said else w.b], (why or VAGUE) if day is None else "" if _NEXT.search(s) else why)
    return None


def cut(text: str, base: date) -> str:
    """去掉他说的从哪天起那几个字，剩下的是改成什么样：「下周一起没说几点的提醒定在 8 点」→「没说几点的提醒定在 8 点」。"""
    b = begins(text, base)
    if b is None:
        return text
    rest = re.sub(r"\s*".join(map(re.escape, b.said)) + r"\s*[，,]?\s*", "", text, count=1, flags=re.I)
    return rest if re.search(r"\w", rest) else text


def lasts(line: str, base: date) -> tuple[date | None, date, str] | None:
    """一句打头说了只到哪天的（「到一月十号为止，」「月底以前」「这周」「下周」「明天」）→（从哪天起，已经开始了的是 None；从哪天起就不是了；去掉那几个字，剩下的）。没说、说不准是哪天的：None。"""
    s = phrase.norm(line)
    ws = [w for w in phrase.words(s, base) if w.kind != "-"][:3]
    m = re.match("(T)?([DS])(?:(Z)|(B))?", phrase.kinds(ws))
    if m is None or ws[0].a or (w := ws[m.start(2)]).kind == "D" and len(w.v) > 1:
        return None
    try:
        first, last = w.v.a if w.kind == "S" else phrase.last_day(w), phrase.last_day(w, m[4] is not None)
    except phrase.Unclear:
        return None
    if last < base:
        return None
    said, rest = s[:ws[m.end() - 1].b], r"[\s，,：:的里]*"
    left = re.sub(r"\A\s*" + r"\s*".join(map(re.escape, said)) + rest, "", line, count=1, flags=re.I)
    return None if m[1] or m[3] or m[4] or first <= base else first, last + timedelta(days=1), left if left != line else re.sub(r"\A" + rest, "", s[len(said):])


def alone(clause: str, base: date) -> bool:
    """这一小句只说了从哪天起（「从九月起，」）：说的是挨着的那一小句。"""
    return begins(clause, base) is not None and re.fullmatch(r"(?:\W|的|就|呢|啊|吧)*", cut(phrase.norm(clause) + "。x", base).removesuffix("x")) is not None


_ANSWER = re.compile(r"[\W从自起开始以后就是的对嗯哦说我指吧啊呢了那这个算今去前明后下年已经早改换搬过到在]*")


def answered(text: str, guess: date | None, base: date) -> date | None:
    """问了他从哪天起，他答的（「明年」「二月十五号」「已经改了」）是哪天；已经改了的是 base。整句不是在答这个：None。guess：多半指的那天。"""
    s = re.sub("不是[^，,。.;；]*[，,。.;；]*", "", phrase.norm(text))
    days = [w for w in phrase.words(s, base) if w.kind in "DS"]
    if guess and agrees(text):
        return guess
    rest = s
    for w in days:
        rest = rest.replace(w.said, "", 1)
    if not s or not _ANSWER.fullmatch(rest):
        return None
    if _DONE.search(s):
        return base
    if guess and _NEXT.search(s) and all(w.kind == "S" and _NEXT.fullmatch(w.said) for w in days):        # 只说了「明年」
        return guess
    return max(day, base) if days and (day := _day(days[0], base)[0]) else None
