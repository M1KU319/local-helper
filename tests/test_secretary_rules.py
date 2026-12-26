"""旧账的规则读取与禁令保护，以及结构化偏好进入规划快照后的执行行为。合成数据。"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from test_agent_kernel import accepted, commit, create, head, lh, plan

from local_helper.secretary import period, rules, standing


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


def filled(rule, **extra):
    """模拟填值协议。原文只用于核对原文引用。"""
    terms = {**standing.NONE, "kind": standing.BAN if rule["kind"] in ("hours", "daily") else standing.DO}
    on = rule.get("on", {})
    terms.update(days=on.get("days"), about=on.get("about"), except_about=on.get("but", {}).get("about"))
    return {"rule": {k: rule.get(k) for k in rules.NONE}, "terms": {**terms, **extra}}


@pytest.mark.parametrize("line,expected", READ.items())
def test_one_decision_keeps_time_and_scope(line, expected):
    item = filled(expected)
    terms, actual = standing.check(item, line)
    assert actual == expected and rules.known(actual) == expected
    assert standing.check(item, "⚓ " + line + " / test")[1] == actual
    if actual["kind"] in ("hours", "daily"):
        assert terms["kind"] == standing.BAN and terms["enforcement"] == "enforced"


@pytest.mark.parametrize("line", NOT_READ)
def test_no_rule_never_becomes_a_preference(line):
    assert standing.check({"rule": rules.NONE, "terms": standing.NONE}, line)[1] is None


def test_wrong_fields_do_not_make_a_rule():
    for answer in answers():
        got = rules.check(answer)
        if answer is None or answer == rules.NONE:
            assert got is None
            continue
        k = answer["kind"]
        fields = {key for key, value in answer.items() if value is not None} - {"kind"}
        if k in rules.CLOCKS:
            valid = fields == {"at"}
        elif k == "followup":
            valid = fields in ({"at"}, {"part"})
        elif k == "hours":
            valid = bool(fields) and fields <= {"start", "end"} and answer["start"] != (24 if answer["end"] == 0 else answer["end"])
        else:
            valid = fields == {"n"} and (0 <= answer["n"] <= 20 if k == "daily" else 1 <= answer["n"] <= 744)
        assert valid == bool(got), answer
        if got:
            assert rules.known(got) == got and rules.say(got)


def test_clock_format_is_normalized_without_changing_the_time():
    assert rules.check({**rules.NONE, "kind": "hours", "start": 20, "end": 0}) == hours(20, 24)
    assert rules.check({**rules.NONE, "kind": "time", "at": "8:00"}) == at("time", "08:00")


EIGHT = "没说几点的提醒都定在早上 8 点"


@pytest.mark.parametrize("bad", [
    {"kind": "cloud.health", "send": True}, {"kind": "hours", "start": True}, {"kind": "daily", "n": False},
    {"kind": "lead", "n": -1}, {"kind": "hours", "start": 8, "end": 8},
    {"kind": "followup", "part": []}, {"kind": "followup", "part": "evening", "at": "08:30"},
    at("time", "24:00"), at("time", "01:61"), at("time", "8:9"), {**at("time", "08:00"), "send": None},
    on(at("time", "08:00"), [1, 1]), on(at("time", "08:00"), [7]), on(at("time", "08:00"), [True]),
    on(hours(3, 10), about="临时"), {"kind": "daily", "n": 2, "on": {"but": {"days": [2]}}},
    None, [], "bad",
])
def test_invalid_ledger_rule_does_not_authorize_anything(bad):
    assert rules.known(bad) is None and rules.check(bad) is None


def test_missing_scope_is_never_silently_generalized():
    for field in ("on", "but"):
        with pytest.raises(ValueError, match="missing_scope"):
            standing.check(filled(at("time", "11:00"), **{field: "周末"}), "周末学习的提醒都定在上午 11 点")
    with pytest.raises(ValueError, match="invalid_quote"):
        standing.check(filled(at("time", "11:00"), about="朋友"), "周末学习的提醒都定在上午 11 点")


WEEKENDS, STUDY, MINE = "周末没说几点的提醒定在上午 11 点", "学习的提醒，没说几点的定在上午 10 点", "周末学习的提醒，没说几点的定在中午 12 点"


def lines(*said: str) -> list[dict]:
    """合成总账，结构化字段均由测试夹具指定。"""
    fixtures = {**READ, EIGHT: at("time", "08:00"), EIGHT.replace("8", "7"): at("time", "07:00"),
                "工作日没说几点的提醒定在早上 7 点": on(at("time", "07:00"), WORKDAY),
                WEEKENDS: on(at("time", "11:00"), WEEKEND), STUDY: on(at("time", "10:00"), about="学习"), MINE: on(at("time", "12:00"), WEEKEND, "学习"),
                "我上夜班的时候，没说几点的提醒都定在早上 10 点": on(at("time", "10:00"), about="我上夜班的时候"),
                "跟进的事晚上问我": {"kind": "followup", "part": "evening"},
                "周末别主动找我": on({"kind": "daily", "n": 0}, WEEKEND), "以后别主动找我": {"kind": "daily", "n": 0},
                "每天最多找我 3 次": {"kind": "daily", "n": 3}, "每天最多找我 5 次": {"kind": "daily", "n": 5},
                "周末每天最多找我 3 次": on({"kind": "daily", "n": 3}, WEEKEND),
                "周末每天最多找我 2 次": on({"kind": "daily", "n": 2}, WEEKEND), "九点以后别找我": {"kind": "hours", "end": 21},
                "晚上八点以后别找我": {"kind": "hours", "end": 20},
                "piano class 的提醒，没说几点的定在上午 11 点": on(at("time", "11:00"), about="piano class"),
                "Piano  Class 的提醒，没说几点的定在上午 10 点": on(at("time", "10:00"), about="Piano  Class")}
    return [{"id": f"h{n}", "line": x, "rule": fixtures[period.unmarked(x)]} for n, x in enumerate(said, 1)]


def preference(line, clock, **bounds):
    return dict(tool="remember", kind="habit", line=line, rule=at("time", clock),
                replaces=None, version=None, starts=bounds.get("starts"), ends=bounds.get("ends"))


def remembered(lh, *preferences):
    device = lh.client().device_id
    result = commit(lh, accepted(lh, device), plan(*preferences))
    turn = accepted(lh, device, "下一批")
    ids = {item["id"] for item in result.evidence["effects"]}
    visible = [m for m in turn[1].context["memory"] if m["id"] in ids]
    assert [m["rule"] for m in visible] == [p["rule"] for p in preferences]
    return turn, visible


def scheduled(lh, turn, *actions):
    result = commit(lh, turn, plan(*actions))
    assert result.code == "ok" and not result.evidence["question"]
    payloads = [head(lh, effect["id"])["payload"] for effect in result.evidence["effects"]]
    expected = [int(datetime.fromisoformat(a["schedule"]["at"]+"+08:00").timestamp()*1000) for a in actions]
    assert [p["due_ms"] for p in payloads] == expected
    return payloads


def test_model_sees_general_and_specific_preferences_together(lh):
    """平日、周末和具体事项的偏好都交给规划器。执行器原样保留它为各项选出的时刻。"""
    lines = [EIGHT, WEEKENDS, STUDY, MINE]
    turn, visible = remembered(lh, *(preference(x, t) for x, t in zip(lines, ["08:00", "11:00", "10:00", "12:00"])))
    assert [m["line"] for m in visible] == lines
    scheduled(lh, turn, create("一般事项", at="2040-06-01T08:00"), create("周末事项", at="2040-06-02T11:00"),
              create("学习", at="2040-06-01T10:00"), create("周末学习", at="2040-06-02T12:00"))


def test_conflicting_preferences_preserve_order_and_explicit_selection(lh):
    turn, entries = remembered(lh, preference(WEEKENDS, "11:00"), preference(STUDY, "10:00"))
    assert entries[0]["version"] < entries[1]["version"]
    scheduled(lh, turn, create("周六学习", at="2040-06-02T10:00"), create("周六另有约定", at="2040-06-02T13:35"))


def test_exclusion_stays_in_the_local_context(lh):
    out = f"{EIGHT}，出差的时候除外"
    turn, entries = remembered(lh, preference(out, "08:00"))
    assert entries[0]["line"] == out
    scheduled(lh, turn, create("出差", at="2040-06-01T09:05"), create("在家", at="2040-06-02T08:00"))


def test_weekend_and_mixed_day_series_keep_their_respective_times(lh):
    turn, _ = remembered(lh, preference(EIGHT, "08:00"), preference(WEEKENDS, "11:00"))
    weekend, mixed = scheduled(lh, turn, create("周末", at="2040-06-02T11:00", repeat="weekly:6,7"),
                               create("跨工作日", at="2040-06-01T08:00", repeat="weekly:5,6"))
    assert "BYDAY=SA,SU" in weekend["repeat"]["rule"]
    assert "BYDAY=FR,SA" in mixed["repeat"]["rule"]


def test_a_line_replaces_another_only_with_the_same_scope():
    r = {x: lines(x)[0] for x in (EIGHT, WEEKENDS, STUDY, MINE, "只在 8 到 22 点找我", "周末九点以后别找我", "九点以后别找我")}
    for new in (EIGHT, WEEKENDS, STUDY, MINE):
        assert [old for old in (EIGHT, WEEKENDS, STUDY, MINE) if rules.over({**r[new], "line": "⚙"}, r[old])] == [new]
    assert not rules.over(r["周末九点以后别找我"], r["九点以后别找我"]) and not rules.over(r["九点以后别找我"], r["只在 8 到 22 点找我"])
    assert rules.over(*lines("piano class 的提醒，没说几点的定在上午 11 点", "Piano  Class 的提醒，没说几点的定在上午 10 点"))      # 空格、大小写不算两样


NEW_YEAR = "2099 年 1 月 1 日"


@pytest.mark.parametrize("line, others, want", [
    ("没说几点的提醒都定在早上 7 点", [MINE], "周末学习的还照中午 12 点"), (MINE, [EIGHT], "别的还照早上 8 点"),
    (STUDY, [WEEKENDS], f"「{WEEKENDS}」还照旧，两条都管得到的照刚说的这条"), (EIGHT, [f"我上夜班的时候，{EIGHT.replace('8', '10')}"], "我上夜班的时候的还照上午 10 点"),
    ("工作日没说几点的提醒定在早上 7 点", [WEEKENDS], "周末的还照上午 11 点"), (EIGHT, ["跟进的事晚上问我"], ""), (EIGHT, [EIGHT.replace("8", "7")], ""),
    (f"{EIGHT}（{NEW_YEAR}起不是了）", [EIGHT.replace("8", "7")], "过了那天还照早上 7 点"), (EIGHT, [f"{EIGHT.replace('8', '7')}（{NEW_YEAR}起不是了）"], f"「{EIGHT.replace('8', '7')}（{NEW_YEAR}起不是了）」还照旧"),
    (f"{EIGHT}（2098 年 1 月 1 日起不是了）", [f"{WEEKENDS}（{NEW_YEAR}起）"], ""), ("周末别主动找我", ["每天最多找我 3 次"], "「每天最多找我 3 次」还在，两条都管得到的时候照严的"),
    ("每天最多找我 3 次", ["周末别主动找我"], "「周末别主动找我」还在，它说的那些日子还是一条都不主动说"), ("以后别主动找我", ["周末每天最多找我 3 次"], "「周末每天最多找我 3 次」还在，现在说的这条先算"),
    ("周末只在 10 点到 22 点找我", ["只在 8 到 22 点找我"], "「只在 8 到 22 点找我」还在，两条都管得到的时候照严的"), ("只在 8 到 22 点找我", ["周末九点以后别找我"], "「周末九点以后别找我」还在，两条都管得到的时候照严的"),
])
def test_a_new_line_says_what_stays_as_it_is(line, others, want):
    said, of = rules.beside(lines(line)[0], lines(*others))
    assert said == want and [e["line"] for e in of] == (others if want else [])


def test_a_day_of_its_own_in_the_hours_never_loosens_what_he_forbade():
    """交集与记录顺序无关，新增偏好不能自行放松已有禁令。"""
    def hours_on(day: int, *said: str) -> tuple[int, int]:
        d = date(2026, 12, 7 + day)                    # 12 月 7 日是周一
        return rules.window(lines(*said), (9, 21), d)[0]
    assert (hours_on(5, "周末只在 10 点到 22 点找我"), hours_on(2, "周末只在 10 点到 22 点找我")) == ((10, 22), (9, 21))
    assert hours_on(5, "周末只在 10 点到 22 点找我", "晚上八点以后别找我") == (10, 20)
    assert hours_on(5, "晚上八点以后别找我", "周末只在 10 点到 22 点找我") == (10, 20)
    assert hours_on(5, "只在 8 到 22 点找我", "周末九点以后别找我") == (8, 21) and hours_on(2, "只在 8 到 22 点找我", "周末九点以后别找我") == (8, 22)
    n = [rules.daily(lines("每天最多找我 3 次", "周末每天最多找我 1 次"), 5, date(2026, 12, d)) for d in (12, 9)]
    assert [(x, w.habit["id"]) for x, w in n] == [(1, "h2"), (3, "h1")]


def test_dated_preferences_keep_boundaries_and_scheduled_instants(lh):
    from local_helper.secretary import period
    turn, entries = remembered(lh, preference(EIGHT, "08:00"),
                               preference("过年前的安排", "10:00", ends="2099-01-01"),
                               preference("新年安排", "07:00", starts="2099-01-01"))
    assert [period.spans(e["line"]) for e in entries] == [
        (None, None), (None, date(2099, 1, 1)), (date(2099, 1, 1), None)]
    scheduled(lh, turn, create("前一天", at="2098-12-31T10:00"), create("当天", at="2099-01-01T07:00"),
              create("不跨用临时偏好", at="2098-12-31T08:00", repeat="daily"))
    # 已有账本中有期限的记录只能在完整覆盖原期限时替换。
    a, b = lines(f"{EIGHT}（{NEW_YEAR}起不是了）", f"{EIGHT}（2098 年 6 月 1 日起不是了）")
    assert rules.over(a, b) and not rules.over(b, a)


def test_not_to_be_contacted_comes_before_any_number():
    """「周末别主动找我」：那几天一条都不说，别的条数、后来说的例外都松不开它。「周末别找我」多半是说这个周末，不当一直这样。"""
    n = lambda day, *said: rules.daily(lines(*said), 3, date(2026, 12, day))              # noqa: E731    12 日是周六
    assert n(12, "周末别主动找我")[0] == n(12, "周末别主动找我", "每天最多找我 5 次")[0] == n(12, "以后别主动找我", "周末每天最多找我 2 次")[0] == 0 and n(9, "周末别主动找我")[0] == 3
    x, way = n(12, "以后别主动找我", "周末每天最多找我 2 次")
    assert (x, way.habit["id"], [(e["id"], why) for e, why in way.lost]) == (0, "h1", [("h2", "quiet")])
    assert rules.describe(lines("周末别主动找我")[0]["rule"]) == "以后周末不主动找你，也不响；你自己定的提醒照常"


def test_every_formatted_scope_retains_its_condition():
    for rule in READ.values():
        rendered = rules.say(rule)
        assert rules.known(rule) == rule
        if scope := rule.get("on"):
            assert rules.where(scope) in rendered
            if "but" in scope:
                assert rules.where(scope["but"]) + "除外" in rendered
