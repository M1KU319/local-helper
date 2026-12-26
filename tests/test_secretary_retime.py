"""改时间怎么换算（secretary/retime.py）：重复的提醒以后每一次都改、只挪这一次、只跳过这一次、撤销规则的改动；不重复的改时间。
不用数据库、不用模型：“他说的新时间”是编的，今天当成 2026 年 12 月 9 日（星期三）14:20。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from local_helper.secretary import correct, ledger, retime, rules, when

ZONE = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 9, 14, 20, tzinfo=ZONE)


def series(text: str, rep: str, at: str, until: str | None = None) -> dict:
    """12 月 1 日建的，到 NOW 已经响过几次。"""
    w = when.repeating(rep, at, until, datetime(2026, 12, 1, 6, 0, tzinfo=ZONE))
    due = when.next_time(w.repeat, "Europe/London", NOW)
    return {"text": text, "due_ms": ledger.ms(due), "repeat": w.repeat, "status": "active", "fired_ms": None, "tz": "Europe/London", "origin": "asked"}


PILL, PIANO, CARD = series("吃药", "每天", "早上8点"), series("练琴", "每天", "晚上8点"), series("打卡", "工作日", "上午9点")
TRASH, MEET = series("倒垃圾", "每周二", "晚上9点"), series("例会", "每周四", "下午2点")
RENT, RUN = series("交房租", "每月5号", "上午9点"), series("跑步", "每周一三五", "早上7点")
LAST, COURSE = series("交房租", "每月", "1号前"), series("吃药", "每天", "早上8点", "12月20日")


def ringing(p: dict, n: int) -> list[datetime]:
    out = [datetime.fromtimestamp(p["due_ms"] / 1000, ZONE)]
    while len(out) < n and (t := when.next_time(p["repeat"], p["tz"], out[-1])):
        out.append(t)
    return out


def times(p: dict, n: int = 3, since: datetime = NOW) -> str:
    """接下来 n 次：「12-10 08:00、12-11 08:00」。"""
    return "、".join(f"{t:%m-%d %H:%M}" for t in ringing(p, n))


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
    assert not retime.is_once(said, None, text, False, NOW)
    q = {**p, **retime.every(said, text, p, NOW, {})}
    assert (q["repeat"]["text"], times(q)) == (rule, next3)


def test_the_end_of_the_series_is_kept():
    q = {**COURSE, **retime.every("九点", "吃药改到九点", COURSE, NOW, {})}
    assert times(q, 20).split("、")[-1] == "12-20 09:00"
    q = {**COURSE, **retime.once("十点", "明天", "明天的药晚点吃，十点再提醒我", COURSE, NOW, {})[0]}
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


@pytest.mark.parametrize("p, said, which, text, next3", [
    (PILL, "十点", "明天", "明天的药晚点吃，十点再提醒我", "12-10 10:00、12-11 08:00、12-12 08:00"),
    (PILL, "明天十点", None, "明天的药晚点吃，十点再提醒我", "12-10 10:00、12-11 08:00、12-12 08:00"),              # 新时间里说了是哪天的：只这一次
    (PILL, "中午", "周五那次", "周五那次吃药改到中午", "12-10 08:00、12-11 12:00、12-12 08:00"),
    (PILL, "晚上", "今天", "今天先推到晚上，吃药", "12-09 20:00、12-10 08:00、12-11 08:00"),                       # 今天的响过了：今天另加一次
    (PILL, "半小时后", None, "半小时后再提醒我吃药", "12-09 14:50、12-10 08:00、12-11 08:00"),
    (PIANO, "九点半", "今晚", "今晚练琴推到九点半", "12-09 21:30、12-10 20:00、12-11 20:00"),
    (PIANO, "明天早上十点", "今晚", "今晚有事，练琴放到明天早上十点，别的照旧", "12-10 10:00、12-10 20:00、12-11 20:00"),
    (CARD, "早半个小时", "明天", "明天打卡早半个小时提醒我，就明天", "12-10 08:30、12-11 09:00、12-14 09:00"),
    (MEET, "周五", "这周", "这周例会临时改到周五", "12-11 14:00、12-17 14:00、12-24 14:00"),
    (series("例会", "每周三", "下午1点"), "周四", "这周", "这周的例会挪到周四", "12-10 13:00、12-16 13:00、12-23 13:00"),
    (MEET, "周五", "下周", "下周的例会挪到周五", "12-10 14:00、12-18 14:00、12-24 14:00"),
    (TRASH, "周一晚上", "下周二", "下周二我不在，垃圾提前到周一晚上提醒一次", "12-14 21:00、12-22 21:00、12-29 21:00"),
    (RENT, "晚两天", "下个月", "下个月的房租晚两天提醒", "01-07 09:00、02-05 09:00、03-05 09:00"),
    # 话里别处的日子不算：挪的是明天那次，不是后天的
    (PIANO, "九点", "明天", "后天有客人，明天的练琴改到九点", "12-09 20:00、12-10 21:00、12-11 20:00"),
    (PIANO, "九点", "明天的练琴", "后天有客人，明天的练琴改到九点", "12-09 20:00、12-10 21:00、12-11 20:00"),      # 多摘了提醒的名字：不碍事
    (PIANO, "九点", "明天有客人", "明天有客人，练琴改到九点", None),                                              # 多摘了别的字，没有着落：问
    (PILL, "上午10点", "明天那次", "吃药明天那次改到上午10点，以后都改到上午9点", "12-10 10:00、12-11 08:00、12-12 08:00"),
    (PILL, "晚一小时二十分钟", "明天", "明天的药晚一小时二十分钟", "12-10 09:20、12-11 08:00、12-12 08:00"),
    (CARD, "十点", "这周", "这周打卡改到十点", None),                                                            # 好几次、一个新时间：问
    (CARD, "十点", "周六", "周六的打卡改到十点", None),                                                          # 那天本来就没有
    (PILL, "三点", "明天", "明天的药改到三点", "12-10 15:00、12-11 08:00、12-12 08:00"),                         # 1 到 5 点当下午
])
def test_only_this_time(p, said, which, text, next3):
    """明说只这一次的：只挪那一次，以后照旧；往前挪的，原来那次不再响。是哪一次只照 which 算。"""
    assert retime.is_once(said, which, text, bool(which) or "再" in text, NOW)
    if next3 is None:
        with pytest.raises(retime.Unclear):
            retime.once(said, which, text, p, NOW, {})
        return
    change, new = retime.once(said, which, text, p, NOW, {})
    q = {**p, **change}
    assert (q["repeat"]["text"], times(q)) == (p["repeat"]["text"], next3)
    assert f"{new:%m-%d %H:%M}" in next3


@pytest.mark.parametrize("p, which, text, next2, n", [
    (CARD, "明天", "明天放假，打卡不用提醒", "12-11 09:00、12-14 09:00", 1),
    (CARD, "下周", "下周不用提醒我打卡", "12-10 09:00、12-11 09:00", 5),
    (CARD, "到周五", "到周五都不用提醒打卡", "12-14 09:00、12-15 09:00", 2),
    (MEET, "这次", "这次不用了", "12-17 14:00、12-24 14:00", 1),
    (MEET, None, "例会这回先不提醒", "12-17 14:00、12-24 14:00", 1),
    # 只算说“不用提醒”的那几天，话里别处的日子不算
    (PIANO, "今天", "今天的练琴不用提醒了，明天照旧", "12-10 20:00、12-11 20:00", 1),
    (PIANO, "今天", "明天有客人来，今天的练琴不用提醒了", "12-10 20:00、12-11 20:00", 1),
    (CARD, "周五", "周五请假，打卡不用提醒，下周照常", "12-10 09:00、12-14 09:00", 1),
    (PILL, "除了周五，这周", "除了周五，这周的药都不用提醒了", "12-11 08:00、12-14 08:00", 3),
    (PILL, "周末", "周末不用提醒吃药", "12-10 08:00、12-11 08:00", 2),
    (PILL, "圣诞节那天", "圣诞节那天不用提醒吃药", "12-10 08:00、12-11 08:00", 1),
    (PILL, "明后天", "明后天的药不用提醒", "12-12 08:00、12-13 08:00", 2),
    (PILL, "接下来一周", "接下来一周不用提醒吃药", "12-17 08:00、12-18 08:00", 7),
    (PILL, "明天和后天", "明天和后天的药不用提醒", "12-12 08:00、12-13 08:00", 2),
])
def test_skipping_some_days(p, which, text, next2, n):
    change, gone = retime.skip(which, text, p, NOW)
    assert (times({**p, **change}, 2), len(gone)) == (next2, n)


@pytest.mark.parametrize("p, which, text, why", [
    (PILL, "今天", "今天的药不用提醒了", "那天没有还没响的"),
    (PILL, "这两天", "这两天的药不用提醒", "没说清是哪几天"),
    (PILL, "出差那几天", "出差那几天不用提醒吃药", "没说清是哪几天"),
    (PILL, "周五", "明天的药不用提醒", "不是他的原话"),
    (CARD, "周六", "周六的打卡不用提醒", "没有要提醒的"),
    (PILL, "以后", "以后的药都不用提醒", "没说清是哪几天"),
])
def test_skip_unclear(p, which, text, why):
    with pytest.raises(retime.Unclear, match=why):
        retime.skip(which, text, p, NOW)


def test_a_moved_day_stays_moved_when_the_clock_changes():
    """先跳过周五那次，再把以后的钟点改了：周五照样不响。"""
    p = {**CARD, **retime.skip("周五", "周五不用提醒打卡", CARD, NOW)[0]}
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
    ("三点", "改到三点", (10, 15, 30), "12-10 15:00"),                 # 没说上午下午的 1 到 5 点：下午
    ("三点", "改到三点", (10, 9, 0), "12-10 15:00"),
    ("九点", "改到九点", (10, 20, 0), "12-10 21:00"),                  # 6 到 12 点：离原来近的
    ("两天后上午九点", "改到两天后上午九点", (10, 15, 0), "12-11 09:00"),
    ("晚一小时二十分钟", "晚一小时二十分钟", (10, 15, 0), "12-10 16:20"),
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


@pytest.mark.parametrize("said, which, text, flagged, want", [
    (None, None, "吃药的提醒取消吧", False, False),
    (None, "明天那次", "明天那次吃药不用提醒了", False, True),               # 模型说不是只这一次，可他说了是哪一次
    (None, None, "明天那次吃药不用提醒了", False, None),                     # 哪一次也没摘出来：不取消整条
    (None, None, "周五的药不用提醒了", False, None),
    (None, None, "那次吃药不用提醒了", False, None),
    (None, None, "以后都不用提醒我吃药了，明天就去复查", False, False),
    (None, "每天", "每天的药不用提醒了", False, False),
    (None, "以后", "以后不用提醒我吃药了", False, False),
    (None, None, "从下周开始不用提醒我吃药了", False, None),                 # 这周的还要：不整条取消
    ("九点", None, "今天太晚了，练琴改到九点", False, None),
    ("九点", None, "明天有客人，以后练琴都改到九点", False, False),
    ("每天九点", "明天", "从明天起练琴改成每天九点", True, False),
    ("后天九点", None, "练琴改到后天九点", False, True),
    ("周一", None, "例会改到周一", False, False),
    ("九点", None, "今天的药改到九点，以后再说", False, None),               # 「以后再说」不是以后都这样
    ("九点", "今天", "今天的药改到九点，往后再看", False, True),
    (None, None, "周五的药不用提醒了，以后的以后再说", False, None),
    ("九点", None, "练琴就这一次改到九点", False, True),
    ("九点", None, "练琴改到九点，别的不动", False, False),                  # 别的几条不动，这一条是改了
    ("九点", None, "练琴改到九点，不是就这一次，以后都这样", False, False),
])
def test_once_or_always(said, which, text, flagged, want):
    """话里说到某一天、某一次的，绝不当成整条：拿不准就问。"""
    if want is None:
        with pytest.raises(retime.Unclear, match="没说清是只那一次|那以前的还要"):
            retime.is_once(said, which, text, flagged, NOW)
    else:
        assert retime.is_once(said, which, text, flagged, NOW) is want


@pytest.mark.parametrize("p, said, which, text, next3", [
    (PIANO, "九点", None, "今天太晚了，练琴改到九点", "12-09 21:00、12-10 20:00、12-11 20:00"),
    (PIANO, None, None, "周五的琴不用提醒了", "12-09 20:00、12-10 20:00、12-12 20:00"),
    (PIANO, "九点", None, "练琴先改到九点", "12-09 21:00、12-10 20:00、12-11 20:00"),
    (PIANO, None, None, "练琴的提醒先停了", "12-10 20:00、12-11 20:00、12-12 20:00"),
    (MEET, "周五", None, "这次例会改到周五", "12-11 14:00、12-17 14:00、12-24 14:00"),
    (PILL, "九点", None, "吃药先改到九点", None),                              # 今天的响过了：说的是响过的那次，还是下一次，不知道
    (PILL, "九点", None, "昨天忘了，吃药改到九点", None),                      # 那天过去了
    (PILL, "九点", None, "这两天吃药改到九点", None),                          # 哪几天没说
    (CARD, "十点", None, "这周打卡改到十点", None),                            # 好几次、一个新时间
    (CARD, None, None, "打卡的提醒停到下周", None),                            # 下周算不算在里面
    (MEET, "周三", None, "这周例会改到周三", "12-16 14:00", ),
])
def test_what_both_readings_change_is_changed(p, said, which, text, next3):
    """没说清是只这一次，还是以后都这样：说到的那一次、没说到就是下一次，两种说法都要改，照改；别的几次不动。说不准是哪一次的：不动，问。"""
    q = {"text": p["text"], "target": "r1", "action": "retime" if said else "cancel", "when": said, "what": None, "which": which, "once": False, "reason": None}
    if next3 is None or next3 == "12-16 14:00":
        with pytest.raises(retime.Unclear):
            correct.change_of(p, q, text, NOW, rules.clocks([]))
        return
    change, _, _, rest = correct.change_of(p, q, text, NOW, rules.clocks([]))
    assert rest and times({**p, **change}) == next3 and change["repeat"]["text"] == p["repeat"]["text"]


@pytest.mark.parametrize("p, said, text", [
    (PIANO, "九点", "明天的练琴改到九点"), (PIANO, "早上9点", "明天的练琴改到早上9点"), (PIANO, "提前半小时", "明天的练琴提前半小时"),
    (CARD, "十点", "明天的打卡改到十点"), (TRASH, "周三", "下周的倒垃圾改到周三"), (MEET, "周五下午三点", "明天的例会改到周五下午三点"),
    (RENT, "3号", "下个月的交房租改到3号"), (RUN, "八点", "周五的跑步改到八点"), (COURSE, "九点", "明天的吃药改到九点"),
    (PIANO, None, "明天的练琴不用提醒"), (CARD, None, "明天的打卡取消"), (RUN, None, "周五的跑步不用提醒了"),
])
def test_the_sentence_for_all_of_them_is_understood(p, said, text):
    """改了一次以后告诉他的那一整句，他照着说：以后每一次都照那样改（不用的整条取消），已经挪过的那一次还在原处、不响两遍；只说后半句、
    不带提醒的名字也一样。"""
    ch = {"target": "r1", "action": "retime" if said else "cancel", "when": said, "what": None, "which": None, "once": False, "reason": None}
    change, _, at, rest = correct.change_of(p, ch, text, NOW, rules.clocks([]))
    q = {**p, **change}
    for whole in (rest, rest.replace(p["text"] + "的提醒", "").replace(p["text"], "")):
        when_ = whole.split("改到")[1] if said else None
        assert correct.plain.change(whole, p["text"], ch["action"], NOW.date(), when_, repeated=True) is None
        new, scope, _, more = correct.change_of(q, {**ch, "when": when_}, whole, NOW, rules.clocks([]))
        assert more is None
        if said is None:
            assert new == {"status": "cancelled"}
            continue
        assert scope == "every" and new["repeat"]["text"] == when_
        got = ringing({**q, **new}, 6)
        assert at in [when.day_time(t, NOW) for t in got] and len({t.date() for t in got}) == 6          # 挪过的那一次还在原处，一天一次


def test_a_moved_one_at_the_new_hour_still_rings():
    """只挪了明天的到九点，再说以后都九点：明天九点照响，不能因为它单独挪过就没了。"""
    p = {**PILL, **retime.once("九点", "明天", "明天的药改到九点", PILL, NOW, {})[0]}
    q = {**p, **retime.every("九点", "吃药以后改到九点", p, NOW, {})}
    assert times(q) == "12-10 09:00、12-11 09:00、12-12 09:00"


def test_this_time_is_the_next_one_only_when_the_days_agree():
    """「这次」是下一次；话里说的日子和下一次对不上：问。"""
    assert retime.skip("这次", "今晚有事，练琴这次不用了", PIANO, NOW)[1] == [datetime(2026, 12, 9, 20, 0)]
    for which in ("这次", None):
        with pytest.raises(retime.Unclear, match="没说清是哪一次"):
            retime.skip(which, "明天有客人来，练琴这次不用了", PIANO, NOW)


# ───────────── 「提前」「推迟」：模型多半只摘后面的日子、钟点 ─────────────

THU = datetime(2026, 12, 10, 10, 0, tzinfo=ZONE)              # 星期四上午，例会是今天下午 2 点
MON, SUN, TWO = series("跑步", "每周一", "早上7点"), series("洗车", "每周日", "上午10点"), series("值日", "每两周的周一", "早上7点")
LOAN, NOON = series("还款", "每月1号", "上午9点"), series("吃药", "每天", "中午12点")
SAT, TWELFTH = series("交水费", "每周六", "上午9点"), series("交水费", "每月12号", "上午9点")


@pytest.mark.parametrize("p, now, said, which, text, next2", [
    (MEET, THU, "周三", None, "这次的例会提前到周三", None),                                      # 昨天过了：不能变成下周三
    (MEET, THU, "周三", None, "这次的例会推迟到周三", "12-16 14:00、12-17 14:00"),
    (MEET, NOW, "周三", "下周", "下周的例会提前到周三", "12-10 14:00、12-16 14:00"),
    (MEET, NOW, "提前到周三", "下周", "下周的例会提前到周三", "12-10 14:00、12-16 14:00"),            # 模型把「提前到」也摘了
    (MON, NOW, "周日", "周一", "周一的跑步提前到周日", "12-13 07:00、12-21 07:00"),                    # 前一天，不是同一周的周日
    (MON, NOW, "周日", "周一", "周一的跑步改到周日", "12-20 07:00、12-21 07:00"),                      # 没说往哪头：同一周的
    (MON, NOW, "周日", "周一那次", "跑步提前一下吧，周一那次改到周日", None),                       # 不挨着：不拿它选日子，对不上就问
    (MON, NOW, "周日", "周一", "老师要提早走，周一的跑步改到周日", None),
    (MON, NOW, "周日", "周一", "周一的跑步提前一下吧，周日", "12-13 07:00、12-21 07:00"),
    (SUN, NOW, "周一", None, "这次洗车往后推到周一", "12-14 10:00、12-20 10:00"),
    (LOAN, NOW, "28号", "下个月", "下个月的还款提前到28号", "12-28 09:00、02-01 09:00"),
    (LOAN, NOW, "28号", "下个月", "下个月的还款推迟到28号", "01-28 09:00、02-01 09:00"),
    (PILL, NOW, "七点", "明天", "明天的药早到七点", "12-10 07:00、12-11 08:00"),
    (PILL, NOW, "九点", "明天", "明天的药提前到九点", None),
    (PILL, NOW, "七点", "明天", "明天的药晚到七点", None),
    (PILL, NOW, "八点", "明天", "明天的药推后到八点", None),                                        # 就是原来那一刻
    (PILL, NOW, "九点", "明天", "上次提前了，明天的药推迟到九点", "12-10 09:00、12-11 08:00"),              # 紧挨着新时间的那个说了算
    (PILL, NOW, "九点", "明天", "刚才提到的药，明天改到九点", "12-10 09:00、12-11 08:00"),                # 「提到」不是提前到
    (MON, NOW, "半小时", "周一", "周一的跑步提前半小时", "12-14 06:30、12-21 07:00"),
    (SAT, NOW, "周五上午十点", None, "这次的交水费推到周五上午十点", None),                          # 这周五还没到，比原来早：是它还是下周五
    (TWELFTH, NOW, "10号", None, "这次的交水费推到10号", None),
    (SAT, NOW, "周二", None, "这次的交水费推到周二", "12-15 09:00、12-19 09:00"),                    # 这周二过了：下周二
    (TWELFTH, NOW, "8号", None, "这次的交水费推到8号", "01-08 09:00、01-12 09:00"),
    (MON, NOW, "周五", "周一", "周一的跑步推到周五", "12-18 07:00、12-21 07:00"),                    # 那一周的周五本来就在后面
    (SAT, NOW, "周五", None, "这次的交水费改到周五", "12-11 09:00、12-19 09:00"),                    # 没说往哪头
])
def test_this_one_moves_the_way_he_said(p, now, said, which, text, next2):
    """他说了提前还是推迟：反了、原地不动的都不改；只说周几、几号的，取往那头数最近的，过了的问他。"""
    if next2 is None:
        with pytest.raises(retime.Unclear):
            retime.once(said, which, text, p, now, {})
    else:
        assert times({**p, **retime.once(said, which, text, p, now, {})[0]}, 2, now) == next2


@pytest.mark.parametrize("p, said, text, rule, next2", [
    (MEET, "周三", "例会以后提前到周三", "每周三 14:00", "12-10 14:00、12-16 14:00"),                    # 今天的钟点过了：这次照旧
    (MEET, "周三", "例会以后推迟到周三", None, None),                                             # 今天就是周三：从今天起还是从下周三起
    (SAT, "周五", "交水费以后推迟到周五", None, None),
    (SAT, "每周五", "交水费以后都推迟到每周五", None, None),
    (TWELFTH, "10号", "交水费以后推迟到10号", None, None),
    (TWELFTH, "每月10号", "交水费以后都推迟到每月10号", None, None),
    (SAT, "周二", "交水费以后推迟到周二", "每周二 09:00", "12-15 09:00、12-22 09:00"),
    (TWELFTH, "8号", "交水费以后推迟到8号", "每月 8 日 09:00", "01-08 09:00、02-08 09:00"),
    (SAT, "周五", "交水费从下周开始都推迟到周五", "每周五 09:00", "12-12 09:00、12-18 09:00"),             # 说了从哪起：这周的照旧
    (MON, "周日", "跑步以后提前到周日", "每周日 07:00", "12-13 07:00、12-20 07:00"),
    (MON, "每周日", "跑步以后都提前到每周日", "每周日 07:00", "12-13 07:00、12-20 07:00"),
    (SUN, "周一", "洗车以后推迟到周一", "每周一 10:00", "12-14 10:00、12-21 10:00"),
    (TWO, "周日", "值日以后提前到周日", "每 2 周的周日 07:00", "12-20 07:00、01-03 07:00"),
    (LOAN, "28号", "还款以后提前到28号", "每月 28 日 09:00", "12-28 09:00、01-28 09:00"),
    (LOAN, "28号", "还款以后推迟到28号", "每月 28 日 09:00", "01-28 09:00、02-28 09:00"),
    (LOAN, "月底", "还款以后提前到月底", "每月最后一天 09:00", "12-31 09:00、01-31 09:00"),
    (PILL, "九点", "吃药以后提前到九点", None, None),
    (PILL, "八点", "吃药以后提前到八点", None, None),
    (NOON, "十点", "吃药以后往后挪到十点", None, None),
    (series("练琴", "每周三", "晚上8点"), "周一和周五", "练琴以后推迟到周一和周五", None, None),             # 两天在两头：不替他定从哪天起
    (series("练琴", "每周一", "晚上8点"), "周二到周四", "练琴以后推迟到周二到周四", "每周二、三、四 20:00", "12-15 20:00、12-16 20:00"),
])
def test_every_one_moves_the_way_he_said(p, said, text, rule, next2):
    if rule is None:
        with pytest.raises(retime.Unclear, match="他说的是往|比原来早"):
            retime.every(said, text, p, NOW, {})
        return
    q = {**p, **retime.every(said, text, p, NOW, {})}
    assert (q["repeat"]["text"], times(q, 2)) == (rule, next2)


@pytest.mark.parametrize("said, text, old, new", [
    ("周三", "体检提前到周三", (17, 9, 0), "12-16 09:00"),                # 下周四的，不是今天
    ("周三", "体检提前到周三", (10, 9, 0), None),                       # 今天 9 点过了
    ("周三", "体检推迟到周三", (17, 9, 0), None),                       # 下周三还没到，比原来早：是它还是再下一周的
    ("周五上午十点", "体检推到周五上午十点", (12, 9, 0), None),
    ("10号", "体检推到10号", (12, 9, 0), None),
    ("周二", "体检推到周二", (11, 9, 0), "12-15 09:00"),                # 这周二过了：下周二
    ("8号", "体检推到8号", (12, 9, 0), "01-08 09:00"),
    ("周五", "体检推到周五", (14, 9, 0), "12-18 09:00"),                # 那一周的周五本来就在后面
    ("周日", "体检提前到周日", (14, 9, 0), "12-13 09:00"),
    ("周五", "体检改到周五", (12, 9, 0), "12-11 09:00"),
    ("周三", "体检改到周三", (17, 9, 0), "12-16 09:00"),                # 没说往哪头：离现在最近的，和以前一样
    ("28号", "体检提前到28号", (31, 9, 0), "12-28 09:00"),
    ("28号", "体检延后到28号", (31, 9, 0), None),                      # 这个月 28 号还没到
    ("十点", "体检提前到十点", (17, 9, 0), None),
    ("明天", "体检推后到明天", (17, 9, 0), None),
    ("九点", "体检推迟到九点", (17, 9, 0), None),                       # 就是原来那一刻
    ("明天", "体检推迟吧，明天再说", (9, 20, 0), "12-10 20:00"),
    ("半小时后", "体检推迟吧，半小时后再提醒", (17, 9, 0), None),
    ("周日下午五点前", "体检提前到周日下午五点前", (12, 9, 0), None),       # 说成截止的一样
])
def test_a_one_time_reminder_moves_the_way_he_said(said, text, old, new):
    p = {"text": "体检", "due_ms": ledger.ms(datetime(2026, 12, *old, tzinfo=ZONE)), "status": "active", "fired_ms": None, "tz": "Europe/London"}
    if new is None:
        with pytest.raises(retime.Unclear) as e:
            retime.one(said, text, p, NOW, {})
        assert str(e.value) != retime.SAME                    # 不说「本来就是这样」：他要的是挪
    else:
        assert f"{datetime.fromtimestamp(retime.one(said, text, p, NOW, {})['due_ms'] / 1000, ZONE):%m-%d %H:%M}" == new


@pytest.mark.parametrize("p, said, text, near, far", [
    (SAT, "周五上午十点", "交水费推到周五上午十点", "12 月 11 日（星期五）", "12 月 18 日（星期五）"),
    (TWELFTH, "10号", "交水费推到10号", "12 月 10 日（星期四）", "1 月 10 日（星期日）"),
])
def test_the_question_names_both_days(p, said, text, near, far):
    """往后挪，说的那天却比原来早、又还没过：问他是哪一天，两个日子都说出来。一次性的、只挪这一次的、以后都改的一样。"""
    alone = {**p, "repeat": None}
    for f in (lambda: retime.one(said, text, alone, NOW, {}), lambda: retime.once(said, None, "这次的" + text, p, NOW, {}),
              lambda: retime.every(said, text, p, NOW, {})):
        with pytest.raises(retime.Unclear) as e:
            f()
        assert near in str(e.value) and far in str(e.value) and "比原来早" in str(e.value)


def test_the_way_in_a_name_or_in_the_other_change_does_not_count():
    """提醒的名字里的「提前」、同一条另一处改动的「提前半小时」，不算这一处的。"""
    p = {"text": "提前交材料", "due_ms": ledger.ms(datetime(2026, 12, 14, 10, 0, tzinfo=ZONE)), "status": "active", "fired_ms": None, "tz": "Europe/London"}
    assert retime.one("周二", "提前交材料那条改到周二", p, NOW, {})["due_ms"] > p["due_ms"]
    text, found = "这次的例会改到周五，提前半小时提醒我", [
        {"target": "r1", "action": "retime", "what": None, "when": w, "which": "这次", "once": True, "reason": None} for w in ("周五", "提前半小时")]
    q = MEET
    for ch in found:
        q = {**q, **correct.change_of(q, ch, text, NOW, rules.clocks([]), found=found)[0]}
    assert times(q, 2) == "12-11 13:30、12-17 14:00"
