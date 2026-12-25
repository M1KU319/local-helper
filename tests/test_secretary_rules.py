"""认成规矩的一句（secretary/rules.py，docs/秘书后台.md「程序认得的习惯」）：模型只说它管的是哪一样，多少由程序照那句话自己读。
不管模型答什么，收下的都要和那句话一个意思；反着说、加了条件、没说清的一律不收。话都是编的。"""

from __future__ import annotations

import pytest
from test_every_pattern import loops, over, parsed, patterns

from local_helper.secretary import rules


def at(kind: str, hm: str) -> dict:
    return {"kind": kind, "at": hm}


def hours(a: int, b: int) -> dict:
    return {"kind": "hours", "start": a, "end": b}


READ = {
    # 正着说
    "没说几点的提醒都定在早上 8 点": at("time", "08:00"), "以后没说几点的提醒都定在 7 点": at("time", "07:00"),
    "算了，没说几点的定在六点半": at("time", "06:30"), "没说几点就早上8点提醒我": at("time", "08:00"),
    "提醒没说具体时间的，默认早上八点。": at("time", "08:00"), "只说下午的提醒都定在 4 点": at("afternoon", "16:00"),
    "上午的提醒都定在 10 点": at("morning", "10:00"), "晚上的提醒放在九点": at("evening", "21:00"),
    # 半点、一刻、上午下午
    "没说几点的提醒都定在 8 点半": at("time", "08:30"), "没说几点的提醒都定在晚上 8 点": at("time", "20:00"),
    "没说几点的提醒定在下午 3 点一刻": at("time", "15:15"), "没说几点的提醒定在 20:30": at("time", "20:30"),
    "晚上的提醒放在 9 点半": at("evening", "21:30"), "没说几点的提醒定在中午 12 点": at("time", "12:00"),
    # 跟进
    "跟进的事都放在晚上问": {"kind": "followup", "part": "evening"}, "跟进的事下午问我": {"kind": "followup", "part": "afternoon"},
    "跟进都在上午": {"kind": "followup", "part": "morning"}, "回头问我进展的事都放在上午": {"kind": "followup", "part": "morning"},
    "跟进的事都晚上八点问": at("followup", "20:00"), "跟进的事下午三点半问": at("followup", "15:30"),
    # 时段：正着说的，说别找他的（剩下的才是）
    "主动找我只在九点到二十一点": hours(9, 21), "只在 8 到 22 点找我": hours(8, 22), "只在8–22点找我": hours(8, 22),
    "只有早上 8 点到晚上 10 点才能找我": hours(8, 22), "早上 8 点以后、晚上 10 点以前可以找我": hours(8, 22),
    "晚上 8 点到 12 点找我": hours(20, 24), "只在晚上十点到凌晨两点找我": hours(22, 2), "晚上十点到早上六点可以找我": hours(22, 6),
    "晚上 10 点到早上 8 点别找我": hours(8, 22), "别在晚上10点到早上8点之间找我": hours(8, 22), "每晚10点到早上8点别找我": hours(8, 22),
    "晚上十点以后、早上八点以前别给我发消息": hours(8, 22), "早上八点以前、晚上十点以后别给我发消息": hours(8, 22),
    "晚上 12 点到早上 8 点不要打扰我": hours(8, 24), "22:00到8:00别找我": hours(8, 22),
    # 只说了一头的
    "晚上十点以后别发消息": {"kind": "hours", "end": 22}, "早上八点以前别找我": {"kind": "hours", "start": 8}, "只在晚上九点以前找我": {"kind": "hours", "end": 21}, "以后都十点以后再找我": {"kind": "hours", "start": 10},
    # 每天几条
    "每天最多主动找我两次": {"kind": "daily", "n": 2}, "一天最多给我发 3 条消息": {"kind": "daily", "n": 3},
    "每天找我不要超过五次": {"kind": "daily", "n": 5}, "主动消息每天别超过 3 条": {"kind": "daily", "n": 3},
    # 截止提前多久
    "有截止的事提前一天提醒我": {"kind": "lead", "n": 24}, "截止前两小时提醒我": {"kind": "lead", "n": 2},
    "截止的事提前三天说": {"kind": "lead", "n": 72}, "有截止日期的事提前三天定": {"kind": "lead", "n": 72}, "有截止时间的事都提前 3 小时定": {"kind": "lead", "n": 3}, "截止的事都提前一周告诉我": {"kind": "lead", "n": 168},
}
NOT_READ = [
    # 反着说
    "没说几点的提醒不要定在早上 8 点", "没说几点的提醒别定在早上 8 点", "没说几点的提醒不是定在早上 8 点", "晚上的提醒不要放在 9 点",
    "跟进别放在晚上问", "跟进的事不要晚上八点问", "截止的事别提前一天提醒我", "截止前两小时不用提醒我", "每天不是最多找我 3 次",
    "别只在早上 8 点到晚上 10 点找我", "不只在早上 8 点到晚上 10 点找我",
    # 加了条件、说的不是全部
    "周末没说几点的提醒定在早上 10 点", "没说几点的提醒周末定在早上 10 点", "没说几点的工作提醒定在早上 8 点", "除了买菜，没说几点的提醒都定在早上 8 点",
    "没说几点的提醒都定在早上 8 点，出差的时候除外", "只有工作日没说几点的提醒才定在早上 8 点", "工作日晚上 10 点到早上 8 点别找我",
    "除了早上 8 点到晚上 10 点别找我", "工作上的跟进都放在晚上问", "工作上的截止提前一天提醒我", "出差那几天每天最多找我 3 次",
    "我上夜班的时候，没说几点的提醒都定在下午 4 点",
    # 说的不是那一刻：以前、以后、约数、说不清上午下午、说了两个
    "没说几点的提醒定在早上 8 点以前", "没说几点的提醒定在早上 8 点或者 9 点", "没说几点的提醒从早上 8 点改到 9 点", "没说几点的提醒早一点",
    "没说几点的提醒定在 12 点", "没说几点的提醒定在晚上 12 点", "只说了下午的提醒定在晚上 8 点", "跟进的事都放在晚上八点以后问", "跟进的事傍晚问",
    "三点以后别找我", "晚上九点以前找我", "9 点到 10 点找我", "晚上 10 点半以后、早上 8 点以前别找我", "晚上 10 点到 12 点别找我",
    "早上 8 点到晚上 10 点别找我", "中午 12 点到 2 点别找我",
    # 没有数、数说的是别的
    "一天别找我太多次", "每天找我几次就行", "每天最多找我两三次", "每天最少找我 3 次", "每天最多提醒我 3 次", "每天最多喝 3 杯咖啡",
    "有截止的事早点提醒我", "截止的事提前半小时提醒我", "截止的事提前一两天提醒我", "截止的事至少提前一天提醒我", "截止的事提前一个月提醒我",
    "截止时间提前一天", "截止时间提前三天定", "有截止日期的事提前三天定不下来", "有截止日期的事别提前三天定",
    # 问着说、引用别人的、不是这几样
    "没说几点的提醒都定在早上 8 点吗？", "没说几点的提醒是定在早上 8 点？", "小满说没说几点的提醒都定在早上 8 点", "「没说几点的提醒都定在早上 8 点」",
    "提醒都放在晚上", "工作上的事不用跟进", "邮件都用英文回", "明天提醒我早上 8 点开会", "回头问我下午三点", "", "提" * 5000, "就" * 79,
]


def answers():
    """模型答得出的各种样子。"""
    for kind in rules.KINDS:
        for h in range(24):
            for m in ("00", "15", "30"):
                yield {**rules.NONE, "kind": kind, "at": f"{h:02d}:{m}"}
        for part in rules.PART:
            yield {**rules.NONE, "kind": kind, "part": part}
        for n in (*range(0, 25), 48, 72, 168):
            yield {**rules.NONE, "kind": kind, "n": n}
        for a in range(24):
            for b in range(25):
                yield {**rules.NONE, "kind": kind, "start": a, "end": b}
            yield {**rules.NONE, "kind": kind, "start": a}
            yield {**rules.NONE, "kind": kind, "end": a}
    yield rules.NONE
    yield None


@pytest.mark.parametrize("line", [*READ, *NOT_READ])
def test_whatever_the_model_says_the_rule_means_what_he_said(line, monkeypatch):
    """不管模型给什么，程序收下的都要和那句话一个意思；模型说对了才收。不许在哪几个钟点找他的，程序读得出就收，模型说什么都一样。"""
    want = READ.get(line)
    assert rules.read(line) == want
    forbids = rules.forbids(line)
    monkeypatch.setattr(rules, "read", lambda _: want)          # 一样的一句不用读几千遍
    monkeypatch.setattr(rules, "forbids", lambda _: forbids)
    got = [r for a in answers() if (r := rules.check(a, line))]
    assert got == [want] * len(got) and bool(got) == bool(want) and (not forbids or len(got) == len([*answers()]))


def test_the_model_may_write_the_hour_its_own_way():
    said = "晚上 8 点到 12 点找我"
    assert rules.check({**rules.NONE, "kind": "hours", "start": 20, "end": 0}, said) == hours(20, 24)
    assert rules.check({**rules.NONE, "kind": "time", "at": "8:00"}, "没说几点的提醒都定在早上 8 点") == at("time", "08:00")


EIGHT = "没说几点的提醒都定在早上 8 点"


@pytest.mark.parametrize("said, ok", [
    (EIGHT, True), (f"以后{EIGHT}。谢谢！", True), (f"记住，{EIGHT}", True), (f"晚上十点以后、早上八点以前别找我，{EIGHT}", True),
    (f"每天最多找我 3 次。{EIGHT}", True),
    # 模型摘成了正着说的一句，他的原话不是这个意思，或者还说了别的
    ("没说几点的提醒不要定在早上 8 点", False), (f"{EIGHT}。算了", False), (f"{EIGHT}，算了", False), (f"周末的话，{EIGHT}", False),
    (f"我上夜班那几天，{EIGHT}。", False), (f"小满问我：\n{EIGHT}", False), (f"{EIGHT}\n？", False), (f"{EIGHT}。算了，没说几点的定在 9 点", False),
    ("没说几点的提醒都定在晚上 8 点", False), ("邮件都用英文回", False), ("", False),
])
def test_what_the_model_took_down_must_be_what_he_said(said, ok):
    """对话里说的：记下的那一句是模型摘的，他的原话里也要是这个意思，整段每一截都读得出来。"""
    assert rules.check({**rules.NONE, "kind": "time", "at": "08:00"}, EIGHT, said) == (at("time", "08:00") if ok else None)


def test_a_line_of_filler_words_is_read_at_once():
    """一句规矩那么长（rules.LONGEST）的一行，式子里每一处重复都填满（「请你，请你，请你……」）、末尾带不带一个不认得的字，都马上读完。
    test_every_pattern.py 用的串更长，这几个式子一看长短就不认，试不到里面。"""
    for name, p in patterns("local_helper.secretary.rules").items():
        texts = {(ahead + w * rules.LONGEST)[:rules.LONGEST - len(end)] + end for ahead, ws in loops(parsed(p), kept=True) for w in ws for end in ("", "鬱")}
        assert (t := over(p, texts, 0.25)) is None, (name, t)


def test_a_rule_in_the_ledger_must_still_mean_what_the_line_says():
    """总账里以前记错的（「不要定在早上 8 点」记成了 8 点）、旧版的，读出来就不算规矩。"""
    eight = at("time", "08:00")
    assert rules.known(eight, EIGHT) == eight
    for rule, line in ((eight, "没说几点的提醒不要定在早上 8 点"), (eight, "没说几点的提醒都定在 8 点半"), ({"kind": "daily", "n": 1}, "一天别找我太多次"),
                       ({"kind": "cloud.health", "send": True}, "健康的事可以发给云端"), (None, EIGHT)):
        assert rules.known(rule, line) is None


def test_of_two_left_from_before_the_later_one_counts():
    """以前留下两条管同一样的：取后记的；同一刻记的比编号的数字（h10 在 h9 后面）。"""
    ways = [{"id": i, "changed_ms": t, "rule": at("time", hm)} for i, t, hm in (("h9", 5, "08:00"), ("h10", 5, "07:00"), ("h11", 4, "06:00"))]
    assert rules.of(ways)["time"]["id"] == "h10"
