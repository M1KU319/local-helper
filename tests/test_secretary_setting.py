"""他定程序的哪一样，写法程序读不出：本机模型把他话里的字分开抄出来，程序一截一截对过、自己写成一句照办（docs/秘书后台.md「它怎么学」）。同一条规矩怎么说都是同一条；多说一个条件，绝不当没说；他没说的钟点、
抄错了的字，绝不照办。人和事全是编的，模型抄成什么样写在话里：[钟点|value]。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_secretary import ASKED, ORDERS, SETTING, STANDING, uid
from test_secretary_learn import heads
from test_secretary_memory import fact, habit, lh, say  # noqa: F401
from test_secretary_orders_kept import item, reads
from test_secretary_proactive import local, proactive, reminders  # noqa: F401
from test_secretary_remembered import forget, kept, turn
from test_secretary_rules_beside import EIGHT, governs, sets
from test_secretary_scope import at, remind

from local_helper.secretary import asked, memory, plain, rules, setting, standing
from local_helper.secretary.standing import DO

NAMES = {v: k for k, v in setting.KINDS.items()}
FIELDS = ("value", "days", "about", "by")


def said(marked: str) -> tuple[str, dict]:
    """「[练瑜伽|about]没说钟点就[晚上七点|value]」→（他的话，模型抄成的样子）。没标的字，模型一处都没抄。"""
    got = {k: [m[1] for m in re.finditer(rf"\[([^|\]]+)\|{k}\]", marked)] for k in (*FIELDS, "rest", "why", "talk")}
    return re.sub(r"\[([^|\]]+)\|\w+\]", r"\1", marked), {**got, **{k: (got[k] or [None])[0] for k in FIELDS}}


def read(kind: str, marked: str, **wrong) -> setting.Set:
    text, ans = said(marked)
    return setting.check({"what": NAMES[kind], **ans, **wrong}, text)


def clear(got: setting.Set) -> bool:
    """当场照办的那一种：写成了一句，一个字都没有没着落的。"""
    return got.line is not None and not got.lost and not got.odd


YOGA = ("time", {"kind": "time", "at": "19:00", "on": {"about": "练瑜伽"}}, [
    "[以后|talk][练瑜伽|about]的提醒，[要是我没说时间|by]，[都放|talk][晚上七点|value]", "[凡是|talk][练瑜伽|about]，我[没提几点|by]，[一概|talk][晚上七点|value][喊我|talk]",
    "[练瑜伽|about][这种事|talk][忘了报钟点|by][的话|talk]，就[晚上七点整|value]吧", "[没讲时间|by]的[练瑜伽|about]，[统统|talk]给我定[晚上7点|value]", "[练瑜伽|about]我[不说几点|by]，[默认|talk][19点|value]",
    "[将来|talk][练瑜伽|about]没说几点，[你看着就按|talk][晚上七点钟|value]"])
BINS = ("time", {"kind": "time", "at": "09:30", "on": {"days": [5, 6], "about": "倒厨余垃圾"}}, [
    "以后[周末|days][倒厨余垃圾|about]的提醒，[我没说几点的话|by]就定在[早上九点半|value]", "[周六周日|days][倒厨余垃圾|about]，[没带时间|by]，[一律|talk][上午九点半|value]", "[每个周末|days][倒厨余垃圾|about]我[忘了讲几点|by]就[9点半|value]",
    "[倒厨余垃圾|about]，[逢周末|days][没报时间|by]的，[麻烦你|talk][早上九点三十分|value][响一声|talk]", "[双休日|days]的[倒厨余垃圾|about][没写钟点|by]，[早晨九点半|value][叫我|talk]", "[周末|days]要[倒厨余垃圾|about]，[没说清几点|by]，那就[早上9:30|value]"])
ANY = ("time", {"kind": "time", "at": "08:20"}, [
    "以后[没说几点|by]的，都给我放到[早上八点二十|value]", "[没带钟点|by]的提醒[统统|talk][八点二十分|value]", "我[没报时间|by]，你就[早上8:20|value]", "[忘了说几点|by]的一律[早晨八点二十|value]", "往后[不讲时间|by]，[默认|talk][8点20分|value]", "提醒[没写时间|by]，按[早上八点二十|value]算"])
NIGHT = ("evening", {"kind": "evening", "at": "21:00"}, [
    "我[说晚上又没说具体几点|by]的，都按[九点|value]来", "[只讲晚上|by]的提醒，[统统|talk][晚上九点|value]", "[说了晚上没报钟点|by]，就[九点钟|value]", "[光说晚上|by]，[默认|talk][21点|value]", "要是我[讲晚上不讲几点|by]，[晚上9点|value]就行", "[提到晚上没带时间|by]的，[你就|talk][晚上九点整|value]"])
WEEKNIGHT = ("evening", {"kind": "evening", "at": "21:00", "on": {"days": [0, 1, 2, 3, 4], "about": "写周报"}}, [
    "[工作日|days][写周报|about]，我[只说晚上|by]就[九点|value]", "[周一到周五|days]的[写周报|about][光讲晚上|by]，[晚上九点|value]", "[平日|days][写周报|about][说了晚上没说几点|by]的[一概|talk][21点|value]", "[写周报|about]，[工作日|days][只提晚上|by]，[默认|talk][九点钟|value]",
    "[每个工作日|days][写周报|about]要是[只说了晚上|by]，[晚上9点|value][喊我|talk]", "[周一至周五|days][写周报|about][讲了晚上没讲钟点|by]就[九点整|value]"])
LEAD = ("lead", {"kind": "lead", "n": 72}, [
    "以后[有期限|by]的[东西|talk]，[早|talk][三天|value][跟我讲一声|talk]", "[快到期|by]的事[提前|talk][3天|value][告诉我|talk]", "[将来凡有截止日期|by]的，[给我留出|talk][三天|value]", "[带截止|by]的提前[三天|value][喊我|talk]", "[有deadline|by]的，[七十二小时|value]前[响|talk]", "[要赶期限|by]的[任务|talk][往前挪|talk][三天|value][提醒|talk]"])
WINDOW = ("hours", {"kind": "hours", "start": 10, "end": 20}, [
    "往后你要找我，[就挑|talk][早上十点到晚上八点|value]之间", "[早上10点到晚上8点|value]再来[烦我|talk]", "主动[找我|by]只在[上午十点到晚上八点|value]", "[有话|talk]就[10点到20点|value][说|talk]", "只许[早上十点至晚上八点|value]给我发消息", "给我发消息，[上午10点到晚上8点|value][才行|talk]"])
SHUT = ("never", {"kind": "hours", "start": 7, "end": 23, "on": {"days": [5, 6]}}, [
    "[周末|days][夜里十一点到早上七点|value]别给我发消息", "[周六周日|days]，[晚上11点到早上7点|value]不许找我", "[周末|days]别找我，[晚上十一点到早上七点|value]", "[双休日|days][23点到7点|value]请勿打扰我", "[每逢周末|days]，[晚上十一点到早上七点|value][这段|talk]别联系我", "[周末|days]的[晚上11点到早上七点|value]不要给我推送"])
ALL = (YOGA, BINS, ANY, NIGHT, WEEKNIGHT, LEAD, WINDOW, SHUT)
WAYS = [(kind, rule, x) for kind, rule, xs in ALL for x in xs]


@pytest.mark.parametrize("kind,rule,marked", WAYS)
def test_one_rule_however_he_puts_it(kind, rule, marked):
    """同一条规矩，六种说法，带不带哪几天、哪一类事，都是同一条；程序写的那一句读回来也是它。"""
    got = read(kind, marked)
    assert clear(got) and got.rule == rule and rules.read(got.line) == rule, (got, marked)


LIMITS = ["我出差那几天除外", "下雨就算了", "我老婆的不算", "先试到月底", "除非我在开会", "等我再想想", "周三不用", "急的另说", "只管大的", "别的时候下午三点", "就这一次", "我妹是这么说的", "是不是太晚了"]


@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize("saw", ["rest", "talk", None])
def test_a_limit_is_never_dropped(limit, saw):
    """每一种说法后面多说一个条件、例外、没定下来：模型写明了的、漏了的，都不当场照办；是带数、带日子、说谁的、反着说的，模型说它没有意思也不算数。"""
    for kind, _, marked in WAYS:
        got = read(kind, f"{marked}，" + (f"[{limit}|{saw}]" if saw else limit))
        if saw != "talk" or limit not in ("急的另说", "只管大的", "下雨就算了", "等我再想想", "就这一次"):          # 这几个字程序不认得，信模型说的
            assert not clear(got), (marked, limit, got)
        if saw == "rest":
            assert limit in "；".join(got.lost), (marked, got)


def test_only_what_he_said_counts():
    """抄来的钟点、哪几天、哪一类事，有一个字不是他说的、改了写法的、一个字抄进两处的、一截里还有别的意思的：不照办。模型说都不是的，什么都没定。"""
    marked = BINS[2][0]
    for wrong in ({"value": "早上十点"}, {"value": "九点半左右"}, {"value": None}, {"days": "周六"}, {"days": "下周末"}, {"about": "倒垃圾"}, {"about": "周末倒厨余垃圾"}, {"about": "倒厨余垃圾的提醒，我没说几点的话"}, {"value": "定在早上九点半"}):
        got = read("time", marked, **wrong)
        assert not clear(got), (wrong, got)
    text, ans = said(marked)
    assert setting.check({"what": rules.NEITHER, **ans}, text) == setting.Set()
    assert not clear(read("evening", "[只说了晚上|by]就[早上九点|value]")) and not clear(read("never", "[早上九点到晚上九点|value]别找我"))          # 晚上的不能定在早上；剩下的里有半夜


@pytest.mark.parametrize("wrong, asks", [({"by": "我出差没说时间"}, "我出差"), ({"by": "我出差没报钟点"}, "我出差"), ({"by": "我出差的时候"}, "我出差的时候"), ({"by": None, "talk": ["就"]}, "没报钟点"),
                                         ({"about": "我出差这种事"}, None), ({"about": "不上班的时候"}, None)])
def test_what_only_the_program_doubts_is_one_question(wrong, asks):
    """只是程序认不准的字：写得出那一句，问他一次，没写进去的几个字是他的原话。管哪一类事，程序单独读不准的，括起来写，读回来一字不差。"""
    text = {"我出差没说时间": "我出差没说时间的就晚上七点", "我出差的时候": "我出差的时候就晚上七点", "我出差这种事": "我出差这种事没报钟点就晚上七点", "不上班的时候": "不上班的时候没报钟点就晚上七点"}.get(
        wrong.get("by") or wrong.get("about"), "我出差没报钟点就晚上七点")
    got = setting.check({"what": NAMES["time"], "value": "晚上七点", "by": "没报钟点", "about": None, "days": None, "rest": [], "why": [], "talk": [], **wrong}, text)
    assert got.line and not got.lost and (asks in "；".join(got.odd) if asks else got.unsure and got.rule["on"] == {"about": wrong["about"]}) and rules.read(got.line) == got.rule, got
    assert all(x in text for x in got.odd)


def test_hours_the_model_did_not_name_as_a_setting(lh, env):  # noqa: F811
    """摘的那一步替他写的一句，程序读得出是不许在哪几个钟点找他的，模型却没说在定哪一样；他自己的写法程序读不出：照样再问一次、不出错，条件也不丢。"""
    for line in ("晚上十点以后别找我", "晚上十点以后别找我，我要睡了"):
        for marked, says_ in (("过了[晚上十点以后|value]就甭[来烦我|by]", "我照这样办：晚上 10 点以后别找我，对吗？"), ("过了[晚上十点以后|value]就甭[来烦我|by]，[我出差那几天除外|rest]", "我出差那几天除外"), ("过了晚上十点甭来烦我", "还没照着办")):
            text = answers(lh, "never", marked)
            if "|" not in marked:
                lh.local.answers[SETTING] = {"what": rules.NEITHER, "about": None, "days": None, "value": None, "by": None, "rest": [], "why": [], "talk": []}
            note = turn(lh, uid(), 1, text, remember=True, heard=[habit(line)])
            assert set(governs(env).values()) <= {None} and says_ in note, (governs(env), note)
            forget(lh)


@pytest.mark.parametrize("saw", [[2], [1, 2]])
def test_saying_no_time_is_no_other_condition(lh, env, saw):  # noqa: F811
    """问以后照不照办的那一步说「我没讲钟点」是条件：说的就是没说几点的那一样，写在那一句里了，不另问。它说是条件、那一句里没有的，问，说出是哪几个字。"""
    text = answers(lh, "time", "[练瑜伽|about]这件事，[要是我没讲钟点|by]，就放[晚上七点|value]，[我那会儿刚下班|why]")
    for more in ([], [4]):
        reads(lh, item(3, on=[*saw, *more], kind=DO), rest=[n for n in (1, 2, 4) if n not in (*saw, *more)])
        note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, YOGA[1]))
        assert list(governs(env).values()) == ([] if more else [YOGA[1]]) and ("「我那会儿刚下班」没写进去" in note) == bool(more), (governs(env), note)
        forget(lh)


def test_what_was_taken_for_what_is_said(lh, env):  # noqa: F811
    """模型说只是在说「没说几点」的几个字，程序不认得这个写法：照办，告诉他哪几个字当成了什么。认得的写法不多说。"""
    for marked, seen in (("[练瑜伽|about][忘了报钟点|by]就[晚上七点|value]", True), ("[练瑜伽|about][没讲时间|by]就放[晚上七点|value]", False)):
        text = answers(lh, "time", marked)
        note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, YOGA[1]))
        assert list(governs(env).values()) == [YOGA[1]] and ("「忘了报钟点」我当成是在说没说几点的提醒，我照上面这一句办" in note) == seen and "当成是在说" * seen in note, note
        forget(lh)


def test_a_day_inside_the_matter_is_kept():
    """哪几天抄进了哪一类事里：还是只管那几天；说的是哪一天的，说出来，不照办。哪一类事、哪几天读不出的，也说出来。"""
    text, base = "周末的游泳没说时间就晚上七点", {"what": NAMES["time"], "value": "晚上七点", "by": "没说时间", "about": "周末的游泳", "days": None, "rest": [], "why": [], "talk": []}
    assert setting.check(base, text).rule["on"] == {"days": [5, 6], "about": "游泳"}
    for x in ("下周末游泳", "除了游泳", "三号的游泳"):
        got = setting.check({**base, "about": x}, text.replace("周末的游泳", x))
        assert got.line is None and got.lost == (x,), got


def test_the_two_steps_disagree_on_what_he_sets():
    """他说这一样的几个字程序不认得，单独问的那一次认成了另一样、写不成一句，照摘的那一步说的写得成：两回说的不一样，拿那一句问他。都写得成的，照单独问的。"""
    text, ans = said("[练瑜伽|about][忘了报钟点|by]就[晚上七点|value]")
    got = setting.check({"what": NAMES["morning"], **ans}, text, "time")
    assert got.unsure and got.rule == YOGA[1] and setting.check({"what": NAMES["morning"], **ans}, text).line is None
    assert not setting.check({"what": NAMES["time"], **ans}, text, "evening").unsure


@pytest.mark.parametrize("by, kind", [("没说时间", "time"), ("没说几点", "time"), ("要是我没讲钟点", "time"), ("只说了晚上", "evening"), ("没说几点只说了晚上", "evening"), ("说了晚上没说几点", "evening")])
@pytest.mark.parametrize("label", rules.CLOCKS)
def test_his_own_words_say_which_one_it_is(by, kind, label):
    """「没说时间」「只说了晚上」程序认得，说的是哪一样照他这几个字，模型说成别的一样也不听；是哪一头定的写着。"""
    got = read(label, f"[周二周四|days][练瑜伽|about]，[{by}|by]的就[晚上八点一刻|value]")
    assert clear(got) and got.rule == {"kind": kind, "at": "20:15", "on": {"days": [1, 3], "about": "练瑜伽"}} and got.form and got.label == label, got


def test_words_that_do_not_say_which_one_leave_it_to_the_model():
    """程序不认得的（「忘了报钟点」）、对得上几样的（「上午下午都没说几点」「找我」）、上午下午晚上抄在别处的：照模型说的。模型说都不是，程序认得也不当规矩。"""
    assert [rules.which(x, []) for x in ("忘了报钟点", "上午下午都没说几点", "找我", "别来找我", "回头问我", "我出差没说几点", "")] == [None] * 7
    for by, label in (("忘了报钟点", "time"), ("忘了报钟点", "evening")):
        got = read(label, f"[练瑜伽|about][{by}|by]就[晚上七点|value]")
        assert got.rule["kind"] == label and not got.form and got.taken, got
    got = read("evening", "[练瑜伽|about][晚上那种|by]就[七点|value]", by="没说时间")          # 他没说过的几个字，定不了
    assert not got.form and not clear(got), got
    text, ans = said("[练瑜伽|about][没说时间|by]就[晚上七点|value]")
    assert setting.check({"what": rules.NEITHER, **ans}, text, "time") == setting.Set()


@pytest.mark.parametrize("label", rules.CLOCKS)
def test_the_part_of_the_day_he_named_beside_it_is_not_lost(label):
    """「晚上」没跟「没说几点」抄在一起，抄进了别处、一处都没抄：不许成了哪个时候都管的一句。"""
    for x in ("[晚上|days]要[练瑜伽|about]", "[晚上的|about]", "[晚上|talk][练瑜伽|about]", "晚上[练瑜伽|about]", "[晚上|rest][练瑜伽|about]"):
        got = read(label, f"{x}[没说几点|by]就[八点一刻|value]")
        assert not clear(got) or got.unsure or got.rule["kind"] == label == "evening", (x, got)


@pytest.mark.parametrize("day", ["周末", "每个周末", "双休日", "周六", "工作日", "周一到周三"])
@pytest.mark.parametrize("what", ["上午九点以前别来找我", "没说几点的提醒都定在上午十点", "每天最多找我两次"])
def test_a_day_of_every_week_is_no_end(day, what):
    """「周末上午九点以前别来找我」今天就是周末也是每个周末，不是到这个周末为止；说了是哪一个的（「这周末」「下周」）才是。"""
    line = f"{day}{what}"
    assert rules.lasts(line, datetime(2026, 12, 26).date()) is None and rules.stated(line, datetime(2026, 12, 26).date()) == [(line, rules.read(line))]
    for x in ("这周末", "下周", "明天"):
        assert rules.lasts(f"{x}{what}", datetime(2026, 12, 23).date())


def test_only_a_whole_clause_is_a_reason():
    """说是在说为什么的，要是一整小句；截下来的半句不算，里面可能有条件。"""
    got = read("time", "[练瑜伽|about][没说时间|by]就[晚上七点|value]，[我那会儿刚下班|why]")
    assert clear(got) and got.why == ("我那会儿刚下班",)
    assert not clear(read("time", "[练瑜伽|about][没说时间|by]就[晚上七点|value]，周三[我那会儿刚下班|why]"))


def test_what_the_program_writes_reads_back_as_the_same_rule():
    """程序自己写的一句（rules.say），哪一样、多少、哪几天，读回来一点不差。"""
    ns = [{"kind": "hours", "start": a, "end": b} for a in range(24) for b in range(1, 25) if a != b % 24] + [{"kind": "hours", "end": x} for x in range(12, 25)] + [{"kind": "hours", "start": x} for x in range(4, 13)]
    ns += [{"kind": "daily", "n": x} for x in range(21)] + [{"kind": "lead", "n": x} for x in (1, 2, 24, 36, 72, 168)] + [{"kind": "followup", "part": x} for x in rules.PART.values()]
    ns += [{"kind": k, "at": f"{h:02d}:{m:02d}"} for k in (*rules.CLOCKS, "followup") for h in range(rules.RANGE.get(k, (0, 23))[0], rules.RANGE.get(k, (0, 23))[1] + 1) for m in (0, 15, 30)]
    for days in (None, [5, 6], [1, 3]):
        for x in ns:
            rule = {**x, **({"on": {"days": days}} if days else {})}
            assert rules.read(rules.say(rule)) == rule, rules.say(rule)


# ───────────── 整个一步 ─────────────

BIN = BINS[2][0]


def answers(lh, kind: str, marked: str) -> str:  # noqa: F811
    text, ans = said(marked)
    lh.local.answers[SETTING] = {"what": NAMES[kind], **ans}
    return text


def picks(line: str, rule: dict) -> list[dict]:
    """摘的那一步：照抄了他的话，也看出来在定哪一样。"""
    return [{**habit(line), "rule": {**rules.NONE, **{k: v for k, v in rule.items() if k != "on"}}}]


def test_a_clear_order_neither_can_read_is_followed_at_once(lh, env):  # noqa: F811
    """他的写法、模型照抄的都读不出：多问一次，当场照办，两句都告诉他；下一条周日的、没说几点的，九点半，周三的不是。"""
    text = answers(lh, "time", BIN)
    note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, BINS[1]))
    ((line, rule),) = governs(env).items()
    assert rule == BINS[1] and f"你说的是「{text}」，我照上面这一句办" in note and "还没照着办" not in note and "吗？" not in note, note
    (s,) = kept(env)["settings"]
    assert (s["prompt"], s["kind"], s["read"], s["lost"], s["odd"]) == (setting.VERSION, "time", True, 0, 0) and "厨余" not in str(s)
    assert (s["label"], s["form"], s["picked"]) == ("time", True, "time")          # 哪一头定的：他说的那几个字，不是模型说的
    c, d = lh.client(), datetime.now().astimezone() + timedelta(days=1)
    sunday, wednesday = (f"{x.month}月{x.day}号" for x in (d + timedelta(days=(n - d.weekday()) % 7) for n in (6, 2)))
    same = {rules.topic(rule["on"]): "是"}
    assert [at(env, r) for what, day in (("倒厨余垃圾", sunday), ("倒厨余垃圾桶", wednesday)) for r in remind(lh, c, what, day, same)] == ["09:30", "09:00"]


def test_a_sentence_the_program_reads_costs_no_extra_question(lh, env):  # noqa: F811
    for text in (EIGHT, "以后周末练吉他的提醒，没说几点就定在上午十一点", "晚上九点以后别找我"):
        turn(lh, uid(), 1, text, remember=True, heard=sets(text))
    turn(lh, uid(), 1, "我不吃香菜", remember=True, heard=[habit("不吃香菜")])
    assert lh.local.asked(SETTING) == [] and [r["kind"] for r in governs(env).values() if r] == ["time", "time", "hours"]


@pytest.mark.parametrize("saw", ["[我出差那几天除外|rest]", "我出差那几天除外"])
@pytest.mark.parametrize("order", [item(1, 2, but=[3], kind=DO), item(1, 2, kind=DO)])
def test_a_condition_beside_it_is_said_and_not_followed(lh, env, saw, order):  # noqa: F811
    """带着条件的，两处模型各看见了、没看见：都不照着办，告诉他是哪几个字没读准，或者拿整句问他一次；不拿丢了条件的一句问他。"""
    text = answers(lh, "time", f"{BIN}，{saw}")
    reads(lh, order, rest=[] if order["but"] else [3])
    note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, BINS[1]))
    assert not any(governs(env).values()) and rules.say(BINS[1]) not in note, note
    if order["but"]:
        assert governs(env) == {text: None} and "还没照着办，「我出差那几天除外」我没读准" in note and "对吗？" not in note, note
    else:
        assert governs(env) == {} and note.count("？") == 1 and f"以后都照「{text}」办，对吗？" in note, note


LIMITED = [("往后周二周四背单词", {"days": "周二周四", "about": "背单词"}), ("我在布展那段日子", {"about": "我在布展那段日子"}), ("我老婆的提醒是这样", {}), ("到月底为止", {}), ("说的是背单词", {"about": "背单词"})]
EIGHTISH = "没说时间的就晚上八点一刻"


@pytest.mark.parametrize("limit, parts", LIMITED, ids=[x for x, _ in LIMITED])
@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("model", ["抄对了", "说是条件", "没看见"])
def test_a_limit_that_became_something_else_still_limits(lh, env, limit, parts, sep, first, model):  # noqa: F811
    """条件另成一小句、另成一句，在前在后，摘的那一步拿它记成了一件事实、一条别的习惯，或者没摘：绝不照着一条没有它的办；没照着办的，说一声或者问一句，那几个字都在里面。
    只有模型单独看过、说这一段不是条件的，才照着办，也说出是哪几个字；同一整句里说到了哪几天的，它说不相干也不算。"""
    text = f"{limit}{sep}{EIGHTISH}" if first else f"{EIGHTISH}{sep}{limit}"
    n, k = (2, 1) if first else (1, 2)
    lh.local.answers[SETTING] = {"what": NAMES["time"], "value": "晚上八点一刻", "by": "没说时间的", "about": None, "days": None, "rest": [limit] if model == "说是条件" else [], "why": [], "talk": [],
                                 **(parts if model == "抄对了" else {})}
    wrong = []
    for kept_as, as_ in {"事实": [fact(limit, "其他")], "习惯": [habit(limit)], "没摘": []}.items():
        for how, order in {"是条件": [item(n, on=[k], kind=DO)], "是他自己的事": [item(n, kind=DO), item(k, kind=DO, who=standing.OWN_LIFE)], "没说是什么": [item(n, on=[n], kind=DO), item(k, kind=DO, who="看不出")], "不相干": [item(n, kind=DO)]}.items():
            reads(lh, *order, rest=[k] if how == "不相干" else [])
            note = turn(lh, uid(), 1, text, remember=True, heard=[*as_, *picks("没说时间的提醒都定在晚上八点一刻", {"kind": "time", "at": "20:15"})])
            ruled = [(x, r) for x, r in governs(env).items() if r]
            fits = all(model == "抄对了" and parts and parts["about"] in str(rule.get("on")) and ("days" in parts) == ("days" in rule["on"]) or limit == "到月底为止" and "2027 年 1 月 1 日起不是了" in x
                       or how in ("是他自己的事", "不相干") and f"「{limit}」我当是在说为什么。要是只管那些" in note and not (how == "不相干" and sep == "，" and "days" in parts) for x, rule in ruled)
            told = limit in note and ("还没照着办" in note or "对吗？" in note)
            if not (fits and (ruled or told) and all(limit in x for x, r in governs(env).items() if not r and "八点一刻" in x)):
                wrong.append((how, kept_as, governs(env), note))
            forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


@pytest.mark.parametrize("why", ["漏了几个字", "和摘的那一步不一样"])
def test_what_is_not_certain_is_asked_once(lh, env, why):  # noqa: F811
    """模型漏了几个字没说、报的数和摘的那一步对不上：不照着办，拿写好的一句问他；答「对」就照办，不答照旧。"""
    text, conv = answers(lh, "time", BIN.replace("就定在", "就挪在") if why == "漏了几个字" else BIN), uid()
    note = turn(lh, conv, 1, text, remember=True, heard=picks(text, BINS[1] if why == "漏了几个字" else {**BINS[1], "at": "21:30"}))
    line = rules.say(BINS[1])
    assert governs(env) == {} and note.count("？") == 1 and f"我照这样办：{line}，对吗？" in note, note
    turn(lh, conv, 2, "对", remember=True)
    assert governs(env) == {line: BINS[1]}


def test_his_own_affairs_are_not_a_setting(lh, env):  # noqa: F811
    """单独问了说都不是：不照着办，告诉他。"""
    text = "以后每周三晚上七点我去练车"
    note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, YOGA[1]))
    assert not any(governs(env).values()) and "还没照着办" in note, note


# ───────────── 筛提醒的当成了要提醒 ─────────────

BILL = "[交水电费|about]的事，[没说几点以后|by]就[中午十二点|value][提醒我|talk]"
NOON = {"kind": "time", "at": "12:00", "on": {"about": "交水电费"}}


def pending(env) -> list[str]:
    p = env.scalar("SELECT payload FROM records WHERE kind = 'audit.asked' ORDER BY seq DESC LIMIT 1")
    return [x["what"] for x in p["pending_out"]]


@pytest.mark.parametrize("same", [True, False])
def test_a_rule_taken_for_an_unclear_reminder_is_a_rule(lh, env, same):  # noqa: F811
    """「交水电费的事，没说几点以后就中午十二点提醒我」：筛提醒的当成一条没说清的提醒、要问他。看出来是在定以后怎么办：记下、照办，那一问不问了，下一句也不当成在答它；决定记录里写着为什么没建。
    本机模型说它就是那条提醒（same），也不问、不算。"""
    text, conv = answers(lh, "time", BILL), uid()
    note = turn(lh, conv, 1, text, remember=True, remind=[{"what": "交水电费", "when": "中午十二点", "repeat": None}], heard=picks(text, NOON), same=[text] if same else ())
    assert [*governs(env).values()] == [NOON] and lh.local.asked(ORDERS) == [], (note, kept(env))
    assert "没建提醒" not in note and "请问他" not in note and f"你说的是「{text}」" in note and pending(env) == [] and reminders(env) == []
    why = env.scalar("SELECT payload FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'unclear' ORDER BY seq DESC LIMIT 1")
    assert why["chose"] == "没建提醒「交水电费」" and "以后怎么办" in why["why"]
    n = len(lh.local.asked(ASKED))
    turn(lh, conv, 2, "明天下午五点", remind=None)
    assert "交水电费" not in "".join(lh.local.asked(ASKED)[n:]) and reminders(env) == []


def test_the_question_about_another_reminder_stays(lh, env):  # noqa: F811
    """同一句里另有一件没说清的提醒：那一问照旧。"""
    text = answers(lh, "time", BILL)
    note = turn(lh, uid(), 1, f"{text}。睡觉前提醒我交表", remember=True, heard=picks(text, NOON),
                remind=[{"what": "交水电费", "when": "中午十二点", "repeat": None}, {"what": "交表", "when": "睡觉前", "repeat": None}])
    assert [*governs(env).values()] == [NOON] and pending(env) == ["交表"] and "「交表」" in note and "没建提醒：" not in note.replace("「交表」", ""), note


RENT, QUARTER = "[凡是|talk][交房租|about]的提醒[没带钟点|by]的，[早上八点一刻|value][叫我就行|talk]", {"kind": "time", "at": "08:15", "on": {"about": "交房租"}}


def test_a_rule_the_reminder_step_took_for_a_reminder(lh, env):  # noqa: F811
    """定查什么说不是要提醒、是有要记的，话里有「叫我」，又筛了一遍，筛的那一步当成了一条提醒、没说是哪天的：不替他补上今天建一条，规矩照记、照办，什么都不问。"""
    text, conv = answers(lh, "time", RENT), uid()
    note = turn(lh, conv, 1, text, remember=True, plan=False, remind=[{"what": "交房租", "when": "早上八点一刻", "repeat": None}], heard=picks(text, QUARTER))
    assert reminders(env) == [] and [*governs(env).values()] == [QUARTER] and pending(env) == [] and kept(env)["open"] == [], note
    assert "没建提醒" not in note and "请问他" not in note and f"你说的是「{text}」" in note, note


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("day", ["明天", ""])
def test_a_reminder_beside_something_to_keep(lh, env, day, plan):  # noqa: F811
    """同一句里有要记的，也有要提醒的：说了是哪天的照建；没说、定查什么又说不是要提醒的，不建，问一次，他答了是哪天就建；定查什么说是要提醒的照旧。"""
    conv, item_ = uid(), {"what": "买药", "when": f"{day}早上八点", "repeat": None}
    note = turn(lh, conv, 1, f"我对花生过敏，{day}早上八点提醒我买药", remember=True, plan=plan, remind=[item_], heard=[fact("对花生过敏", "身体")])
    assert [h["line"] for h in heads(env).values()] == ["对花生过敏"]
    asks = not plan and not day
    assert [r["text"] for r in reminders(env)] == ([] if asks else ["买药"]) and pending(env) == (["买药"] if asks else []) and ("请问他" in note) == asks, note
    if asks:
        turn(lh, conv, 2, "明天", remember=True, plan=False, remind=[{"what": "买药", "when": "明天", "repeat": None}])
        (r,) = reminders(env)
        due = datetime.fromtimestamp(r["due_ms"] / 1000).astimezone()
        assert (r["text"], due.date(), due.hour) == ("买药", (datetime.now().astimezone() + timedelta(days=1)).date(), 8)


def test_whose_day_it_is():
    """定查什么说不是要提醒的一句里，哪天是他说的才建：「两小时后」「每天」「月底」、接着前面一件的那天，都算他说的。没说的问，他答「今天」就是今天，答「对」还是不知道哪天。"""
    now = datetime(2026, 12, 26, 4, 49, tzinfo=ZoneInfo("Europe/London"))

    def one(what: str, when: str | None, **k) -> dict:
        return {"what": what, "when": when, "repeat": None, "until": None, "deadline": False, "after": plain.NOTHING, **k}

    def settle(text: str, *items: dict, **k) -> tuple[list[str], list[dict]]:
        made, unclear = asked.settle([*items], text, now, maybe=True, **k)
        return [f"{w.due:%m-%d %H:%M}" for _, w in made], unclear
    for text, items, due in (("两小时后提醒我关火", [one("关火", "两小时后")], ["12-26 06:49"]), ("今晚九点提醒我关窗", [one("关窗", "今晚九点")], ["12-26 21:00"]),
                             ("每天八点提醒我吃药", [one("吃药", None, repeat="每天八点")], ["12-26 08:00"]), ("月底提醒我交表", [one("交表", "月底")], ["12-31 09:00"]),
                             ("明天九点提醒我开会，十点提醒我交表", [one("开会", "明天九点"), one("交表", "十点")], ["12-27 09:00", "12-27 10:00"])):
        assert settle(text, *items) == (due, []), text
    text, item_ = "早上八点一刻叫我交房租", one("交房租", "早上八点一刻")
    made, (left,) = settle(text, item_)
    assert made == [] and left["doubt"] and left["undated"] and [f"{w.due:%m-%d %H:%M}" for _, w in asked.settle([item_], text, now)[0]] == ["12-26 08:15"]
    old = {**{k: left[k] for k in ("what", *asked.TIMES, "deadline", "rest", "said_ms", "gone", "undated", "clear", "both", "ahead")}, "turns": [1]}
    for answer, when, due in (("今天", "今天", ["12-26 08:15"]), ("明天", "明天", ["12-27 08:15"]), ("对", None, [])):
        got, left = settle(answer, one("交房租", when), pending=[old], before=text)
        assert got == due and len(left) == (not due), (answer, got, left)


ELEVEN = {"kind": "time", "at": "11:00"}
UNSAID, SUNDAY = "往后我不说时间你就按上午十一点来", "礼拜天可别"


def excepted(lh, env, limit: str, *items: dict, first: bool = False, order: dict | None = None, but=(2,), sep: str = "，", **quoted) -> tuple[str, dict, str, list]:  # noqa: F811
    """「往后我不说时间你就按上午十一点来，<limit>」走一轮。order：limit 那一段模型又看成了哪一件；but：它是不是第一件的例外；items：摘的那一步另摘的，first：先摘的它们；quoted：单独问的那一次抄出来的。返回他的话、记着的、备注、问着的。"""
    text = f"{UNSAID}{sep}{limit}"
    lh.local.answers[SETTING] = {"what": NAMES["time"], "value": "上午十一点", "by": "不说时间", "about": None, "days": None, "rest": [], "why": [], "talk": ["往后", "你就", "按", "来"], **quoted}
    reads(lh, item(1, but=but, kind=DO), *([order] if order else []))
    note = turn(lh, uid(), 1, text, remember=True, heard=[*items, *picks(UNSAID, ELEVEN)] if first else [*picks(UNSAID, ELEVEN), *items])
    got = text, governs(env), note, kept(env)["open"]
    with env.pool.connection() as conn:
        assert all(memory.banned(e) for e in memory.active(conn, ("chat.habit",)) if e["line"] == text and "别" in limit)
    forget(lh)
    return got


@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("first", [True, False])
def test_an_exception_is_neither_a_condition_nor_an_order_of_its_own(lh, env, sep, first):  # noqa: F811
    """「礼拜天可别」模型说是那一件的例外，又当成另一件不许的（摘成了「礼拜天不要提醒」），单独问的那一次还把礼拜天抄成了哪几天：只记他整句的话，不照着办，说出是哪几个字，不拿反过来的一句问他，也不多记一条更宽的。"""
    text, got, note, asks = excepted(lh, env, SUNDAY, habit("礼拜天不要提醒"), first=first, order=item(2), sep=sep, days="礼拜天")
    assert got == {text: None} and asks == [] and f"「{SUNDAY}」" in note and "还没照着办" in note and "吗？" not in note and "不要提醒" not in note, (got, note)


def test_an_exception_nothing_was_copied_from_is_named(lh, env):  # noqa: F811
    for limit in ("我妈的事可别", "过年那几天不算", "修车的另说"):
        text, got, note, asks = excepted(lh, env, limit)
        assert got == {text: None} and asks == [] and f"「{limit}」" in note and "还没照着办" in note, (limit, got, note)


@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("first", [True, False])
def test_two_picks_that_end_as_one_sentence_are_kept_once(lh, env, sep, first):  # noqa: F811
    """两半各摘了一条，都是定几点，一半是另一半的例外：照不了，两条记的都是他整句的话。只记一次、只说一次，哪一半都不拿来单独照办。"""
    rule, limit = "给绿萝浇水我不说时间你就按上午九点来", "周末没说几点就上午十点半"
    text = f"{rule}{sep}{limit}"
    lh.local.answers[SETTING] = {"what": NAMES["time"], "value": "上午九点", "by": "不说时间", "about": "给绿萝浇水", "days": None, "rest": [limit], "why": [], "talk": []}
    reads(lh, item(1, but=[2], kind=DO), item(2, kind=DO))
    two = [*picks(rule, {"kind": "time", "at": "09:00"}), *sets(limit)]
    note = turn(lh, uid(), 1, text, remember=True, heard=two[::-1] if first else two)
    assert governs(env) == {text: None}, (governs(env), note)
    assert note.count("还没照着办") == 1 and limit in note and kept(env)["open"] == [], note


@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("first", [True, False])
def test_a_ban_the_program_keeps_itself_stays_its_own(lh, env, sep, first):  # noqa: F811
    """例外那几个字自己就是程序管得了的一条不许的：那一条照记、照管；没说几点的那一条带着例外，不照着办，说出来。"""
    limit = "周末别主动找我"
    text, got, note, asks = excepted(lh, env, limit, *sets(limit), first=first, order=item(2), sep=sep, days="周末")
    assert got == {limit: rules.read(limit), text: None} and rules.quiet(got[limit]) and asks == [] and f"「{limit}」" in note and "还没照着办" in note, (got, note)


def test_a_ban_that_is_nobodys_exception_stays_as_it_was(lh, env):  # noqa: F811
    limit = "周报别发给我哥"
    for first in (True, False):
        text, got, note, asks = excepted(lh, env, limit, habit(limit), first=first, order=item(2), but=())
        assert limit in got and got[limit] is None, (got, note)


def test_a_condition_with_its_day_copied_is_followed(lh, env):  # noqa: F811
    text = answers(lh, "time", "往后[周二周四|days][练瑜伽|about]，[没说时间的|by]就[晚上七点|value]")
    reads(lh, item(2, on=[1], kind=DO))
    note = turn(lh, uid(), 1, text, remember=True, heard=picks(text, YOGA[1]))
    assert list(governs(env).values()) == [{"kind": "time", "at": "19:00", "on": {"days": [1, 3], "about": "练瑜伽"}}] and kept(env)["open"] == [], note
