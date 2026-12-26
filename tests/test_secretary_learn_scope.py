"""学来的一句管多宽（secretary/learn.py 的 narrow、_settle，docs/秘书后台.md「它怎么学」）：他改成一样的几处 → 说得中它们的最窄的一句；反例、没动的、只是那一次的、
到哪天的、照习惯定的、推后的、表单里的一格。都走真的入口。话是编的。"""

from __future__ import annotations

import re
import threading
from datetime import date, datetime, timedelta

import pytest
from test_erase_memory import wipe
from test_secretary import CORRECT, LEARN, uid
from test_secretary_learn import asked_record, cancelled, corrs, head, learns, lh, looked, on, past, rang, sees, ten  # noqa: F401
from test_secretary_memory import heads
from test_secretary_proactive import inferred, proactive
from test_secretary_scope import GEN, at, keep, remind, timed

from local_helper import erase
from local_helper.secretary import corrections, decisions, learn, ledger, period, rules
from local_helper.secretary.client import follow

STUDY = "周末学习的提醒，没说几点的都定在上午 11 点"
JAPANESE = "复习日语的提醒，没说几点的都定在"


def move(lh, env, c, what: str, day: str, to: int) -> str:
    """说一条没说几点的提醒，在 App 里改到那天 to 点，没说原因。"""
    (rid,) = remind(lh, c, what, day)
    due = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
    c.reminder(rid, due_ms=ledger.ms(due.replace(hour=to, minute=0)))
    return rid


def told(lh, c, what: str, to: str, reason: str, conv: str | None = None) -> None:
    """在对话里把一条改到 to，说了原因。"""
    lh.local.correct = True
    lh.local.answers[CORRECT] = lambda p: {"changes": [{"what": None, "once": False, "target": re.search(rf"^(r\d+)：[^\n]*{what}", p, re.M)[1], "action": "retime", "when": to, "reason": reason}]}
    lh.cloud.answers.append(["好的。"])
    assert follow(c.send(conv or uid(), uid(), f"{what}改成{to}，{reason}"))["end"]["type"] == "done"
    lh.local.correct, lh.local.answers[CORRECT] = False, {"changes": []}


def follows(env, rid: str) -> set:
    """这条提醒彻底删的时候，跟着它删的（erase._followers）。"""
    with env.pool.connection() as conn, conn.cursor() as cur:
        return erase._followers(cur, {(erase.CHAT_SOURCE, "chat.reminder", rid)})


def card(env) -> dict:
    (x,) = learns(env)
    return x


# ───────────── 哪几天、哪一类事 ─────────────

def test_two_weekend_study_changes_make_one_narrow_habit(lh, env):  # noqa: F811
    """周六、周日的两条学习都改到 11 点：问的一句带着两样条件，写明别的照旧；答了「是」，周六的学习 11 点，周六洗车、周三学习、周三交电费还是 9 点。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    lh.beat(ten())
    assert learns(env) == [] and lh.local.asked(LEARN) == []                      # 第一次，没说原因：不问，也不问模型
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten(minutes=30))
    (m,) = proactive(env, "learn")
    assert m["text"] == ("你把周六的“复习日语”从 09:00 改到 11:00，又把周日的“复习统计”从 09:00 改到 11:00。"
                         f"以后都这样吗：{STUDY}（是：以后照这一句，别的事、平日的还照上午 9 点。只这一次：不记，以后照旧。想管得宽些、换个说法：改一下再记，自己写。）")
    assert len(lh.local.asked(LEARN)) == 1 and looked(env)[-1]["drafted"] == {"kind": "pattern", "about": "学习", "same": ["c1"], "until": None, "on": None, "but": None}
    got = c.learn(card(env)["learn_id"], answer="yes")
    assert got["effect"] == "记下了，以后周末学习的事，没说几点的提醒定在 11:00"
    assert heads(env)["h1"]["rule"] == {"kind": "time", "at": "11:00", "on": {"days": [5, 6], "about": "学习"}}
    yes, no = {"学习": "是"}, {"学习": "不是"}
    ids = [remind(lh, c, what, on(d), fit)[0] for what, d, fit in (("背单词", 5, yes), ("洗车", 5, no), ("练听力", 2, yes), ("交电费", 2, no))]
    assert [at(env, i) for i in ids] == ["11:00", "09:00", "09:00", "09:00"]
    assert STUDY in timed(c, ids[0])["why"] and timed(c, ids[1])["basis"] == "self"


@pytest.mark.parametrize("days, line, stays", [
    ((5, 5, 5), "周六没说几点的提醒都定在上午 11 点", "别的日子的还照上午 9 点"), ((5, 6, 5), "周末没说几点的提醒都定在上午 11 点", "平日的还照上午 9 点"),
    ((1, 3, 2), "工作日没说几点的提醒都定在上午 11 点", "周末的还照上午 9 点")])
def test_the_days_come_from_the_cases(lh, env, days, line, stays):  # noqa: F811
    """三件不一样的事、找不出是哪一类的：几处都落在的那几天，一定写进去。只有两件的时候不问：说不了那几天的事都这样。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for n, (what, d) in enumerate(zip(("洗车", "交电费", "寄包裹"), days)):
        assert learns(env) == []
        move(lh, env, c, what, on(d), 11)
        lh.beat(ten(minutes=20 * n))
    assert (card(env)["line"], card(env)["stays"]) == (line, stays)


def test_two_things_with_nothing_in_common_are_only_watched(lh, env):  # noqa: F811
    """平日一条、周末一条，也不是一类事：不问，更不写成不带条件的。第三条还是找不出一样的地方，才问不带条件的。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "洗车", on(5), 11)
    move(lh, env, c, "交电费", on(2), 11)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.NOTHING
    move(lh, env, c, "寄包裹", on(3), 11)
    lh.beat(ten(minutes=30))
    assert (card(env)["line"], card(env)["stays"], len(card(env)["of"])) == ("没说几点的提醒都定在上午 11 点", None, 3)


def test_the_same_kind_of_thing_on_any_day(lh, env):  # noqa: F811
    """平日、周末都有，是一类事：只带那一类。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(2), 11)
    lh.beat(ten())
    assert (card(env)["line"], card(env)["stays"]) == ("学习的提醒，没说几点的都定在上午 11 点", "别的事还照上午 9 点")


# ───────────── 反例、没动的 ─────────────

def test_a_change_to_something_else_inside_it_means_no_question(lh, env):  # noqa: F811
    """周末的学习两条改到 11 点、一条改到 8 点：不问。改到 8 点的是洗车（不在里面）：照问，洗车不受影响。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习历史", on(5), 8)
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.MIXED
    assert "d1：复习历史；" in lh.local.asked(LEARN)[-1] and "c1：复习日语；" in lh.local.asked(LEARN)[-1]


def test_a_change_to_something_else_outside_it_does_not_matter(lh, env):  # noqa: F811
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "洗车", on(5), 8)
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten())
    assert card(env)["line"] == STUDY


def test_on_working_days_a_counterexample_leaves_only_that_day(lh, env):  # noqa: F811
    """周三的两条改到 11 点，周四的一条改到 8 点：说不了「工作日」，说「周三」。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "洗车", on(2), 11)
    move(lh, env, c, "交电费", on(3), 8)
    move(lh, env, c, "寄包裹", on(2), 11)
    move(lh, env, c, "取快递", on(2), 11)
    lh.beat(ten())
    assert card(env)["line"] == "周三没说几点的提醒都定在上午 11 点"


def test_later_three_in_a_row_outweigh_an_older_one(lh, env):  # noqa: F811
    """早先改成过 8 点，后来一连三次都改成 11 点：真的变了，问。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习历史", on(5), 8)
    for what, d in (("复习日语", 5), ("复习统计", 6), ("复习地理", 6)):
        move(lh, env, c, what, on(d), 11)
    lh.beat(ten())
    assert card(env)["line"] == STUDY and len(card(env)["of"]) == 3


def untouched(env, what: str, day: int, weeks: int = 1) -> str:
    """一条没说几点、定在 9 点的提醒，几周以后的那个星期几响了，他没动。"""
    d = datetime.now().astimezone().replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while d.weekday() != day:
        d += timedelta(days=1)
    d += timedelta(weeks=weeks)
    rid = asked_record(env, what, d, d)
    with env.pool.connection() as conn:
        p = {**ledger.head(conn, "chat.reminder", rid)["payload"], "how": {"said": "那天", "rule": "只说了哪天：取上午 9 点"}}
        ledger.append(conn, env.ctx.blobs, "dev_secretary", [ledger.record("chat.reminder", rid, p, ledger.now_ms())], 1 << 20)
    env.project()
    return rid


def test_the_ones_he_left_alone_only_hold_it_back(lh, env):  # noqa: F811
    """里面没动的和改了的一样多：先不问；没动的是别的事、别的日子的，不拦。光有没动的，从来不问。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    a, b = untouched(env, "复习历史", 5), untouched(env, "复习地理", 6)
    lh.beat(ten(20))
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.QUIET and {a, b} <= {*looked(env)[-1]["shown"]}
    alone = re.findall(r"^k\d：(.*?)；.*；没动；（没说）$", lh.local.asked(LEARN)[-1], re.M)          # 照响的先后编号，今天星期几就谁在前
    assert sorted(alone) == ["复习历史", "复习地理"], alone


def test_the_ones_left_alone_outside_it_do_not_matter(lh, env):  # noqa: F811
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    for what, d in (("洗车", 5), ("倒垃圾", 6), ("复习历史", 2), ("复习地理", 3)):
        untouched(env, what, d)
    lh.beat(ten(20))
    assert card(env)["line"] == STUDY


# ───────────── 写不成的、只是那一次的、到哪天的 ─────────────

def test_a_kind_the_program_cannot_write_is_not_widened(lh, env):  # noqa: F811
    """模型说的那一类写不成程序读得准的条件：不问，留底里有它答的和为什么；不会丢下条件换成宽的。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("他想学的那些", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten())
    x = looked(env)[-1]
    assert learns(env) == [] and x["drafted"]["about"] == "他想学的那些" and (x["skipped"], x["line"], x["learn_id"]) == ("说的是哪一类，写不成程序读得准的一句", None, None)


@pytest.mark.parametrize("reason, about, line", [
    ("周末学习我想晚点开始", "学习", STUDY), ("我每天十点才到家", None, f"{JAPANESE}上午 11 点"), ("我十点才起床", None, f"周六{JAPANESE}上午 11 点"),
    ("出差的时候我想晚点", "出差的时候", "周六出差的时候，没说几点的提醒都定在上午 11 点"),
    # 条件、日子没认准的，模型没说出来的：不问
    ("出差的时候我想晚点", None, None), ("出差的时候学习我想晚点", "学习", None), ("除了周末我都想早点", None, None), ("周六要上课，周日才有空", None, None), ("学习除了英语都晚点", "学习", None), ("平日学习我想晚点", "学习", None),
    # 说的不是哪天都这样；说了几处日子、隔周的、从哪天起到哪天为止没认准的
    ("冬天天亮得晚", None, f"周六{JAPANESE}上午 11 点"), ("下午要去总部开会", None, f"周六{JAPANESE}上午 11 点"), ("隔周的周六要送孩子", None, None), ("到一月十号我周六都有课", None, None),
    ("每月第一个周六要开会", None, None), ("周六要接孩子，一月十号以后就不用了", None, None), ("这学期周六有课", None, None)])
def test_a_reason_keeps_its_conditions(lh, env, reason, about, line):  # noqa: F811
    """说了原因的，一次就问：他说的日子、情形都在那一句里；有一样没认准的，不问。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees(about)
    told(lh, c, "复习日语", "上午十一点", reason)
    lh.beat(ten())
    assert [x["line"] for x in learns(env)] == ([line] if line else []), looked(env)
    assert not line or f"说“{reason}”。以后都这样吗：" in proactive(env, "learn")[0]["text"]


@pytest.mark.parametrize("reason, kind, asked", [("那天我不在家", "once", 0), ("明天要早起", "once", 0), ("这回先这样", "once", 0), ("我先去一趟银行", "once", 1), ("我说的不是这个", "wrong", 1),
                                                 ])
def test_a_one_off_or_a_mistake_teaches_nothing(lh, env, reason, kind, asked):  # noqa: F811
    """只是那一次的、它弄错了的：不问，留底里记着是哪一种；后来再有一处改成一样的，也不拿它凑数。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees(kind=kind)
    told(lh, c, "复习日语", "上午十一点", reason)
    lh.beat(ten())
    assert learns(env) == [] and (looked(env)[-1]["kind"], looked(env)[-1]["correction_id"]) == (kind, corrs(env)[-1]["correction_id"])
    assert len(lh.local.asked(LEARN)) == asked
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "洗车", on(5), 11)
    lh.beat(ten(minutes=30))
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "第一次，没说原因"


@pytest.mark.parametrize("more, line", [({"on": "周末学习"}, STUDY), ({"on": "周末学习", "but": "学习"}, None), ({"on": "我值班"}, None), ({"on": "周末考完试的学习"}, None)])
def test_the_condition_the_model_read_has_to_be_in_the_line(lh, env, more, line):  # noqa: F811
    """模型认出的条件、例外（on、but，和记习惯的时候一样）写不进那一句的、不是他的字的：不问，不悄悄丢下。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees("学习", **more)
    told(lh, c, "复习日语", "上午十一点", "周末学习我值班起不来" if more["on"] == "我值班" else "周末学习我想晚点")
    lh.beat(ten())
    assert [x["line"] for x in learns(env)] == ([line] if line else []), looked(env)
    assert line or looked(env)[-1]["skipped"] == learn.UNSURE


def test_this_month_on_means_from_now_on(lh, env):  # noqa: F811
    """「这个月起我十点上班」是已经这样了，不是只到月底。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees()
    told(lh, c, "复习日语", "上午十一点", "这个月起我十点上班")
    lh.beat(ten())
    assert card(env)["line"] == f"周六{JAPANESE}上午 11 点"


BASE = date(2026, 12, 25)          # 周五


@pytest.mark.parametrize("reason, want", [
    ("我每天十点才到家", rules.Said(rules.ALL)), ("天天都要早起", rules.Said(rules.ALL)), ("冬天天亮得晚", rules.Said()), ("这几天天冷，起不来", rules.Said()), ("下午要去总部开会", rules.Said()), ("孩子每天七点起床", rules.Said()),
    ("这个月起我十点上班", rules.Said()), ("这周开始我上早班", rules.Said()), ("今年起我上晚班", rules.Said()), ("下个月起我十点上班", rules.Said(None, date(2027, 1, 1))), ("到一月十四号我都在布展", rules.Said(None, None, date(2027, 1, 15))),
    ("到周五我都在外面", rules.Said(None, None, date(2026, 12, 26))), ("我周三要接孩子", rules.Said(frozenset({2}))), ("周二和周四要上课", rules.Said(frozenset({1, 3}))), ("因为我周末学习", rules.Said(rules.WEEKEND)),
    *((x, rules.Said(unclear=True)) for x in ("周三要接孩子，一月十号以后就不用了", "一月十号起就不用早起了", "这周以后就不用了", "到一月十号我周三都有课", "一月份我周三有课", "隔周的周三要送孩子", "每月第一个周三要开会", "单数周的周三要上课",
                                              "下学期周三有课", "这学期周三有课", "周三和下周五有课", "孩子周三上课", "三天后要考试"))])
def test_the_days_in_a_reason(reason, want):
    assert rules.heard(reason, BASE) == want


def test_a_habit_until_a_day_he_said(lh, env):  # noqa: F811
    """他说了只到哪天：那一句写上到哪天，答了「是」到那天为止照它，那天以后照旧。只说了「考完以前」的，算不出是哪天，不问。"""
    c, last = lh.client(), datetime.now().astimezone() + timedelta(days=20)
    (rid,) = remind(lh, c, "交电费", on(2))
    lh.local.answers[LEARN] = sees()
    told(lh, c, "交电费", "上午十一点", f"到{last.month}月{last.day}号我都在布展")
    lh.beat(ten())
    end = last.date() + timedelta(days=1)
    line = f"工作日交电费的提醒，没说几点的都定在上午 11 点（{period.day_text(end)}起不是了）"
    assert card(env)["line"] == line and f"。那天以前都这样吗：{line}（是：以后照这一句，别的事、周末的还照上午 9 点。" in proactive(env, "learn")[0]["text"]
    c.learn(card(env)["learn_id"], answer="yes")
    later = end + timedelta(days=1)
    while later.weekday() > 4:
        later += timedelta(days=1)
    ids = [remind(lh, c, what, d, {"交电费": fit})[-1] for what, d, fit in (("去交电费", on(3), "是"), ("寄包裹", on(3), "不是"), ("交电费", f"{later.month}月{later.day}号", "是"))]
    assert [at(env, i) for i in ids] == ["11:00", "09:00", "09:00"]
    (rid,) = remind(lh, c, "买菜", on(1), {"交电费": "不是"})
    lh.local.answers[LEARN] = sees(until="考完以前")
    told(lh, c, "买菜", "上午八点", "考完以前先这样")
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == "说了只到什么时候，算不出是哪一天"


def test_undone_while_the_model_was_thinking(lh, env):  # noqa: F811
    """归纳的这一会儿他把改的撤销了：不问。问好了还没发的，发以前撤销了：也不发，也不再占着。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    conv = uid()
    told(lh, c, "复习日语", "上午十一点", "周末学习我想晚点开始", conv)
    cid = corrs(env)[-1]["correction_id"]

    def undo(prompt: str) -> dict:
        c.call("PATCH", f"/v1/corrections/{cid}", {"status": "undone"})
        return sees("学习")(prompt)
    lh.local.answers[LEARN] = undo
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "这一会儿他撤销了"
    lh.local.answers[LEARN] = sees("学习")
    told(lh, c, "复习日语", "上午十一点", "周末学习我想晚点开始", conv)
    now = ten(minutes=30)
    learn.consider(lh.app, now)
    assert card(env)["status"] == "pending"
    c.call("PATCH", f"/v1/corrections/{corrs(env)[-1]['correction_id']}", {"status": "undone"})
    lh.beat(now)
    assert card(env)["status"] == "dropped" and proactive(env, "learn") == [] and [i for i in c.sync("0")["items"] if i["type"] == "learn"] == []


def test_a_line_he_set_himself_is_not_traded_for_a_learned_one(lh, env):  # noqa: F811
    """改了以后他自己写了「周末……8 点」：以前改成 11 点的几处凑够了，也不问要不要换掉它。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "洗车", on(5), 11)
    move(lh, env, c, "买花", on(6), 11)
    move(lh, env, c, "寄包裹", on(6), 11)
    keep(lh, c, "周末没说几点的提醒定在早上 8 点")
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "一样的事，他定过别的"


# ───────────── 改了一次浇花：问多宽、答什么就只办什么 ─────────────

WATER, WIDER = "工作日给绿萝浇水的提醒，没说几点的都定在晚上 6 点半", "工作日没说几点的提醒都定在晚上 6 点半"


def watered(lh, env, c, day: int = 0, **answer) -> dict:  # noqa: F811
    """周三的「给绿萝浇水」改到六点半，说了原因、没说是哪一类事；心跳（day 天以后的）问了一次。返回那张卡片。"""
    remind(lh, c, "给绿萝浇水", on(2))
    lh.local.answers[LEARN] = sees(answer.get("about"), kind=answer.get("kind", "pattern"))
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家")
    lh.beat(ten(day))
    return card(env)


def hours(lh, env, c, *fits: str, week: int = 1) -> list[str]:  # noqa: F811
    """week 个星期以后再说四条没说几点的：周四给绿萝浇水、周四续借图书馆的书、周六给绿萝浇水、周六续借。各定在几点。fits：在用的、只管一类事的几条说的是哪一类。"""
    out, today = [], date.today()
    for d in (3, 5):
        day = today + timedelta(days=(d - today.weekday()) % 7 + 7 * week)
        for what in ("给绿萝浇水", "续借图书馆的书"):
            ids = remind(lh, c, what, f"{day.month}月{day.day}号", {f: "是" if "浇水" in what else "不是" for f in fits})
            out += [at(env, i) for i in ids if datetime.fromtimestamp(head(env, i)["due_ms"] / 1000).date() == day]
    return out


@pytest.mark.parametrize("answer", [{"about": None}, {"about": "浇水"}, {"about": "家务"}, {"about": None, "kind": "unsure"}, {"about": "家务", "kind": "unsure"}], ids=["没认出", "浇水", "家务", "看不出", "看不出，家务"])
def test_one_change_asks_about_that_one_thing(lh, env, answer):  # noqa: F811
    """改了一次：不管模型说它是哪一类、看不看得出以后是不是都这样，问的只是这一件事、那几天；三个答法各是什么都写着，不提更宽的一句。没答：以后照旧，什么都没记，不再问第二遍。"""
    c = lh.client()
    x = watered(lh, env, c, **answer)
    text = proactive(env, "learn")[0]["text"]
    assert (x["line"], x["over"]) == (WATER, []) and WIDER not in text and "家务" not in text
    assert text.endswith(f"。以后都这样吗：{WATER}（是：以后照这一句，别的事、周末的还照上午 9 点。只这一次：不记，以后照旧。想管得宽些、换个说法：改一下再记，自己写。）")
    assert hours(lh, env, c) == ["09:00"] * 4 and heads(env) == {}
    lh.beat(ten(minutes=30))
    lh.beat(ten(minutes=60))
    assert len(learns(env)) == 1 and len(proactive(env, "learn")) == 1


@pytest.mark.parametrize("typed", [None, "就这一次", "不用了"])
def test_only_this_time_keeps_the_default(lh, env, typed):  # noqa: F811
    """答只这一次（点的、打字的都一样）：什么都不记，说清楚以后照什么；以后再改一次一样的，也不再问。"""
    c = lh.client()
    x = watered(lh, env, c, -1 if typed else 0)       # 打字的那一句，时刻是真的现在：昨天问的
    if typed:
        lh.cloud.answers.append(["好的。"])
        assert follow(c.send(decisions.INBOX, uid(), typed))["end"]["type"] == "done"
    else:
        c.learn(x["learn_id"], answer="no")
    assert (card(env)["status"], card(env)["effect"]) == ("no", "只这一次，没记。以后还照上午 9 点，不再问这个")
    assert hours(lh, env, c) == ["09:00"] * 4 and heads(env) == {}
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家")
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1


def test_yes_moves_only_the_watering(lh, env):  # noqa: F811
    c = lh.client()
    c.learn(watered(lh, env, c, about="家务")["learn_id"], answer="yes")
    assert hours(lh, env, c, "给绿萝浇水") == ["18:30", "09:00", "09:00", "09:00"]


def test_the_wide_rule_he_writes_himself_holds_until_he_changes_it(lh, env):  # noqa: F811
    """他在「改一下再记」里自己写了管所有平日的一句：续借的书也照它，周末不照。再在「记住的事」里改钟点、旁边加一条窄的例外、去掉平常的那条：以后建的照新的，建好的不动。"""
    c = lh.client()
    got = c.learn(watered(lh, env, c)["learn_id"], answer="edit", line="工作日没说几点的提醒都定在晚上六点半")
    hid = got["habit_id"]
    assert hours(lh, env, c) == ["18:30", "18:30", "09:00", "09:00"]
    old = remind(lh, c, "寄包裹", on(3))[0]
    c.rewrite(hid, "工作日没说几点的提醒都定在晚上七点", got["line"])
    keep(lh, c)
    assert hours(lh, env, c, week=2) == ["19:00", "19:00", "09:00", "09:00"] and at(env, old) == "18:30"
    keep(lh, c, "工作日给绿萝浇水的提醒，没说几点的都定在下午 5 点")
    assert hours(lh, env, c, "给绿萝浇水", week=3) == ["17:00", "19:00", "09:00", "09:00"]
    c.rewrite(hid, None, "工作日没说几点的提醒都定在晚上七点")
    assert hours(lh, env, c, "给绿萝浇水", week=4) == ["17:00", "09:00", "09:00", "09:00"] and at(env, old) == "18:30"


@pytest.mark.parametrize("what,reason,about,line", [
    ("去复印店拿照片", "复印店上午不开门", None, "复印店的"), ("去复印店拿照片", "复印店上午不开门", "取东西", "复印店的"), ("给房东打电话", "上午不方便打电话", None, "打电话的"),
    ("给我妈打电话", "我妈早上都在睡觉", None, "给我妈打电话的"), ("去跑步", "我九点才起床", "运动", "去跑步的"), ("学线性代数", "学习我想晚点", "学习", "学习的"),
    ("学线性代数", "出差的时候我想晚点", "出差的时候", None), ("去复印店拿照片", "我和我妈约好去的", None, "去复印店拿照片的")])
def test_the_reason_says_how_wide(lh, env, what, reason, about, line):  # noqa: F811
    """原因里说到了这件事里的一样、说了是哪一类事、什么情形的，照他说的；只说了时候、只有「去」「我」这样的字一样的，还是这一件事。"""
    c = lh.client()
    remind(lh, c, what, on(2))
    lh.local.answers[LEARN] = sees(about)
    told(lh, c, what, "晚上六点半", reason)
    lh.beat(ten())
    assert card(env)["line"] == (f"工作日{line}提醒，没说几点的都定在晚上 6 点半" if line else "工作日出差的时候，没说几点的提醒都定在晚上 6 点半")


def test_two_unlike_things_ask_only_about_the_one_with_a_reason(lh, env):  # noqa: F811
    """两件不相干的事改成一样的：后一件说了原因，只问它；不说这几天的事都这样。两件里都写着的（浇水），问的是那几个字。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "给多肉浇水", on(1), 11)
    remind(lh, c, "寄包裹", on(3))
    told(lh, c, "寄包裹", "上午十一点", "我十点半才出门")
    lh.beat(ten())
    assert (card(env)["line"], len(card(env)["of"])) == ("工作日寄包裹的提醒，没说几点的都定在上午 11 点", 1)
    c.learn(card(env)["learn_id"], answer="no")
    move(lh, env, c, "给绿萝浇水", on(3), 11)
    lh.beat(ten(minutes=30))
    assert (learns(env)[-1]["line"], len(learns(env)[-1]["of"])) == ("工作日浇水的提醒，没说几点的都定在上午 11 点", 2)


def test_one_change_makes_no_exception_for_the_whole_kind(lh, env):  # noqa: F811
    """记着「学习的提醒……上午 11 点」，他只把一件「复习日语」改了、没说学习都这样：不写成学习的例外；说了的才写。"""
    c = lh.client()
    keep(lh, c, "学习的提醒，没说几点的都定在上午 11 点")
    for what, reason, want in (("复习日语", "周六我下午才有空", []), ("复习统计", "周六学习我想放在晚上", ["周六学习的提醒，没说几点的都定在晚上 6 点半"])):
        remind(lh, c, what, on(5), {"学习": "是"})
        lh.local.answers[LEARN] = sees("学习")
        told(lh, c, what, "晚上六点半", reason)
        lh.beat(ten(minutes=len(want) * 30))
        assert [x["line"] for x in learns(env)] == want, [x["skipped"] for x in looked(env)]


# ───────────── 照习惯定的 ─────────────

def test_correcting_a_habit_on_weekends_offers_an_exception(lh, env):  # noqa: F811
    """照平常那条定的，周末的学习改了两次：问要不要记一条例外，平常那条留着、写明还照它；答了「是」两条都在。"""
    c = lh.client()
    keep(lh, c, GEN)
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.FIRST and lh.local.asked(LEARN) == []
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten(minutes=30))
    x = card(env)
    assert (x["line"], x["stays"], x["about"], x["cites"]) == (STUDY, "别的还照早上 8 点", "rule:time", ["h1"])
    assert proactive(env, "learn")[0]["text"].startswith(f"照你的习惯「{GEN}」定的，你把周六的“复习日语”从 08:00 改到 11:00，又把")
    c.learn(x["learn_id"], answer="yes")
    assert {k: (e["line"], e["status"]) for k, e in heads(env).items()} == {"h1": (GEN, "active"), "h2": (STUDY, "active")}
    ids = [remind(lh, c, what, on(d), {"学习": f})[0] for what, d, f in (("背单词", 5, "是"), ("洗车", 5, "不是"), ("练听力", 2, "是"))]
    assert [at(env, i) for i in ids] == ["11:00", "08:00", "08:00"]


def test_the_habit_that_set_it_is_not_the_one_that_lost(lh, env):  # noqa: F811
    """两条都说到的，照窄的定：他改的是窄的那一条定的，和没照的那一条不相干。"""
    c = lh.client()
    keep(lh, c, GEN, "周末没说几点的提醒定在下午 3 点")
    for what, d in (("洗车", 5), ("买花", 6)):
        move(lh, env, c, what, on(d), 17 if d == 5 else 19)
    lh.beat(ten())
    assert (card(env)["about"], card(env)["line"]) == ("habit:h2", "周末没说几点的提醒定在下午 3 点")


@pytest.mark.parametrize("have, what, days, about, stays", [
    ((GEN, "周末没说几点的提醒定在上午 11 点"), ("洗车", "买花", "寄包裹"), (1, 2, 3), "跑腿", "周末的还照上午 11 点"), (("周末没说几点的提醒定在上午 11 点",), ("洗车", "买花", "寄包裹"), (1, 2, 3), None, "周末的还照上午 11 点"),
    ((STUDY,), ("复习日语", "复习统计"), (1, 2), "学习", "别的事、周末的还照上午 9 点；周末学习的还照上午 11 点")])
def test_the_card_says_what_the_other_days_really_follow(lh, env, have, what, days, about, stays):  # noqa: F811
    """别的几天照什么，照真管着那几天的一条说：周末有自己的一条的，不说周末还照默认。"""
    c = lh.client()
    keep(lh, c, *have)
    lh.local.answers[LEARN] = sees(about, "复习|车|花|包裹")
    for w, d in zip(what, days):
        move(lh, env, c, w, on(d), 7)
    lh.beat(ten())
    x = card(env)
    assert x["line"].startswith("工作日") and stays.split("；")[-1] in x["stays"], x["stays"]
    assert "周末的还照上午 9 点" not in x["stays"] or about


def widens(lh, env, c) -> dict:  # noqa: F811
    """记着「周末学习的……11 点」，平日的学习也改到 11 点两次：问的宽的一句，写明换掉那一条。"""
    keep(lh, c, STUDY)
    lh.local.answers[LEARN] = sees("学习", "复习")
    for what, d in (("复习日语", 1), ("复习统计", 3)):
        (rid,) = remind(lh, c, what, on(d), {"学习": "是"})
        c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 2 * 3_600_000)
    lh.beat(ten())
    return card(env)


@pytest.mark.parametrize("edit, status", [(None, "replaced"), ("周末学习的提醒，没说几点的都定在下午 2 点", "active")])
def test_a_yes_replaces_only_what_the_card_showed(lh, env, edit, status):  # noqa: F811
    """问的时候写明要换掉的那一条，后来他自己改过了：答「是」也不换它。"""
    c = lh.client()
    x = widens(lh, env, c)
    assert x["over"] == [{"id": "h1", "line": STUDY}]
    if edit:
        keep(lh, c)
        c.rewrite("h1", edit)
    c.learn(x["learn_id"], answer="yes")
    assert heads(env)["h1"]["status"] == status and heads(env)["h1"]["line"] == (edit or STUDY)


@pytest.mark.parametrize("how", ["no", "yes"])
def test_an_answer_about_a_line_he_rewrote_since_leaves_it(lh, env, how):  # noqa: F811
    """问“这条还照着办吗”以后他自己改过那一句：答的是以前那一句，现在这一句不去掉。"""
    c = lh.client()
    keep(lh, c, GEN)
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "洗车", on(6), 14)
    lh.beat(ten())
    x, new = card(env), "没说几点的提醒都定在早上 7 点"
    c.rewrite("h1", new)
    assert c.learn(x["learn_id"], answer=how)["effect"] == "那条习惯你后来改过了，没动它"
    assert {k: (e["line"], e["status"]) for k, e in heads(env).items()} == {"h1": (new, "active")}


def test_an_edit_that_ends_does_not_cost_the_lasting_one(lh, env):  # noqa: F811
    """他把那一句改成只到哪天的：换掉的一条都不换，那天以后还照以前的。"""
    c, last = lh.client(), datetime.now().astimezone() + timedelta(days=9)
    c.learn(widens(lh, env, c)["learn_id"], answer="edit", line=f"到{last.month}月{last.day}号为止，学习的提醒，没说几点的都定在上午 11 点")
    assert {k: e["status"] for k, e in heads(env).items()} == {"h1": "active", "h2": "active"}


def test_changed_to_different_hours_the_habit_itself_is_asked_about(lh, env):  # noqa: F811
    """照习惯定的改了两次，改到的钟点不一样：问那条习惯还照不照着办，不用模型。改一下再记成只管一部分的：原来那条还在。"""
    c = lh.client()
    keep(lh, c, GEN)
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "洗车", on(6), 14)
    lh.beat(ten())
    x = card(env)
    assert (x["about"], x["line"]) == ("habit:h1", GEN) and lh.local.asked(LEARN) == []
    got = c.learn(x["learn_id"], answer="edit", line="周末没说几点的提醒定在中午 12 点")
    assert got["effect"] == "记下了，以后周末没说几点的提醒定在 12:00；原来那条还在"
    assert {k: e["status"] for k, e in heads(env).items()} == {"h1": "active", "h2": "active"}


@pytest.mark.parametrize("line, left, effect", [
    ("没说几点的提醒定在上午 10 点", ["h2"], "记下了，以后没说几点的提醒定在 10:00"), ("没说几点的提醒都晚一点", ["h1", "h2"], "记下了，不过还没照着办，这句话我没读准，先照旧")])
def test_rewording_the_habit_replaces_it_only_when_it_is_read(lh, env, line, left, effect):  # noqa: F811
    c = lh.client()
    keep(lh, c, GEN)
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "洗车", on(6), 14)
    lh.beat(ten())
    got = c.learn(card(env)["learn_id"], answer="edit", line=line)
    assert got["effect"].startswith(effect) and [k for k, e in heads(env).items() if e["status"] == "active"] == left
    assert c.learn(card(env)["learn_id"], answer="edit", line=line) == got


def test_a_line_whose_days_are_over_is_not_noted(lh, env):  # noqa: F811
    """答的时候那段日子已经过了：不记，照实说；没发的不发了。问的那条习惯已经不在用了，他改了一句的：照他写的记。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for what, d in (("复习日语", 5), ("洗车", 6), ("寄包裹", 5)):
        move(lh, env, c, what, on(d), 11)
    lh.beat(ten())
    say = "周末没说几点的提醒定在中午 12 点（2026 年 12 月 1 日起不是了）"
    got = c.learn(card(env)["learn_id"], answer="edit", line=say)
    assert (got["effect"], got["line"], got["habit_id"]) == ("那段日子已经过了，没记", say, None) and heads(env) == {}
    assert c.learn(card(env)["learn_id"], answer="edit", line=say) == got
    with env.pool.connection() as conn:
        assert learn._stale(conn, {**card(env), "line": say}) and not learn._stale(conn, {**card(env), "line": STUDY})
    keep(lh, c, GEN)
    move(lh, env, c, "看牙", on(5), 11)
    move(lh, env, c, "买花", on(6), 14)
    lh.beat(ten(minutes=30))
    x = learns(env)[-1]
    c.rewrite(x["habit_id"], None, GEN)
    got = c.learn(x["learn_id"], answer="edit", line="周末没说几点的提醒定在中午 12 点")
    assert got["effect"] == "记下了，以后周末没说几点的提醒定在 12:00" and [e["line"] for e in heads(env).values() if e["status"] == "active"] == ["周末没说几点的提醒定在中午 12 点"]


def test_a_dated_line_typed_on_the_card(lh, env):  # noqa: F811
    """「改一下再记」打头写了只到哪天的：和在对话里说的一样，写成到那天为止；再答一样的原样返回。"""
    c, last = lh.client(), datetime.now().astimezone() + timedelta(days=20)
    lh.local.answers[LEARN] = sees()
    for what, d in (("复习日语", 5), ("洗车", 6), ("寄包裹", 5)):
        move(lh, env, c, what, on(d), 11)
    lh.beat(ten())
    say = f"到{last.month}月{last.day}号为止，周末没说几点的提醒定在中午 12 点"
    got = c.learn(card(env)["learn_id"], answer="edit", line=say)
    assert got["line"] == f"周末没说几点的提醒定在中午 12 点（{period.day_text(last.date() + timedelta(days=1))}起不是了）"
    assert c.learn(card(env)["learn_id"], answer="edit", line=say) == got and heads(env)["h1"]["rule"]["at"] == "12:00"


# ───────────── 说过的、放宽 ─────────────

def test_a_new_default_leaves_the_exception_alone(lh, env):  # noqa: F811
    """先有「周末学习的……」，后来三条不同的事、平日周末都改到 8 点：问不带条件的一句，写明例外还照它；答了「是」例外还在。"""
    c = lh.client()
    keep(lh, c, STUDY)
    lh.local.answers[LEARN] = sees()
    for what, d in (("洗车", 5), ("交电费", 2), ("寄包裹", 3)):
        (rid,) = remind(lh, c, what, on(d), {"学习": "不是"})
        due = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
        assert due.hour == 9
        c.reminder(rid, due_ms=ledger.ms(due.replace(hour=8)))
    lh.beat(ten())
    x = card(env)
    assert (x["line"], x["stays"]) == ("没说几点的提醒都定在早上 8 点", "周末学习的还照上午 11 点")
    c.learn(x["learn_id"], answer="yes")
    assert [e["status"] for e in heads(env).values()] == ["active", "active"]


def test_more_of_the_same_on_other_days_widens_it(lh, env):  # noqa: F811
    """平日的学习也有两条改到 11 点：问宽的一句，写明换掉哪一条；答了「是」只剩宽的。"""
    c = lh.client()
    x = widens(lh, env, c)
    assert (x["line"], x["over"], x["stays"]) == ("学习的提醒，没说几点的都定在上午 11 点", [{"id": "h1", "line": STUDY}], f"换掉「{STUDY}」；别的事还照上午 9 点")
    c.learn(x["learn_id"], answer="yes")
    hs = heads(env)
    assert (hs["h1"]["status"], hs["h1"]["replaced_by"], hs["h2"]["status"]) == ("replaced", "h2", "active")


def refuse(lh, env, c, day: tuple[int, int, int], when: datetime) -> None:  # noqa: F811
    for what, d in zip(("洗车", "交电费", "看牙"), day):
        move(lh, env, c, what, on(d), 11)
    lh.beat(when)
    c.learn(learns(env)[-1]["learn_id"], answer="no")


def test_no_to_a_narrow_one_also_covers_the_wider_ones(lh, env):  # noqa: F811
    """说过不要「周六的……」：同一句、「周末的……」都不再问；「工作日的……」不受影响。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    refuse(lh, env, c, (5, 5, 5), ten())
    move(lh, env, c, "寄包裹", on(5), 11)
    move(lh, env, c, "买花", on(6), 11)
    move(lh, env, c, "取快递", on(6), 11)
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == "他说过不是他的习惯"


def test_no_to_a_wide_one_does_not_cover_the_narrower_ones(lh, env):  # noqa: F811
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    refuse(lh, env, c, (5, 6, 5), ten())
    move(lh, env, c, "寄包裹", on(5), 11)
    move(lh, env, c, "买花", on(5), 11)
    move(lh, env, c, "取快递", on(5), 11)
    lh.beat(ten(minutes=30))
    assert [(x["line"], x["status"]) for x in learns(env)] == [("周末没说几点的提醒都定在上午 11 点", "no"), ("周六没说几点的提醒都定在上午 11 点", "asked")]


# ───────────── 推后的 ─────────────

@pytest.mark.weekly
def test_what_he_puts_off_every_weekend_makes_a_narrow_card(lh, env):  # noqa: F811
    """响了以后三条周末的复习都推到 11 点：和改时间的走同一处，问的一句带着那几天、那一类；问模型一次。那几条里哪一条提醒彻底删了，问的也跟着删。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    ids = [rang(lh, env, c, f"复习第 {i} 课", "11:00", day=n) for i, n in enumerate(past({5, 6}, 3))]
    lh.beat(ten())
    x = card(env)
    assert (x["line"], x["stays"], {*x["of"]}) == (STUDY, "别的事、平日的还照上午 9 点", {*ids})
    assert x["because"].startswith("没说几点的提醒我定在 09:00，响了以后你有 3 次往后推，都推到了上午 11 点前后：“复习第") and len(lh.local.asked(LEARN)) == 1
    lh.beat(ten(minutes=30))
    assert len(lh.local.asked(LEARN)) == 1
    assert any(i[1] == "chat.learn" for i in follows(env, ids[0]))


@pytest.mark.weekly
def test_put_off_ones_he_already_answered_about_do_not_speak_against_new_ones(lh, env):  # noqa: F811
    """答过「不是」的那几条推后，既不凑数，也不当反例：后来周六又推了三条，照样问窄的一句。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for i, n in enumerate(past({5, 6}, 3)):
        rang(lh, env, c, f"杂事 {i}", "11:00", day=n)
    lh.beat(ten())
    c.learn(card(env)["learn_id"], answer="no")
    with env.pool.connection() as conn:
        g, = [x for x in learn.pushed(conn, ten()) if x["about"] == "rule:time"]
        since = erase.ledger_top(conn)
    t = ledger.now_ms()
    new = [x._replace(id=uid(), at=t, days=frozenset({5}), line=f"学习 {i}") for i, x in enumerate(g["to"])]
    lh.local.answers[LEARN] = sees("学习", "学习")
    assert learn._put_off(lh.app, "next/rule:time", {**g, "to": [*g["to"], *new]}, ten(), since) == 1
    assert learns(env)[-1]["line"] == "周六学习的提醒，没说几点的都定在上午 11 点"


@pytest.mark.weekly
def test_put_off_while_the_model_is_down_is_looked_at_later(lh, env):  # noqa: F811
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    for i, n in enumerate(past({5, 6}, 3)):
        rang(lh, env, c, f"复习第 {i} 课", "11:00", day=n)
    lh.local.down = True
    lh.beat(ten())
    assert learns(env) == [] and looked(env) == []
    lh.local.down = False
    lh.beat(ten(minutes=30))
    assert card(env)["line"] == STUDY


@pytest.mark.weekly
def test_putting_off_what_a_habit_set_on_weekends_offers_an_exception(lh, env):  # noqa: F811
    c = lh.client()
    keep(lh, c, GEN)
    lh.local.answers[LEARN] = sees("学习", "复习")
    for i, n in enumerate(past({5, 6}, 3)):
        rang(lh, env, c, f"复习第 {i} 课", "11:00", day=n, how="只说了哪天：按你的习惯取 08:00", habit="h1", hour=8)
    lh.beat(ten())
    assert (card(env)["line"], card(env)["stays"]) == (STUDY, "别的还照早上 8 点") and card(env)["because"].startswith(f"照你的习惯「{GEN}」定的提醒，")


# ───────────── 表单里的一格 ─────────────

def refilled(lh, env, name: str, value: str, site: str = "visa.example", whose: str | None = None, said: str = "换一个", point: str = "fill", order: str | None = None) -> None:  # noqa: F811
    """办事时它填的一格，他说了一句，照他的话换了。order：他叫办这件事的时候说的（空的：没有这一条记录）。"""
    order = (f"帮我{whose}填申请表" if whose else "帮我填申请表") if order is None else order
    t, eid = ledger.now_ms(), f"2026-12-2{len(corrs(env))}-101010"
    d = decisions.record(point, f"「{name}」填了「学生」", "self", "我猜的", by="model", conversation_id=None, errand={"id": eid, "step": f"{eid}/3"}, detail={"value": "学生", "exact": False}, t_ms=t)
    k = corrections.of_errand({"ext_id": d["ext_id"], "payload": d["payload"]}, {"group": None, "on": name, "site": site, "value": value, "cites": [{"line": said}], **({"whose": whose} if whose else {})},
                              {"id": eid, "step": f"{eid}/5"}, t)
    lh.app.write([d, k], since=None)
    if order:
        env.w.upload([{"source": "mac:errand", "kind": "errand.said", "ext_id": f"{eid}/s1", "t_event_ms": t, "payload": {"errand": eid, "said": order}}])


@pytest.mark.parametrize("orders, whose, line", [
    (("帮我妈填养老金的申请表", "再帮我妈填一次养老金的申请表"), None, None), (("帮我填签证申请表", "帮我妈填养老金的申请表"), None, None), (("填一下签证申请表", "帮我填签证申请表"), None, "在 visa.example 办事时「职业」填「退休」"),
    (("帮我妈填养老金的申请表", "给妈妈填申请表"), "妈妈", "在 visa.example 给妈妈办事时「职业」填「退休」"), (("帮我填签证申请表", "帮我妈填养老金的申请表"), "妈妈", None), (("帮我给我妈填申请表",) * 2, "妈妈", "在 visa.example 给妈妈办事时「职业」填「退休」"), (("帮我和我妈填申请表",) * 2, None, None),
    (("", ""), None, None)])
def test_whose_form_it_was_comes_from_the_order(lh, env, orders, whose, line):  # noqa: F811
    """给谁办的，照他叫办那件事的话看：说到了别人、模型又没记下是谁的，一处也不算；记下了是谁的，他说的也要是那个人。看不到他怎么说的，不算。"""
    for x in orders:
        refilled(lh, env, "职业", "退休", whose=whose, said="职业填退休", order=x)
    lh.beat(ten())
    assert [x["line"] for x in learns(env)] == ([line] if line else []), looked(env)


def test_a_box_belongs_to_one_site_and_one_person(lh, env):  # noqa: F811
    """同一格要同一个网站、同一个人才算一样的；那一句两样都写明，妈妈表上的「退休」不会变成他自己的。"""
    c = lh.client()
    refilled(lh, env, "职业", "退休", whose="妈妈")
    refilled(lh, env, "职业", "退休")
    refilled(lh, env, "职业", "退休", site="bank.example")
    lh.beat(ten())
    assert learns(env) == [] and lh.local.asked(LEARN) == []
    refilled(lh, env, "职业", "退休", whose="妈妈")
    lh.beat(ten(minutes=30))
    assert card(env)["line"] == "在 visa.example 给妈妈办事时「职业」填「退休」"
    c.learn(card(env)["learn_id"], answer="yes")
    refilled(lh, env, "职业", "退休")
    lh.beat(ten(minutes=60))
    assert [x["line"] for x in learns(env)][1:] == ["在 visa.example 办事时「职业」填「退休」"]


@pytest.mark.parametrize("more, why", [({"said": "我妈退休了"}, "没认准是给谁办的"), ({"whose": "别人"}, "没认准是给谁办的"), ({"point": "act"}, "同意、签名只认他自己点的"),
                                       ({"value": "4242 4242 4242 4242"}, "像是卡号，不记")])
def test_boxes_that_never_become_a_habit(lh, env, more, why):  # noqa: F811
    for _ in range(2):
        refilled(lh, env, **{"name": "职业", "value": "退休", **more})
    lh.beat(ten())
    assert learns(env) == [] and [x["skipped"] for x in looked(env)] == [why] * 2


def test_the_same_box_changed_to_two_values_is_not_asked(lh, env):  # noqa: F811
    for v in ("会计", "老师", "会计"):
        refilled(lh, env, "职业", v)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.MIXED


# ───────────── 取消的 ─────────────

def test_a_cancelled_follow_up_is_about_one_kind_of_thing(lh, env):  # noqa: F811
    """取消跟进归纳出来的一句由程序写；说了只到哪天的，写上到哪天。他没说是哪一类事的，只问这一件，从来不写成什么都不跟进。"""
    c, last = lh.client(), datetime.now().astimezone() + timedelta(days=20)
    lh.local.answers[LEARN] = sees()
    cancelled(lh, c, uid(), "周报写完了吗", "我自己记着呢")
    lh.beat(ten())
    assert (card(env)["line"], card(env)["stays"]) == ("「周报写完了吗」的事不用跟进", "别的事照旧")
    assert c.learn(card(env)["learn_id"], answer="no")["effect"] == "只这一次，没记。以后照旧，不再问这个"
    lh.local.answers[LEARN] = sees("工作")
    cancelled(lh, c, uid(), "合同寄了吗", f"到{last.month}月{last.day}号工作的事不用跟进")
    lh.beat(ten(minutes=30))
    x = learns(env)[-1]
    assert (x["line"], x["stays"]) == (f"工作的事不用跟进（{period.day_text(last.date() + timedelta(days=1))}起不是了）", "别的事照旧")
    lh.local.answers[LEARN] = sees()
    c.learn(x["learn_id"], answer="yes")
    cancelled(lh, c, uid(), "灯修好了吗", "以后别回头问我了")
    lh.beat(ten(minutes=60))
    assert learns(env)[-1]["line"] == "「灯修好了吗」的事不用跟进"
    c.learn(learns(env)[-1]["learn_id"], answer="no")
    cancelled(lh, c, uid(), "体检约了吗", "这种事以后别问我了")          # 说的是哪一种，它没写出来：不写成什么都不跟进
    lh.beat(ten(minutes=90))
    assert learns(env)[-1]["line"] == "「体检约了吗」的事不用跟进"


def test_follow_ups_he_let_stand_hold_it_back(lh, env):  # noqa: F811
    """工作上的跟进取消了两条，另两条照问了他、他没取消：先不问。"""
    c, t = lh.client(), ten(20)
    lh.local.answers[LEARN] = sees("工作", "周报|合同|报价|排期")
    for what in ("周报写完了吗", "合同寄了吗"):
        cancelled(lh, c, uid(), what, None)
    for what in ("报价回了吗", "排期定了吗"):
        rid = inferred(env, what, t - timedelta(days=5))
        with env.pool.connection() as conn:              # 到点问过他了
            ledger.append(conn, env.ctx.blobs, "dev_secretary", [ledger.record("chat.reminder", rid, {**ledger.head(conn, "chat.reminder", rid)["payload"], "fired_ms": ledger.ms(t - timedelta(days=5))}, ledger.now_ms())], 1 << 20)
    env.project()
    lh.beat(t)
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.QUIET and len(looked(env)[-1]["shown"]) == 3


# ───────────── 删、两件事一起 ─────────────

def test_erasing_the_habit_takes_the_question_that_quoted_it(lh, env):  # noqa: F811
    """例外那一问里引着平常的那条：彻底删了平常那条，那一问、那条消息都不在了；答了记下的例外还在。"""
    c = lh.client()
    keep(lh, c, GEN)
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    lh.beat(ten())
    c.learn(card(env)["learn_id"], answer="yes")
    wipe(lh, memory="h1")
    assert learns(env) == [] and proactive(env, "learn") == [] and heads(env)["h2"]["status"] == "active"
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE %s", f"%{GEN}%") == 0


def test_erasing_a_reminder_takes_what_was_learned_from_seeing_it(lh, env):  # noqa: F811
    """给模型看过的一条没动的提醒彻底删了：看它的那条留底跟着删。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", on(5), 11)
    move(lh, env, c, "复习统计", on(6), 11)
    rid = untouched(env, "复习历史", 5)
    lh.beat(ten(20))
    assert [rid in x["shown"] for x in looked(env)] == [False, True]
    got = follows(env, rid)
    assert any(i[1] == "audit.learn" for i in got) and all(i[1] != "chat.learn" for i in got)


def test_erasing_what_it_was_shown_keeps_the_mark_that_it_was_a_one_off(lh, env):  # noqa: F811
    """看那一处的时候给模型看过的一条彻底删了：他说只是那一次的，记号还在，以后不拿那一处凑数。模型写的字不留。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "买花", on(6), 15)                                          # 看复习日语那一处时，给模型看过它
    lh.beat(ten())
    rid = corrs(env)[-1]["target"]["id"]
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees(kind="once")
    told(lh, c, "复习日语", "上午十一点", "有点事")
    lh.beat(ten(minutes=10))
    (mark,) = [x for x in looked(env) if x["kind"] == "once"]
    assert mark["shown"], mark
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=head(env, rid)["conversation_id"]), by="测试", screenpipe=None)
    (left,) = [x for x in looked(env) if x["kind"] == "once"]
    assert left["correction_id"] == mark["correction_id"] and left["shown"] == [] and left["drafted"] is None
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "洗车", on(5), 11)
    lh.beat(ten(minutes=30))
    assert learns(env) == []


def test_two_changes_at_the_same_moment_make_one_question(lh, env):  # noqa: F811
    """两个对话里同时改的两条，说的是一样的原因：一次心跳只问一次。"""
    c = lh.client()
    for what, d in (("复习日语", 5), ("复习统计", 6)):
        remind(lh, c, what, on(d))
    lh.local.answers[LEARN] = sees("学习", "复习")
    ids = {r["text"]: r["reminder_id"] for r in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.reminder'")}
    ts = [threading.Thread(target=c.reminder, args=(i,), kwargs={"due_ms": head(env, i)["due_ms"] + 2 * 3_600_000}) for i in ids.values()]
    [t.start() for t in ts]
    [t.join() for t in ts]
    lh.beat(ten())
    assert card(env)["line"] == STUDY and len(card(env)["of"]) == 2 and len(looked(env)) == 2


def test_whatever_the_program_writes_is_read_back_the_same():
    for kind, amount in (("time", "11:00"), ("morning", "10:00"), ("afternoon", "16:30"), ("evening", "21:00"), ("followup", "20:00"), ("lead", 48)):
        for days in (rules.ALL, {5}, {6}, rules.WEEKEND, rules.WORKDAYS, {2}, {0, 1, 2, 3, 4, 5}):
            for about in (None, "学习", "交费", "工作上", "出差的时候", "Study Group", "交费、还款"):
                rule = {"kind": kind, **({"n": amount} if kind == "lead" else {"at": amount}), **({"on": o} if (o := rules.scope(frozenset(days), about)) else {})}
                assert rules.same(rules.read(rules.say(rule)), rule), rules.say(rule)
