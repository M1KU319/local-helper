"""一句话里好几件，后面的只说了钟点：是哪一天的（asked.settle）。many.txt 一行一句，照着查；问过以后他下一句怎么接。不用数据库、不用模型。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import pytest

from local_helper.secretary import asked, when

LONDON = when.zone("Europe/London")
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=LONDON)
ROWS = [line for line in Path(__file__).with_name("many.txt").read_text().splitlines() if " => " in line]


def at(s: str) -> datetime:
    """「12-25 11:00」「2027-01-01 08:00」。"""
    return datetime.strptime(s if s.count("-") == 2 else f"{NOW.year}-{s}", "%Y-%m-%d %H:%M").replace(tzinfo=LONDON)


def read(line: str) -> tuple[str, list[dict], datetime, date | None, list[str]]:
    left, right = line.split(" => ")
    text, items, now, last = "", [], NOW, None
    for part in left.split("；"):
        key, _, x = part.partition("：")
        if key == "摘":
            what, when_, repeat, until = (y.strip() or None for y in (x + "|||").split("|")[:4])
            items.append({"what": what, "when": when_, "repeat": repeat, "until": until, "deadline": bool(when_ and when_.endswith("前")), "after": "没有"})
        elif key == "现在":
            now = at(x)
        elif key == "上回":
            last = asked.UNSAID if x == "没说清" else at(x + " 00:00").date()
        else:
            text = x.replace("⏎", "\n")
    return text, items, now, last, right.split("；")


@pytest.mark.parametrize("line", ROWS)
def test_the_day_of_each(line):
    text, items, now, last, want = read(line)
    made, unclear = asked.settle(items, text, now, real=now, last=last)
    for it, each in zip(items, want, strict=True):
        ws, why = [w for x, w in made if x["what"] == it["what"]], next((x["why"] for x in unclear if x["what"] == it["what"]), None)
        if each == "不要":
            assert not ws and why is None, why
        elif each.startswith("问："):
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
    (TWO, "都是明天", [("开会", "明天"), ("遛狗", "明天")], {"开会": "12-25 11:00", "遛狗": None}),
    (TWO, "开会明天，遛狗今天", [("开会", "明天"), ("遛狗", "今天")], {"开会": "12-25 11:00", "遛狗": "12-24 20:00"}),
    (TWO, "开会明天十点，遛狗晚上八点", [("开会", "明天十点"), ("遛狗", "晚上八点")], {"开会": "12-25 10:00", "遛狗": "12-25 20:00"}),
    (TWO, "开会十二点", [("开会", "十二点")], {"开会": None}),                    # 还是没说哪天
    (TWO, "开会后天下午三点", [("开会", "后天下午三点")], {"开会": "12-26 15:00"}),
    (("提醒我交表和开会", [("交表", None), ("开会", None)]), "交表明天九点，开会十一点", [("交表", "明天九点"), ("开会", "十一点")],
     {"交表": "12-25 09:00", "开会": "12-25 11:00"}),
    # 知道是哪天，不知道是早上还是晚上：他只说晚上几点，还是那一天、那几天的
    (("明天九点提醒我交表，六点提醒我接孩子", [("交表", "明天九点"), ("接孩子", "六点")]), "下午六点", [("接孩子", "下午六点")], {"接孩子": "12-25 18:00"}),
    (("工作日八点提醒我出门，六点提醒我下班", [("出门", "工作日八点"), ("下班", "六点")]), "晚上六点", [("下班", "晚上六点")], {"下班": "12-24 18:00"}),
    # 今晚还是明早：不知道是哪天，只说几点不算说清了
    (("今晚十点提醒我关灯，六点提醒我喂猫", [("关灯", "今晚十点"), ("喂猫", "六点")]), "早上六点", [("喂猫", "早上六点")], {"喂猫": None}),
    (("明天九点提醒我交表，再过两小时提醒我开会", [("交表", "明天九点"), ("开会", "再过两小时")]), "明天十一点", [("开会", "明天十一点")], {"开会": "12-25 11:00"}),
    # 上一句说的提前多久、是截止，他只答几点、哪天，还算数；这一句另说了提前多久的，照这一句
    (("明天九点提醒我交表，六点接孩子提前半小时提醒我", [("交表", "明天九点"), ("接孩子", "六点")]), "下午六点", [("接孩子", "下午六点")], {"接孩子": "12-25 17:30"}),
    (("明天九点提醒我交表，六点接孩子提前半小时提醒我", [("交表", "明天九点"), ("接孩子", "六点")]), "下午六点，提前一小时", [("接孩子", "下午六点")], {"接孩子": "12-25 17:00"}),
    (("明天九点提醒我交表。十点提前十分钟提醒我开会", [("交表", "明天九点"), ("开会", "十点")]), "明天", [("开会", "明天")], {"开会": "12-25 09:50"}),
    (("明天九点提醒我交表。八点提前十分钟提醒我开会", [("交表", "明天九点"), ("开会", "八点")]), "明天早上八点", [("开会", "明天早上八点")], {"开会": "12-25 07:50"}),
    (("开会提前十分钟提醒我", [("开会", None)]), "明天九点", [("开会", "明天九点")], {"开会": "12-25 08:50"}),
    (("明天九点前提醒我交表，六点前提醒我给老板回话", [("交表", "明天九点前"), ("给老板回话", "六点前")]), "明天下午六点", [("给老板回话", "明天下午六点")], {"给老板回话": "12-25 17:00"}),
    (("每周三九点提醒我倒垃圾，六点提醒我接孩子提前半小时", [("倒垃圾", "每周三九点"), ("接孩子", "六点")]), "下午六点", [("接孩子", "下午六点")], {"接孩子": "12-30 17:30"}),
    # 哪天、早上晚上都说不准：他只说了哪天，还不知道是早上还是晚上
    (("明天九点提醒我交表。六点提醒我接孩子", [("交表", "明天九点"), ("接孩子", "六点")]), "明天", [("接孩子", "明天")], {"接孩子": None}),
    (("明天九点提醒我交表。十一点提醒我开会", [("交表", "明天九点"), ("开会", "十一点")]), "明天", [("开会", "明天")], {"开会": "12-25 11:00"}),
    # 「那天」是哪天还不知道：只说几点不算说清了，不当成今天
    (("那天下午提醒我出门", [("出门", "那天下午")]), "五点半提醒我出门吧", [("出门", "五点半")], {"出门": None}),
    (("当天早上九点叫我一声，带病历", [("带病历", "当天早上九点")]), "下午四点", [("带病历", "下午四点")], {"带病历": None}),
    (("那天下午三点提醒我买菜", [("买菜", "那天下午三点")]), "30号", [("买菜", "30号")], {"买菜": "12-30 15:00"}),
    (("那天下午三点提醒我买菜", [("买菜", "那天下午三点")]), "今天四点", [("买菜", "今天四点")], {"买菜": "12-24 16:00"}),
    # 一件事两个钟点，问的是后一个：前一个等他答了一起建
    (("明天九点和六点提醒我量血压", [("量血压", "明天九点和六点")]), "晚上六点", [("量血压", "晚上六点")], {"量血压": "12-25 09:00、12-25 18:00"}),
    (("1月32号下午三点提醒我交房租", [("交房租", "1月32号下午三点")]), "1月30号", [("交房租", "1月30号")], {"交房租": "2027-01-30 15:00"}),
])
def test_what_he_says_when_asked_which_day(first, said, then, want):
    """他只答哪天：几点照上一句说的，不变成早上九点；只答几点：还是不知道是哪天，不当成今天。"""
    before, items = first
    _, pending = asked.settle([one(*x) for x in items], before, NOW)
    made, unclear = asked.settle([one(*x) for x in then], said, NOW, pending=pending, before=before)
    assert sorted((it["what"], w.due) for it, w in made) == sorted((k, at(x)) for k, v in want.items() if v for x in v.split("、"))
    assert {x["what"] for x in unclear} == {k for k, v in want.items() if not v}


def test_the_days_he_said_stay_when_he_only_says_the_hour():
    """「每天九点、六点」问的是早上六点还是晚上六点；他答「晚上六点」：还是每天的，九点那次一起建。"""
    text = "每天九点、六点提醒我喝水"
    for its in ([{**one("喝水", "九点、六点"), "repeat": "每天"}], [{**one("喝水", None), "repeat": "每天九点、六点"}], [one("喝水", "每天九点、六点")]):
        _, pending = asked.settle(its, text, NOW)
        made, unclear = asked.settle([one("喝水", "晚上六点")], "晚上六点", NOW, pending=pending, before=text)
        assert not unclear and sorted(w.repeat["text"] for _, w in made) == ["每天 09:00", "每天 18:00"]
