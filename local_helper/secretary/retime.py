"""Operations on persisted recurrences. No language parsing."""
from __future__ import annotations

from datetime import datetime
from dateutil.rrule import rrule, rruleset, rrulestr

from ..contracts import Conflict
from . import ledger, when

SAME = "本来就是这个时候"

def _local(ms: int, now: datetime) -> datetime:
    return datetime.fromtimestamp(ms / 1000, now.tzinfo).replace(tzinfo=None, microsecond=0)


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


def replace_first(repeat: dict, due: datetime, first: datetime) -> dict:
    """Keep DTSTART anchored to the series. Use the persisted local-clock exception format."""
    rule, ex, rd = _read(repeat["rule"])
    if when.repeats_fold(rule) and any(t.utcoffset() != t.replace(fold=1).utcoffset() for t in (due, first)):
        # EXDATE and RDATE have no fold bit. Replacing either of two identical wall times would affect both.
        raise Conflict("invalid_first", first_at=first.isoformat(), at=due.isoformat(), reason="repeated_clock")
    ex.add(due.replace(tzinfo=None))
    rd.add(first.replace(tzinfo=None))
    return {**repeat, "rule": _write(rule, ex, rd, datetime.min)}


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

    def drop(self, t: datetime) -> None:
        self.rd.discard(t)
        self.ex.add(t)

    def add(self, t: datetime) -> None:
        self.ex.discard(t)
        self.rd.add(t)

    def saved(self, text: str | None = None) -> dict:
        """改完以后存进提醒的几项。下一次：到点了还没发的那次还在就还是它，不然是现在以后的第一次；一次都没有了：整条取消。"""
        s = _all(self.r, self.ex, self.rd)
        if self.open and self.cur <= self.base and s.between(self.cur, self.cur, inc=True):
            return {"due_ms": self.p["due_ms"], "repeat": self.repeat(text)}
        due = when.occurrence(s, self.now)
        if due is None:
            return {"status": "cancelled"}
        same = due.replace(tzinfo=None) == self.cur
        return {"due_ms": self.p["due_ms"] if same else ledger.ms(due), "repeat": self.repeat(text)}

    def repeat(self, text: str | None = None) -> dict:
        return {**self.p["repeat"], "text": text or self.p["repeat"]["text"], "rule": _write(self.r, self.ex, self.rd, self.base)}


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
    if not nxt:
        # The original series has expired. An abandoned rule's next due must never survive undo.
        return {**restore, "status": "done", "done_by": "repeat_end"}
    return {"repeat": restore["repeat"], "due_ms": ledger.ms(nxt)}
