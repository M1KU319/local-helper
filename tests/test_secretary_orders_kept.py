"""他说「以后别……」的一直算数，「要是……就……」的不丢条件（docs/秘书后台.md「它记住什么」）。人和事全是编的。"""

from __future__ import annotations

import inspect
import json
import re
import time
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from test_consent_sources import step
from test_secretary import CHECK, LASTING, REMEMBER, STANDING, all_his, follow, uid
from test_secretary_learn import cloud_user, heads
from test_secretary_memory import ask, explain, fact, habit, lh, say  # noqa: F401
from test_secretary_proactive import local, proactive
from test_secretary_remembered import active, forget, kept, noted, turn

from local_helper.pseudonym import normalize
from local_helper.secretary import correct, decisions, errands, heartbeat, memory, remember, rules, standing
from local_helper.vision import BadAnswer

CALL = "别给房东打电话"
NOT_CHECKED = f"- {remember.NOT_CHECKED}"                 # 备注里的那一行


@pytest.mark.parametrize("line", [
    "以后别给房东打电话", "以后都别跟我提赵敏", "不要再给我推荐奶茶", "邮件里不写电话号码", "不要用感叹号", "别替我回工作群的消息", "绝不要把地址告诉别人", "不能删照片", "不主动给房东发消息",
    "开会的时候不要打扰我", "周末不谈工作", "晚上十点以后别给我发消息", "Never call my landlord", "Don't use emojis"])
def test_what_he_forbids(line):
    assert rules.bans(line)


@pytest.mark.parametrize("line", [
    "邮件都用英文回", "别忘了每天提醒我吃药", "不用每次都问我", "没说几点的提醒定在早上 8 点", "特别重要的事打电话给我", "分别列出来", "不要紧的事放到周末说", "订机票先看价格，不要求直飞",
    "不能忘了带护照", "可以给房东打电话了", "跟进的事晚上问我"])
def test_what_is_no_ban(line):
    assert not rules.bans(line)


@pytest.mark.parametrize("line,want", [
    ("以后别主动找我", True), ("别主动给我发消息了", True), ("以后都不要来找我", True), ("别找我", False), ("今天别找我", False), ("以后别主动找我妈", False), ("以后别在周末主动找我", False)])
def test_never_on_its_own_is_a_rule(line, want):
    assert (rules.read(line) == {"kind": "daily", "n": 0}) is want


def item(*what: int, on=(), but=(), kind: str = standing.BAN, who: str = standing.HIS, now: str = standing.HOLDS, long: str = standing.ALWAYS) -> dict:
    """本机模型看他叫助手以后照办的一处，回答里的一件。"""
    return {"what": [*what], "on": [*on], "but": [*but], "kind": kind, "who": who, "now": now, "long": long}


def may(*what: int, **more) -> dict:
    return item(*what, kind=standing.MAY, **more)


def reads(lh, *items: dict, rest=(), bans=()) -> None:
    """本机模型看他那段话的回答。bans：给它看的几条不许的，照先后各怎么样了，（哪一种，说到它的几段）；没写的，还照旧。"""
    def answer(prompt: str) -> dict:
        listed = re.findall(r"^第 (\d+) 条：", prompt, re.M)
        got = [*bans, *[(standing.STAYS,)] * len(listed)][:len(listed)]
        return {"items": [*items], "rest": [*rest], "bans": [{"no": int(n), "how": how, "by": by} for n, (how, *by) in zip(listed, got)]}
    lh.local.answers[STANDING] = answer


@pytest.mark.parametrize("text,found,want", [
    # 问的
    (f"今天好累。以后{CALL}，烦死了", [], {2}), ("医生说，以后别喝酒", [], {2}), (f"以后{CALL}，除非漏水", [f"以后{CALL}"], {1, 2}), (f"以后{CALL}", [], {1}),
    ("以后别给我推荐奶茶了，我只要咖啡", [], {1, 2}), ("房东说，要是周二不行就告诉我", [], {2}), (f"以后{CALL}，好？", [f"以后{CALL}"], {1}),
    # 不问的：整段就是那一件、说的不是以后怎么办
    (f"以后{CALL}", [f"以后{CALL}"], set()), (f"以后{CALL}，谢谢", [CALL], set()), ("九点以后别找我", [], set()),
    ("我爸主要是血压高，我得每个月陪他复查一次", [], set()), ("要是明天下雨怎么办？", [], set()), ("以后别这样了", [], set()), ("他的话很多，我住在约克", [], set()), ("邮件都用英文回", ["邮件都用英文回"], set())])
def test_where_it_has_to_ask(text, found, want):
    """词只找地方：标出来的几段才问；普通的一句话、清清楚楚只说了一件的，不多问。"""
    assert standing.find(text, [{"kind": "chat.habit", "line": x} for x in found]) == want


@pytest.mark.parametrize("ans", [
    {}, {"items": [], "rest": [9]}, {"items": [item(3)], "rest": []}, {"items": [{**item(1), "kind": "别的"}], "rest": []}, {"items": [{k: v for k, v in item(1).items() if k != "who"}], "rest": []}, {"items": [item(True)], "rest": []},
    {"items": "没有", "rest": []}, {"items": [], "rest": [], "bans": [{"no": 2, "how": standing.FREED, "by": [1]}]}, {"items": [], "rest": [], "bans": [{"no": 1, "how": "别的", "by": []}]},
    {"items": [], "rest": [], "bans": [{"no": 1, "how": standing.FREED, "by": [3]}]}, {"items": [], "rest": [], "bans": [{"no": 1, "how": standing.FREED, "by": [1]}, {"no": 1, "how": standing.STAYS, "by": []}]}])
def test_an_answer_that_does_not_fit_is_no_answer(ans):
    with pytest.raises(BadAnswer):
        standing.check(ans, 2, 1)


def test_a_ban_it_says_nothing_about_is_unclear():
    """给它看了两条不许的，只答了一条：另一条不知道怎么样了。"""
    _, _, bans = standing.check({"items": [], "rest": [], "bans": [{"no": 2, "how": standing.STAYS, "by": []}]}, 1, 2)
    assert [b.how for b in bans] == [standing.UNSURE, standing.STAYS]


# ───────────── 真的入口、真的数据库 ─────────────

def told(lh, text: str) -> bool:
    """最近一次发给云端的全文里有没有这几行（发出去的都规范化过）。"""
    return json.dumps(normalize(text), ensure_ascii=False)[1:-1] in cloud_user(lh)


def banned(lh, line: str = f"以后{CALL}") -> tuple[str, str]:
    conv = uid()
    turn(lh, conv, 1, line, remember=True, heard=[habit(line)])
    [mid] = [k for k, h in heads(lh.env).items() if h["status"] == "active"]
    return conv, mid


def test_the_model_cannot_take_a_ban_away(lh, env):  # noqa: F811
    """摘的那一步说新的一条换掉了不许的那条：不算数，拿他整段话问过才知道；说的不是那一条不用守了：照旧。"""
    conv, mid = banned(lh)
    for n, (said, line, ans) in enumerate((("给房东打电话的时候先说我是 5B 的", "给房东打电话先说是 5B 的", {"bans": [(standing.STAYS, 1)]}), ("可以给房东打电话吗，漏水了", "可以给房东打电话", {"rest": [2], "bans": [(standing.STAYS, 1)]}),
                                           ("要是漏水了可以给房东打电话了", "可以给房东打电话", {"bans": [(standing.UNSURE, 1)]})), 2):
        reads(lh, item(1, kind=standing.DO), **ans)
        note = turn(lh, conv, n, said, remember=True, heard=[{**habit(line), "replaces": mid}])
        assert active(heads(env)) == [f"以后{CALL}"] and "还照旧" in note, (said, note)
    reads(lh, item(1, kind=standing.DO), bans=[(standing.STAYS, 1)])
    conv = uid()
    note = turn(lh, conv, 1, "给房东打电话先说我是 5B 的", remember=True, heard=[habit("给房东打电话先说是 5B 的")])          # 别的对话里，模型也没说换掉
    assert active(heads(env)) == [f"以后{CALL}"] and "要放开的话，说一声那一条不要了" in note
    for n, said in enumerate(("好", "对", "继续吧", "都行"), 2):                                      # 随口答应，放不开它
        turn(lh, conv, n, said)
        assert active(heads(env)) == [f"以后{CALL}"], said


@pytest.mark.parametrize("found,text", [(True, "可以给房东打电话了"), (False, "可以给房东打电话了"), (False, "可以给房东打电话了，谢谢")])
def test_he_lifts_it_himself(lh, env, found, text):  # noqa: F811
    """他整段话只说了可以了：拿这段话、前面刚说过的、记着的那一条问一次，模型说是不用守了：还照旧，说他不许的要他点了头才放开，说出是哪一条、问他；他答了对，才放开，告诉他。模型没摘出来也一样。App 里撤得回来。"""
    conv, mid = banned(lh)
    reads(lh, may(*range(1, len(text.split("，")) + 1)), bans=[(standing.FREED, 1)])
    n = len(lh.local.asked(STANDING))
    note = turn(lh, conv, 2, text, remember=found, heard=[habit("可以给房东打电话了")] if found else [])
    assert active(heads(env)) == [f"以后{CALL}"] and "要你点了头才放开" in note and "没看准" not in note and note.endswith(ASKED) and len(lh.local.asked(STANDING)) == n + 1, note
    assert f"第 1 条：以后{CALL}\n" in lh.local.asked(STANDING)[-1]
    note = turn(lh, conv, 3, "对")
    assert active(heads(env)) == [] and f"撤销了记下的「以后{CALL}」" in note and len(lh.local.asked(STANDING)) == n + 1, note
    correct.undo(lh.app, env.scalar("SELECT ext_id FROM records WHERE kind = 'chat.correction'"), "app")
    assert active(heads(env)) == [f"以后{CALL}"]


@pytest.mark.parametrize("text,items", [
    ("那条不用了，谢谢", [item(1, 2, kind=standing.GONE)]), ("不用帮我记下，谢谢", [item(1, 2, kind=standing.GONE)]), ("取消吧", [item(1, kind=standing.GONE)]), ("可以给房东打电话了。中介说的", [may(1, 2)]), ("可以给房东打电话了 😂", [may(1)]),
    ("别给房东打电话那条不要了", [item(1, kind=standing.GONE)])])
@pytest.mark.parametrize("points", [False, True])
def test_the_models_reading_never_lifts_it(lh, env, text, items, points):  # noqa: F811
    """模型看错了、看对了，都一样：它说不用守了，那一条照旧，最多问他一句。他接着说别的，还是照旧。"""
    conv, mid = banned(lh)
    reads(lh, *items, bans=[(standing.FREED, 1)])
    note = turn(lh, conv, 2, text, points=[{"target": mid, "action": "undo"}] if points else [])
    assert active(heads(env)) == [f"以后{CALL}"] and "撤销了" not in note and note.count("对吗？") == note.count(ASKED) <= 1, note
    reads(lh)
    turn(lh, conv, 3, "明天天气怎么样")
    turn(lh, conv, 4, "对")
    assert active(heads(env)) == [f"以后{CALL}"]


@pytest.mark.parametrize("said", ["不用帮我记下，谢谢", "只有房东", "房东的可以", "对，但中介还是不行", "不用了", "不是"])
def test_no_or_only_part_of_it_leaves_it_whole(lh, env, said):  # noqa: F811
    """问他放不放开，他说不、说只放开一样：整条照旧，请他把还不许的说全；哪怕模型又说不用守了，也不再问第二遍，后面一声「对」放不开它。"""
    line = "以后别给房东和中介打电话"
    conv, mid = banned(lh, line)
    reads(lh, may(1), bans=[(standing.FREED, 1)])
    assert f"「{line}」这一条从现在起不算数了，对吗？" in turn(lh, conv, 2, "可以给房东打电话了")
    reads(lh, item(1, kind=standing.GONE), bans=[(standing.FREED, 1)])
    note = turn(lh, conv, 3, said, points=[{"target": mid, "action": "undo"}])
    assert active(heads(env)) == [line] and "对吗？" not in note, note
    assert "什么都没有改动、取消、放开" in note if said in ("不用了", "不是") else note.count("还照旧") == 1 and "请你把现在还不许什么说全一遍" in note, note
    turn(lh, conv, 4, "对")
    assert active(heads(env)) == [line]


def test_something_else_he_allows_does_not_lift_it(lh, env):  # noqa: F811
    conv, mid = banned(lh)
    for n, said in enumerate(("可以给房东的律师打电话了", "房东可以给我打电话了"), 2):
        reads(lh, may(1))
        turn(lh, conv, n, said, remember=True, heard=[{**habit(said), "replaces": mid}])
        assert heads(env)[mid]["status"] == "active" and said in active(heads(env))


def test_a_model_that_points_at_it_does_not_take_it_away(lh, env):  # noqa: F811
    """认改动的模型说他是在撤那一条：不许的不在那里撤，拿他整段话再问一次；说的不是它：不动。他自己说那一条不要了，问他一句，他答了对才撤。"""
    conv, mid = banned(lh)
    for n, said in enumerate(("帮我给房东打个电话", "房东的电话是多少", "好的，继续吧", "这次给房东打个电话吧"), 2):
        reads(lh, item(1, kind=standing.DO, long=standing.ONCE))
        turn(lh, conv, n, said, points=[{"target": mid, "action": "undo"}])
        assert heads(env)[mid]["status"] == "active", said
    reads(lh, item(1, kind=standing.GONE), bans=[(standing.FREED, 1)])
    assert ASKED in turn(lh, conv, 6, "别给房东打电话那条不要了", points=[{"target": mid, "action": "undo"}]) and heads(env)[mid]["status"] == "active"
    turn(lh, conv, 7, "对")
    assert heads(env)[mid]["status"] == "removed"


# ───────────── 不许的一条，放不放开只在一处定：拿他整段话问，模型怎么看都只引出一问，他答了是才放开 ─────────────

ASKED = f"「以后{CALL}」这一条从现在起不算数了，对吗？"


@pytest.mark.parametrize("text,items,rest,how", [
    ("可以给房东打电话了。算了，还是别打了", [may(1), item(3)], [2], standing.FREED), ("可以给房东打电话了。算了，还是别打了", [may(1), item(2, 3)], [], standing.FREED),
    ("可以给房东打电话了。不对，还是先别给他打", [may(1), item(3)], [2], standing.FREED), ("可以给房东打电话了。除非他先骂人", [may(1), item(2, but=[2])], [], standing.FREED),
    ("可以给房东打电话了。除非他先骂人", [may(1)], [2], standing.FREED), ("可以给房东打电话了。仅限今天", [may(1)], [2], standing.FREED), ("可以给房东打电话了。开玩笑的", [may(1)], [2], standing.FREED),
    ("可以给房东打电话了。中介说的", [may(1)], [2], standing.FREED), ("可以给房东打电话了。中介说的", [may(1)], [], standing.FREED), ("可以给房东打电话了，嗯？", [may(1, 2)], [], standing.FREED), ("可以给房东打电话了，好的？", [may(1, 2)], [], standing.FREED),
    ("可以给房东打电话了, ?", [may(1)], [], standing.FREED), ("可以给房东打电话了 😂", [may(1, now=standing.TAKEN_BACK)], [], standing.UNSURE), ("可以给房东打电话了，就今天", [may(1, 2, long=standing.ONCE)], [], standing.UNSURE),
    ("等我签完字，可以给房东打电话了", [may(2, on=[1])], [], standing.FREED), ("今天好累。可以给房东打电话了", [may(2)], [1], standing.FREED), ("可以给房东打电话了", [], [], standing.FREED), ("可以给房东打电话了", [may(1)], [], standing.UNSURE), ("可以给房东打电话了，谢谢", [may(1)], [2], standing.FREED), ("可以给房东打电话了。😂", [may(1)], [], standing.FREED)])
def test_it_is_not_freed_while_anything_else_is_said(lh, env, text, items, rest, how):  # noqa: F811
    """他还说了别的（归不到哪一件的、还有一件的、问着的、带条件的），哪怕模型说这一条不用守了：照旧，不另记，回答的末尾程序问他一句，说出是哪一条；又说可以又说不许的，请他把还不许的说全。"""
    conv, mid = banned(lh)
    n = next(n for n, c in enumerate(re.split("(?<=[，。])", text), 1) if "可以给" in c)
    reads(lh, *items, rest=rest, bans=[(how, *{n, *(x for i in items if i["kind"] == standing.BAN and not i["but"] for x in i["what"])})])
    note = turn(lh, conv, 2, text)
    if any(x["kind"] == standing.BAN and not x["but"] for x in items):
        assert active(heads(env)) == [f"以后{CALL}"] and "请你把现在还不许什么说全一遍" in note and not kept(env)["open"], note
        return
    assert f"以后{CALL}" in active(heads(env)) and not any("可以" in x or "还是" in x for x in active(heads(env))) and ASKED in note and [x["of"] for x in kept(env)["open"]] == [[mid]], note
    turn(lh, conv, 3, "对")
    assert heads(env)[mid]["status"] == "removed"


def test_an_unread_answer_frees_nothing(lh, env):  # noqa: F811
    """这一问没有答成：什么都不动，不问他，说没能检查。"""
    conv, mid = banned(lh)
    lh.local.answers[STANDING] = httpx.Response(400, text="unknown parameter")
    assert turn(lh, conv, 2, "可以给房东打电话了") == NOT_CHECKED and heads(env)[mid]["status"] == "active"


def asked(lh, line: str = f"以后{CALL}", **more) -> tuple[str, str]:
    """记着一条不许的，他说得不清楚，程序在回答的末尾问了他。"""
    conv, mid = banned(lh, line)
    reads(lh, may(1), rest=[2], bans=[(standing.FREED, 1)])
    turn(lh, conv, 2, "可以给房东打电话了。今天好累", **more)
    return conv, mid


@pytest.mark.parametrize("said,gone", [("对", True), ("好", True), ("嗯", True), ("是的", True), ("都行", False), ("好的，继续", False), ("你定吧", False), ("照原样记", False), ("就这么记", False), ("帮我记一下吧", False), ("好的，记一下", False), ("就这样", False), ("没错", True), ("不用了", False), ("不对", False), ("对，除了周末", False), ("对吗？", False)])
def test_only_a_plain_yes_answers_it(lh, env, said, gone):  # noqa: F811
    conv, mid = asked(lh)
    reads(lh)
    n = len(lh.local.asked(STANDING))
    turn(lh, conv, 3, said)
    assert (heads(env)[mid]["status"] == "removed") == gone and (len(lh.local.asked(STANDING)) == n or not gone)
    turn(lh, conv, 4, "对")                                     # 只有紧接着的一句答得了它
    assert (heads(env)[mid]["status"] == "removed") == gone


@pytest.mark.parametrize("line,edit", [(f"周末{CALL}", CALL), (CALL, f"周末{CALL}"), (f"以后{CALL}", None)])
@pytest.mark.parametrize("two", [False, True])
def test_a_yes_counts_only_for_what_was_offered_as_it_was(lh, env, line, edit, two):  # noqa: F811
    """问他的那几条，答以前有一条改宽了、改窄了、改回原样了、去掉了：那一声「对」不算，一条都不放开。"""
    conv, mid = banned(lh, line)
    if two:
        turn(lh, uid(), 1, "以后别给房东发短信", remember=True, heard=[habit("以后别给房东发短信")])
    reads(lh, may(1), bans=[(standing.FREED, 1)] * (1 + two))
    assert turn(lh, conv, 2, "可以给房东打电话、发短信了").endswith("对吗？")
    files, by = lh.app.memory_files(), {"by": "app", "device_id": "d"}
    memory.edit(files, mid, edit, by, line)
    if edit == CALL and two:                         # 改了又改回来：也不是问他的那一版
        memory.edit(files, mid, line, by, edit)
    left = active(heads(env))
    note = turn(lh, conv, 3, "对")
    assert active(heads(env)) == left and "撤销了" not in note, note


def test_what_the_program_fills_in_later_does_not_void_his_yes(lh, env):  # noqa: F811
    """问了他以后，后台给那一条补填了几个值：他没动过它，他答的「对」照算。"""
    conv, mid = asked(lh)
    with lh.app.pool.connection() as conn:
        memory.append(lh.app.memory_files(), conn, [memory.version(memory.head(conn, "chat.habit", mid), {"tries": 1}, {"by": "fill"}, int(time.time() * 1000))])
    assert "撤销了" in turn(lh, conv, 3, "对") and active(heads(env)) == []


@pytest.mark.parametrize("new,old,want", [
    ("晚上十一点以后别找我", "晚上九点以后别找我", True), ("晚上九点以后别找我", "晚上十一点以后别找我", False), ("晚上九点以后别找我", "晚上九点以后别找我", False),
    ("周末晚上十一点以后别找我", "晚上九点以后别找我", True), ("周末晚上八点以后别找我", "晚上九点以后别找我", False), ("没说几点的提醒都定在晚上 11 点", "晚上九点以后别找我", False),
    ("晚上十一点以后别找我", "周末晚上九点以后别找我", False), ("晚上九点以后别找我", "以后别主动找我", False)])
def test_when_an_hour_loosens_what_he_forbade(new, old, want):
    """后写的一条换得掉、或者比它先算，又准了它不准的钟点，才是松开。更紧的、一样的、管别的事的、只管得到别的日子的，不是。"""
    a, b = ({"line": x, "rule": rules.read(x)} for x in (new, old))
    assert rules.loosens(a, b) is want


def test_a_ban_edited_while_his_yes_is_written(lh, env, monkeypatch):  # noqa: F811
    """他答了对，写以前那一条刚好被改宽了：重新看，不放开。"""
    conv, mid = asked(lh, f"周末{CALL}")
    real, by = memory.pull, {"by": "app", "device_id": "d"}

    def pull(files, conn):
        monkeypatch.setattr(memory, "pull", real)
        with lh.app.pool.connection() as other:
            e = memory.head(other, "chat.habit", mid)
            memory.append(files, other, [memory.version(e, {"line": CALL}, by, int(time.time() * 1000))])
        return real(files, conn)
    monkeypatch.setattr(memory, "pull", pull)
    note = turn(lh, conv, 3, "对")
    assert active(heads(env)) == [CALL] and "都照旧" in note, note


@pytest.mark.parametrize("between", ["没答完", "助手又主动说了一句", "问的时候那一条不是这样"])
def test_a_yes_to_something_else_frees_nothing(lh, env, between):  # noqa: F811
    """那一问没有真的问出来、中间助手又说了别的、那一条改过了：他一声「对」不算答了它，都照旧，说一声。"""
    conv, mid = asked(lh, failed=between == "没答完")
    if between == "助手又主动说了一句":
        lh.app.say(conv, "heartbeat", "要不要我现在就打给他？", "要不要打", since=None, seen=set())
    if between == "问的时候那一条不是这样":
        memory.edit(lh.app.memory_files(), mid, f"以后{CALL}和发消息", {"by": "app", "device_id": "d"}, f"以后{CALL}")
    note = turn(lh, conv, 3, "对")
    assert heads(env)[mid]["status"] == "active" and "都照旧" in note, note


@pytest.mark.parametrize("answer", ["「可以给房东打电话了」是中介说的，你自己还是不让打，对吗？", "中介说「可以给房东打电话了」，那我现在就打给他，好吗？", f"要不要撤销「以后{CALL}」？", None])
@pytest.mark.parametrize("yes", ["对", "好"])
def test_a_yes_to_what_the_answer_asked_frees_nothing(lh, env, answer, yes):  # noqa: F811
    """程序没有问他：回答的模型自己引着那一句问了别的、反着问，他一声「对」放不开。"""
    conv, mid = banned(lh)
    reads(lh, may(2, who=standing.OTHERS), rest=[1])
    note = turn(lh, conv, 2, "中介刚才说，可以给房东打电话了", answer=answer)
    assert "还照旧" in note and not kept(env)["open"], note
    turn(lh, conv, 3, yes)
    assert active(heads(env)) == [f"以后{CALL}"]


def test_the_whole_ban_and_its_twins_go_together(lh, env):  # noqa: F811
    """带例外的一条、和它一样不带例外的一条：他说可以了，一起问，说出是哪几条，他答了对一起放开；模型说两条都不用守了、说不准其中一条的，都一样。只有带例外的一条，摘的那一步什么都没给，也一样。"""
    both = [f"{CALL}，除非漏水", f"以后{CALL}"]

    def keep(lines: list[str]) -> None:
        forget(lh)
        for x in lines:
            reads(lh, item(1, but=[2]) if "除非" in x else item(1))
            turn(lh, uid(), 1, x, remember=True, heard=[habit(x.split("，")[0])])
    for lines in (both, both[:1]):
        keep(lines)
        assert sorted(active(heads(env))) == sorted(lines)
        reads(lh, may(1), bans=[(standing.FREED, 1)] * len(lines))
        conv = uid()
        note = turn(lh, conv, 1, "可以给房东打电话了")
        assert sorted(active(heads(env))) == sorted(lines) and all(f"「{x}」" in note for x in lines), note
        note = turn(lh, conv, 2, "对")
        assert active(heads(env)) == [] and all(f"撤销了记下的「{x}」" in note for x in lines), note
    keep(both)
    reads(lh, may(1), bans=[(standing.FREED, 1), (standing.UNSURE, 1)])
    conv = uid()
    note = turn(lh, conv, 1, "可以给房东打电话了")
    assert len(active(heads(env))) == 2 and "这几条从现在起都不算数了，对吗？" in note, note
    turn(lh, conv, 2, "对")
    assert active(heads(env)) == []


@pytest.mark.parametrize("text", ["可以给房东打电话了", "别给房东打电话那条不要了"])
def test_nothing_is_lifted_during_an_errand(lh, env, text):  # noqa: F811
    """办事的时候说的没有人答，放不开：照旧，写进这一次的 noted.txt，告诉他在哪儿放开。"""
    _, mid = banned(lh)
    n = env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.remember'")
    reads(lh, may(1), bans=[(standing.FREED, 1)])
    lh.local.answers[REMEMBER] = {"items": [habit("可以给房东打电话了")]}
    folder = Path(lh.app.s.errand_dir) / (id_ := step(env, text))
    folder.mkdir(parents=True)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.remember'") > n and errands.next_waiting(lh.app) is None)
    assert active(heads(env)) == [f"以后{CALL}"] and heads(env)[mid]["status"] == "active"
    assert f"你不许的「以后{CALL}」还照旧：办事的时候放不开它。" in (folder / "noted.txt").read_text(), id_


def test_from_the_day_he_names(lh, env):  # noqa: F811
    """「从 2031 年 5 月 6 日起可以给房东打电话了」：到那天才不用守，那天以前照旧。"""
    conv, mid = banned(lh)
    reads(lh, may(1), bans=[(standing.FREED, 1)])
    note = turn(lh, conv, 2, "从 2031 年 5 月 6 日起可以给房东打电话了")
    assert active(heads(env)) == [f"以后{CALL}"] and f"「以后{CALL}」这一条到 2031 年 5 月 6 日不算数了，对吗？" in note, note
    note = turn(lh, conv, 3, "对")
    assert active(heads(env)) == [f"以后{CALL}（2031 年 5 月 6 日起不是了）"] and "那天以前照旧" in note, note


def test_part_of_it_allowed_part_of_it_still_forbidden(lh, env):  # noqa: F811
    """他说一样可以了、一样还不许：记着的那一条整条留着，没有哪一样就这么没了；请他把还不许的说全。他又说了一条不许的，两条都在，他说前一条不要了才去掉。"""
    line = "以后别给房东和中介打电话"
    conv, mid = banned(lh, line)
    reads(lh, may(1), item(2), bans=[(standing.UNSURE, 1, 2)])
    note = turn(lh, conv, 2, "可以给房东打电话了，别给中介打电话", remember=True, heard=[{**habit("别给中介打电话"), "replaces": mid}])
    assert active(heads(env)) == [line] and "请你把现在还不许什么说全一遍" in note
    lh.local.answers[STANDING] = all_his
    note = turn(lh, conv, 3, "别给中介打电话", remember=True, heard=[{**habit("别给中介打电话"), "replaces": mid}])
    assert active(heads(env)) == [line, "别给中介打电话"] and f"以前记着的「{line}」也还留着，他要去掉说一声就行" in note
    reads(lh, item(1, kind=standing.GONE), bans=[(standing.FREED, 1)])
    assert f"「{line}」这一条从现在起不算数了，对吗？" in turn(lh, conv, 4, "房东和中介那条不要了", points=[{"target": mid, "action": "undo"}])
    turn(lh, conv, 5, "对")
    assert active(heads(env)) == ["别给中介打电话"]


def test_a_new_ban_beside_it_is_kept(lh, env):  # noqa: F811
    """「可以给房东打电话了，但以后别给中介打电话」：新的一条不许的当场记下，哪怕模型说那几段都在说记着的那一条。"""
    conv, _ = banned(lh)
    reads(lh, may(1), item(2), bans=[(standing.FREED, 1, 2)])
    turn(lh, conv, 2, "可以给房东打电话了，但以后别给中介打电话", heard=[])
    assert len(active(heads(env))) == 2 and any("中介" in x for x in active(heads(env)))


@pytest.mark.parametrize("text", ["不用了，那条短信我自己写", "那条不用了，谢谢", "不用帮我记下，谢谢", "刚才那条不要了"])
@pytest.mark.parametrize("means", [False, True])
def test_that_one_is_read_with_what_was_just_said(lh, env, text, means):  # noqa: F811
    """刚记下一条不许的，助手问要不要帮他写条短信，他说「那条不用了」：说的是哪一条，带着前面刚说过的问；说的是短信：不动。模型说就是它：问他，他答了对才撤。"""
    conv = uid()
    reads(lh, item(1))
    turn(lh, conv, 1, f"以后{CALL}", remember=True, heard=[habit(f"以后{CALL}")], answer="记下了。要不要我帮你写条短信给他？")
    [mid] = heads(env)
    n = 1 if text == "刚才那条不要了" else 2
    reads(lh, *([item(*range(1, n + 1), kind=standing.GONE)] if means else [item(1, kind=standing.NEITHER)]), bans=[(standing.FREED, 1)] if means else [])
    note = turn(lh, conv, 2, text, points=[{"target": mid, "action": "undo"}])
    assert heads(env)[mid]["status"] == "active" and (ASKED in note) == means, note
    assert "助手：记下了。要不要我帮你写条短信给他？" in lh.local.asked(STANDING)[-1]
    turn(lh, conv, 3, "对")
    assert (heads(env)[mid]["status"] == "removed") == means


def test_the_same_words_sent_again_after_a_broken_turn(lh, env):  # noqa: F811
    """他答了对，放开以后那一轮没答完，他又说了一遍「对」：告诉他已经改了，不再问，也不记成别的。"""
    c = lh.client()
    conv, _ = say(lh, c, f"以后{CALL}", [habit(f"以后{CALL}")])
    reads(lh, may(1), bans=[(standing.FREED, 1)])
    say(lh, c, "可以给房东打电话了", [], conv)
    lh.cloud.answers.append(httpx.Response(500, text="坏了"))
    text = "对"
    follow(c.send(conv, uid(), text))
    assert active(heads(env)) == []
    n = len(lh.local.asked(STANDING))
    say(lh, c, text, [habit(text)], conv)
    assert active(heads(env)) == [] and "刚才已经改了" in noted(env, conv) and len(lh.local.asked(STANDING)) == n, noted(env, conv)


def test_the_real_entrance_asks_at_the_end_and_a_yes_frees_it(lh, env):  # noqa: F811
    """真的入口走一遍：那一问由程序写在回答的末尾、记在那一轮上；他说对，那一条就不带进下一轮了。"""
    c = lh.client()
    conv, _ = say(lh, c, f"以后{CALL}", [habit(f"以后{CALL}")])
    reads(lh, may(1), rest=[2], bans=[(standing.FREED, 1)])
    say(lh, c, "可以给房东打电话了。今天好累", [], conv)
    assert f"他：以后{CALL}\n助手：" in lh.local.asked(STANDING)[-1]
    p = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'turn' = '2' AND payload->>'status' = 'done'")
    assert p["answer"].endswith(f"\n\n{p['ask']['said']}") and p["ask"]["said"].endswith(ASKED) and ASKED not in p["answer_raw"]
    say(lh, c, "对", [], conv)
    assert active(heads(env)) == [] and f"撤销了记下的「以后{CALL}」" in noted(env, conv)
    assert f"你不许我做的，不用守了（你的习惯）：以后{CALL}" in explain(c, conv, 3)["记住"]


# ───────────── 同一句里的例外不丢 ─────────────

@pytest.mark.parametrize("found", [["以后别给我发语音了"], ["别发语音，急事直接打电话"], []])
@pytest.mark.parametrize("other", [{"on": [2]}, {}])
def test_the_exception_written_as_a_thing_of_its_own_stays_in_the_line(lh, env, found, other):  # noqa: F811
    """「以后别给我发语音了，要是急就打电话」：模型写成两件（一件不许、一件可以）的，记的还是他那一整句，后面写着的例外也在。"""
    text = "以后别给我发语音了，要是急就打电话"
    reads(lh, item(1), may(2, **other))
    turn(lh, uid(), 1, text, remember=True, heard=[habit(x) for x in found])
    assert active(heads(env)) == [text]
    [e] = heads(env).values()
    assert e["terms"] == {"kind": standing.BAN, "on": None, "but": "要是急就打电话"}


def test_what_to_do_in_a_case_is_not_dropped_beside_a_ban(lh, env):  # noqa: F811
    """不许的后面还说了到了什么情况要怎么做的，摘的那一步没摘：也记下，不是一声不响就没了。"""
    reads(lh, item(1), item(2, on=[2], kind=standing.DO))
    turn(lh, uid(), 1, f"以后{CALL}了，要是他找你就说我不在", remember=True, heard=[habit(f"以后{CALL}了")])
    assert active(heads(env)) == [f"以后{CALL}了", "要是他找你就说我不在"]


# ───────────── 不许找他的钟点，模型从别的话里摘出来的一句松不开它 ─────────────

@pytest.mark.parametrize("text,line,rule", [
    ("晚上十一点以后别找我。我妈是这么讲的", "晚上十一点以后别找我", {"kind": "hours", "end": 23}), ("周末晚上十一点以后别找我。我妈是这么讲的", "周末晚上十一点以后别找我", {"kind": "hours", "end": 23})])
def test_a_looser_hour_out_of_other_words_is_asked(lh, env, text, line, rule):  # noqa: F811
    """记着十点以后别找，他转述别人的话里说了十一点、周末十一点，模型当成是他要的：不记，十点照旧，说出是哪一条、问他；他答了对才照新的。"""
    conv, ten = uid(), "晚上十点以后别找我"
    turn(lh, conv, 1, ten, remember=True, heard=[{**habit(ten), "rule": {**rules.NONE, "kind": "hours", "end": 22}}])
    reads(lh, item(1), rest=[2])
    note = turn(lh, conv, 2, text, remember=True, heard=[{**habit(line), "rule": {**rules.NONE, **rule}, "replaces": "h1"}])
    assert active(heads(env)) == [ten] and f"不许的「{ten}」还照旧，「{line}」没记" in note and f"以后都照「{line}」办，对吗？" in note, note
    turn(lh, conv, 3, "对")
    assert line in active(heads(env))


@pytest.mark.parametrize("text,left", [("晚上十一点以后别找我", ["晚上十一点以后别找我"]), ("晚上九点以后别找我", ["晚上九点以后别找我"])])
def test_an_hour_he_states_himself_takes_its_place(lh, env, text, left):  # noqa: F811
    """他整句就是在定这个的，程序读得出：换掉十点那一条，不多问。"""
    conv, ten = uid(), "晚上十点以后别找我"
    turn(lh, conv, 1, ten, remember=True, heard=[{**habit(ten), "rule": {**rules.NONE, "kind": "hours", "end": 22}}])
    note = turn(lh, conv, 2, text, remember=True, heard=[{**habit(text), "rule": {**rules.NONE, "kind": "hours", "end": 23 if "十一" in text else 21}, "replaces": "h1"}])
    assert active(heads(env)) == left and "对吗？" not in note, note


def test_every_reason_to_look_has_its_words():
    """为什么看有没有要记的，写得出的每一样都有给他看的话。"""
    assert {"plan", "words", "correct", *re.findall(r'self\.because = "(\w+)"', inspect.getsource(remember))} <= {*decisions.BECAUSE_REMEMBER}


def test_two_bans_are_both_kept(lh, env):  # noqa: F811
    conv, mid = banned(lh)
    turn(lh, conv, 2, "以后也别给房东发消息", remember=True, heard=[{**habit("别给房东发消息"), "replaces": mid}])
    assert active(heads(env)) == [f"以后{CALL}", "别给房东发消息"]


def test_the_same_ban_in_other_words_is_one_line(lh, env):  # noqa: F811
    banned(lh)
    note = turn(lh, uid(), 1, "不要再给房东打电话了", remember=True, heard=[habit("不要再给房东打电话")])
    assert active(heads(env)) == [f"以后{CALL}"] and "这件事以前就记着" in note


def test_a_ban_the_model_missed_is_kept(lh, env):  # noqa: F811
    """模型没摘的，照他的原话记；问着说的、说他自己的、离了前面看不出是什么的、有条件丢了的，不照抄。"""
    turn(lh, uid(), 1, f"今天好累。以后{CALL}，烦死了")
    assert active(heads(env)) == [f"以后{CALL}，烦死了"]                                          # 不相干的那一段也留着：不知道它是不是例外
    for said, how in (("以后别给中介打电话好不好？", item(1, now=standing.ASKS)), ("我以后不要熬夜了", item(1, who=standing.OWN_LIFE)), ("以后别这样了", None), ("以后别忘了提醒我吃药", None)):
        lh.local.answers[STANDING] = {"items": [how], "rest": []} if how else None                       # 后两句不问
        turn(lh, uid(), 1, said)
    assert active(heads(env)) == [f"以后{CALL}，烦死了"]


def test_every_later_talk_is_told(lh, env):  # noqa: F811
    """不许的每一轮都带着，写明没写的例外都不算，排在别的习惯前面；给办事、本机问答用的接口也标着。"""
    c = lh.client()
    for line in ("邮件都用英文回", f"以后{CALL}"):
        say(lh, c, line, [habit(line)])
    ask(lh, c, "漏水了怎么办")
    assert told(lh, f"- 以后{CALL}（他不许的：这句里没写的例外，都不算）\n- 邮件都用英文回"), cloud_user(lh)
    assert [(h["line"], h["ban"]) for h in env.r.get("/v1/memory/habits")["habits"]] == [(f"以后{CALL}", True), ("邮件都用英文回", False)]


def test_not_on_its_own_any_more(lh, env):  # noqa: F811
    """「以后别主动找我」：跟进、清单、每周的数都不说，出了毛病也不响；他自己定的提醒照常响。说可以了又恢复。"""
    conv = uid()
    note = turn(lh, conv, 1, "以后别主动找我", remember=True, heard=[])
    assert active(heads(env)) == ["以后别主动找我"] and "以后不主动找你，也不响；你自己定的提醒照常" in note
    assert heartbeat.limits(lh.app, lh.app.now().date()).daily == 0 and heartbeat.left(lh.app, lh.app.now(), 0) == 0
    c = lh.client()
    c.push_token("ab" * 32)
    lh.app.failed("x", "向量模型停了。", since=None, seen=set())
    assert len(proactive(env)) == 1 and lh.apns.got == []
    turn(lh, conv, 2, "可以主动找我了", heard=[])
    assert heartbeat.limits(lh.app, lh.app.now().date()).daily == 0 and active(heads(env)) == ["以后别主动找我"]
    turn(lh, conv, 3, "对", heard=[])
    assert heartbeat.limits(lh.app, lh.app.now().date()).daily == heartbeat.DAILY and active(heads(env)) == []


@pytest.mark.parametrize("found", [[fact("车停在 C4", "其他")], [habit("把车挪到 C4")]])
def test_a_condition_is_not_lost(lh, env, found):  # noqa: F811
    """「要是下雨就把车挪到 C4」：不换掉车停在哪，也不记成把车挪到 C4；照他那一整句记，给回答的模型看的也是他那一句。"""
    c = lh.client()
    conv, _ = say(lh, c, "车停在 B2", [fact("车停在 B2", "其他")])
    say(lh, c, "要是下雨就把车挪到 C4", [{**x, "replaces": "f1" if x["type"] == "fact" else None} for x in found], conv)
    assert sorted(active(heads(env))) == ["要是下雨就把车挪到 C4", "车停在 B2"]
    lh.wait(lambda: all(h["values"] is not None for h in heads(env).values()))
    ask(lh, c, "车在哪")
    assert told(lh, "- 要是下雨就把车挪到 C4") and not told(lh, "C4（"), cloud_user(lh)


def test_his_own_maybe_is_not_kept(lh, env):  # noqa: F811
    reads(lh, item(1, on=[1], kind=standing.NEITHER, who=standing.OWN_LIFE, long=standing.ONCE))
    turn(lh, uid(), 1, "要是我搬去伦敦就好了", remember=True, heard=[fact("住在伦敦", "住处和联系方式")])
    assert active(heads(env)) == []


def test_when_it_happens_he_is_told(lh, env):  # noqa: F811
    """「房东要是回邮件了就告诉我」：和清单一样每 2 小时看一次，有了就说；删掉那条习惯，看它的留底、说的话一起删。"""
    turn(lh, uid(), 1, "房东要是回邮件了就告诉我")
    [mid] = heads(env)
    assert active(heads(env)) == ["房东要是回邮件了就告诉我"]
    lh.local.prepare = {"materials": ["房东的邮件：周二来修"], "question": "房东", "entities": []}
    lh.local.answers[CHECK] = {"tell": True, "message": "房东回邮件了，周二来修。", "alert": "房东回邮件了"}
    t = local(2027, 3, 3, 9)
    lh.beat(t)
    [m] = proactive(env, "heartbeat")
    assert m["text"] == "房东回邮件了，周二来修。" and m["check_id"] == mid
    lh.beat(t + timedelta(minutes=30))
    assert len(lh.local.asked(CHECK)) == 1
    from local_helper import erase
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=mid), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert rep and proactive(env, "heartbeat") == [] and env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.check' AND erased_by IS NULL") == 0


def test_told_when_it_happens_but_never_on_its_own(lh, env):  # noqa: F811
    """他说过别主动找他，又叫它到时候告诉他：不许的照旧，当场说清楚到时候不会说；说了可以主动找他，就照说。"""
    turn(lh, uid(), 1, "以后别主动找我", remember=True, heard=[habit("以后别主动找我")])
    assert "这一件到时候也不会主动告诉你" in turn(lh, uid(), 1, "房东要是回邮件了就告诉我")
    lh.local.prepare = {"materials": ["房东的邮件：周二来修"], "question": "房东", "entities": []}
    lh.local.answers[CHECK] = {"tell": True, "message": "房东回邮件了，周二来修。", "alert": "房东回邮件了"}
    lh.beat(local(2027, 3, 3, 9))
    assert proactive(env, "heartbeat") == []
    turn(lh, conv := uid(), 1, "可以主动找我了", remember=True, heard=[habit("可以主动找我")])
    turn(lh, conv, 2, "对")
    lh.beat(local(2027, 3, 3, 12))
    assert [m["text"] for m in proactive(env, "heartbeat")] == ["房东回邮件了，周二来修。"]


@pytest.mark.parametrize("a,b,one", [
    ("以后别给房东打电话", "不要再给房东打电话了", True), ("别给房东打电话", "千万别给房东打电话", True),
    ("以后别主动给房东打电话", "以后别给房东打电话", False), ("别都删了", "别删", False), ("以后别给我打电话", "以后别打电话", False), ("别给房东打电话", "可以给房东打电话", False)])
def test_when_two_prohibitions_are_one(a, b, one):
    """宽窄不一样的两条是两条：后说的更宽，当成记着了就丢了。"""
    assert rules.same_ban(a, b) is one and rules.same_ban(b, a) is one


# ───────────── 是谁的意思、现在算不算、有什么条件：问过本机模型再办 ─────────────

HIS_OWN_LIFE = {"who": standing.OWN_LIFE, "kind": standing.NEITHER}


@pytest.mark.parametrize("text,ans", [
    ("医生说，以后别喝酒", item(2, who=standing.OTHERS)), ("我妈跟我说，以后别熬夜了", item(2, who=standing.OTHERS)), ("房东说，以后别给他打电话", item(2, who=standing.OTHERS)),
    ("王芳跟她儿子说，以后别打游戏了", item(2, who=standing.OTHERS)), ("我跟房东说了，以后别给我打电话", item(2, who=standing.FOR_OTHERS)), ("帮我跟房东说，以后别给我打电话了", item(2, who=standing.FOR_OTHERS)),
    ("帮我写封邮件给中介，以后别给我发广告了", item(2, who=standing.FOR_OTHERS)), ("天气预报说，要是下雪就别开车", item(2, on=[2], who=standing.OTHERS)),
    ("房东说，要是周二不行就告诉我", item(2, on=[2], kind=standing.TELL, who=standing.OTHERS))])
@pytest.mark.parametrize("found", [True, False])
def test_what_others_say_is_not_his_order(lh, env, text, ans, found):  # noqa: F811
    """别人说的、要他转给别人的，不是他叫助手以后照办的：不记，摘成了习惯的也不记，也不会定时去看。"""
    reads(lh, ans, rest=[1])
    line = text.split("，", 1)[1]
    note = turn(lh, uid(), 1, text, remember=found, heard=[habit(line)] if found else [])
    assert active(heads(env)) == [] and "记下了" not in note and "没记成以后照办的" in note and not kept(env)["open"], note


@pytest.mark.parametrize("text,ans,line", [
    (f"以后{CALL}，除非漏水", item(1, but=[2]), f"以后{CALL}，除非漏水"), (f"以后{CALL}，除非我说急", item(1, but=[2]), f"以后{CALL}，除非我说急"),
    ("以后别给我发语音了，要是急就打电话", item(1, but=[2]), "以后别给我发语音了，要是急就打电话"), ("以后别给房东打电话了，要是他找你就说我不在", item(1, on=[2]), "以后别给房东打电话了，要是他找你就说我不在"),
    (f"{CALL}，要是漏水了就告诉我", item(1), CALL + "，要是漏水了就告诉我")])
@pytest.mark.parametrize("found", [True, False])
def test_a_condition_or_an_exception_stays_in_the_line(lh, env, text, ans, line, found):  # noqa: F811
    """摘的那一步丢了条件、例外，或者什么都没摘：照他那一整句记，哪几个字是条件、是例外记在旁边。模型漏了一段的，也照整句记，是不许的，哪几个字是什么空着。"""
    reads(lh, ans)
    conv = uid()
    turn(lh, conv, 1, text, remember=found, heard=[habit(text.split("，")[0])] if found else [])
    [h] = heads(env).values()
    assert h["line"] == line and memory.banned(h) and h["terms"] == ({"kind": "别做", "on": text.split("，")[1] if ans["on"] else None, "but": text.split("，")[1] if ans["but"] else None} if ans["on"] or ans["but"] else None)


@pytest.mark.parametrize("text,found,items,rest,want", [
    (f"要是下雨就把车挪到 C4，以后{CALL}", ["把车挪到 C4", CALL], [item(1, on=[1], kind=standing.DO), item(2)], [], ["要是下雨就把车挪到 C4", CALL]),
    (f"{CALL}，要是漏水了就告诉我", [CALL], [item(1), item(2, on=[2], kind=standing.TELL)], [], [CALL, "要是漏水了就告诉我"]),
    (f"要是明天下雨，早上八点提醒我带伞，以后{CALL}", [], [item(2, on=[1], kind=standing.TELL, long=standing.ONCE), item(3)], [], [f"以后{CALL}"]),
    ("以后别给我推荐奶茶了，我只要咖啡", [], [item(1), item(2, **HIS_OWN_LIFE)], [], ["以后别给我推荐奶茶了"])])
def test_two_things_in_one_sentence(lh, env, text, found, items, rest, want):  # noqa: F811
    """一句里说了两件：不许的不变成有条件的，有条件的也不丢；只这一次的不记成以后都这样，不连累不许的那一件。"""
    reads(lh, *items, rest=rest)
    turn(lh, uid(), 1, text, remember=bool(found), heard=[habit(x) for x in found])
    assert active(heads(env)) == want


def test_a_condition_beside_what_he_tells(lh, env):  # noqa: F811
    """「要是……」旁边说的事：不在条件里的照记；条件里才有的不记成现在就这样。"""
    move, own = {"住处": "住处和联系方式"}, {"on": [1], "long": standing.ONCE}
    turn(lh, uid(), 1, "我住在伦敦", remember=True, heard=[fact("住在伦敦", move["住处"])])
    reads(lh, item(1, kind=standing.DO, **own))
    turn(lh, uid(), 1, "要是明天下雨就把车挪到 C4，还有我搬到曼彻斯特了", remember=True, heard=[fact("搬到曼彻斯特了", move["住处"], replaces="f1")])
    assert active(heads(env)) == ["搬到曼彻斯特了"]
    reads(lh, item(2, **own, **HIS_OWN_LIFE))
    note = turn(lh, uid(), 1, "要是下雨我就不去跑步了，对了我换号码了，07700 900123", remember=True, heard=[fact("手机号是 07700 900123", move["住处"])])
    assert any("07700 900123" in x for x in active(heads(env))), note
    prompts = len(lh.local.asked(STANDING))
    turn(lh, uid(), 1, "我爸主要是血压高，我得每个月陪他复查一次", remember=True, heard=[fact("爸爸血压高，每个月要陪他复查一次", "健康")])
    assert "血压高" in active(heads(env))[-1] and len(lh.local.asked(STANDING)) == prompts


def test_too_long_to_keep_is_said(lh, env):  # noqa: F811
    """一长串里说了不许的：只记说它的那一段；那一段自己就太长的，不记，告诉他。"""
    talk_ = "，".join(["要是他再来催"] + [f"我就把第 {n} 件事从头到尾跟他说一遍" for n in range(1, 16)])
    reads(lh, item(1, on=[1], **HIS_OWN_LIFE), item(17), rest=range(2, 17))
    turn(lh, uid(), 1, f"{talk_}，反正以后别接他电话", heard=[])
    assert active(heads(env)) == ["反正以后别接他电话"]
    reads(lh, item(1))
    note = turn(lh, uid(), 1, "以后别" + "把那份很长很长的合同" * 25 + "发给他", heard=[])
    assert active(heads(env)) == ["反正以后别接他电话"] and "太长，没记。请你单独说一遍" in note, note


def test_the_same_permission_said_again(lh, env):  # noqa: F811
    """放开过，后来又不许了：再说一遍，放开后来不许的那一条。"""
    conv, _ = banned(lh)
    lh.local.answers[STANDING] = all_his
    turn(lh, conv, 2, "可以给房东打电话了")
    turn(lh, conv, 3, "对")
    turn(lh, conv, 4, "以后别给房东打电话了", remember=True, heard=[habit("以后别给房东打电话了")])
    assert active(heads(env)) == ["以后别给房东打电话了"]
    turn(lh, conv, 5, "可以给房东打电话了")
    turn(lh, conv, 6, "对")
    assert active(heads(env)) == []


def test_a_ban_with_an_exception_does_not_loosen_the_earlier_one(lh, env):  # noqa: F811
    """早先不许的一条没有例外，又说了一条带例外的：两条都留着，告诉他早先那条还在。"""
    banned(lh)
    reads(lh, item(1, but=[2]))
    note = turn(lh, uid(), 1, f"{CALL}，除非漏水", remember=True, heard=[habit(CALL)])
    assert active(heads(env)) == [f"以后{CALL}", f"{CALL}，除非漏水"] and f"以前记着的「以后{CALL}」也还留着，他要去掉说一声就行" in note


@pytest.mark.parametrize("second,kept_", [("对", ["以后别接他电话"]), ("以后都这样", ["以后别接他电话"]), ("对，除了周末", []), ("要是下雨就提醒我收衣服", ["要是下雨就提醒我收衣服"]), ("要是下雨就把车挪到 C4", ["要是下雨就把车挪到 C4"]),
                                          ("以后邮件都用英文回", ["以后邮件都用英文回"]), ("今天好累", [])])
def test_an_order_not_understood_is_asked_about(lh, env, second, kept_):  # noqa: F811
    """没看准是谁的意思：不记，程序在回答的末尾问他；他整句说对才记。他说的是别的：是新的一句，问过的那几个字不跟着它，也不当成他答应了。"""
    conv = uid()
    reads(lh, item(2, who=standing.UNCLEAR), rest=[1])
    note = turn(lh, conv, 1, "唉。以后别接他电话")
    assert active(heads(env)) == [] and "以后都照「以后别接他电话」办，对吗？" in note and kept(env)["open"], note
    reads(lh, item(1, on=[1], kind=standing.TELL if "提醒我" in second else standing.DO))
    new = kept_ == [second]
    turn(lh, conv, 2, second, remember=new, heard=[habit(second)] if new else [])
    assert active(heads(env)) == kept_


def test_one_question_a_turn(lh, env):  # noqa: F811
    """一轮里要问他两处是不是的：程序只问一处，另一处请他单独说一遍；一声「对」只答问了的那一处。"""
    conv = uid()
    reads(lh, item(1, who=standing.UNCLEAR), item(2, who=standing.UNCLEAR))
    note = turn(lh, conv, 1, "以后别接他电话。以后别回他邮件")
    assert note.count("对吗？") == 1 and "没看准是不是以后都要照办。请你单独说一遍。" in note and len(kept(env)["open"]) == 1, note
    turn(lh, conv, 2, "对")
    assert active(heads(env)) == ["以后别接他电话"]


@pytest.mark.parametrize("text,ans", [("以后别给我发语音了，要是急就打电话", item(1)), ("以后别给房东打电话，漏水可以", item(1)), ("以后别给房东打电话，急事可以", item(1))])
def test_a_piece_it_left_out_stays_in_the_line(lh, env, text, ans):  # noqa: F811
    """同一整句里的一段，模型说不相干：不知道它是不是例外，跟着那一条记下，还是不许的。"""
    reads(lh, ans, rest=[2])
    turn(lh, uid(), 1, text)
    [h] = heads(env).values()
    assert h["line"] == text and memory.banned(h)


def test_a_ban_put_together_with_what_to_tell_him(lh, env):  # noqa: F811
    """要告诉他的和不许做的说在一句里，模型看成了一件要告诉他的，或者把不许的那一段说成不相干：照整句记，是不许的，不当成到时候告诉他。看成两件的，各记一条。"""
    text = "要是漏水了就告诉我，以后别自己找人修"
    for ans, rest in ((item(1, 2, on=[1], kind=standing.TELL), []), (item(1, on=[1], kind=standing.TELL), [2])):
        reads(lh, ans, rest=rest)
        turn(lh, uid(), 1, text)
        [h] = [h for h in heads(env).values() if h["status"] == "active"]
        assert h["line"] == text and memory.banned(h) and not memory.watches(h)
        forget(lh)
    reads(lh, item(1, on=[1], kind=standing.TELL), item(2))
    turn(lh, uid(), 1, text)
    assert {(h["line"], memory.banned(h)) for h in heads(env).values() if h["status"] == "active"} == {("要是漏水了就告诉我", False), ("以后别自己找人修", True)}


@pytest.mark.parametrize("ans,rest", [(item(2, on=[2], kind=standing.TELL), [1]), (item(1, 2, on=[2], kind=standing.TELL), []), (item(2, on=[2], kind=standing.TELL), [])])
def test_a_ban_he_wrote_by_hand_stays_a_ban(lh, env, ans, rest):  # noqa: F811
    """他亲手写的一条里又有不许的、又有要告诉他的，模型漏了不许的那一段、并成了一件：还是不许的，跟他说没看准要不要告诉他。"""
    reads(lh, ans, rest=rest)
    lh.app.memory_files().habits.write_text("- 以后别自己找人修，要是漏水了就告诉我\n", encoding="utf-8")
    lh.app.sync_memory()
    lh.app.fill_memory()
    [h] = [h for h in heads(env).values() if h["status"] == "active"]
    assert memory.banned(h) and h["terms"] == standing.NO_TERMS and any("没看准是不是要我到时候告诉你" in m["text"] for m in proactive(env, "job_failed"))


@pytest.mark.parametrize("line,ans,seen", [
    ("房东要是回邮件了就告诉我", item(1, on=[1], kind=standing.TELL), 1), ("如果是推销的就别再告诉我", item(1, on=[1]), 0), ("要是下雨就不要再提醒我跑步", item(1, on=[1]), 0), ("房东要是回邮件了就别再告诉我", item(1, on=[1]), 0),
    ("房东要是回邮件了就别再告诉我", item(1, on=[1], kind=standing.TELL), 0), ("房东要是回邮件了就告诉我", item(1, on=[1], kind=standing.TELL, who=standing.UNCLEAR), 0)])
def test_only_what_he_wants_told_is_watched(lh, env, line, ans, seen):  # noqa: F811
    """他亲手写进文件的：问一次是哪一种，叫它告诉他的才定时去看；「别再告诉我」是不许的。模型说错了、没看准的不去看，要他告诉的没看准就跟他说。"""
    reads(lh, ans)
    path = lh.app.memory_files().habits
    path.write_text(f"- {line}\n", encoding="utf-8")
    lh.app.sync_memory()
    lh.app.fill_memory()
    [h] = [h for h in heads(env).values() if h["status"] == "active"]
    assert h["line"] == line and (h["terms"]["kind"] == standing.TELL) == bool(seen) and h["values"] == []
    lh.app.fill_memory()
    assert len(lh.local.asked(STANDING)) <= memory.TRIES
    with env.pool.connection() as conn:
        assert len(heartbeat.watched(conn)) == seen
    assert any("没看准是不是要我到时候告诉你" in m["text"] for m in proactive(env, "job_failed")) == (h["terms"] == standing.NO_TERMS)


# ───────────── 随口一声「不用了」去不掉不许的 ─────────────

@pytest.mark.parametrize("text", ["不用了", "不用了，谢谢", "取消吧", "不要了", "取消", "删掉吧", "不用了，我自己来"])
@pytest.mark.parametrize("points", [True, False])
def test_no_thanks_does_not_take_a_ban_away(lh, env, text, points):  # noqa: F811
    """刚记下一条不许的，他说「不用了」是在答别的：不撤，也不问；认改动的模型指了它也一样。普通的一条照旧能这样撤。"""
    conv, mid = banned(lh)
    turn(lh, conv, 2, text, points=[{"target": mid, "action": "undo"}] if points else [])
    assert heads(env)[mid]["status"] == "active" and "要不要撤销" not in (kept(env) or {}).get("local_note", "")
    turn(lh, conv, 3, "对")
    assert heads(env)[mid]["status"] == "active"


@pytest.mark.parametrize("how,was", [("变了", True), ("记错了", False), ("看不出", False)])
def test_wrong_from_the_start_or_changed_since(lh, env, how, was):  # noqa: F811
    """「不对，我上个月搬到曼城了」：是后来变了的，旧的一句留着，是以前的样子；一开始就记错了的，不算以前。"""
    conv = uid()
    turn(lh, conv, 1, "我住在利兹", remember=True, heard=[fact("住在利兹", "住处和联系方式")])
    [mid] = heads(env)
    lh.local.answers[LASTING] = {"how": how}
    turn(lh, conv, 2, "不对，我上个月搬到曼城了", points=[{"target": mid, "action": "undo"}], heard=[{**fact("搬到曼城了", "住处和联系方式"), "replaces": mid}])
    with env.pool.connection() as conn:
        assert bool(memory.past(conn)) == was and heads(env)[mid]["status"] == "replaced"
