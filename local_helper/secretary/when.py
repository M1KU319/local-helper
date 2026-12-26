"""Deterministic calendar, timezone and recurrence operations."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, YEARLY, rrule, rruleset, rrulestr
from . import phrase
DAYS = phrase.DAYS


def day_name(t: date, now: date | None = None) -> str:
    """12 月 10 日（星期四）。给了 now、不是今年的，写出是哪一年：「2027 年 1 月 5 日（星期二）」。"""
    return (f"{t.year} 年 " if now and t.year != now.year else "") + f"{t.month} 月 {t.day} 日（星期{DAYS[t.weekday()]}）"


def day_time(t: datetime, now: date | None = None) -> str:
    """12 月 10 日（星期四）09:00。给他看的都给 now：不是今年的要写出是哪一年。"""
    return f"{day_name(t, now)}{t:%H:%M}"

def calendar(now: datetime) -> str:
    """上周、这周、下周的每一天是几号，写给本地模型看：它自己从「周日」算几号常差一天。"""
    monday = now - timedelta(days=now.weekday())
    return "；".join(f"{name}：" + "、".join(f"周{DAYS[i]} {monday + timedelta(days=7 * k + i):%m-%d}" for i in range(7))
                    for k, name in ((-1, "上周"), (0, "这周"), (1, "下周")))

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


def span(hours: int) -> str:
    """24 → 1 天，2 → 2 小时。"""
    return f"{hours // 24} 天" if hours % 24 == 0 else f"{hours} 小时"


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


def repeats_fold(one: rrule) -> bool:
    """按小时或更密的系列，回拨的一小时内相同钟点会出现两次。"""
    return one._freq in (HOURLY, MINUTELY, SECONDLY) and {HOURLY: 3600, MINUTELY: 60, SECONDLY: 1}[one._freq] * one._interval <= 3600


def occurrence(r: rrule | rruleset, after: datetime) -> datetime | None:
    """在提醒所在时区计算下一次。按真实时刻排序，兼顾拨快或拨回的钟。"""
    one = r if isinstance(r, rrule) else r._rrule[0]
    extra = r._rdate if isinstance(r, rruleset) else ()
    until = one._until and one._until.replace(tzinfo=after.tzinfo).timestamp()
    often = repeats_fold(one)
    late = []
    for t in r.xafter(after.replace(tzinfo=None) - timedelta(hours=2), inc=True):
        for fold in ((0, 1) if often else (0,)):
            at = t.replace(tzinfo=after.tzinfo, fold=fold).timestamp()
            # 春季缺失钟点顺延后仍须遵守截止。手动延后的 RDATE 有自己的明确时刻。
            if at > after.timestamp() and (until is None or at <= until or t in extra):
                late.append((at, t))
        if late and t > late[0][1] + timedelta(hours=1):
            break
    return datetime.fromtimestamp(min(late)[0], after.tzinfo) if late else None


def next_time(repeat: dict, tz: str, after: datetime) -> datetime | None:
    """重复的提醒在 after（带时区）之后的下一次，一定比 after 晚；规则用完了（过了截止）None。"""
    return occurrence(rrulestr(repeat["rule"]), after.astimezone(zone(tz)))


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


def zone(name: str) -> ZoneInfo:
    """IANA 时区名 → ZoneInfo；不认识抛 ValueError。"""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError) as e:      # ZoneInfoNotFoundError 是 KeyError；带 .. 之类的是 ValueError
        raise ValueError(f"不认识的时区：{name}") from e
