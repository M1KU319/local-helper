"""他说几点、几条的一句，旁边还有别的话：是条件、例外、到哪天，还是在说为什么，不从字里猜，一个字也不悄悄丢（docs/秘书后台.md「它怎么学」）。人和事全是编的。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from test_secretary import ASIDE, REMEMBER, STANDING, all_reasons, follow, uid
from test_secretary_learn import heads, on
from test_secretary_memory import habit, lh, say  # noqa: F401
from test_secretary_orders_kept import item, reads
from test_secretary_proactive import local, proactive  # noqa: F401
from test_secretary_remembered import active, turn
from test_secretary_scope import answered, at, keep, remind

from local_helper import gateway
from local_helper.secretary import memory, remember, rules, standing
from local_helper.secretary.standing import ALWAYS, DO, MAY, ONCE, TAKEN_BACK

EIGHT = "没说几点的提醒都定在晚上 8 点"
NO_CALLS = "晚上九点以后别找我"
HOURS = "只在早上 9 点到晚上 9 点找我"


def sets(*lines: str) -> list[dict]:
    """摘出来的几条习惯，模型也说对了各在定哪一样。"""
    return [{**habit(x), "rule": answered(x)} for x in lines]


def governs(env) -> dict[str, dict | None]:
    """在用的每一条管着程序的哪一样。"""
    with env.pool.connection() as conn:
        return {e["line"]: e["rule"] for e in memory.active(conn, ("chat.habit",))}


def window(env, day: date) -> tuple[int, int]:
    with env.pool.connection() as conn:
        return rules.window(memory.governing(conn), (9, 21), day)[0]


def daily(env, day: date) -> int:
    with env.pool.connection() as conn:
        return rules.daily(memory.governing(conn), 3, day)[0]


WEEK = [date.today() + timedelta(days=n) for n in range(7)]


@pytest.mark.parametrize("text, order", [
    (f"我妈的事，{EIGHT}", item(2, on=[1], kind=DO)), (f"{EIGHT}，我老婆的还是 9 点", item(1, but=[2], kind=DO)), (f"{EIGHT}，我出差那几天", item(1, on=[2], kind=DO)),
    (f"{EIGHT}，我指的是学习", item(1, on=[2], kind=DO)), (f"我在布展那段日子，{EIGHT}", item(2, on=[1], kind=DO)), (f"{EIGHT}，因为我妈的药要饭后吃，只说吃药的", item(1, on=[3], kind=DO))])
def test_a_condition_beside_a_time_is_kept_and_asked_about(lh, env, text, order):  # noqa: F811
    """条件、例外程序认不出：整句照他说的记着，程序不照它定，告诉他怎么说才办得到。平常的不会变成那个钟点。"""
    reads(lh, order, rest=[2] if "只说" in text else [])
    note = turn(lh, uid(), 1, text, remember=True, heard=sets(EIGHT))
    assert governs(env) == {text: None} and "先照旧" in note and f"单独说「{EIGHT}」" in note
    (h,) = heads(env).values()
    assert env.scalar("SELECT payload->'detail'->'unread' FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'remember' ORDER BY seq DESC LIMIT 1") is True          # 留底里也写着：记了，还没照着办
    assert (h["terms"]["on"] or h["terms"]["but"]) and [phrase in text for phrase in (h["terms"]["on"] or "", h["terms"]["but"] or "")] == [True, True]


def test_a_mere_reason_does_not_cost_the_rule(lh, env):  # noqa: F811
    """只是在说为什么的：看过了没有条件、例外，照着办，那一句里留着他说的原因。"""
    for text, what, rest in ((f"{EIGHT}，我白天在布展", 1, 2), (f"因为要接孩子，{EIGHT}", 2, 1)):
        reads(lh, item(what, kind=DO), rest=[rest])
        turn(lh, uid(), 1, text, remember=True, heard=sets(EIGHT))
        assert governs(env) == {text: {"kind": "time", "at": "20:00"}}          # 后一句换掉前一句


def asides(lh, **by) -> None:
    """旁边、模型说不相干的几段，单独再问的回答：by 里那一段（n1、n2……）是什么，没写的是在说为什么。"""
    lh.local.answers[ASIDE] = lambda p: {"parts": [{"no": x["no"], "is": by.get(f"n{x['no']}", standing.WHY)} for x in all_reasons(p)["parts"]]}


@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("beside, how, where", [("我妈的事", standing.ONLY, "on"), ("我出差那几天", standing.ONLY, "on"), ("我老婆的还是照旧", standing.EXCEPT, "but"), ("我妈说太晚了", standing.OPEN, None), ("我那边的", standing.UNCLEAR, None), ("我那边的", None, None)])
def test_a_condition_the_model_called_unrelated_is_asked_again(lh, env, beside, how, where, sep):  # noqa: F811
    """模型说旁边那一段不相干：不就当没有，单独再问一次。是条件、例外的，归到那一件里；没定下来、看不出、没答到的，也不照着办。都不会变成什么时候都那样，都告诉他怎么说。"""
    reads(lh, item(1, kind=DO), rest=[2])
    asides(lh, n2=how) if how else lh.local.answers.update({ASIDE: {"parts": []}})
    note = turn(lh, uid(), 1, f"{EIGHT}{sep}{beside}", remember=True, heard=sets(EIGHT))
    assert not any(governs(env).values()) and ("先照旧" in note or "对吗？" in note), note
    if where:
        (h,) = heads(env).values()
        assert h["line"] == f"{EIGHT}{sep}{beside}" and h["terms"][where] == beside
    (p,) = lh.local.asked(ASIDE)
    assert f"2 {beside}\n>>>" in p and f"<<<\n{EIGHT}\n>>>" in p


def test_a_reason_is_said_to_be_taken_as_one(lh, env):  # noqa: F811
    """照着办的，说出旁边哪几个字当成了在说为什么，他好纠正。另一整句说的是别的事：不碍着，也不提。"""
    asides(lh, n3=standing.APART)
    reads(lh, item(1, kind=DO), rest=[2, 3])
    note = turn(lh, uid(), 1, f"{EIGHT}，我白天在布展。今天好累", remember=True, heard=sets(EIGHT))
    assert governs(env) == {f"{EIGHT}，我白天在布展": {"kind": "time", "at": "20:00"}}
    assert "什么时候都这样；「我白天在布展」我当是在说为什么" in note and "今天好累" not in note.split("什么时候都这样")[1], note


@pytest.mark.parametrize("second", [item(2, kind=DO), item(2, kind=MAY), item(2, kind=standing.TELL), item(2, kind=DO, who=standing.OWN_LIFE)])
@pytest.mark.parametrize("beside, how", [("我妈的事", standing.ONLY), ("我出差那几天", standing.ONLY), ("我老婆的还是照旧", standing.EXCEPT), ("先这么试几天", standing.UNCLEAR), ("我妈的事", standing.WHY)])
def test_a_condition_in_its_own_sentence_is_not_another_matter(lh, env, second, beside, how):  # noqa: F811
    """另说一句的条件，模型当成了单独的一件：也再问一次。是条件的归回来，不照着办，告诉他；说是原因、又当成一件吩咐的，也不照着办；照着办了的，一定说出当成了原因的是哪几个字。"""
    asides(lh, n2=how)
    reads(lh, item(1, kind=DO), second)
    note = turn(lh, uid(), 1, f"{EIGHT}。{beside}", remember=True, heard=sets(EIGHT))
    if any(governs(env).values()):
        assert how == standing.WHY and second["who"] == standing.OWN_LIFE and f"「{beside}」我当是在说为什么" in note, note
    else:
        assert "先照旧" in note or "对吗？" in note, note
    if how in (standing.ONLY, standing.EXCEPT):
        assert heads(env)["h1"]["terms"]["on" if how == standing.ONLY else "but"] == beside


def ends(env) -> str | None:
    """程序自己接在回答末尾的那一句。"""
    return ((env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'status' = 'done' ORDER BY seq DESC LIMIT 1") or {}).get("ask") or {}).get("said")


@pytest.mark.parametrize("plan", [True, False])
@pytest.mark.parametrize("order", [item(1, on=[1, 2], kind=DO, long=ONCE), item(1, on=[2], kind=DO, long=ONCE), item(1, on=[2], kind=DO), item(1, 2, kind=DO, long=ONCE), item(1, kind=DO, who=standing.OWN_LIFE), None])
def test_an_order_with_a_clock_is_never_dropped(lh, env, order, plan):  # noqa: F811
    """「没说几点的……，我妈来住的那阵子」：定查什么的没说要记、模型说只是这一阵、说成了他自己的事、一段都没归，都不悄悄丢：记着、说还没照着办，或者问他。都不照着办。"""
    text = f"{EIGHT}，我妈来住的那阵子"
    asides(lh, n1=standing.UNCLEAR, n2=standing.ONLY)
    reads(lh, *([order] if order else []), rest=[] if order else [1, 2])
    note = turn(lh, uid(), 1, text, remember=plan, heard=sets(EIGHT))
    assert not any(governs(env).values()) and ends(env), note
    kept = order and order["on"]
    assert governs(env) == ({text: None} if kept else {})
    assert f"{text}（还没照着办，先照旧：" in ends(env) and f"单独说「{EIGHT}」" in ends(env) if kept else ends(env).endswith("对吗？") and "没记" in ends(env)


@pytest.mark.parametrize("plan", [True, False])
def test_a_plain_order_with_a_clock_does_not_wait_for_the_plan(lh, env, plan):  # noqa: F811
    """整句程序自己读得出的：定查什么的说不用记，也看。照着办了的，末尾不另说。"""
    turn(lh, uid(), 1, EIGHT, remember=plan, heard=sets(EIGHT))
    assert governs(env) == {EIGHT: {"kind": "time", "at": "20:00"}} and ends(env) is None


GUITAR = "以后周末练吉他的提醒，没说几点就定在上午十一点"
ELEVEN = {"kind": "time", "at": "11:00", "on": {"days": [5, 6], "about": "练吉他"}}


@pytest.mark.parametrize("heard", [[habit(GUITAR)], [{**habit("练吉他的提醒，没说几点就定在上午十一点"), "rule": answered("没说几点的提醒定在上午十一点")}],
                                   [{**habit(GUITAR), "rule": {**answered(GUITAR), "at": "10:00"}}]])
def test_one_plain_rule_is_kept_as_he_said_it_whatever_the_model_wrote(lh, env, heard):  # noqa: F811
    """整句程序自己读得出、就是一样，模型也只摘出一件，可没报、写漏、报错了：照他的话记，照着办，不问他一共定了几样。"""
    turn(lh, uid(), 1, GUITAR, remember=True, heard=heard)
    assert governs(env) == {GUITAR: ELEVEN} and ends(env) is None
    assert env.scalar("SELECT payload->'detail'->'unread' FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'remember' AND payload->'memory_id' <> 'null' ORDER BY seq LIMIT 1") is False


def test_an_exception_behind_the_rule_is_never_lost(lh, env):  # noqa: F811
    text = f"{GUITAR}，除了下周"
    reads(lh, item(1, 2, kind=DO), rest=[3])
    asides(lh, n3=standing.UNCLEAR)
    turn(lh, uid(), 1, text, remember=True, heard=[habit(GUITAR)])
    assert all("除了下周" in x and rule is None for x, rule in governs(env).items()) and "除了下周" in ends(env)


def test_two_rules_and_one_found_are_asked_about_in_the_programs_own_words(lh, env):  # noqa: F811
    """说了两样、只摘出一样：问他，问话由程序写在回答的末尾，不让回答的模型改说法；他说「对」，两样都记。"""
    conv, two = uid(), ("没说几点的提醒都定在晚上八点", "每天最多找我三次")
    turn(lh, conv, 1, "，".join(two), remember=True, heard=sets(two[0]))
    said = ends(env)
    assert governs(env) == {} and all(f"「{x}」" in said for x in two) and said.endswith("都照着办，对吗？") and "你说的" in said and "他" not in said
    turn(lh, conv, 2, "对", heard=sets(*two))
    assert {k: v["kind"] for k, v in governs(env).items()} == dict(zip(two, ("time", "daily")))


STAY = f"{EIGHT}，我妈来住的那阵子"


def told(lh, env, text: str, conv: str, heard: list[dict]) -> tuple[dict, int]:  # noqa: F811
    """真的入口走一遍，云端没有备好的回答：（那一轮的留底，问了云端几次）。"""
    lh.local.remember, lh.local.answers[REMEMBER], n = True, {"items": heard}, len(lh.cloud.bodies)
    got = follow(lh.client().send(conv, uid(), text))
    lh.local.remember = False
    assert got["end"]["type"] == "done", got["end"]
    return env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'conversation' = %s AND payload->>'status' = 'done' ORDER BY seq DESC LIMIT 1", conv), len(lh.cloud.bodies) - n


def test_the_programs_words_are_the_whole_answer_when_nothing_else_is_asked(lh, env):  # noqa: F811
    """他说的就这一样，要问他的由程序问：不问回答的模型，什么都不发；他答「对」，照样认得出答的是它。"""
    conv = uid()
    asides(lh, n1=standing.UNCLEAR, n2=standing.ONLY)
    reads(lh, rest=[1, 2])
    p, sent = told(lh, env, STAY, conv, sets(EIGHT))
    assert sent == 0 and p["answered_by"] == "local" and p["answer"] == p["ask"]["said"] and p["answer"].endswith("对吗？") and p["local_note"] is None and not any(governs(env).values())
    lh.cloud.answers.append(["好的。"])
    told(lh, env, "对", conv, [habit(STAY)])
    assert "我妈来住的那阵子" in "".join(governs(env))


@pytest.mark.parametrize("more", ["。明天几点开会", "，明天几点开会？", "。把昨天的会议总结一下", "\n把昨天的会议总结一下"])
def test_another_request_beside_it_is_still_answered(lh, env, more):  # noqa: F811
    """同一句里还有别的要答的：照常去答，备注里只有一行叫它别提；程序的话还在末尾。程序把他整句话都引了，也不当成全答了。"""
    asides(lh, n1=standing.UNCLEAR, n2=standing.ONLY, n3=standing.UNCLEAR)
    reads(lh, rest=[1, 2, 3])
    lh.local.keywords = ["会议"]
    lh.cloud.answers.append(["会议是十点。"])
    p, sent = told(lh, env, STAY + more, uid(), sets(EIGHT))
    assert sent == 1 and p["answer"] == f"会议是十点。\n\n{p['ask']['said']}" and p["local_note"] == remember.QUIET


def test_the_closing_words_always_stand_last():
    """回答的模型自己也写了这一句：不看它写了什么，程序的照接在最后，他答的就是最后这一句。"""
    for answer in ("好的。", "好的。是以后都这样，还是只这一次？", ""):
        rec = {"ask": {"said": "是以后都这样，还是只这一次？"}}
        assert (answer + gateway.asking(rec, answer)).endswith("是以后都这样，还是只这一次？") and rec["ask"]["t_ms"]
    assert gateway.asking({"ask": None}, "好的。") is None


def test_a_prohibition_in_its_own_sentence_is_kept_whatever_it_is_called(lh, env):  # noqa: F811
    """另说一句的不许，单独问的时候说成了条件：那一条钟点不照着办，不许的照记、照守。"""
    asides(lh, n2=standing.ONLY)
    reads(lh, item(1, kind=DO), item(2))
    turn(lh, uid(), 1, f"{EIGHT}。以后别给房东打电话", remember=True, heard=[*sets(EIGHT), habit("以后别给房东打电话")])
    with env.pool.connection() as conn:
        assert [e["line"] for e in memory.governing(conn) if memory.banned(e)] and not any(e["rule"] for e in memory.governing(conn))


@pytest.mark.parametrize("beside", ["我妈的事", "我出差那几天", "就是复诊那些"])
def test_a_reason_in_its_own_sentence_is_named_too(lh, env, beside):  # noqa: F811
    """当成了原因的一段在另一整句里、没跟着记的：也说出来。"""
    reads(lh, item(1, kind=DO), rest=[2])
    note = turn(lh, uid(), 1, f"{EIGHT}。{beside}", remember=True, heard=sets(EIGHT))
    assert any(governs(env).values()) and f"「{beside}」我当是在说为什么" in note, note


def test_a_condition_written_by_hand_is_asked_again_too(lh, env):  # noqa: F811
    """他亲手写的一句也一样。"""
    asides(lh, n1=standing.ONLY)
    reads(lh, item(2, kind=DO), rest=[1])
    line = f"我妈的事，{EIGHT}"
    keep(lh, lh.client(), line)
    assert governs(env) == {line: None} and [h["terms"]["on"] for h in heads(env).values()] == ["我妈的事"]
    lh.wait(lambda: any("我自己认不准" in p["text"] for p in proactive(env)))          # 入口自己也在后台认，说这一句的可能是它


@pytest.mark.parametrize("order, says", [(item(1, 2, kind=DO, now=TAKEN_BACK), "又收回了"), (item(1, kind=DO), "没看准"), (item(1, 2, kind=DO, long=ONCE), "没看准")])
def test_taking_it_back_is_no_rule(lh, env, order, says):  # noqa: F811
    """「我反悔了」：收回了的不记。漏了的一段既不是条件也没说不相干，照不了。"""
    reads(lh, order)
    note = turn(lh, uid(), 1, f"{EIGHT}，我反悔了", remember=True, heard=sets(EIGHT))
    assert not any(governs(env).values()) and (says in note or "先照旧" in note)


@pytest.mark.parametrize("reason", ["明天我要早起", "下周起我上早班"])
def test_a_day_in_the_reason_does_not_date_the_rule(lh, env, reason):  # noqa: F811
    """旁边那几个字里说着哪天，模型说不相干：不把规矩当成从那天起、只到那天的，也不照着办。"""
    reads(lh, item(1, kind=DO), rest=[2])
    turn(lh, uid(), 1, f"{EIGHT}，{reason}", remember=True, heard=sets(EIGHT))
    assert governs(env) == {f"{EIGHT}，{reason}": None}


def test_a_reminder_beside_a_rule_is_another_matter(lh, env):  # noqa: F811
    """「明天下午三点提醒我看牙，以后没说几点的……」：看牙不是在说为什么，那一条规矩照记，不带着它，也不只到明天。"""
    reads(lh, item(2, kind=DO), rest=[1])
    turn(lh, uid(), 1, f"明天下午三点提醒我看牙，以后{EIGHT}", remember=True, heard=sets(EIGHT))
    assert governs(env) == {EIGHT: {"kind": "time", "at": "20:00"}}


@pytest.mark.parametrize("heard_", ["rule", "none"])
def test_a_rule_with_a_sentence_nobody_accounts_for_says_how_to_say_it(lh, env, heard_):  # noqa: F811
    """另一整句没有着落，规矩先不照办，记下的一句里也有那几个字：告诉他单独说哪一句就行。模型没说它在定哪一样的，也照程序读到的那一样说，不会出错。"""
    reads(lh, item(1, kind=DO))
    note = turn(lh, uid(), 1, f"以后{EIGHT}。爸妈来住几天", remember=True, heard=sets(EIGHT) if heard_ == "rule" else [habit(EIGHT)])
    assert governs(env) == {f"以后{EIGHT}。爸妈来住几天": None} and f"单独说「以后{EIGHT}」" in note and "出错" not in note, note


def test_nothing_is_a_rule_while_a_day_is_left_over(lh, env):  # noqa: F811
    """模型说不相干的一段里说着哪几天的：不照着办。"""
    reads(lh, item(1, kind=DO), rest=[2])
    turn(lh, uid(), 1, f"{EIGHT}，我周末不在家", remember=True, heard=sets(EIGHT))
    assert not any(governs(env).values())


# ───────────── 他不许找他的 ─────────────

@pytest.mark.parametrize("old, text, order", [
    (HOURS, "只在早上 9 点到晚上 11 点找我，我放假那几天", item(1, on=[2], kind=DO)), (NO_CALLS, "我值夜班那几天，晚上 8 点到早上 4 点可以找我", item(2, on=[1], kind=MAY)),
    (NO_CALLS, "我值班那几天，只在晚上 8 点到早上 4 点找我", item(2, on=[1], kind=DO)), (NO_CALLS, "早上 7 点到晚上 11 点可以找我，我出差那几天", item(1, on=[2], kind=MAY))])
@pytest.mark.parametrize("named", [False, True])
def test_a_conditional_line_never_loosens_a_ban(lh, env, old, text, order, named):  # noqa: F811
    """有条件的一句放不开他不许的，模型说换掉也不算数：以前那条照旧，每一天都是。"""
    keep(lh, lh.client(), old)
    was = window(env, WEEK[0])
    reads(lh, order)
    short = text.split("，")[order["what"][0] - 1]
    note = turn(lh, uid(), 1, text, remember=True, heard=[{**x, "replaces": "h1" if named else None} for x in sets(short)])
    assert old in active(heads(env)) and {window(env, d) for d in WEEK} == {was}, note
    assert text in active(heads(env)) and "改成" not in note, note


def test_a_ban_added_by_hand_stands_beside_a_conditional_line(lh, env):  # noqa: F811
    """App 里写的也一样：条件认不出的一句不照着办，说一声该怎么写。"""
    c = lh.client()
    keep(lh, c, NO_CALLS, "以后别主动找我")
    lh.local.answers[STANDING] = lambda p: {"items": [item(2, on=[1], kind=MAY) if "可以找我" in p else item(1, on=[2], kind=DO)], "rest": []}
    keep(lh, c, "我值夜班那几天，晚上 8 点到早上 4 点可以找我", "每天最多找我 2 次，我值班那几天")
    assert [governs(env)[x] for x in ("我值夜班那几天，晚上 8 点到早上 4 点可以找我", "每天最多找我 2 次，我值班那几天")] == [None, None]
    assert {window(env, d) for d in WEEK} == {(9, 21)} and {daily(env, d) for d in WEEK} == {0}
    told = [p["text"] for p in proactive(env)]
    assert sum("每天最多找我 2 次，我值班那几天" in x for x in told) == 1, told


@pytest.mark.parametrize("text, order", [("我出差那几天，别主动找我", item(2, on=[1])), ("我值夜班那几天，只在下午 4 点到晚上 11 点找我", item(2, on=[1], kind=DO))])
def test_a_ban_for_some_days_is_not_a_ban_for_every_day(lh, env, text, order):  # noqa: F811
    reads(lh, order)
    note = turn(lh, uid(), 1, text, remember=True, heard=sets(text.split("，")[1]))
    assert governs(env) == {text: None} and "先照旧" in note and {daily(env, d) for d in WEEK} == {3} and {window(env, d) for d in WEEK} == {(9, 21)}


# ───────────── 到哪天为止 ─────────────

def day_name(d: date) -> str:
    return "周" + "一二三四五六日"[d.weekday()]


@pytest.mark.parametrize("what, rule", [("别主动找我", {"kind": "daily", "n": 0}), ("每天最多找我一次", {"kind": "daily", "n": 1}), (EIGHT, {"kind": "time", "at": "20:00"})])
@pytest.mark.parametrize("whole", [False, True])
def test_until_friday_is_an_end_not_every_friday(lh, env, what, rule, whole):  # noqa: F811
    """「到周六，别主动找我」：从今天起到那天，过了就不是了。不是每个周六。"""
    end = WEEK[2]
    text = f"到{day_name(end)}，{what}"
    turn(lh, uid(), 1, text, remember=True, heard=[{**habit(text if whole else what), "rule": answered(what)}])
    assert list(governs(env).values()) == [rule] and lh.local.asked(STANDING) == []
    (h,) = heads(env).values()
    with env.pool.connection() as conn:
        ways = rules.Ways(memory.governing(conn))
        assert [d <= end for d in WEEK] == [ways(rule["kind"], d).habit is not None for d in WEEK], h["line"]


def test_until_a_day_beside_a_reason(lh, env):  # noqa: F811
    """到哪天写得进那一句的，不算认不出的条件。"""
    text = f"到{day_name(WEEK[2])}，别主动找我，我在布展"
    reads(lh, item(2, on=[1]), rest=[3])
    turn(lh, uid(), 1, text, remember=True, heard=sets("别主动找我"))
    assert [daily(env, d) for d in WEEK] == [0, 0, 0, 3, 3, 3, 3]
    assert all("我在布展" in x for x in active(heads(env)))


# ───────────── 他说了几样，就要有几样 ─────────────

BOTH = "没说几点的提醒都定在上午 11 点，但学习的定在 9 点"


def test_the_exception_is_recorded_with_its_default(lh, env):  # noqa: F811
    turn(lh, uid(), 1, BOTH, remember=True, heard=sets("没说几点的提醒都定在上午 11 点", "学习的提醒，没说几点的定在早上 9 点"))
    assert [*governs(env).values()] == [{"kind": "time", "at": "11:00"}, {"kind": "time", "at": "09:00", "on": {"about": "学习"}}]


@pytest.mark.parametrize("heard", [["没说几点的提醒都定在上午 11 点"], ["没说几点的提醒都定在上午 11 点", "学习的定在 9 点"], ["学习的提醒，没说几点的定在早上 9 点"], []])
def test_never_the_default_without_its_exception(lh, env, heard):  # noqa: F811
    """模型漏摘了一样、有一样对不上：一样都不当规矩记，放在一问里问他；他说对，两样一起记。"""
    conv = uid()
    note = turn(lh, conv, 1, BOTH, remember=True, heard=[{**habit(x), "rule": answered(x) if rules.read(x) else rules.NONE} for x in heard],
                answer="没说几点的提醒，以后都定在上午 11 点、学习的定在 9 点，对吗？")
    assert not any(governs(env).values())
    assert "没说几点的提醒都定在上午 11 点" in note and "学习" in note and note.count("对吗？") == 1
    turn(lh, conv, 2, "对")
    assert [r for r in governs(env).values() if r] == [{"kind": "time", "at": "11:00"}, {"kind": "time", "at": "09:00", "on": {"about": "学习"}}]


def test_an_exception_the_program_cannot_read_stops_the_default(lh, env):  # noqa: F811
    """两整句，后一句的例外认不出：平常的那条也不先照着办。"""
    reads(lh, item(1, kind=DO), item(2, kind=DO))
    turn(lh, uid(), 1, f"{EIGHT}。考试周的定在 9 点。", remember=True, heard=[*sets(EIGHT), {**habit("考试周的定在 9 点"), "rule": {**rules.NONE, "kind": "time", "at": "21:00"}}])
    assert not any(governs(env).values())


def test_another_matter_in_the_message_does_not_stop_a_rule(lh, env):  # noqa: F811
    """别的一整句说的是另一件事、看准了的，再问一次也说是另一件：不碍着。"""
    asides(lh, n2=standing.APART)
    reads(lh, item(1, kind=DO), item(2))
    turn(lh, uid(), 1, f"{EIGHT}。以后别给房东打电话。", remember=True, heard=[*sets(EIGHT), habit("以后别给房东打电话")])
    assert governs(env) == {EIGHT: {"kind": "time", "at": "20:00"}, "以后别给房东打电话": None}


# ───────────── 新说的平常的一条 ─────────────

def test_a_new_default_replaces_the_old_one_with_exceptions(lh, env):  # noqa: F811
    """以前平常的那条带着「学习除外」：新说了平常的就换掉它，备注说清换掉的是哪一句、哪几条例外还在。"""
    c = lh.client()
    keep(lh, c, "没说几点的提醒都定在早上 8 点，学习除外", "周末没说几点的提醒定在上午 11 点")
    note = turn(lh, uid(), 1, "没说几点的提醒都定在上午 10 点", remember=True, heard=sets("没说几点的提醒都定在上午 10 点"))
    assert active(heads(env)) == ["周末没说几点的提醒定在上午 11 点", "没说几点的提醒都定在上午 10 点"]
    assert "换掉以前记的「没说几点的提醒都定在早上 8 点，学习除外」" in note and "周末的还照上午 11 点" in note
    (rid,) = remind(lh, c, "交电费", on(2))
    assert at(env, rid) == "10:00"


def test_a_ban_with_an_exception_is_not_a_default():
    """他不许的，带着例外的也只认一样的范围。"""
    old = {"line": "别主动找我，周末除外", "rule": rules.read("别主动找我，周末除外")}
    assert old["rule"] and not rules.over({"line": "每天最多找我 3 次", "rule": rules.read("每天最多找我 3 次")}, old)


# ───────────── 只看字 ─────────────

@pytest.mark.parametrize("line, on_", [
    ("以后凡是没说几点的提醒都定在早上 8 点", None), ("要是周末，没说几点的提醒定在早上 8 点", {"days": [5, 6]}), ("如果是学习的提醒，没说几点的定在早上 8 点", {"about": "学习"}),
    ("周六日语课的提醒，没说几点的定在早上 8 点", {"days": [5], "about": "日语课"}), ("周三五金店的提醒，没说几点的定在早上 8 点", {"days": [2], "about": "五金店"}), ("周六日没说几点的提醒定在早上 8 点", {"days": [5, 6]})])
def test_what_the_line_is_about(line, on_):
    assert rules.read(line) == {"kind": "time", "at": "08:00", **({"on": on_} if on_ else {})}


@pytest.mark.parametrize("line", ["周末休息，没说几点的提醒定在上午 11 点", "到周五，没说几点的提醒定在上午 11 点", "我妈的事，没说几点的提醒定在上午 11 点", "没说几点的提醒定在上午 11 点，我老婆的还是 9 点",
                                  "没说几点的提醒定在上午 11 点，我白天在布展", "因为要接孩子，没说几点的提醒定在上午 11 点"])
def test_words_nobody_asked_about_are_never_dropped(line):
    """旁边的话没问过是条件还是原因：读不出；问过了没有条件的才算。"""
    ok = {"kind": standing.DO, "on": None, "but": None}
    assert rules.read(line) is None and rules.mixed(line) and rules.read(line, standing.NO_TERMS) is None and rules.read(line, {**ok, "on": "我妈的事"}) is None
    assert (rules.read(line, ok) is None) == ("周" in line)                      # 说着哪几天的，不当只是在说为什么
    assert ALWAYS == "以后都算"
