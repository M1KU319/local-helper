"""改时间怎么换算（secretary/retime.py）：重复的提醒以后每一次都改、只挪这一次、只跳过这一次、撤销规则的改动；不重复的改时间。
不用数据库、不用模型：“他说的新时间”是编的，今天当成 2026 年 12 月 9 日（星期三）14:20。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from local_helper.secretary import ledger, retime, when

ZONE = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 9, 14, 20, tzinfo=ZONE)


def series(rep: str, at: str, until: str | None = None, due: datetime | None = None) -> dict:
    w = when.repeating(rep, at, until, NOW)
    return {"text": "吃药", "due_ms": ledger.ms(due or w.due), "repeat": w.repeat, "status": "active", "fired_ms": None, "tz": "Europe/London"}


PILL, PIANO, CARD, TRASH = series("每天", "早上8点"), series("每天", "晚上8点"), series("工作日", "上午9点"), series("每周二", "晚上9点")
MEET, RENT, RUN = series("每周四", "下午2点"), series("每月5号", "上午9点"), series("每周一三五", "早上7点")
LAST, COURSE = series("每月", "1号前"), series("每天", "早上8点", "12月20日")


def times(p: dict, n: int = 3, since: datetime = NOW) -> str:
    """接下来 n 次：「12-10 08:00、12-11 08:00」。"""
    out = [datetime.fromtimestamp(p["due_ms"] / 1000, ZONE)]
    while len(out) < n and (t := when.next_time(p["repeat"], p["tz"], out[-1])):
        out.append(t)
    return "、".join(f"{t:%m-%d %H:%M}" for t in out)


@pytest.mark.parametrize("p, said, text, rule, next3", [
    (PILL, "早上七点半", "吃药的提醒改到早上七点半", "每天 07:30", "12-10 07:30、12-11 07:30、12-12 07:30"),
    (PILL, "九点", "吃药改到九点", "每天 09:00", "12-10 09:00、12-11 09:00、12-12 09:00"),
    (PIANO, "九点", "练琴改到九点", "每天 21:00", "12-09 21:00、12-10 21:00、12-11 21:00"),                    # 没说上下午：离原来近的
    (PIANO, "早上8点", "练琴改到早上8点", "每天 08:00", "12-09 20:00、12-10 08:00、12-11 08:00"),              # 今天的新时刻过了：今天照旧
    (PIANO, "提前半小时", "练琴提前半小时吧，以后都这样", "每天 19:30", "12-09 19:30、12-10 19:30、12-11 19:30"),
    (CARD, "八点半", "打卡那条以后八点半就提醒我", "工作日 08:30", "12-10 08:30、12-11 08:30、12-14 08:30"),
    (TRASH, "周一", "垃圾以后周一倒，提醒跟着改", "每周一 21:00", "12-14 21:00、12-21 21:00、12-28 21:00"),
    (MEET, "周二和周四", "例会以后改到周二和周四", "每周二、四 14:00", "12-10 14:00、12-15 14:00、12-17 14:00"),
    (MEET, "每周一上午十点", "例会以后改成每周一上午十点", "每周一 10:00", "12-10 14:00、12-14 10:00、12-21 10:00"),
    (MEET, "每周三下午三点", "例会从下周开始改成每周三下午三点", "每周三 15:00", "12-10 14:00、12-16 15:00、12-23 15:00"),
    (RENT, "每月一号", "房租以后每月一号交，提醒也改过去", "每月 1 日 09:00", "01-01 09:00、02-01 09:00、03-01 09:00"),
    (RENT, "20号", "房租以后改到20号", "每月 20 日 09:00", "01-20 09:00、02-20 09:00、03-20 09:00"),
    (LAST, "10点", "房租改到10点", "每月最后一天 10:00", "12-31 10:00、01-31 10:00、02-28 10:00"),
    (COURSE, "九点", "吃药改到九点", "每天 09:00，到 12 月 20 日为止", "12-10 09:00、12-11 09:00、12-12 09:00"),       # 到什么时候为止照旧
])
def test_every_time_from_now_on(p, said, text, rule, next3):
    """默认改以后每一次：能改钟点、能改哪一天。"""
    assert not retime.is_once(said, text, False)
    q = {**p, **retime.every(said, text, p, NOW, {})}
    assert (q["repeat"]["text"], times(q)) == (rule, next3)


def test_the_end_of_the_series_is_kept():
    q = {**COURSE, **retime.every("九点", "吃药改到九点", COURSE, NOW, {})}
    assert times(q, 20).split("、")[-1] == "12-20 09:00"
    q = {**COURSE, **retime.once("十点", "明天的药晚点吃，十点再提醒我", COURSE, NOW, {})[0]}
    assert times(q, 20).split("、")[-1] == "12-20 08:00"


@pytest.mark.parametrize("p, said, text, why", [
    (PILL, "八点", "吃药改到八点", retime.SAME),
    (PILL, "周四", "吃药以后改到周四", "它不是每周提醒的"),
    (RUN, "周四", "跑步以后改到周四", "它不是一周一次的，没说清改哪一天"),
    (PIANO, "晚一点", "以后练琴晚一点", "没说挪多少"),
    (PILL, "早上八点和晚上八点", "吃药改成早上八点和晚上八点", "说了好几个时刻"),
    (PILL, "九点", "吃药改一下时间", "摘出的时间不是他的原话"),
])
def test_every_time_unclear(p, said, text, why):
    with pytest.raises(retime.Unclear, match=why):
        retime.every(said, text, p, NOW, {})


@pytest.mark.parametrize("p, said, text, flagged, next3", [
    (PILL, "十点", "明天的药晚点吃，十点再提醒我", True, "12-10 10:00、12-11 08:00、12-12 08:00"),
    (PILL, "明天十点", "明天的药晚点吃，十点再提醒我", False, "12-10 10:00、12-11 08:00、12-12 08:00"),          # 新时间里说了是哪天的：只这一次
    (PILL, "中午", "周五那次吃药改到中午", True, "12-10 08:00、12-11 12:00、12-12 08:00"),
    (PILL, "晚上", "今天先推到晚上，吃药", True, "12-09 20:00、12-10 08:00、12-11 08:00"),                       # 今天的响过了：今天另加一次
    (PILL, "半小时后", "半小时后再提醒我吃药", True, "12-09 14:50、12-10 08:00、12-11 08:00"),
    (PIANO, "九点半", "今晚练琴推到九点半", True, "12-09 21:30、12-10 20:00、12-11 20:00"),
    (PIANO, "明天早上十点", "今晚有事，练琴放到明天早上十点，别的照旧", True, "12-10 10:00、12-10 20:00、12-11 20:00"),
    (CARD, "早半个小时", "明天打卡早半个小时提醒我，就明天", True, "12-10 08:30、12-11 09:00、12-14 09:00"),
    (MEET, "周五", "这周例会临时改到周五", True, "12-11 14:00、12-17 14:00、12-24 14:00"),
    (series("每周三", "下午1点"), "周四", "这周的例会挪到周四", True, "12-10 13:00、12-16 13:00、12-23 13:00"),
    (MEET, "周五", "下周的例会挪到周五", True, "12-10 14:00、12-18 14:00、12-24 14:00"),
    (TRASH, "周一晚上", "下周二我不在，垃圾提前到周一晚上提醒一次", True, "12-14 21:00、12-22 21:00、12-29 21:00"),
    (RENT, "晚两天", "下个月的房租晚两天提醒", True, "01-07 09:00、02-05 09:00、03-05 09:00"),
])
def test_only_this_time(p, said, text, flagged, next3):
    """明说只这一次的：只挪那一次，以后照旧；往前挪的，原来那次不再响。"""
    assert retime.is_once(said, text, flagged)
    change, new = retime.once(said, text, p, NOW, {})
    q = {**p, **change}
    assert (q["repeat"]["text"], times(q)) == (p["repeat"]["text"], next3)
    assert f"{new:%m-%d %H:%M}" in next3


@pytest.mark.parametrize("p, text, next2, n", [
    (CARD, "明天放假，打卡不用提醒", "12-11 09:00、12-14 09:00", 1),
    (CARD, "下周不用提醒我打卡", "12-10 09:00、12-11 09:00", 5),
    (CARD, "到周五都不用提醒打卡", "12-14 09:00、12-15 09:00", 2),
    (MEET, "这次不用了", "12-17 14:00、12-24 14:00", 1),
])
def test_skipping_some_days(p, text, next2, n):
    change, gone = retime.skip(text, p, NOW)
    assert (times({**p, **change}, 2), len(gone)) == (next2, n)


def test_skip_unclear():
    for text, why in (("今天的药不用提醒了", "那天没有还没响的"), ("这两天的药不用提醒", "没说清是哪几天")):
        with pytest.raises(retime.Unclear, match=why):
            retime.skip(text, PILL, NOW)


def test_a_moved_day_stays_moved_when_the_clock_changes():
    """先跳过周五那次，再把以后的钟点改了：周五照样不响。"""
    p = {**CARD, **retime.skip("周五不用提醒打卡", CARD, NOW)[0]}
    q = {**p, **retime.every("八点半", "打卡以后八点半提醒", p, NOW, {})}
    assert times(q) == "12-10 08:30、12-14 08:30、12-15 08:30"


def test_undo_of_a_rule():
    """撤销：没响过的，下一次和规则都回到原来的；照新规则响过一次的，下一次照原来的规则重算；又改过的：None。"""
    change = retime.every("九点", "吃药改到九点", PILL, NOW, {})
    q, was = {**PILL, **change}, {k: PILL[k] for k in ("due_ms", "repeat")}
    assert retime.back(q, change, was, NOW) == was
    ten = datetime(2026, 12, 10, 10, 0, tzinfo=ZONE)
    rung = {**q, "fired_ms": q["due_ms"], "due_ms": ledger.ms(datetime(2026, 12, 11, 9, 0, tzinfo=ZONE))}
    assert times({**rung, **retime.back(rung, change, was, ten)}, 2) == "12-11 08:00、12-12 08:00"
    assert retime.back({**q, **retime.every("十点", "吃药改到十点", q, NOW, {})}, change, was, NOW) is None
    assert retime.back({**q, "status": "cancelled"}, change, was, NOW) is None


@pytest.mark.parametrize("said, text, old, new", [
    ("三点", "改到三点", (10, 15, 30), "12-10 15:00"),                 # 没说上下午：离原来近的
    ("周五", "推到周五", (10, 15, 0), "12-11 15:00"),                  # 没说几点：照原来几点
    ("晚一个小时", "晚一个小时", (10, 15, 0), "12-10 16:00"),           # 从原来那个时刻算
    ("往后挪一天", "往后挪一天", (10, 15, 0), "12-11 15:00"),
    ("一小时后", "一小时后再提醒", (9, 14, 0), "12-09 15:20"),           # 从现在算
    ("8号", "推到8号", (31, 9, 0), "01-08 09:00"),                     # 这个月的过了：下个月
    ("下周三上午", "体检往后延到下周三上午", (14, 8, 30), "12-16 08:30"),
])
def test_one_time_reminders(said, text, old, new):
    p = {"text": "体检", "due_ms": ledger.ms(datetime(2026, 12, *old, tzinfo=ZONE)), "status": "active", "fired_ms": None, "tz": "Europe/London"}
    due = retime.one(said, text, p, NOW, {})["due_ms"]
    assert f"{datetime.fromtimestamp(due / 1000, ZONE):%m-%d %H:%M}" == new
