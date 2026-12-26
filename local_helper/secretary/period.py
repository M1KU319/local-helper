"""记住的一句从哪天起才是这样、从哪天起不是了（docs/秘书后台.md「它记住什么」）。日子写在那一句末尾，他在文件里、App 里看得见，改了也算数：
  钢琴课每周四（2027 年 9 月 1 日起）          那天以前还不是这样；习惯那天才开始照办
  钢琴课每周三（2027 年 9 月 1 日起不是了）    到那天就是以前的事（ledger.memory_entry 算成被换掉了）
"""

from __future__ import annotations

import re
from datetime import date, datetime

_MARK = re.compile(r"(?<!\s)\s*+（\s*([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日起(不是了)?\s*）\s*$")


def today() -> date:
    return datetime.now().astimezone().date()


def day_text(d: date) -> str:
    return f"{d.year} 年 {d.month} 月 {d.day} 日"


def unmarked(line: str) -> str:
    while (short := _MARK.sub("", line)) != line:
        line = short
    return line


def spans(line: str, *, strict: bool = False) -> tuple[date | None, date | None]:
    """（从哪天起才是这样，从哪天起不是了）。没写、写的没有这一天：None。"""
    start = over = None
    while m := _MARK.search(line):
        try:
            day = date(int(m[1]), int(m[2]), int(m[3]))
            if strict and (over if m[4] else start) is not None:
                raise ValueError("duplicate date")
            start, over = (start, day) if m[4] else (day, over)
        except ValueError:
            if strict:
                raise
        line = line[:m.start()]
    if strict and start and over and start >= over:
        raise ValueError("empty period")
    return start, over


def redated(old: str, new: str) -> bool:
    """Only the existing calendar suffix may differ. Never infer scope from prose."""
    if unmarked(old) != unmarked(new):
        return False
    try:
        spans(new, strict=True)
    except ValueError:
        return False
    return True


def mark(line: str, start: date | None, over: date | None = None) -> str:
    """这一句后面写上从哪天起、从哪天起不是了；以前写着的换掉。"""
    return unmarked(line) + (f"（{day_text(start)}起）" if start else "") + (f"（{day_text(over)}起不是了）" if over else "")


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
