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
    it, text = {"what": "到点了", "when": None, "repeat": None, "until": None, "deadline": False}, None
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
