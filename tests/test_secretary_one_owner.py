"""他一句话的每一小句归一步（remember.Owners）：在定以后怎么办的归记忆，成了提醒的、改了提醒的归提醒，别的归记忆；两头都不记两遍，也不漏。给他的备注是什么、归谁说，在写它的地方就定了（remember.Note）。
人和事全是编的。"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from test_secretary import ASKED, CORRECT, LASTING, ORDERS, uid
from test_secretary_learn import heads
from test_secretary_memory import fact, habit, lh, say  # noqa: F401
from test_secretary_orders_kept import item, reads
from test_secretary_proactive import local, proactive, reminders  # noqa: F401
from test_secretary_remembered import active, forget, kept, noted, ordered, turn
from test_secretary_rules_beside import ELEVEN, GUITAR, governs, sets, told
from test_secretary_scope import at, remind, timed

from local_helper.secretary import again, plain, remember, rules
from local_helper.secretary.remember import NO_ORDER, REMINDS, RULES
from local_helper.secretary.standing import DO


def day(weekday: int) -> datetime:
    """下一个星期几（0 是周一；今天不算）。"""
    d = datetime.now().astimezone() + timedelta(days=1)
    return d + timedelta(days=(weekday - d.weekday()) % 7)


def live(env) -> list[dict]:
    return [r for r in reminders(env) if r["status"] == "active"]


# --- 在定以后怎么办的，归记忆

@pytest.mark.parametrize("found", [[], [{"what": "练吉他", "when": "上午十一点", "repeat": "每个周末"}]])
def test_a_rule_about_reminders_is_his_rule_not_a_reminder(lh, env, found):  # noqa: F811
    """「以后周末练吉他的提醒，没说几点就定在上午十一点」：照他的原话记成规矩，筛提醒的摘出一条也不建、也不问；不问本机模型它是不是一条提醒。下一条周末练吉他、没说几点的，定在十一点，说得出是照哪一条定的；
    说了几点的、别的事、平日的，都不照它。"""
    note = turn(lh, uid(), 1, GUITAR, remember=True, heard=[habit(GUITAR)], remind=found, same=[GUITAR])
    assert governs(env) == {GUITAR: ELEVEN} and not live(env) and "没另记" not in note and lh.local.asked(ORDERS) == [], note
    assert kept(env)["owners"] == {"rule": [1, 2], "made": [], "changed": [], "wait": [], "dropped": [], "when": [], "placed": True}
    c, sunday = lh.client(), f"{day(6).month}月{day(6).day}号"
    (rid,) = remind(lh, c, "练吉他", sunday, {rules.topic(ELEVEN["on"]): "是"})
    assert at(env, rid) == "11:00" and GUITAR in str(timed(c, rid))
    (other,), (hour,) = remind(lh, c, "交水费", sunday), remind(lh, c, "练吉他和弦", f"{sunday}下午四点")
    (monday,) = remind(lh, c, "练吉他音阶", f"{day(0).month}月{day(0).day}号")
    assert at(env, hour) == "16:00" and "11:00" not in (at(env, other), at(env, monday))


def test_a_reminder_beside_his_rule_is_still_made(lh, env):  # noqa: F811
    """「以后没说几点的都定在十一点，周日提醒我练吉他」：规矩和提醒都有，一样一份。"""
    rule = "以后没说几点的都定在十一点"
    note = turn(lh, uid(), 1, f"{rule}，周日提醒我练吉他", remember=True, heard=sets(rule), remind=[{"what": "练吉他", "when": "周日", "repeat": None}])
    assert [r["text"] for r in live(env)] == ["练吉他"] and [(r["kind"], r["at"]) for r in governs(env).values() if r] == [("time", "11:00")] and lh.local.asked(ORDERS) == [], (note, governs(env))


@pytest.mark.parametrize("line", ["以后每个周末上午十一点提醒我练吉他", "每个周末上午十一点练吉他"])
def test_a_repeating_reminder_is_only_a_reminder(lh, env, line):  # noqa: F811
    """「以后每个周末上午十一点提醒我练吉他」：一条提醒，不另记习惯。"""
    turn(lh, uid(), 1, "以后每个周末上午十一点提醒我练吉他", remember=True, heard=[habit(line)], remind=[{"what": "练吉他", "when": None, "repeat": "每个周末上午十一点"}])
    assert [r["text"] for r in live(env)] == ["练吉他"] and governs(env) == {} and lh.local.asked(ORDERS) == []
    assert kept(env)["theirs"] == [{"kind": "chat.habit", "clauses": [1], "why": "made", "kept": []}]


# --- 成了提醒的一句：他的事照记

def test_what_a_new_reminder_says_about_somebody_is_still_remembered(lh, env):  # noqa: F811
    """「提醒我周五给住在利兹的妹妹打电话」：建提醒，妹妹住在利兹也记着。"""
    turn(lh, uid(), 1, "提醒我周五给住在利兹的妹妹打电话", remember=True, heard=[fact("妹妹住在利兹", "其他", ("妹妹", "人物"))], remind=[{"what": "给妹妹打电话", "when": "周五", "repeat": None}])
    (line,) = active(heads(env))
    assert "住在利兹" in line and "妹妹" in line and len(live(env)) == 1 and kept(env)["theirs"] == []


# --- 改了提醒的一句：改了就是全部，习惯、事实都不记

def guitar(lh, env) -> dict:  # noqa: F811
    """已经有一条周日上午十点练吉他的提醒。"""
    turn(lh, uid(), 1, "周日上午十点提醒我练吉他", remind=[{"what": "练吉他", "when": "周日上午十点", "repeat": None}])
    (r,) = live(env)
    return r


@pytest.mark.parametrize("text,heard,want,theirs", [
    ("周日的练吉他改到周六", [fact("练吉他改到周六", "日程")], [], [1]),
    ("周日的练吉他改到周六", [habit("练吉他改到周六")], [], [1]),
    ("练吉他改到周六，因为周日我要上班了", [fact("周日要上班", "日程")], ["周日要上班"], None),
    ("练吉他改到周六，因为周日我要上班了", [fact("练吉他改到周六，因为周日要上班", "日程")], ["因为周日我要上班了"], [1]),
    ("周日的练吉他改到周六，以后周日我要去教堂", [fact("练吉他改到周六", "日程"), fact("周日要去教堂", "日程")], ["周日要去教堂"], [1])])
def test_a_changed_reminder_leaves_only_what_else_he_said(lh, env, text, heard, want, theirs):  # noqa: F811
    """没另记的，这一轮的留底里写着是哪几小句、为什么。"""
    r = guitar(lh, env)
    turn(lh, uid(), 1, text, remember=True, points=[{"target": "r1", "action": "retime", "when": "周六"}], heard=heard)
    (now,) = live(env)
    assert now["due_ms"] != r["due_ms"] and datetime.fromtimestamp(now["due_ms"] / 1000).weekday() == 5
    assert active(heads(env)) == [plain.dated(x, date.today()) for x in want], kept(env)          # 「周日」离了今天说不通，后面写着哪天说的
    assert [(x["clauses"], x["why"]) for x in kept(env)["theirs"]] == ([(theirs, "changed")] if theirs else []) and lh.local.asked(ORDERS) == []


@pytest.mark.parametrize("text,when", [("以后练吉他都改到周六", "周六"), ("练吉他以后都改到早上八点半", "早上八点半")])
def test_a_lasting_change_of_a_repeating_reminder_is_not_a_second_habit(lh, env, text, when):  # noqa: F811
    """「以后练吉他都改到周六」：改的是那条提醒，从此都这样；不另记一条习惯、一件事实。"""
    turn(lh, uid(), 1, "每周日上午十点提醒我练吉他", remind=[{"what": "练吉他", "when": None, "repeat": "每周日上午十点"}])
    turn(lh, uid(), 1, text, remember=True, points=[{"target": "r1", "action": "retime", "when": when}], heard=[habit(text), fact(text.replace("以后", ""), "日程")])
    assert active(heads(env)) == [] and [x["why"] for x in kept(env)["theirs"]] == ["changed", "changed"], kept(env)


@pytest.mark.parametrize("text,heard,want,left,why", [
    ("我最近不上夜班了", "最近不上夜班", ["最近不上夜班"], 1, "wait"),
    ("上夜班的提醒取消吧", "上夜班的提醒取消", [], 0, "changed"),
    ("上夜班的提醒取消吧，我换到白班了", "换到白班了", ["换到白班了"], 0, "changed")])
def test_a_clause_is_the_change_only_if_it_changed_something(lh, env, text, heard, want, left, why):  # noqa: F811
    """模型都当成取消提醒：只是一件事实的，程序不动那条提醒、只问他，那件事照记；真取消了的，不另记；一句里两样都有的，提醒取消，那件事也记。"""
    conv = uid()
    turn(lh, conv, 1, "每周一晚上八点提醒我上夜班", remind=[{"what": "上夜班", "when": None, "repeat": "每周一晚上八点"}])
    note = turn(lh, conv, 2, text, remember=True, points=[{"target": "r1", "action": "cancel"}], heard=[fact(heard, "日程")])
    assert len(live(env)) == left and [plain.undated(x) for x in active(heads(env))] == want, (note, kept(env))
    assert kept(env)["owners"][why] == [1] and ("「上夜班」没动" in note) == bool(left), note


@pytest.mark.parametrize("text,when,habit,same,want", [
    ("交水电费的事，没说几点以后就中午十二点提醒我", "中午十二点", "交水电费的事没说几点的提醒定在中午十二点", False, 1),
    ("以后有空的时候提醒我交水电费", "有空的时候", "以后有空的时候提醒交水电费", True, 0)])
def test_a_clause_that_only_led_to_a_question_about_a_new_reminder_is_still_read(lh, env, text, when, habit, same, want):  # noqa: F811
    """摘成了一条提醒、没说哪一天，只问了他：那一句里定以后怎么办的照记；本机模型说就是那条提醒的，不另记。提醒那一问照旧。"""
    line = text if not same else habit
    note = turn(lh, uid(), 1, text, remember=True, remind=[{"what": "交水电费", "when": when}], heard=sets(line), same=(line,) if same else ())
    assert live(env) == [] and len(active(heads(env))) == want and "「交水电费」" in note, (note, kept(env))
    assert kept(env)["owners"]["made"] == [] and kept(env)["owners"]["wait"], kept(env)["owners"]


# --- 办了的一句归那条提醒，它的原因留在更正里；别的几句说了什么，才照那几句记

DONE = {                                             # 他怎么说的、认改动的、筛提醒的各看出什么
    "改了时间": ("遛狗那条改到晚上七点半", {"action": "retime", "when": "晚上七点半"}, None), "取消了": ("遛狗那条取消吧", {"action": "cancel"}, None),
    "改了写法": ("遛狗那条改成遛狗和倒垃圾", {"action": "reword", "what": "遛狗和倒垃圾"}, None), "新建的": ("明天晚上七点半提醒我洗车", None, {"what": "洗车", "when": "明天晚上七点半", "repeat": None}),
    "只问了他": ("遛狗那条换个时间", {"action": "retime", "when": None}, None)}
BESIDE = {                                           # 旁边的一句，它是什么
    "原因": ("我下午要去开会", None), "带着时候的原因": ("天热的时候地面太烫", None), "一直这样的原因": ("我一般吃完晚饭才有空", None), "别人的事": ("我妹妹对狗毛过敏", fact("妹妹对狗毛过敏", "健康", ("妹妹", "人物"))),
    "另一条做法": ("以后出门前都提醒我带水", habit("出门前都提醒带水")), "没有别的": ("", None)}


@pytest.mark.parametrize("model", ["看得准", "都当成做法"])
@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize("beside", BESIDE)
@pytest.mark.parametrize("act", DONE)
def test_a_mere_change_is_never_a_habit(lh, env, monkeypatch, act, beside, found, model):  # noqa: F811
    """摘的那一步把整句当成一条习惯（看不准的，原因也另摘成一条）：建了、改了、取消了的那一句说的，一个字都不进记着的事，不管本机模型后来怎么看它、那条更正查不查得到（found）；改它的原因不记成习惯，留在更正里；
    别人的事照记，另一句定的做法只照那一句记，一样只记一遍。新建的、只问了他的，没有更正可查：看得准的模型说了算，看不准的，也只会记那另一句他自己的字。"""
    said, change, made = DONE[act]
    words, item_ = BESIDE[beside]
    conv, text = uid(), f"{said}，{words}" if words else said
    turn(lh, conv, 1, "1月6号下午五点提醒我遛狗", remind=[{"what": "遛狗", "when": "1月6号下午五点", "repeat": None}])
    if beside == "另一条做法":
        reads(lh, item(2, kind=DO), rest=[1])
    if not found:
        monkeypatch.setattr(again, "changes", lambda *_: [])

    def looks(prompt: str) -> dict:
        return {n: RULES if model == "都当成做法" or "带水" in x else REMINDS if said[:2] in x or said[-4:] in x else NO_ORDER for n, x in ordered(prompt)[1]}
    note = turn(lh, conv, 2, text, remember=True, points=[{"target": "r1", **change, "reason": words if "原因" in beside else None}] if change else [], remind=[made] if made else [], same=looks,
                heard=[habit(text), *([item_] if item_ else [habit(words)] if words and model == "都当成做法" else [])])
    lines = [(e["kind"], e["line"]) for e in heads(env).values() if e["status"] == "active"]
    habits, facts = [x for k, x in lines if k == "chat.habit"], [x for k, x in lines if k == "chat.fact"]
    assert len(facts) == (beside == "别人的事"), (lines, note)
    if act == "只问了他" and model == "都当成做法" and not words:          # 整句都在问他的：模型说是另外的做法，照记
        return
    assert not [x for x in habits if any(w in x for w in ("七点半", "取消", "倒垃圾", "换个时间"))], (habits, note)
    if beside == "另一条做法":
        assert len(habits) == 1 and "带水" in habits[0], (habits, note)
    elif model == "看得准" or act not in ("新建的", "只问了他"):
        assert habits == [], (habits, note, kept(env))
    if act not in ("新建的", "只问了他"):
        assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.correction'") == 1


# --- 备注是什么，在写它的地方定，不从字里认

@pytest.mark.parametrize("his", ["前台请问他要找谁", "他说不用再问", "不用特意跟他说的那扇门", "说一声对吗"])
def test_his_own_words_never_decide_how_a_note_is_sorted(lh, env, his):  # noqa: F811
    """他的原话里有「请问他」「不用再问」「对吗？」这样的字，引的时候一个字不改；有没有这些字，是不是要问他、归谁说，都一样。"""
    def sort(words: str) -> tuple[list[str], str]:
        line = f"没说几点的提醒都定在晚上 8 点，{words}"
        note = turn(lh, uid(), 1, f"{line}，每天最多找我三次", remember=True, heard=sets("没说几点的提醒都定在晚上 8 点"))
        assert words in note, note
        rows, marked = [x.replace(words, "#") for x in note.splitlines()], kept(env)["open"]
        forget(lh)
        return rows, [x["lack"] for x in marked]
    assert sort(his) == sort("楼下那扇绿色的门")


def test_what_the_program_says_to_him_calls_him_you(lh, env):  # noqa: F811
    """程序自己跟他说的一句，说的是「你」；他的原话里的「他」照旧。"""
    conv = uid()
    turn(lh, conv, 1, "没说几点的提醒都定在晚上 8 点，每天最多找我三次，他来的那天", remember=True, heard=sets("没说几点的提醒都定在晚上 8 点", "每天最多找我三次"))
    said = noted(env, conv)
    assert "他来的那天" in said and "他" not in said.replace("他来的那天", ""), said


# --- 只这一次、记错了、从此变了

HOTEL = "这趟出差住的是快捷酒店"


@pytest.mark.parametrize("how", ["这一次", "看不出", "记错了"])
def test_this_trip_does_not_change_where_he_usually_stays(lh, env, how):  # noqa: F811
    """「这趟出差住的是快捷酒店」：记着的「出差住公寓」不动，最多问一句；模型说是「记错了」，他没说哪里不对，也一样。"""
    conv = uid()
    turn(lh, conv, 1, "我出差住公寓", remember=True, heard=[fact("出差住公寓", "其他")])
    lh.local.answers[LASTING] = {"how": how}
    turn(lh, conv, 2, HOTEL, remember=True, heard=[fact("出差住快捷酒店", "其他", replaces="f1")])
    assert active(heads(env)) == ["出差住公寓"] and [x["lack"] for x in kept(env)["open"]] == [remember.INSTEAD] and noted(env, conv).count("吗？") == 1, noted(env, conv)


@pytest.mark.parametrize("points,text,said", [(True, HOTEL, "没看准你是不是要改它"), (False, HOTEL, None), (False, "牙医约的是十点半", None), (False, f"不对，{HOTEL}", "你说不对"), (True, f"不对，{HOTEL}", "你说不对")])
def test_he_is_not_told_he_said_it_was_wrong_when_he_did_not(lh, env, points, text, said):  # noqa: F811
    """他没说记着的一条不对，只是说了和它像的一件事：不动，问他是不是要改，不说成「你说不对」。他说了不对的，才这么说。"""
    conv = uid()
    turn(lh, conv, 1, "我出差住公寓", remember=True, heard=[fact("出差住公寓", "其他")])
    note = turn(lh, conv, 2, text, points=[{"target": "f1", "action": "undo"}] if points else [])
    assert active(heads(env)) == ["出差住公寓"] and (said in note if said else "出差住公寓" not in note) and ("你说不对" in note) == (said == "你说不对"), note


def test_what_he_says_was_wrong_is_replaced_and_never_was(lh, env):  # noqa: F811
    """「不对，是核桃不是花生」：换掉，旧的一句不算「以前是这样」。"""
    conv, lh.local.answers[LASTING] = uid(), {"how": "记错了"}
    turn(lh, conv, 1, "佟芷兮对花生过敏", remember=True, heard=[fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    note = turn(lh, conv, 2, "不对，是核桃不是花生", remember=True, heard=[fact("佟芷兮对核桃过敏", "健康", ("佟芷兮", "人物"), replaces="f1")])
    (old,) = [e for e in heads(env).values() if e["status"] == "replaced"]
    assert active(heads(env)) == ["佟芷兮对核桃过敏"] and old["ended"] is None, note


def test_what_changed_from_now_on_did_hold_before(lh, env):  # noqa: F811
    """对照：从此变了的，旧的一句留着是哪天改掉的。"""
    conv = uid()
    turn(lh, conv, 1, "我出差住公寓", remember=True, heard=[fact("出差住公寓", "其他")])
    turn(lh, conv, 2, "我出差改住青旅了", remember=True, heard=[fact("出差住青旅", "其他", replaces="f1")])
    (old,) = [e for e in heads(env).values() if e["status"] == "replaced"]
    assert active(heads(env)) == ["出差住青旅"] and old["ended"] == date.today().isoformat()


@pytest.mark.parametrize("how,changed", [("记错了", False), ("看不出", False), ("变了", True)])
def test_he_mixed_it_up_ends_in_the_change_or_in_one_question(lh, env, how, changed):  # noqa: F811
    """「我记混了，牙医约的是十点半」：换掉，或者问他一句，不会一声不响。"""
    conv = uid()
    turn(lh, conv, 1, "牙医约的是九点", remember=True, heard=[fact("牙医约的是九点", "日程")])
    lh.local.answers[LASTING] = {"how": how}
    said = turn(lh, conv, 2, "我记混了，牙医约的是十点半", remember=True, heard=[fact("牙医约的是十点半", "日程", replaces="f1")])
    now = active(heads(env))
    assert len(now) == 1 and ("十点半" in now[0] and "十点半" in said or "九点" in now[0] and said.count("？") == 1), (now, said)
    assert not changed or "十点半" in now[0]


# --- 要撤的一条没撤、问他的：程序说的就是全部

RULE = "周末倒厨余垃圾的提醒，没说几点就定在早上九点半"


@pytest.mark.parametrize("more,answer", [("", ""), ("，明天几点开会？", "本机答的\n\n")])
def test_taking_a_rule_back_is_asked_about_by_one_voice(lh, env, more, answer):  # noqa: F811
    """「周末倒厨余垃圾那条规矩不要了」：问他要不要撤，问的话由程序说，不再问回答的模型，不会一边问一边说没查到；还问了别的，照样答。他答「对」，撤掉。"""
    conv, c = uid(), lh.client()
    turn(lh, conv, 1, RULE, remember=True, heard=sets(RULE))
    (mid,) = governs(env) and heads(env)
    lh.local.correct, lh.local.answers[CORRECT] = True, {"changes": [{"target": mid, "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
    p, _ = told(lh, env, f"周末倒厨余垃圾那条规矩不要了{more}", new := uid(), [])
    assert p["ask"]["said"].count(f"要不要撤销「{RULE}」？") == 1 and governs(env)[RULE] and p["answer"] == answer + p["ask"]["said"], (p["ask"], p["answer"])
    lh.local.answers[CORRECT] = {"changes": []}
    lh.cloud.answers.append(["好的。"])
    told(lh, env, "对", new, [])
    assert governs(env) == {}


# --- 上一轮问了他，他这一整句只在定以后怎么办：不是在答，那一问接着等

EIGHT = "以后没说几点的都定在早上八点"
WAITS = "上一轮问你的还等着你答："


def hears(lh, env, conv: str, text: str, remind=(), changes=(), heard=()) -> dict:  # noqa: F811
    """真的入口走一轮：定查什么的认出他要提醒、在改；返回这一轮的留底。"""
    lh.local.remind, lh.local.correct = bool(remind), bool(changes)
    lh.local.answers[ASKED], lh.local.answers[CORRECT], lh.cloud.answers[:] = {"reminders": [*remind]}, {"changes": [*changes]}, [["好的。"]]
    p, _ = told(lh, env, text, conv, [*heard])
    lh.local.remind = lh.local.correct = False
    return p


def hand(what: str, when: str | None) -> dict:
    return {"what": what, "when": when, "repeat": None, "until": None}


@pytest.mark.parametrize("asked,first,then,due", [
    ("明天睡觉前提醒我交表", "明天睡觉前", "晚上十点", "22:00"), ("提醒我交表", None, "明天早上七点半", "07:30")])
@pytest.mark.parametrize("rules_", [[EIGHT], [EIGHT, GUITAR]])
def test_a_rule_does_not_use_up_the_question_when_to_remind(lh, env, asked, first, then, due, rules_):  # noqa: F811
    """问了他哪天几点，他下一句（两句）只定了一条规矩：不问本机模型，那件接着等，说一声还等着；他再说几点，提醒就建上。"""
    conv = uid()
    assert "ask" not in hears(lh, env, conv, asked, remind=[hand("交表", first)]) and not live(env)
    n = len(lh.local.asked(ASKED))
    for x in rules_:
        p = hears(lh, env, conv, x, heard=sets(x))
        assert p["ask"]["said"] == f"{WAITS}「交表」还没建提醒，要你说具体哪天几点。" and p["remind_check"]["because"] == "kept"
    assert governs(env).keys() == {*rules_} and not live(env) and len(lh.local.asked(ASKED)) == n
    assert "还没建，等你说清：交表" in str(lh.client().turn(conv, 2)["explain"])
    hears(lh, env, conv, then, remind=[hand("交表", then)])
    (r,) = live(env)
    assert (r["text"], datetime.fromtimestamp(r["due_ms"] / 1000).date(), at(env, r["reminder_id"])) == ("交表", date.today() + timedelta(1), due)


@pytest.mark.parametrize("rule", ["以后开会的提醒，没说几点就定在早上九点", EIGHT])
def test_a_rule_does_not_use_up_the_question_what_to_change(lh, env, rule):  # noqa: F811
    """问了他改到几点，他下一句只定了一条规矩：那条提醒不动，说一声还等着；他再说「改到十点」，改的就是它。"""
    conv = uid()
    hears(lh, env, conv, "明天下午三点提醒我开会", remind=[hand("开会", "明天下午三点")])
    (r,) = live(env)
    change = {"target": "r1", "action": "retime", "what": None, "when": None, "which": None, "once": False, "reason": None}
    hears(lh, env, conv, "开会那条改个时间", changes=[change])
    n = len(lh.local.asked(CORRECT))
    p = hears(lh, env, conv, rule, heard=sets(rule))
    assert p["ask"]["said"].startswith(WAITS) and "开会" in p["ask"]["said"] and p["ask"]["said"].endswith("还没动，要你说改到哪天几点。"), p["ask"]
    assert rule in governs(env) and live(env) == [r] and len(lh.local.asked(CORRECT)) == n
    assert "等你说改到哪天几点" in str(lh.client().turn(conv, 3)["explain"])
    hears(lh, env, conv, "改到上午十点", changes=[{**change, "when": "上午十点"}])
    (now,) = live(env)
    assert now["reminder_id"] == r["reminder_id"] and at(env, now["reminder_id"]) == "10:00"


def test_a_rule_does_not_use_up_the_question_whether_to_take_one_back(lh, env):  # noqa: F811
    """问了他要不要撤一条，他下一句只定了另一条：接着问；他答「对」，撤的是问的那一条。这一句换掉了它的，不再问。"""
    for new, still in ((EIGHT, True), ("以后周末倒厨余垃圾的提醒，没说几点就定在早上十点", False)):
        conv = uid()
        turn(lh, uid(), 1, RULE, remember=True, heard=sets(RULE))
        (mid,) = [k for k, e in heads(env).items() if e["line"] == RULE and e["status"] == "active"]
        hears(lh, env, conv, "周末倒厨余垃圾那条规矩不要了", changes=[{"target": mid, "action": "undo", "what": None, "when": None, "once": False, "reason": None}])
        p = hears(lh, env, conv, new, heard=[{**x, "replaces": None if still else mid} for x in sets(new)])
        assert (p.get("ask") or {"said": ""})["said"] == (f"{WAITS}要不要撤销「{RULE}」？" if still else ""), p
        hears(lh, env, conv, "对")
        assert governs(env).keys() == ({EIGHT} if still else {EIGHT, new})


@pytest.mark.parametrize("before", [None, "明天早上七点提醒我交表"])
def test_a_rule_says_nothing_more_when_nothing_was_asked(lh, env, before):  # noqa: F811
    conv = uid()
    if before:
        hears(lh, env, conv, before, remind=[hand("交表", "明天早上七点")])
    p = hears(lh, env, conv, EIGHT, heard=sets(EIGHT))
    assert not p.get("ask") and p["remind_check"]["because"] is None and WAITS not in p["answer"]


@pytest.mark.parametrize("text", ["谢谢", "好的，明天早上七点"])
def test_polite_words_alone_are_not_a_rule(text):
    assert rules.settled(text, date.today()) == (set(), text)


@pytest.mark.parametrize("text,heard,want", [
    ("周末倒厨余垃圾那条规矩不要了", [habit("周末倒厨余垃圾那条规矩取消，不用再提醒")], []),
    ("周末倒厨余垃圾那条规矩不要了", [fact("周末不用倒厨余垃圾", "其他")], []),
    ("倒厨余垃圾那条不要了", [habit("倒厨余垃圾不用再提醒")], []),
    ("倒厨余垃圾那条不要了，我不对花粉过敏", [habit("倒厨余垃圾不用再提醒"), fact("不对花粉过敏", "其他")], ["不对花粉过敏"]),
    ("周末倒厨余垃圾那条规矩不要了，以后周末上午别给我排事", [habit("以后周末上午别给我排事")], ["以后周末上午别给我排事"])])
def test_taking_a_rule_back_never_leaves_another_one(lh, env, text, heard, want):  # noqa: F811
    """说记着的一条不要了（撤了，或者还在问他）：这一小句归撤的那一步，模型又摘成一条「…取消了」的，不记，也不拿它换掉那一条；同一句里别的照记。"""
    turn(lh, uid(), 1, RULE, remember=True, heard=sets(RULE))
    (mid,) = heads(env)
    turn(lh, conv := uid(), 1, text, remember=True, heard=[{**x, "replaces": mid if x["line"] not in want else None} for x in heard],
         points=[{"target": mid, "action": "undo", "reason": None}])
    now = heads(env)
    assert [e["line"] for i, e in now.items() if i != mid and e["status"] == "active"] == want and now[mid]["replaced_by"] is None, now
    assert now[mid]["status"] == "removed" or f"要不要撤销「{RULE}」？" in noted(env, conv)
