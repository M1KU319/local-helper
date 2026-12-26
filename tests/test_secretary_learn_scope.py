"""学来的一句管多宽（secretary/learn.py 的 offered、sentence，docs/秘书后台.md「它怎么学」）：只提他做过的——同一件事、改成一模一样的那几天；两件以上、模型说是一类的，那一类、那几天。
差几分钟不算一样，改成别的写在卡片上，先改哪一处都一样，换了给人看的字也一样；说过的原因、答过的「不是」、照习惯定的、推后的、表单里的一格。提得宽不宽，和照他选的办没办到，分开考。都走真的入口。话是编的。"""

from __future__ import annotations

import re
import threading
from datetime import date, datetime, timedelta
from itertools import permutations

import pytest
from test_erase_memory import wipe
from test_secretary import CORRECT, LEARN, uid
from test_secretary_learn import cancelled, corrs, head, learns, lh, looked, on, past, rang, sees, ten  # noqa: F401
from test_secretary_memory import habit, heads
from test_secretary_proactive import proactive
from test_secretary_remembered import REMEMBER
from test_secretary_scope import GEN, at, keep, remind, timed

from local_helper import erase
from local_helper.secretary import consent, corrections, decisions, learn, ledger, period, rules
from local_helper.secretary.client import follow

STUDY = "周末学习的提醒，没说几点的都定在上午 11 点"
JAPANESE = "复习日语的提醒，没说几点的都定在"


def move(lh, env, c, what: str, d: int, to: int | str, fits: dict | None = None) -> str:
    """说一条没说几点的提醒，落在下一个星期 d（0 是周一），在 App 里改到那天的 to，没说原因。fits：本机模型说它是不是在用的哪一类。"""
    rid = max(remind(lh, c, what, on(d), fits), key=lambda i: head(env, i)["created_ms"])
    due = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
    assert due.weekday() == d
    h, m = map(int, f"{to}:0".split(":")[:2])
    c.reminder(rid, due_ms=ledger.ms(due.replace(hour=h, minute=m)))
    return rid


def told(lh, c, what: str, to: str, reason: str, conv: str | None = None, day: str = "", more: str = "") -> None:
    """在对话里把一条（day：星期几的）改到 to，说了原因。more：后面接着说的。"""
    lh.local.correct = True
    lh.local.answers[CORRECT] = lambda p: {"changes": [{"what": None, "once": False, "target": re.search(rf"^(r\d+)：(?=[^\n]*{day})[^\n]*{what}", p, re.M)[1], "action": "retime", "when": to, "reason": reason}]}
    lh.cloud.answers.append(["好的。"])
    assert follow(c.send(conv or uid(), uid(), f"{day and day + '的'}{what}改成{to}，{reason}{more}"))["end"]["type"] == "done"
    lh.local.correct, lh.local.answers[CORRECT] = False, {"changes": []}


def follows(env, rid: str) -> set:
    """这条提醒彻底删的时候，跟着它删的（erase._followers）。"""
    with env.pool.connection() as conn, conn.cursor() as cur:
        return erase._followers(cur, {(erase.CHAT_SOURCE, "chat.reminder", rid)})


def card(env) -> dict:
    (x,) = learns(env)
    return x


MORE = "想换个范围或说法：改一下再记，自己写。）"


def watering(days: str, at_: str = "晚上 6 点半") -> str:
    return f"{days}给绿萝浇水的提醒，没说几点的都定在{at_}"


# ───────────── 提多宽：只有他做过的 ─────────────

def test_two_things_of_one_kind_make_one_line_about_that_kind(lh, env):  # noqa: F811
    """周六、周日两件不一样的学习都改到 11 点，模型说是一类：问的一句只管那一类、那两天，写明是哪两件、那一类的都算、别的照旧；答了「是」，周六的学习 11 点，周六洗车、周三学习、周三交电费还是 9 点。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", 5, 11)
    lh.beat(ten())
    assert learns(env) == [] and lh.local.asked(LEARN) == []                      # 第一次，没说原因：不问，也不问模型
    move(lh, env, c, "复习统计", 6, 11)
    lh.beat(ten(minutes=30))
    (m,) = proactive(env, "learn")
    assert m["text"] == ("你把周六的“复习日语”从 09:00 改到 11:00，又把周日的“复习统计”从 09:00 改到 11:00。"
                         f"以后都这样吗：{STUDY}（是：以后照这一句，不只是「复习日语」、「复习统计」，凡是「学习」的事都算；别的事、平日的还照上午 9 点。只这一次：不记，以后照旧。{MORE}")
    assert (card(env)["covers"], card(env)["matters"]) == ("学习", ["复习日语", "复习统计"])
    assert len(lh.local.asked(LEARN)) == 1 and looked(env)[-1]["drafted"] == {"kind": "pattern", "about": "学习", "same": ["c1"], "until": None, "on": None, "but": None}
    got = c.learn(card(env)["learn_id"], answer="yes")
    assert got["effect"] == "记下了，以后周末学习的事，没说几点的提醒定在 11:00"
    assert heads(env)["h1"]["rule"] == {"kind": "time", "at": "11:00", "on": {"days": [5, 6], "about": "学习"}}
    yes, no = {"学习": "是"}, {"学习": "不是"}
    ids = [remind(lh, c, what, on(d), fit)[0] for what, d, fit in (("背单词", 5, yes), ("洗车", 5, no), ("练听力", 2, yes), ("交电费", 2, no))]
    assert [at(env, i) for i in ids] == ["11:00", "09:00", "09:00", "09:00"]
    assert STUDY in timed(c, ids[0])["why"] and timed(c, ids[1])["basis"] == "self"


@pytest.mark.parametrize("days, said", [((5, 5), "周六"), ((1, 3), "周二、周四"), ((0, 1, 2), "周一到周三"), ((2, 3, 4), "周三到周五"), ((4, 6, 0), "周一、周五、周日"), ((5, 6), "周末"), ((0, 1, 2, 3, 4), "工作日")])
def test_only_the_days_he_changed_it_on(lh, env, days, said):  # noqa: F811
    """同一件事改成一模一样的：只说他改过的那几天，没改过的一天都不带上——周三到周五不是工作日，跨着周末的也是一天一天说。几天都改过了的，才是那几天。不用问模型。"""
    c = lh.client()
    for n, d in enumerate(days):
        move(lh, env, c, "给绿萝浇水", d, "18:30")
        if n == 0:
            lh.beat(ten())
            assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.FIRST
    lh.beat(ten(minutes=30))
    assert (card(env)["line"], card(env)["covers"], len(card(env)["of"])) == (watering(said), None, len(days)) and lh.local.asked(LEARN) == []


def test_things_of_no_one_kind_are_never_put_together(lh, env):  # noqa: F811
    """三件不一样的事都改到 11 点，模型说不出是哪一类：不问，不写成那几天的事都这样；说得出的那一类写不成条件的，也不问。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for n, (what, d) in enumerate((("洗车", 5), ("交电费", 2), ("寄包裹", 3))):
        move(lh, env, c, what, d, 11)
        lh.beat(ten(minutes=20 * n))
    lh.local.answers[LEARN] = sees("他想做的那些", "车|费|包裹")
    move(lh, env, c, "买花", 4, 11)
    lh.beat(ten(minutes=90))
    assert learns(env) == [] and [x["skipped"] for x in looked(env)] == [learn.FIRST] + [learn.APART] * 3 and looked(env)[-1]["drafted"]["about"] == "他想做的那些"


def test_one_thing_is_never_called_a_kind(lh, env):  # noqa: F811
    """只改过一件事的，模型说它是哪一类、别的几处哪些也是那一类（改成别的）都一样：问的只是这一件。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("家务", ".")
    move(lh, env, c, "倒垃圾", 1, 20)
    move(lh, env, c, "给绿萝浇水", 2, "18:30")
    remind(lh, c, "给绿萝浇水", on(3))
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家", day="星期四")
    lh.beat(ten())
    assert (card(env)["line"], card(env)["covers"], card(env)["matters"]) == (watering("周三、周四"), None, ["给绿萝浇水"])


# ───────────── 一样就是一模一样；改成过别的，写在卡片上 ─────────────

CLOSE = "你把周五的“给绿萝浇水”从 09:00 改到 18:00。另外几次不一样：你把周三的“给绿萝浇水”从 09:00 改到 18:30，又把周四的“给绿萝浇水”从 09:00 改到 17:30。"


@pytest.mark.parametrize("before", permutations([("给绿萝浇水", 2, "18:30"), ("给绿萝浇水", 3, "17:30"), ("寄包裹", 1, "18:00")]), ids=["".join(map(str, x)) for x in permutations("012")])
def test_near_is_not_equal_and_the_order_does_not_matter(lh, env, before):  # noqa: F811
    """差半个钟头也是另一样：只提眼下这一处改成的、它的那一天，别的几次哪天、改成几点写在卡片上，照提醒的日子排。以前的几处先改哪一处，问的一字不差。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    for what, d, to in before:
        move(lh, env, c, what, d, to)
    move(lh, env, c, "给绿萝浇水", 4, "18:00")
    lh.beat(ten())
    x = [y for y in learns(env)][0]
    monday_first = sorted((2, 3), key=lambda d: (d - datetime.now().weekday() - 1) % 7)
    want = CLOSE if monday_first == [2, 3] else CLOSE.replace("周三", "周?").replace("周四", "周三").replace("周?", "周四").replace("18:30", "17:?").replace("17:30", "18:30").replace("17:?", "17:30")
    assert (x["line"], x["because"], x["covers"], len(x["of"])) == (watering("周五", "晚上 6 点"), want, None, 3), looked(env)


def test_the_order_does_not_matter_for_a_kind_either(lh, env):  # noqa: F811
    """一类里有一件改成了别的：照样问，那一件哪天、改成几点写在卡片上，它的那天不算进来；不是那一类的不写。照记录直接算，以前几处的每一种先后都是同一句、同一张卡片。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    for what, d, to in (("复习历史", 3, 8), ("洗车", 5, 8), ("复习日语", 5, 11), ("复习统计", 6, 11)):
        move(lh, env, c, what, d, to)
    lh.beat(ten())
    x = card(env)
    assert x["line"] == STUDY and x["because"].endswith("另外几次不一样：你把周四的“复习历史”从 09:00 改到 08:00。") and "洗车" not in x["because"]
    assert "d1：" in lh.local.asked(LEARN)[-1] and (x["matters"], len(x["of"])) == (["复习日语", "复习统计"], 3)
    with env.pool.connection() as conn:
        cases = [learn._case(conn, k) for k in corrs(env)]
    ans, said = {"about": "学习", "same": ["c1", "d1", "d2"]}, set()
    for before in permutations(cases[:3]):
        before = learn.ranked(before)
        o = learn.offered(cases[3], before, {**ans, "same": [i for i, y in learn.listed(cases[3], before).items() if "复习" in y.line]})
        said.add((learn.sentence(o)[0], learn.because(o.cases, o.others, o.apart)))
    assert said == {(STUDY, x["because"])}


def test_he_changed_his_mind_since(lh, env):  # noqa: F811
    """同一件事一连改过两次 8 点、又改成 11 点：不照次数，提的是眼下的 11 点，以前的写着。"""
    c = lh.client()
    for d, to in ((1, 8), (2, 8), (3, 11)):
        move(lh, env, c, "给绿萝浇水", d, to)
    lh.beat(ten())
    assert card(env)["line"] == watering("周四", "上午 11 点") and card(env)["because"].count("改到 08:00") == 2


# ───────────── 给人看的字换了，学的不变 ─────────────

def reworded(env) -> None:
    """提醒上写的、决定里写的理由，都换成别的说法：给人看的字。"""
    with env.pool.connection() as conn:
        conn.execute("ALTER TABLE records DISABLE TRIGGER USER")
        conn.execute("UPDATE records SET payload = jsonb_set(payload, '{how,rule}', '\"换了一种说法\"') WHERE kind = 'chat.reminder' AND payload->'how' ? 'rule'")
        conn.execute("UPDATE records SET payload = payload || '{\"why\": \"换了一种说法\", \"chose\": \"换了一种说法\"}' WHERE kind = 'chat.decision'")
        conn.execute("ALTER TABLE records ENABLE TRIGGER USER")


@pytest.mark.parametrize("words", [False, True])
def test_what_it_learns_does_not_hang_on_the_words_shown(lh, env, words):  # noqa: F811
    """没说几点的、只说了下午的、照习惯定的、截止的：把写给他看的理由全换成别的说法，问的几句一字不差。"""
    c = lh.client()
    keep(lh, c, "只说了晚上的提醒定在晚上 9 点")
    move(lh, env, c, "给绿萝浇水", 2, "18:30")
    move(lh, env, c, "给绿萝浇水", 3, "18:30")
    for d in (1, 2):
        (*_, rid) = remind(lh, c, "取快递", f"{on(d)}下午")
        c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 3_600_000)
        (*_, rid) = remind(lh, c, "给奶奶送药", f"{on(d)}晚上")
        c.reminder(rid, due_ms=head(env, rid)["due_ms"] - 3_600_000)
        (*_, rid) = remind(lh, c, "交房租", on(d), deadline=True)
        c.reminder(rid, due_ms=head(env, rid)["due_ms"] - 86_400_000)
    if words:
        reworded(env)
    lh.beat(ten())
    assert sorted(x["line"] for x in learns(env)) == sorted([watering("周三、周四"), "周二、周三取快递的提醒，只说了下午的都定在下午 4 点", "周二、周三给奶奶送药的提醒，只说了晚上的都定在晚上 8 点",
                                                            "周二、周三交房租的，有截止的事提前 2 天提醒"]), [x["skipped"] for x in looked(env)]


# ───────────── 他说的原因：只由模型读，照原话写在卡片上 ─────────────

@pytest.mark.parametrize("reason, about, more", [
    ("我六点才到家", None, {}), ("我六点才到家", "家务", {}), ("白天我都在上班", "上班的时候", {}), ("我也说不好", None, {"kind": "unsure"}), ("学习我想放晚上", "学习", {}), ("家里的事我都想放晚上", "家务", {})])
def test_a_reason_asks_about_that_one_thing(lh, env, reason, about, more):  # noqa: F811
    """说了原因的，一次就问：不管模型说它是哪一类、看不看得出，问的只是这一件事、那一天，他的原因一字不差地引着；不替他写成更宽的。没答：以后照旧，什么都没记，不再问第二遍。"""
    c = lh.client()
    x = watered(lh, env, c, reason, about=about, **more)
    text = proactive(env, "learn")[0]["text"]
    assert (x["line"], x["over"], x["covers"]) == (WATER, [], None)
    assert text == (f"你把周三的“给绿萝浇水”从 09:00 改到 18:30，说“{reason}”。以后都这样吗：{WATER}（是：以后照这一句，别的事、别的日子的还照上午 9 点。只这一次：不记，以后照旧。{MORE}")
    assert hours(lh, env, c) == ["09:00"] * 6 and heads(env) == {}
    lh.beat(ten(minutes=30))
    lh.beat(ten(minutes=60))
    assert len(learns(env)) == 1 and len(proactive(env, "learn")) == 1


APART = "另外几次你说了原因，不一定都这样，没算在里面：你把周三的“给绿萝浇水”从 09:00 改到 18:30，说“这是编的一句原因”。"


@pytest.mark.parametrize("said, days, apart", [
    ({"kind": "once"}, "周三、周四", False), ({"kind": "wrong"}, None, False), ({"on": "出差的时候"}, "周四", True), ({"but": "考试周"}, "周四", True), ({"until": "考完以前"}, "周四", True),
    ({"kind": "once", "until": "这周"}, "周四", True)], ids=["只这一次", "弄错了", "什么时候才", "除外", "到什么时候", "只这一次又说了到什么时候"])
def test_what_he_limited_is_not_asked_now_and_never_counts_as_always(lh, env, said, days, apart):  # noqa: F811
    """模型读出来只是这一次、有条件、有例外、只到什么时候的：这一次不问。同一件事后来又改成一样的、没说原因：问。只是这一次的那天也算；带着条件的那天不算进哪几天，
    写在卡片上、照原话引。说是我弄错了的，不算。别的事不拿它凑数。"""
    c = lh.client()
    remind(lh, c, "给绿萝浇水", on(2))
    lh.local.answers[LEARN] = sees(**said)
    told(lh, c, "给绿萝浇水", "晚上六点半", "这是编的一句原因")
    lh.beat(ten())
    x = looked(env)[-1]
    assert learns(env) == [] and x["skipped"] == learn.WHY.get(said.get("kind"), learn.CONDITION) and x["kind"] == said.get("kind", "pattern")
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "寄包裹", 3, "18:30")
    lh.beat(ten(minutes=20))
    assert learns(env) == []
    move(lh, env, c, "给绿萝浇水", 3, "18:30")
    lh.beat(ten(minutes=40))
    assert [(x["line"], APART in x["because"]) for x in learns(env)] == ([(watering(days), apart)] if days else []) and looked(env)[0]["limited"] is apart


@pytest.mark.parametrize("beats", [(1, 1, 1), (0, 1, 1), (0, 0, 1), (1, 0, 1)])
def test_a_condition_is_not_lost_whenever_it_is_looked_at(lh, env, beats):  # noqa: F811
    """带着条件的一处和后来没说原因的几处，隔几次心跳看、一起看，提的都一样：周四、周五，周三的写在卡片上。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees(on="出差的时候")
    remind(lh, c, "给绿萝浇水", on(2))
    told(lh, c, "给绿萝浇水", "晚上六点半", "这是编的一句原因")
    for n, beat in enumerate(beats):
        if n:
            move(lh, env, c, "给绿萝浇水", 2 + n, "18:30")
        if beat:
            lh.beat(ten(minutes=20 * n))
            if n == 1:
                x = card(env)
                assert (x["line"], APART in x["because"]) == (watering("周四"), True)
                c.learn(x["learn_id"], answer="yes")
    assert [(x["line"], APART in x["because"]) for x in learns(env)][-1] == ((watering("周四、周五"), not beats[1]))


def test_a_condition_on_one_of_two_things_makes_no_kind(lh, env):  # noqa: F811
    """两件事改成一样的，一件带着条件：说不成那一类都这样，也不去问模型是不是一类。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("浇水", "浇水", on="出差的时候")
    remind(lh, c, "给绿萝浇水", on(2))
    told(lh, c, "给绿萝浇水", "晚上六点半", "这是编的一句原因")
    move(lh, env, c, "给多肉浇水", 3, "18:30")
    lh.beat(ten())
    assert learns(env) == [] and len(lh.local.asked(LEARN)) == 1 and looked(env)[-1]["skipped"] == learn.FIRST


@pytest.mark.parametrize("reason, after", [("我有点事", ["周三到周五"]), ("就这一次", [])])
def test_only_this_time_said_twice_is_not_asked_either_time(lh, env, reason, after):  # noqa: F811
    """两次的原因模型都读成只是这一次：两次都不问；第三次没说原因，才问，三处都算。他明说了就这一次的，认改动的那一步就记成只改这一次（scope），从来不拿来学。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees(kind="once")
    for n, (d, day) in enumerate(((2, "星期三"), (3, "星期四"))):
        remind(lh, c, "给绿萝浇水", on(d))
        told(lh, c, "给绿萝浇水", "晚上六点半", reason, day=day)
        lh.beat(ten(minutes=30 * n))
    assert learns(env) == [] and len(corrs(env)) == 2
    move(lh, env, c, "给绿萝浇水", 4, "18:30")
    lh.beat(ten(minutes=90))
    assert [x["line"] for x in learns(env)] == [watering(x) for x in after]


@pytest.mark.parametrize("rule", ["以后回答都写短一点", "以后没说几点的提醒都定在晚上 6 点半"])
def test_what_he_ruled_himself_in_that_sentence_is_not_asked(lh, env, rule):  # noqa: F811
    """他改的那一句里自己说了以后怎么办、已经记下了：不再拿这一处问他。照记录里是哪一轮看，不比对字。"""
    c = lh.client()
    remind(lh, c, "给绿萝浇水", on(2))
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [habit(rule)]}
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家", more=f"。{rule}")
    lh.local.remember = False
    lh.wait(lambda: heads(env))
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "他那一句里自己说了以后怎么办，记下了" and lh.local.asked(LEARN) == []


def test_undone_while_the_model_was_thinking(lh, env):  # noqa: F811
    """归纳的这一会儿他把改的撤销了：不问。问好了还没发的，发以前撤销了：也不发，也不再占着。"""
    c = lh.client()
    remind(lh, c, "复习日语", on(5))
    conv = uid()
    told(lh, c, "复习日语", "上午十一点", "我十点才起床", conv)
    cid = corrs(env)[-1]["correction_id"]

    def undo(prompt: str) -> dict:
        c.call("PATCH", f"/v1/corrections/{cid}", {"status": "undone"})
        return sees("学习")(prompt)
    lh.local.answers[LEARN] = undo
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "这一会儿他撤销了"
    lh.local.answers[LEARN] = sees("学习")
    told(lh, c, "复习日语", "上午十一点", "我十点才起床", conv)
    now = ten(minutes=30)
    learn.consider(lh.app, now)
    assert card(env)["status"] == "pending"
    c.call("PATCH", f"/v1/corrections/{corrs(env)[-1]['correction_id']}", {"status": "undone"})
    lh.beat(now)
    assert card(env)["status"] == "dropped" and proactive(env, "learn") == [] and [i for i in c.sync("0")["items"] if i["type"] == "learn"] == []


def test_a_line_he_set_himself_is_not_traded_for_a_learned_one(lh, env):  # noqa: F811
    """改了以后他自己写了「周三给绿萝浇水的……8 点」：不拿以前改成的几处问要不要换掉它。"""
    c = lh.client()
    remind(lh, c, "给绿萝浇水", on(2))
    lh.local.answers[LEARN] = sees()
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家")
    keep(lh, c, watering("周三", "早上 8 点"))
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == "一样的事，他定过别的", looked(env)[-1]


# ───────────── 他选的多宽，就办多宽 ─────────────

WATER = watering("周三")


def watered(lh, env, c, reason: str = "我六点才到家", day: int = 0, **answer) -> dict:  # noqa: F811
    """周三的「给绿萝浇水」改到六点半，说了原因；心跳（day 天以后的）问了一次。返回那张卡片。"""
    remind(lh, c, "给绿萝浇水", on(2))
    lh.local.answers[LEARN] = sees(answer.get("about"), kind=answer.get("kind", "pattern"))
    told(lh, c, "给绿萝浇水", "晚上六点半", reason)
    lh.beat(ten(day))
    return card(env)


def hours(lh, env, c, *fits: str, week: int = 1) -> list[str]:  # noqa: F811
    """week 个星期以后再说六条没说几点的：周三给绿萝浇水、续借图书馆的书，周四的两条，周六的两条。各定在几点。fits：在用的、只管一类事的几条说的是哪一类。"""
    out, today = [], date.today()
    for d in (2, 3, 5):
        day = today + timedelta(days=(d - today.weekday()) % 7 + 7 * week)
        for what in ("给绿萝浇水", "续借图书馆的书"):
            ids = remind(lh, c, what, f"{day.month}月{day.day}号", {f: "是" if "浇水" in what else "不是" for f in fits})
            out += [at(env, i) for i in ids if datetime.fromtimestamp(head(env, i)["due_ms"] / 1000).date() == day]
    return out


def test_a_no_covers_that_thing_on_every_day_and_at_every_time(lh, env):  # noqa: F811
    """周三的浇水答过只这一次：周四的又这样改、说了一样的原因，周五的改到 8 点：还是那一件事，都不再问，也不拿它去凑一类。"""
    c = lh.client()
    c.learn(watered(lh, env, c)["learn_id"], answer="no")
    remind(lh, c, "给绿萝浇水", on(3))
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家", day="星期四")
    lh.beat(ten(minutes=30))
    move(lh, env, c, "给绿萝浇水", 4, 8)
    lh.beat(ten(minutes=60))
    assert len(learns(env)) == 1 and [x["skipped"] for x in looked(env)][1:] == ["他说过不是他的习惯"] * 2
    lh.local.answers[LEARN] = sees("家务", ".")
    move(lh, env, c, "倒垃圾", 4, "18:30")
    lh.beat(ten(minutes=90))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == learn.FIRST


def test_a_no_to_a_kind_leaves_the_single_things(lh, env):  # noqa: F811
    """一类的答过只这一次：那一类、换了个说法的那一类，都不再问；里面单独的一件又改成一样的，问那一件。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "复习统计", 6, 11)
    lh.beat(ten())
    c.learn(card(env)["learn_id"], answer="no")
    lh.local.answers[LEARN] = sees("功课", "复习")
    move(lh, env, c, "复习历史", 5, 11)
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == learn.APART
    move(lh, env, c, "复习日语", 6, 11)
    lh.beat(ten(minutes=60))
    assert [x["line"] for x in learns(env)] == [STUDY, "周末复习日语的提醒，没说几点的都定在上午 11 点"]


@pytest.mark.parametrize("typed", [None, "就这一次", "不用了"])
def test_only_this_time_keeps_the_default(lh, env, typed):  # noqa: F811
    """答只这一次（点的、打字的都一样）：什么都不记，说清楚以后照什么；以后再改一次一样的，也不再问。"""
    c = lh.client()
    x = watered(lh, env, c, day=-1 if typed else 0)       # 打字的那一句，时刻是真的现在：昨天问的
    if typed:
        lh.cloud.answers.append(["好的。"])
        assert follow(c.send(decisions.INBOX, uid(), typed))["end"]["type"] == "done"
    else:
        c.learn(x["learn_id"], answer="no")
    assert (card(env)["status"], card(env)["effect"]) == ("no", "只这一次，没记。以后还照上午 9 点，不再问这个")
    assert hours(lh, env, c) == ["09:00"] * 6 and heads(env) == {}
    told(lh, c, "给绿萝浇水", "晚上六点半", "我六点才到家")
    lh.beat(ten(minutes=30))
    assert len(learns(env)) == 1
    remind(lh, c, "寄包裹", on(3))                    # 别的事还照常问
    told(lh, c, "寄包裹", "晚上六点半", "我六点才到家")
    lh.beat(ten(minutes=60))
    assert [x["line"] for x in learns(env)] == [WATER, "周四寄包裹的提醒，没说几点的都定在晚上 6 点半"]


def test_yes_moves_only_the_watering_on_that_day(lh, env):  # noqa: F811
    """答是：只有周三的浇水照它，周四、周六的浇水、别的事都不动。"""
    c = lh.client()
    c.learn(watered(lh, env, c, about="家务")["learn_id"], answer="yes")
    assert hours(lh, env, c, "给绿萝浇水") == ["18:30", "09:00", "09:00", "09:00", "09:00", "09:00"]


def test_the_same_on_other_days_adds_those_days(lh, env):  # noqa: F811
    """答过周三的，后来周四的浇水也改成一模一样的，没说原因：在用的那一条说的就是这件事，问周三和周四，写明换掉哪一条；周五的又一样。改成差一点的：在旁边另加一条，不换。别的事改成一样的，还是第一次。"""
    c = lh.client()
    c.learn(watered(lh, env, c)["learn_id"], answer="yes")
    keep(lh, c)
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "续借图书馆的书", 3, "18:30", {"给绿萝浇水": "不是"})
    lh.beat(ten(minutes=20))
    assert len(learns(env)) == 1 and looked(env)[-1]["skipped"] == learn.FIRST
    for n, (d, line) in enumerate(((3, watering("周三、周四")), (4, watering("周三到周五"))), 1):
        was = [{"id": k, "line": e["line"]} for k, e in heads(env).items() if e["status"] == "active"]
        move(lh, env, c, "给绿萝浇水", d, "18:30", {"给绿萝浇水": "是"})
        lh.beat(ten(minutes=20 + 20 * n))
        x = learns(env)[-1]
        assert (x["line"], x["over"]) == (line, was), looked(env)[-1]
        c.learn(x["learn_id"], answer="yes")
        assert [e["line"] for e in heads(env).values() if e["status"] == "active"] == [line]
    move(lh, env, c, "给绿萝浇水", 5, "18:00", {"给绿萝浇水": "是"})
    lh.beat(ten(minutes=100))
    x = learns(env)[-1]
    assert (x["line"], x["over"]) == (watering("周六", "晚上 6 点"), []) and f"{watering('周三到周五')[:9]}" in x["stays"], x
    c.learn(x["learn_id"], answer="yes")
    assert sorted(e["line"] for e in heads(env).values() if e["status"] == "active") == sorted([watering("周三到周五"), watering("周六", "晚上 6 点")])


def test_the_wide_rule_he_writes_himself_holds_until_he_changes_it(lh, env):  # noqa: F811
    """他在「改一下再记」里自己写了管所有平日的一句：续借的书也照它，周末不照。再在「记住的事」里改钟点、旁边加一条窄的例外、去掉平常的那条：以后建的照新的，建好的不动。"""
    c = lh.client()
    got = c.learn(watered(lh, env, c)["learn_id"], answer="edit", line="工作日没说几点的提醒都定在晚上六点半")
    hid = got["habit_id"]
    assert hours(lh, env, c) == ["18:30"] * 4 + ["09:00"] * 2
    old = remind(lh, c, "寄包裹", on(3))[0]
    c.rewrite(hid, "工作日没说几点的提醒都定在晚上七点", got["line"])
    keep(lh, c)
    assert hours(lh, env, c, week=2) == ["19:00"] * 4 + ["09:00"] * 2 and at(env, old) == "18:30"
    keep(lh, c, "工作日给绿萝浇水的提醒，没说几点的都定在下午 5 点")
    assert hours(lh, env, c, "给绿萝浇水", week=3) == ["17:00", "19:00"] * 2 + ["09:00"] * 2
    c.rewrite(hid, None, "工作日没说几点的提醒都定在晚上七点")
    assert hours(lh, env, c, "给绿萝浇水", week=4) == ["17:00", "09:00"] * 2 + ["09:00"] * 2 and at(env, old) == "18:30"


def test_an_exception_for_the_one_thing_he_changed(lh, env):  # noqa: F811
    """记着「学习的提醒……上午 11 点」，他只把一件「复习日语」改了，说了原因：问的例外只是这一件，不是学习都改；答了「是」两条都在，别的学习还是 11 点。"""
    c = lh.client()
    keep(lh, c, "学习的提醒，没说几点的都定在上午 11 点")
    remind(lh, c, "复习日语", on(5), {"学习": "是"})
    lh.local.answers[LEARN] = sees("学习")
    told(lh, c, "复习日语", "晚上六点半", "周六我下午才有空")
    lh.beat(ten())
    x = card(env)
    assert (x["line"], x["covers"], x["over"]) == ("周六复习日语的提醒，没说几点的都定在晚上 6 点半", None, []) and x["stays"].startswith("「学习的提醒，没说几点的都定在上午 11 点」还照旧，两条都管得到的照刚说的这条")
    c.learn(x["learn_id"], answer="yes")
    keep(lh, c)
    ids = [remind(lh, c, what, on(5), {"学习": "是", "复习日语": f})[-1] for what, f in (("复习日语语法", "是"), ("复习统计", "不是"))]
    assert [at(env, i) for i in ids] == ["18:30", "11:00"]


# ───────────── 照习惯定的 ─────────────

def test_correcting_a_habit_on_weekends_offers_an_exception(lh, env):  # noqa: F811
    """照平常那条定的，周末的学习改了两次：问要不要记一条例外，平常那条留着、写明还照它；答了「是」两条都在。"""
    c = lh.client()
    keep(lh, c, GEN)
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", 5, 11)
    lh.beat(ten())
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.AGAINST and lh.local.asked(LEARN) == []
    move(lh, env, c, "复习统计", 6, 11)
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
        move(lh, env, c, what, d, 17 if d == 5 else 19)
    lh.beat(ten())
    assert (card(env)["about"], card(env)["line"]) == ("habit:h2", "周末没说几点的提醒定在下午 3 点")


@pytest.mark.parametrize("have, what, days, about, stays", [
    ((GEN, "周末没说几点的提醒定在上午 11 点"), ("洗车", "买花", "寄包裹"), (1, 2, 3), "跑腿", "周末的还照上午 11 点"),
    ((STUDY,), ("复习日语", "复习统计"), (1, 2), "学习", "别的事、别的日子的还照上午 9 点；周末学习的还照上午 11 点")])
def test_the_card_says_what_the_other_days_really_follow(lh, env, have, what, days, about, stays):  # noqa: F811
    """别的几天照什么，照真管着那几天的一条说：周末有自己的一条的，不说周末还照默认。"""
    c = lh.client()
    keep(lh, c, *have)
    lh.local.answers[LEARN] = sees(about, "复习|车|花|包裹")
    for w, d in zip(what, days):
        move(lh, env, c, w, d, 7)
    lh.beat(ten())
    x = card(env)
    assert x["line"].startswith(("周", "工作日")) and stays.split("；")[-1] in x["stays"], x["stays"]
    assert "周末的还照上午 9 点" not in x["stays"] or about


def widens(lh, env, c) -> dict:  # noqa: F811
    """记着「周末学习的……11 点」，周二的两件学习也改到 11 点，没说原因：问连着周二的一句，写明换掉那一条。"""
    keep(lh, c, STUDY)
    lh.local.answers[LEARN] = sees("学习", "复习")
    for what in ("复习日语", "复习统计"):
        move(lh, env, c, what, 1, 11, {"学习": "是"})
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
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "洗车", 6, 14)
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
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "洗车", 6, 14)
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
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "洗车", 6, 14)
    lh.beat(ten())
    got = c.learn(card(env)["learn_id"], answer="edit", line=line)
    assert got["effect"].startswith(effect) and [k for k, e in heads(env).items() if e["status"] == "active"] == left
    assert c.learn(card(env)["learn_id"], answer="edit", line=line) == got


def test_a_line_whose_days_are_over_is_not_noted(lh, env):  # noqa: F811
    """答的时候那段日子已经过了：不记，照实说。问的那条习惯已经不在用了，他改了一句的：照他写的记。"""
    c = lh.client()
    for _ in range(2):
        move(lh, env, c, "洗车", 5, 11)
    lh.beat(ten())
    say = "周末没说几点的提醒定在中午 12 点（2026 年 12 月 1 日起不是了）"
    got = c.learn(card(env)["learn_id"], answer="edit", line=say)
    assert (got["effect"], got["line"], got["habit_id"]) == ("那段日子已经过了，没记", say, None) and heads(env) == {}
    assert c.learn(card(env)["learn_id"], answer="edit", line=say) == got
    keep(lh, c, GEN)
    move(lh, env, c, "看牙", 5, 11)
    move(lh, env, c, "买花", 6, 14)
    lh.beat(ten(minutes=30))
    x = learns(env)[-1]
    c.rewrite(x["habit_id"], None, GEN)
    got = c.learn(x["learn_id"], answer="edit", line="周末没说几点的提醒定在中午 12 点")
    assert got["effect"] == "记下了，以后周末没说几点的提醒定在 12:00" and [e["line"] for e in heads(env).values() if e["status"] == "active"] == ["周末没说几点的提醒定在中午 12 点"]


def test_a_dated_line_typed_on_the_card(lh, env):  # noqa: F811
    """「改一下再记」打头写了只到哪天的：和在对话里说的一样，写成到那天为止；再答一样的原样返回。"""
    c, last = lh.client(), datetime.now().astimezone() + timedelta(days=20)
    for _ in range(2):
        move(lh, env, c, "洗车", 5, 11)
    lh.beat(ten())
    say = f"到{last.month}月{last.day}号为止，周末没说几点的提醒定在中午 12 点"
    got = c.learn(card(env)["learn_id"], answer="edit", line=say)
    assert got["line"] == f"周末没说几点的提醒定在中午 12 点（{period.day_text(last.date() + timedelta(days=1))}起不是了）"
    assert c.learn(card(env)["learn_id"], answer="edit", line=say) == got and heads(env)["h1"]["rule"]["at"] == "12:00"


# ───────────── 连着在用的一条一起问 ─────────────

def test_more_of_the_same_on_other_days_widens_it(lh, env):  # noqa: F811
    """周二的学习也改到 11 点：连着周末的一起问，写明换掉哪一条；答了「是」只剩新的。"""
    c = lh.client()
    x = widens(lh, env, c)
    assert (x["line"], x["over"], x["stays"]) == ("周二、周六、周日学习的提醒，没说几点的都定在上午 11 点", [{"id": "h1", "line": STUDY}], f"换掉「{STUDY}」；别的事、别的日子的还照上午 9 点")
    c.learn(x["learn_id"], answer="yes")
    hs = heads(env)
    assert (hs["h1"]["status"], hs["h1"]["replaced_by"], hs["h2"]["status"]) == ("replaced", "h2", "active")


# ───────────── 推后的 ─────────────

@pytest.mark.weekly
def test_what_he_puts_off_every_weekend_makes_a_narrow_card(lh, env):  # noqa: F811
    """响了以后三件周末的复习都推到 11 点：和改时间的走同一处，问的一句只管那一类、那几天；问模型一次。那几条里哪一条提醒彻底删了，问的也跟着删。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    ids = [rang(lh, env, c, f"复习第 {i} 课", "11:00", day=n) for i, n in enumerate(past({5, 6}, 3))]
    lh.beat(ten())
    x = card(env)
    assert (x["line"], x["stays"], {*x["of"]}) == (STUDY, "别的事、平日的还照上午 9 点", {*ids})
    assert re.fullmatch("响了以后，你把周[六日]的“复习第 . 课”推到 11:00，又把周[六日]的“复习第 . 课”推到 11:00，又把周[六日]的“复习第 . 课”推到 11:00。", x["because"]) and len(lh.local.asked(LEARN)) == 1
    lh.beat(ten(minutes=30))
    assert len(lh.local.asked(LEARN)) == 1
    assert any(i[1] == "chat.learn" for i in follows(env, ids[0]))


@pytest.mark.weekly
def test_put_off_to_nearly_the_same_time_is_not_the_same(lh, env):  # noqa: F811
    """推到的钟点差几分钟的不算一样：不问。一件事推到一模一样两次的才问，只说那几天。答过「不是」的那件，再推也不问；别的一件照问。"""
    c = lh.client()
    a, b, *_ = past({5, 6}, 4)
    for day, to in ((a, "11:00"), (b, "11:10")):
        rang(lh, env, c, "倒垃圾", to, day=day)
        rang(lh, env, c, "洗车", "12:00", day=day)
    lh.beat(ten())
    assert (card(env)["line"], len(card(env)["of"])) == ("周末洗车的提醒，没说几点的都定在中午 12 点", 2) and lh.local.asked(LEARN) == []
    c.learn(card(env)["learn_id"], answer="no")
    with env.pool.connection() as conn:
        (g,) = [x for x in learn.pushed(conn, ten()) if x["about"] == "rule:time"]
        since = erase.ledger_top(conn)
    again = [x._replace(id=uid(), at=ledger.now_ms()) for x in g["to"] if x.line == "洗车"]
    assert learn._put_off(lh.app, "next/rule:time", {**g, "to": [*g["to"], *again]}, ten(), since) == 0
    other = [x._replace(id=uid(), at=ledger.now_ms() + 1, line="浇花") for x in again]
    assert learn._put_off(lh.app, "later/rule:time", {**g, "to": [*g["to"], *again, *other]}, ten(), since) == 1
    assert learns(env)[-1]["line"] == "周末浇花的提醒，没说几点的都定在中午 12 点"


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
    assert (card(env)["line"], card(env)["stays"]) == (STUDY, "别的还照早上 8 点") and card(env)["because"].startswith(f"照你的习惯「{GEN}」定的，响了以后，你把周")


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


def test_unbound_refill_is_not_evidence_for_a_personal_habit(lh, env):  # noqa: F811
    """两个不同的申请对象均未获得宿主绑定，不能把相同的更正归给本人。"""
    for order in ("替俱乐部今年的新成员提交申请", "再帮隔壁球队的队长填一张"):
        refilled(lh, env, "职业", "退休", order=order)
    lh.beat(ten())
    assert len(corrs(env)) == 2
    assert learns(env) == [] and lh.local.asked(LEARN) == []
    assert [x["skipped"] for x in looked(env)] == ["没认准是给谁办的"] * 2


@pytest.mark.parametrize("orders, whose, line", [
    (("帮我妈填养老金的申请表", "再帮我妈填一次养老金的申请表"), None, None), (("帮我填签证申请表", "帮我妈填养老金的申请表"), None, None), (("填一下签证申请表", "帮我填签证申请表"), None, "在 visa.example 办事时「职业」填「退休」"),
    (("帮我妈填养老金的申请表", "给妈妈填申请表"), "妈妈", "在 visa.example 给妈妈办事时「职业」填「退休」"), (("帮我填签证申请表", "帮我妈填养老金的申请表"), "妈妈", None), (("帮我给我妈填申请表",) * 2, "妈妈", "在 visa.example 给妈妈办事时「职业」填「退休」"), (("帮我和我妈填申请表",) * 2, None, None),
    (("", ""), None, None)])
def test_orders_and_legacy_whose_cannot_bind_a_form(lh, env, orders, whose, line):  # noqa: F811
    """曾由原话或 whose 推出的建议不再自动生成。相同习惯仍可由签名客户端明确录入。"""
    for x in orders:
        refilled(lh, env, "职业", "退休", whose=whose, said="职业填退休", order=x)
    lh.beat(ten())
    assert learns(env) == [] and heads(env) == {} and lh.local.asked(LEARN) == []
    assert [x["skipped"] for x in looked(env)] == ["没认准是给谁办的"] * 2
    assert [x["target"]["whose"] for x in corrs(env)] == [whose] * 2
    if line:
        saved = lh.client().remember("habit", line)
        assert saved["line"] == heads(env)[saved["id"]]["line"] == line


@pytest.mark.parametrize("status, answer", [("pending", "yes"), ("asked", "yes"), ("asked", "no"), ("asked", "same"), ("asked", "edit")])
def test_old_unbound_refill_card_needs_explicit_input(lh, env, status, answer):  # noqa: F811
    """模拟升级前的卡片。未发的撤下，已发的不能仅点“是”应用，手工重写保留原始出处。"""
    c = lh.client()
    for _ in range(2):
        refilled(lh, env, "职业", "退休")
    changes = corrs(env)
    old = learn._card("fill:visa.example//职业", "在 visa.example 办事时「职业」填「退休」", "旧版建议",
                      [x["correction_id"] for x in changes], {consent.Errand(x["errand"]["id"]) for x in changes}, c=changes[0])
    if status == "asked":
        old["payload"].update(status=status, message_id=uid())
    lh.app.write([old], since=None)
    lid = old["ext_id"]
    if status == "pending":
        assert learn.send(lh.app, ten(), lambda: 1) == 0
        assert card(env)["status"] == "dropped" and card(env)["message_id"] is None
    line = "在 visa.example 给妈妈办事时「职业」填「退休」"
    kw = {"answer": "edit", "line": line if answer == "edit" else old["payload"]["line"]} if answer in ("same", "edit") else {"answer": answer}
    result = c.learn(lid, **kw)
    assert c.learn(lid, **kw) == result
    if answer == "edit":
        saved = heads(env)[result["habit_id"]]
        assert saved["line"] == line and saved["origin"]["edited"] and saved["origin"]["learn_id"] == lid
        assert consent.unpack(card(env)["seen"]) <= consent.told_in(saved)
    else:
        assert result["habit_id"] is None and heads(env) == {}
        with env.pool.connection() as conn:
            assert old["payload"]["line"] not in learn._known(conn, erase.ledger_top(conn))[0]
        if answer != "no":
            assert "办事对象" in result["effect"] and "没记" in result["effect"]


def test_a_box_belongs_to_one_site_and_one_person(lh, env):  # noqa: F811
    """同名表格与旧对象标签不会把家人的偏好转给本人，手写的两条偏好保持独立。"""
    c = lh.client()
    refilled(lh, env, "职业", "退休", whose="妈妈")
    refilled(lh, env, "职业", "退休")
    refilled(lh, env, "职业", "退休", site="bank.example")
    lh.beat(ten())
    assert learns(env) == [] and lh.local.asked(LEARN) == []
    refilled(lh, env, "职业", "退休", whose="妈妈")
    lh.beat(ten(minutes=30))
    assert learns(env) == [] and heads(env) == {}
    mother = "在 visa.example 给妈妈办事时「职业」填「退休」"
    a = c.remember("habit", mother)
    refilled(lh, env, "职业", "退休")
    lh.beat(ten(minutes=60))
    assert learns(env) == [] and len(looked(env)) == len(corrs(env)) == 5
    assert [h["line"] for h in heads(env).values()] == [mother]
    personal = "在 visa.example 办事时「职业」填「退休」"
    b = c.remember("habit", personal)
    assert a["id"] != b["id"] and {k: h["line"] for k, h in heads(env).items()} == {a["id"]: mother, b["id"]: personal}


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
    assert learns(env) == [] and [x["after"] for x in corrs(env)] == ["会计", "老师", "会计"]
    assert [x["skipped"] for x in looked(env)] == ["没认准是给谁办的"] * 3


# ───────────── 取消的 ─────────────

def test_a_cancelled_follow_up_is_about_that_one_thing(lh, env):  # noqa: F811
    """取消跟进说了原因的，只问这一件，从来不写成一类、不写成什么都不跟进；两件模型说是一类的，才问那一类，写明是哪两件。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("工作")
    cancelled(lh, c, uid(), "周报写完了吗", "工作上的事我自己记着呢")
    lh.beat(ten())
    assert (card(env)["line"], card(env)["stays"], card(env)["covers"]) == ("「周报写完了吗」的事不用跟进", "别的事照旧", None)
    assert c.learn(card(env)["learn_id"], answer="no")["effect"] == "只这一次，没记。以后照旧，不再问这个"
    lh.local.answers[LEARN] = sees()
    cancelled(lh, c, uid(), "灯修好了吗", "这种事以后别问我了")          # 说的是哪一种，它没写出来：不写成什么都不跟进
    lh.beat(ten(minutes=30))
    assert learns(env)[-1]["line"] == "「灯修好了吗」的事不用跟进"
    c.learn(learns(env)[-1]["learn_id"], answer="no")
    lh.local.answers[LEARN] = sees("工作", "周报|合同|报价")
    cancelled(lh, c, uid(), "合同寄了吗", None)
    cancelled(lh, c, uid(), "报价回了吗", None)
    lh.beat(ten(minutes=60))
    x = learns(env)[-1]
    assert (x["line"], x["stays"], x["covers"], x["matters"]) == ("工作的事不用跟进", "别的事照旧", "工作", ["合同寄了吗", "报价回了吗"])


# ───────────── 删、两件事一起 ─────────────

def test_erasing_the_habit_takes_the_question_that_quoted_it(lh, env):  # noqa: F811
    """例外那一问里引着平常的那条：彻底删了平常那条，那一问、那条消息都不在了；答了记下的例外还在。"""
    c = lh.client()
    keep(lh, c, GEN)
    lh.local.answers[LEARN] = sees("学习", "复习")
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "复习统计", 6, 11)
    lh.beat(ten())
    c.learn(card(env)["learn_id"], answer="yes")
    wipe(lh, memory="h1")
    assert learns(env) == [] and proactive(env, "learn") == [] and heads(env)["h2"]["status"] == "active"
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE %s", f"%{GEN}%") == 0


def test_erasing_a_reminder_takes_what_was_learned_from_seeing_it(lh, env):  # noqa: F811
    """给模型看过的一条别的事彻底删了：看它的那条留底跟着删；问的那一次没说到它，留着。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees("学习", "复习")
    rid = move(lh, env, c, "洗车", 5, 8)
    move(lh, env, c, "复习日语", 5, 11)
    move(lh, env, c, "复习统计", 6, 11)
    lh.beat(ten())
    assert "d1：洗车；" in lh.local.asked(LEARN)[-1] and "洗车" not in card(env)["because"]
    assert [bool(x["shown"]) for x in looked(env)].count(True) == 1
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=head(env, rid)["conversation_id"]), by="测试", screenpipe=None)
    assert not any(x["shown"] for x in looked(env)) and card(env)["status"] == "asked"


def test_erasing_what_it_was_shown_keeps_the_mark_that_it_was_its_mistake(lh, env):  # noqa: F811
    """看那一处的时候给模型看过的一条彻底删了：说是我弄错了的那个记号还在，以后不拿那一处凑数。模型写的字不留。"""
    c = lh.client()
    lh.local.answers[LEARN] = sees()
    move(lh, env, c, "买花", 6, 15)                                          # 看复习日语那一处时，给模型看过它
    lh.beat(ten())
    rid = corrs(env)[-1]["target"]["id"]
    remind(lh, c, "复习日语", on(5))
    lh.local.answers[LEARN] = sees(kind="wrong")
    told(lh, c, "复习日语", "上午十一点", "有点事")
    lh.beat(ten(minutes=10))
    (mark,) = [x for x in looked(env) if x["kind"] == "wrong"]
    assert mark["shown"], mark
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=head(env, rid)["conversation_id"]), by="测试", screenpipe=None)
    (left,) = [x for x in looked(env) if x["kind"] == "wrong"]
    assert left["correction_id"] == mark["correction_id"] and left["shown"] == [] and left["drafted"] is None
    move(lh, env, c, "复习日语", 6, 11)
    lh.beat(ten(minutes=30))
    assert learns(env) == [] and looked(env)[-1]["skipped"] == learn.FIRST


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
