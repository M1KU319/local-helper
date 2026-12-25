"""认成规矩的一句（secretary/rules.py，docs/秘书后台.md「程序认得的习惯」）：模型只说它管的是哪一样，多少由程序照那句话自己读。
不管模型答什么，收下的都要和那句话一个意思；只管哪几天、哪一类事的，那个条件也在里面（on）；反着说、条件读不准、没说清的一律不收。话都是编的。"""

from __future__ import annotations

from datetime import date

import pytest
from test_every_pattern import loops, over, parsed, patterns

from local_helper.secretary import rules


def at(kind: str, hm: str) -> dict:
    return {"kind": kind, "at": hm}


def hours(a: int, b: int) -> dict:
    return {"kind": "hours", "start": a, "end": b}


def on(rule: dict, days: list[int] | None = None, about: str | None = None) -> dict:
    """只管一部分的：哪几天、哪一类事。"""
    return {**rule, "on": {**({"days": days} if days else {}), **({"about": about} if about else {})}}


WEEKEND, WORKDAY = [5, 6], [0, 1, 2, 3, 4]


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
    # 只管哪几天的：几种摆法
    "周末没说几点的提醒定在早上 10 点": on(at("time", "10:00"), WEEKEND), "没说几点的提醒周末定在早上 10 点": on(at("time", "10:00"), WEEKEND),
    "没说几点的提醒，周末的定在上午 11 点": on(at("time", "11:00"), WEEKEND), "双休日没说几点的提醒定在上午 11 点": on(at("time", "11:00"), WEEKEND),
    "周六没说几点的提醒定在上午 11 点": on(at("time", "11:00"), [5]), "周二和周四，没说几点的提醒定在早上 7 点": on(at("time", "07:00"), [1, 3]),
    "周一到周五晚上的提醒放在 9 点": on(at("evening", "21:00"), WORKDAY), "只有工作日没说几点的提醒才定在早上 8 点": on(at("time", "08:00"), WORKDAY),
    "没说几点的提醒定在早上 8 点，周末除外": on(at("time", "08:00"), WORKDAY), "除了周末，没说几点的提醒都定在早上 8 点": on(at("time", "08:00"), WORKDAY),
    "没说几点的提醒定在早上 8 点（工作日除外）": on(at("time", "08:00"), WEEKEND), "每个周三跟进的事晚上问我": on({"kind": "followup", "part": "evening"}, [2]),
    "工作日晚上 10 点到早上 8 点别找我": on(hours(8, 22), WORKDAY), "周末只在 10 点到 22 点找我": on(hours(10, 22), WEEKEND), "周末九点以后别找我": on({"kind": "hours", "end": 21}, WEEKEND),
    "周末每天最多找我 1 次": on({"kind": "daily", "n": 1}, WEEKEND), "周末截止的事提前三天提醒我": on({"kind": "lead", "n": 72}, WEEKEND),
    # 只管哪一类事、什么情形的：照他的原话记
    "没说几点的工作提醒定在早上 8 点": on(at("time", "08:00"), about="工作"), "学习的提醒，没说几点的都定在上午 11 点": on(at("time", "11:00"), about="学习"),
    "工作上的跟进都放在晚上问": on({"kind": "followup", "part": "evening"}, about="工作上"), "工作上的截止提前一天提醒我": on({"kind": "lead", "n": 24}, about="工作上"),
    "我上夜班的时候，没说几点的提醒都定在下午 4 点": on(at("time", "16:00"), about="我上夜班的时候"), "Piano Class 的提醒，没说几点的定在上午 11 点": on(at("time", "11:00"), about="Piano Class"),
    # 两样一起、除了哪一类
    "周末学习的提醒，没说几点的都定在上午 11 点": on(at("time", "11:00"), WEEKEND, "学习"), "周末学习的提醒都定在上午 11 点": on(at("time", "11:00"), WEEKEND, "学习"),
    "学习的事，周末没说几点的定在上午 11 点": on(at("time", "11:00"), WEEKEND, "学习"),
    "除了买菜，没说几点的提醒都定在早上 8 点": {**at("time", "08:00"), "on": {"but": {"about": "买菜"}}},
    "没说几点的提醒都定在早上 8 点，出差的时候除外": {**at("time", "08:00"), "on": {"but": {"about": "出差的时候"}}},
    "周末没说几点的提醒定在上午 11 点，出差的时候除外": {**at("time", "11:00"), "on": {"days": WEEKEND, "but": {"about": "出差的时候"}}},
}
NOT_READ = [
    # 反着说
    "没说几点的提醒不要定在早上 8 点", "没说几点的提醒别定在早上 8 点", "没说几点的提醒不是定在早上 8 点", "晚上的提醒不要放在 9 点",
    "跟进别放在晚上问", "跟进的事不要晚上八点问", "截止的事别提前一天提醒我", "截止前两小时不用提醒我", "每天不是最多找我 3 次",
    "别只在早上 8 点到晚上 10 点找我", "不只在早上 8 点到晚上 10 点找我",
    # 条件读不准、记不下来：主动消息没有哪一类事，说了两处哪一类事，说的是哪一天、哪一阵子，说的是「别的」
    "除了早上 8 点到晚上 10 点别找我", "出差那几天每天最多找我 3 次", "工作的事九点以后别找我", "周末学习的提醒，没说几点的定在上午 11 点，考试除外", "周末和学习的提醒没说几点的定在上午 11 点",
    "明天没说几点的提醒定在 11 点", "下周三没说几点的提醒定在 11 点", "月底没说几点的提醒定在 11 点", "国庆没说几点的提醒定在 11 点", "最近没说几点的提醒定在早上 8 点", "平时没说几点的提醒定在早上 8 点",
    "别的提醒没说几点的定在早上 8 点", "周末可以晚点找我", "跟进的事周末上午问我", "没说几点的提醒定在周末上午 11 点", "周末下午学习的提醒定在 3 点", "没说几点的提醒定在早上 8 点，除了",
    # 带着条件反着说、问着说、别人说的
    "周末别把没说几点的提醒定在早上 8 点", "周末没说几点的提醒不要定在早上 8 点", "周末学习的提醒没说几点的别定在早上 8 点", "周末要是没说几点的提醒定在早上 8 点吗", "小满说周末没说几点的提醒定在早上 8 点",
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
    monkeypatch.setattr(rules, "read", lambda *_: want)          # 一样的一句不用读几千遍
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
    ("没说几点的提醒不要定在早上 8 点", False), (f"{EIGHT}。算了", False), (f"{EIGHT}，算了", False), (f"周末的话，{EIGHT}", False), (f"{EIGHT}，周末除外", False),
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


def test_the_condition_must_be_in_what_he_said_too():
    """他原话里带着条件，模型摘丢了的：不收；一起带着的，收，条件也在。一段里定了平常的、又定了周末的：两样都算，一样一份。"""
    raw = {**rules.NONE, "kind": "time", "at": "11:00"}
    said = "周末学习的提醒，没说几点的都定在上午 11 点"
    assert rules.check(raw, "没说几点的提醒都定在上午 11 点", said) is None
    assert rules.check(raw, "周末的提醒，没说几点的都定在上午 11 点", said) is None
    assert rules.check(raw, said, f"以后{said}") == READ[said]
    both = f"{EIGHT}，周末的定在上午 11 点"
    assert [r for _, r in rules.told(both)] == [at("time", "08:00"), on(at("time", "11:00"), WEEKEND)]
    assert rules.told(f"{said}。算了，{said.replace('11', '10')}") == []


# ───────────── 照哪一条 ─────────────

def lines(*said: str) -> list[dict]:
    """记住的几条习惯，先写的在前。"""
    return [{"id": f"h{n}", "line": x, "rule": rules.read(x)} for n, x in enumerate(said, 1)]


def picked(said: list[str], day: int, fits: dict | None = None, kind: str = "time") -> tuple:
    w = rules.clocks(lines(*said)).about(fits)(kind, frozenset({day}))
    return w.habit and w.habit["id"], {e["id"]: why for e, why in w.lost}, w.doubt


WEEKENDS, STUDY, MINE = "周末没说几点的提醒定在上午 11 点", "学习的提醒，没说几点的定在上午 10 点", "周末学习的提醒，没说几点的定在中午 12 点"


def test_the_narrowest_line_that_fits_counts():
    """平常的一条和例外都在：管得到的里面照说得最具体的；没照的各是为什么也说得出。写的先后不管。"""
    for said in ([EIGHT, WEEKENDS], [WEEKENDS, EIGHT]):
        usual, exception = (f"h{said.index(x) + 1}" for x in (EIGHT, WEEKENDS))
        assert picked(said, 5) == (exception, {usual: "narrower"}, None)
        assert picked(said, 2) == (usual, {exception: "day"}, None)
    every = [EIGHT, WEEKENDS, STUDY, MINE]
    yes, no, unsure = ({"h3": x, "h4": x} for x in (rules.YES, rules.NO, rules.UNSURE))
    assert picked(every, 6, yes) == ("h4", {"h1": "narrower", "h2": "narrower", "h3": "narrower"}, None)
    assert picked(every, 2, yes) == ("h3", {"h2": "day", "h4": "day", "h1": "narrower"}, None)
    assert picked(every, 6, no) == ("h2", {"h3": "other", "h4": "other", "h1": "narrower"}, None)
    assert picked(every, 6, unsure) == ("h2", {"h3": "unsure", "h4": "unsure", "h1": "narrower"}, None)       # 看不出：不算那一类
    assert picked(every, 2) == ("h1", {"h2": "day", "h3": "unasked", "h4": "day"}, None)                     # 没看过：也不算
    assert picked([], 2) == (None, {}, None) and picked([WEEKENDS], 2) == (None, {"h1": "day"}, None)


def test_of_two_equally_narrow_lines_the_later_one_counts():
    """「周末」和「学习」谁也不比谁具体：照后写的，另一条说得出是为什么。以前留下两条管同一样、同一个范围的，也照后写的。"""
    assert picked([WEEKENDS, STUDY], 5, {"h2": rules.YES}) == ("h2", {"h1": "later"}, None)
    assert picked([STUDY, WEEKENDS], 5, {"h1": rules.YES}) == ("h2", {"h1": "later"}, None)
    assert picked([EIGHT, EIGHT.replace("8", "7")], 5) == ("h2", {"h1": "later"}, None)


def test_a_line_with_an_exclusion():
    """「出差的时候除外」：是出差的不照它；看不出的照它（当不是），说得出没看准。"""
    out = f"{EIGHT}，出差的时候除外"
    assert picked([out], 2, {"h1": rules.YES}) == (None, {"h1": "but"}, None)
    assert picked([out], 2, {"h1": rules.NO}) == ("h1", {}, None)
    assert picked([out], 2, {"h1": rules.UNSURE}) == ("h1", {}, "unsure")
    assert picked([out], 2) == ("h1", {}, "unasked")


def test_a_repeating_reminder_follows_only_what_fits_every_time():
    ways = rules.clocks(lines(EIGHT, WEEKENDS))
    assert ways("time", frozenset({5, 6})).habit["id"] == "h2" and ways("time", frozenset({5})).habit["id"] == "h2"
    w = ways("time", frozenset({4, 5}))
    assert w.habit["id"] == "h1" and [(e["id"], why) for e, why in w.lost] == [("h2", "some")]


def test_a_line_replaces_another_only_with_the_same_scope():
    r = {x: lines(x)[0] for x in (EIGHT, WEEKENDS, STUDY, MINE, "只在 8 到 22 点找我", "周末九点以后别找我", "九点以后别找我")}
    for new in (EIGHT, WEEKENDS, STUDY, MINE):
        assert [old for old in (EIGHT, WEEKENDS, STUDY, MINE) if rules.over(lines(new.replace("定在", "都定在").replace("都都", "都"))[0], r[old])] == [new]
    assert not rules.over(r["周末九点以后别找我"], r["九点以后别找我"]) and not rules.over(r["九点以后别找我"], r["只在 8 到 22 点找我"])
    assert rules.over(*lines("piano class 的提醒，没说几点的定在上午 11 点", "Piano  Class 的提醒，没说几点的定在上午 10 点"))      # 空格、大小写不算两样


NEW_YEAR = "2099 年 1 月 1 日"


@pytest.mark.parametrize("line, others, want", [
    ("没说几点的提醒都定在早上 7 点", [MINE], "周末学习的还照中午 12 点"), (MINE, [EIGHT], "别的还照早上 8 点"),
    (STUDY, [WEEKENDS], f"「{WEEKENDS}」还照旧，两条都管得到的照刚说的这条"), (EIGHT, [f"我上夜班的时候，{EIGHT.replace('8', '10')}"], "我上夜班的时候还照上午 10 点"),
    ("工作日没说几点的提醒定在早上 7 点", [WEEKENDS], "周末的还照上午 11 点"), (EIGHT, ["跟进的事晚上问我"], ""), (EIGHT, [EIGHT.replace("8", "7")], ""),
    (f"{EIGHT}（{NEW_YEAR}起不是了）", [EIGHT.replace("8", "7")], "过了那天还照早上 7 点"), (EIGHT, [f"{EIGHT.replace('8', '7')}（{NEW_YEAR}起不是了）"], f"「{EIGHT.replace('8', '7')}（{NEW_YEAR}起不是了）」还照旧"),
    (f"{EIGHT}（2098 年 1 月 1 日起不是了）", [f"{WEEKENDS}（{NEW_YEAR}起）"], ""), ("周末别主动找我", ["每天最多找我 3 次"], "别的还照每天 3 次"),
    ("每天最多找我 3 次", ["周末别主动找我"], "「周末别主动找我」还在，它说的那些日子还是一条都不主动说"), ("以后别主动找我", ["周末每天最多找我 3 次"], "「周末每天最多找我 3 次」还在，现在说的这条先算"),
    ("周末只在 10 点到 22 点找我", ["只在 8 到 22 点找我"], "别的还照8–22 点"), ("只在 8 到 22 点找我", ["周末九点以后别找我"], "「周末九点以后别找我」还在，两条都管得到的时候照严的"),
])
def test_a_new_line_says_what_stays_as_it_is(line, others, want):
    said, of = rules.beside(lines(line)[0], lines(*others))
    assert said == want and [e["line"] for e in of] == (others if want else [])


def test_a_day_of_its_own_in_the_hours_never_loosens_what_he_forbade():
    """主动消息的时段：那一天的那条先算。后来说的不许，说到了那一天，前面的例外松不开它；先说的不许，他后来自己给那一天说清楚了的，照后来的。"""
    def hours_on(day: int, *said: str) -> tuple[int, int]:
        d = date(2026, 12, 7 + day)                    # 12 月 7 日是周一
        return rules.window(lines(*said), (9, 21), d)[0]
    assert (hours_on(5, "周末只在 10 点到 22 点找我"), hours_on(2, "周末只在 10 点到 22 点找我")) == ((10, 22), (9, 21))
    assert hours_on(5, "周末只在 10 点到 22 点找我", "晚上八点以后别找我") == (10, 20)
    assert hours_on(5, "晚上八点以后别找我", "周末只在 10 点到 22 点找我") == (10, 22)
    assert hours_on(5, "只在 8 到 22 点找我", "周末九点以后别找我") == (8, 21) and hours_on(2, "只在 8 到 22 点找我", "周末九点以后别找我") == (8, 22)
    n = [rules.daily(lines("每天最多找我 3 次", "周末每天最多找我 1 次"), 5, date(2026, 12, d)) for d in (12, 9)]
    assert [(x, w.habit["id"]) for x, w in n] == [(1, "h2"), (3, "h1")]


def test_a_line_with_dates_counts_on_the_days_it_names():
    """末尾写着从哪天起、到哪天的（period.py）：看这件事在哪天，不看今天。同一个范围的，有期限的那几天先照它，过了照平常的；谁也不换谁。重复的一直都有，不照会到期的、还没开始的；
    说好了哪天由别的一条接着的（replaced_by），那天以前的照旧，重复的也照它。"""
    def way(hs: list[dict], day: date | frozenset[int]) -> tuple:
        w = rules.clocks(hs)("time", day)
        return w.habit and w.habit["id"], {e["id"]: why for e, why in w.lost}
    until, since = f"{EIGHT.replace('8', '10')}（{NEW_YEAR}起不是了）", f"{EIGHT.replace('8', '7')}（{NEW_YEAR}起）"
    hs, eve, day, each = lines(EIGHT, until), date(2098, 12, 31), date(2099, 1, 1), frozenset({2})
    assert way(hs, eve) == way(hs[::-1], eve) == ("h2", {"h1": "dated"}) and way(hs, day) == ("h1", {"h2": "day"}) and way(hs, each) == ("h1", {"h2": "until"})
    assert not rules.over(*hs) and not rules.over(*hs[::-1])
    a, b = lines(until, f"{EIGHT}（2098 年 6 月 1 日起不是了）")
    assert rules.over(a, b) and not rules.over(b, a)                                # 后写的把那几天都盖住了才换
    hs = lines(f"{EIGHT}（{NEW_YEAR}起不是了）", since)
    hs[0]["replaced_by"] = "h2"
    assert way(hs, eve) == ("h1", {"h2": "day"}) and way(hs, day) == ("h2", {"h1": "day"}) and way(hs, each) == ("h1", {"h2": "soon"})
    assert way(lines(WEEKENDS, until), date(2026, 12, 12)) == ("h1", {"h2": "narrower"})             # 说得更具体的还是在前


def test_not_to_be_contacted_comes_before_any_number():
    """「周末别主动找我」：那几天一条都不说，别的条数、后来说的例外都松不开它。「周末别找我」多半是说这个周末，不当一直这样。"""
    n = lambda day, *said: rules.daily(lines(*said), 3, date(2026, 12, day))              # noqa: E731    12 日是周六
    assert n(12, "周末别主动找我")[0] == n(12, "周末别主动找我", "每天最多找我 5 次")[0] == n(12, "以后别主动找我", "周末每天最多找我 2 次")[0] == 0 and n(9, "周末别主动找我")[0] == 3
    x, way = n(12, "以后别主动找我", "周末每天最多找我 2 次")
    assert (x, way.habit["id"], [(e["id"], why) for e, why in way.lost]) == (0, "h1", [("h2", "quiet")])
    assert rules.read("以后周末别找我") == rules.read("每个周末都别找我") == rules.read("周末别主动找我") and rules.read("周末别找我") is None
    assert rules.describe(rules.read("周末别主动找我")) == "以后周末不主动找你，也不响；你自己定的提醒照常"


def test_what_the_program_writes_reads_back_with_its_condition():
    """程序写的一句（say）读回来是同一样，条件一个不少。"""
    for rule in READ.values():
        if rule["kind"] in rules.CLOCKS or rule["kind"] == "lead" or rule.get("at"):
            assert rules.read(rules.say(rule)) == rule, rules.say(rule)
