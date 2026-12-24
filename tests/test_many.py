"""一句话里好几件，后面的只说了钟点：是哪一天的（asked.settle）。many.txt 一行一句，照着查；问过以后他下一句怎么接。不用数据库、不用模型。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from local_helper.secretary import asked, when

LONDON = when.zone("Europe/London")
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=LONDON)
ROWS = [line for line in Path(__file__).with_name("many.txt").read_text().splitlines() if " => " in line]


def at(s: str) -> datetime:
    """「12-25 11:00」「2027-01-01 08:00」。"""
    return datetime.strptime(s if s.count("-") == 2 else f"{NOW.year}-{s}", "%Y-%m-%d %H:%M").replace(tzinfo=LONDON)


def read(line: str) -> tuple[str, list[dict], datetime, list[str]]:
    left, right = line.split(" => ")
    text, items, now = "", [], NOW
    for part in left.split("；"):
        key, _, x = part.partition("：")
        if key == "摘":
            what, when_, repeat, until = (y.strip() or None for y in (x + "|||").split("|")[:4])
            items.append({"what": what, "when": when_, "repeat": repeat, "until": until, "deadline": bool(when_ and when_.endswith("前")), "after": "没有"})
        elif key == "现在":
            now = at(x)
        else:
            text = x.replace("⏎", "\n")
    return text, items, now, right.split("；")


@pytest.mark.parametrize("line", ROWS)
def test_the_day_of_each(line):
    text, items, now, want = read(line)
    made, unclear = asked.settle(items, text, now, real=now)
    for it, each in zip(items, want, strict=True):
        ws, why = [w for x, w in made if x["what"] == it["what"]], next((x["why"] for x in unclear if x["what"] == it["what"]), None)
        if each.startswith("问："):
            assert not ws, [f"{w.due}" for w in ws]
            for x in each[2:].split("/"):
                assert (when.day_time(at(x), now) if re.match(r"[-\d]+ \d", x) else x) in why, why
        else:
            assert why is None, why
            got = [w.repeat["text"] if w.repeat else w.due for w in ws]
            assert got == [at(x) if x[0].isdigit() else x for x in each.split("、")]


def test_the_table_is_long_enough():
    assert len(ROWS) >= 60 and sum("问：" in x.split(" => ")[1] for x in ROWS) >= 15 and len(set(ROWS)) == len(ROWS)


def one(what: str, when_: str | None) -> dict:
    return {"what": what, "when": when_, "repeat": None, "until": None, "deadline": False, "after": "没有"}


TWO = "明天九点提醒我交表。十一点提醒我开会。八点提醒我遛狗", [("交表", "明天九点"), ("开会", "十一点"), ("遛狗", "八点")]


@pytest.mark.parametrize("first, said, then, want", [
    (TWO, "都是明天", [("开会", "明天"), ("遛狗", "明天")], {"开会": "12-25 11:00", "遛狗": "12-25 08:00"}),
    (TWO, "开会明天，遛狗今天", [("开会", "明天"), ("遛狗", "今天")], {"开会": "12-25 11:00", "遛狗": "12-24 20:00"}),
    (TWO, "开会明天十点，遛狗晚上八点", [("开会", "明天十点"), ("遛狗", "晚上八点")], {"开会": "12-25 10:00", "遛狗": "12-25 20:00"}),
    (TWO, "开会十二点", [("开会", "十二点")], {"开会": None}),                    # 还是没说哪天
    (TWO, "开会后天下午三点", [("开会", "后天下午三点")], {"开会": "12-26 15:00"}),
    (("提醒我交表和开会", [("交表", None), ("开会", None)]), "交表明天九点，开会十一点", [("交表", "明天九点"), ("开会", "十一点")],
     {"交表": "12-25 09:00", "开会": "12-25 11:00"}),
    (("1月32号下午三点提醒我交房租", [("交房租", "1月32号下午三点")]), "1月30号", [("交房租", "1月30号")], {"交房租": "2027-01-30 15:00"}),
])
def test_what_he_says_when_asked_which_day(first, said, then, want):
    """他只答哪天：几点照上一句说的，不变成早上九点；只答几点：还是不知道是哪天，不当成今天。"""
    before, items = first
    _, pending = asked.settle([one(*x) for x in items], before, NOW)
    made, unclear = asked.settle([one(*x) for x in then], said, NOW, pending=pending, before=before)
    assert {it["what"]: w.due for it, w in made} == {k: at(v) for k, v in want.items() if v}
    assert {x["what"] for x in unclear} == {k for k, v in want.items() if not v}
