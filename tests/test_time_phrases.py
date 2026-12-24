"""说时间的话认得对不对：tests/time_phrases.txt 一行一句，照着查。不用数据库、不用模型。

规矩：原话里每个字都要有着落。听懂了就按懂的那样建；有一个字没着落就不建、问他，说出是哪几个字。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from local_helper.secretary import asked, when

LONDON = ZoneInfo("Europe/London")
TABLE = Path(__file__).with_name("time_phrases.txt")


def cases() -> list:
    now, out = None, []
    for n, line in enumerate(TABLE.read_text().splitlines(), 1):
        line = re.sub(r"(?:^|\s{2,})#.*", "", line).strip()
        if line.startswith("现在 "):
            now = line.removeprefix("现在 ")
        elif " => " in line:
            left, right = line.split(" => ")
            out.append(pytest.param(now, left, right, id=f"{n}:{left}"))
    return out


def item(left: str) -> tuple[dict, str]:
    """左边的几样 → 模型摘出的一件、他的整句话。"""
    it, text = {"what": "到点了", "when": None, "repeat": None, "until": None, "deadline": False, "after": "没有"}, None
    for x in left.split("；"):
        k, _, v = x.partition("：")
        if x == "截止":
            it["deadline"] = True
        elif k == "句":
            text = v
        elif k in ("重复", "到", "事"):
            it[{"重复": "repeat", "到": "until", "事": "what"}[k]] = v
        else:
            it["when"] = x
    if text is None:
        rep, at = it["repeat"] or "", it["when"] or ""
        k = next((k for k in range(min(len(rep), len(at)), 1, -1) if rep.endswith(at[:k])), 0)
        text = rep + at[k:] + (f"，到{it['until']}" if it["until"] else "")
    return it, text


def show(w: when.When, now: datetime) -> str:
    t = w.due.astimezone(LONDON)
    at = ("" if t.year == now.year else f"{t.year}-") + f"{t:%m-%d %H:%M}" + (f":{t:%S}" if t.second else "")
    return f"{w.repeat['text']} @ {at}" if w.repeat else at


@pytest.mark.parametrize("now, left, right", cases())
def test_phrase(now, left, right):
    base = datetime.fromisoformat(now).replace(tzinfo=LONDON)
    it, text = item(left)
    ws, why = asked.judge(it, text, base)
    if right.startswith("问："):
        assert not ws and why and right.removeprefix("问：") in why, (why, [show(w, base) for w in ws])
    else:
        want = re.split(r"、(?=每|工作日|周末|[0-9]{2,4}-)", right)
        assert why is None and [show(w, base) for w in ws] == want, why


# 备注里请云端说给他听的：不是今年的写出是哪一年，程序替他定的、照他说的提前算的都说清楚
TOLD = [
    ("12-24 10:00", "句：今天六点提醒我取快递；今天六点", "12 月 24 日（星期四）18:00", "他没说上午还是下午，按晚上算的，晚上 6 点提醒"),
    ("12-24 14:00", "句：7点叫我起床；事：起床；7点", "12 月 25 日（星期五）07:00", ""),
    ("12-24 18:30", "句：7点叫我起床；事：起床；7点", "12 月 25 日（星期五）07:00", ""),
    ("12-24 10:00", "句：周四上午9点提醒我；周四上午9点", "12 月 31 日（星期四）09:00", ""),
    ("12-24 10:00", "句：3月5号提醒我；3月5号", "2027 年 3 月 5 日（星期五）09:00", ""),
    ("12-24 10:00", "句：20号提醒我；20号", "2027 年 1 月 20 日（星期三）09:00", ""),
    ("12-24 10:00", "句：明晚8点的飞机，提前3小时提醒我；明晚8点", "12 月 25 日（星期五）17:00", "他说的事是 12 月 25 日（星期五）20:00，提前 3 小时提醒"),
    ("12-24 10:00", "句：1月5号看牙，前一天晚上8点提醒我；1月5号", "2027 年 1 月 4 日（星期一）20:00", "他说的事是 1 月 5 日（星期二），提前 1 天提醒"),
    ("12-24 10:00", "句：每周一早上8点的课，提前10分钟提醒我；重复：每周一；早上8点", "12 月 28 日（星期一）07:50", "他说的事是每周一 08:00，提前 10 分钟提醒"),
    ("12-24 10:00", "句：每月第五个周五下午3点提醒我；重复：每月第五个周五；下午3点", "2027 年 1 月 29 日（星期五）15:00", "没有第五个周五的月份不提醒"),
    ("12-24 10:00", "句：元旦后每天早上8点提醒我吃药；重复：元旦后每天；早上8点", "2027 年 1 月 1 日（星期五）08:00", "从 1 月 1 日（星期五）那天开始"),
]


@pytest.mark.parametrize("at, left, day, more", TOLD, ids=[x[1] for x in TOLD])
def test_what_he_is_told(at, left, day, more):
    now = datetime.fromisoformat(f"2026-{at}").replace(tzinfo=LONDON)
    it, text = item(left)
    (w,), why = asked.judge(it, text, now)
    assert why is None and (when.day_time(w.due, now), when.assumed(w)) == (day, more)
