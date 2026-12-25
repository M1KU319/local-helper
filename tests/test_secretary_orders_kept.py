"""他说「以后别……」的一直算数，「要是……就……」的不丢条件（docs/秘书后台.md「它记住什么」）。人和事全是编的。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from test_secretary import CHECK, uid
from test_secretary_learn import cloud_user, heads
from test_secretary_memory import ask, fact, habit, lh, say  # noqa: F401
from test_secretary_proactive import local, proactive
from test_secretary_remembered import active, turn

from local_helper.pseudonym import normalize
from local_helper.secretary import heartbeat, memory, rules
from local_helper.secretary.plain import conditional, if_orders, tell_me

CALL = "别给房东打电话"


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


@pytest.mark.parametrize("said,want", [
    ("可以给房东打电话了", True), ("现在又能给房东打电话了", True), ("You can call my landlord again", True),
    ("可以给房东打电话吗", False), ("要是他不回，可以给房东打电话了", False), ("这次可以给房东打电话", False), ("今天可以给房东打电话了", False), ("房东说可以给他打电话了", False),
    ("不能给房东打电话了", False), ("只有急事才可以打给房东了", False), ("给房东打电话", False)])
def test_what_clearly_lifts_a_ban(said, want):
    """清清楚楚说可以了的才算；问着说的、有条件的、只这一次的、转述别人的、反着说的，都不算。"""
    assert rules.lifts(said) is want


@pytest.mark.parametrize("said,ban,want", [
    ("可以给房东打电话了", "以后别给房东打电话", True), ("现在又能给房东打电话了", "以后别给房东打电话", True), ("可以给房东和中介打电话了", "别给房东和中介打电话", True), ("邮件里可以写电话号码了", "邮件里不写电话号码", True),
    ("可以把地址告诉别人了", "绝不要把地址告诉别人", True), ("You can call my landlord again", "Never call my landlord", True), ("可以主动找我了", "以后别主动找我", True),
    ("可以给房东打电话了", "别给房东和中介打电话", False), ("可以给房东打电话了", "别给房东以外的人打电话", False), ("可以打扰我了", "开会的时候不要打扰我", False), ("可以给房东的律师打电话了", "以后别给房东打电话", False),
    ("房东可以给我打电话了", "以后别给房东打电话", False), ("我妹可以给房东打电话了", "以后别给房东打电话", False), ("you can mail Orla my clean landlord card again", "Never call my landlord", False)])
def test_he_has_to_name_just_that(said, ban, want):
    """放开的是哪一条：说的和那一条一样才算；只说了一半的、多说了一样的、字一样先后不一样的，都不算。"""
    assert rules.frees(said, ban) is want


@pytest.mark.parametrize("line,want", [
    ("以后别主动找我", True), ("别主动给我发消息了", True), ("以后都不要来找我", True), ("别找我", False), ("今天别找我", False), ("以后别主动找我妈", False), ("以后别在周末主动找我", False)])
def test_never_on_its_own_is_a_rule(line, want):
    assert (rules.read(line) == {"kind": "daily", "n": 0}) is want


def test_a_condition_and_what_it_asks():
    assert [o for *_, o in if_orders("要是下雨就把车挪到 C4")] == [True] and [o for *_, o in if_orders("要是下雨我就不去了")] == [False]
    assert [o for *_, o in if_orders("如果下雨要不要带伞？")] == [False] and if_orders("他的话很多，我住在约克") == []
    [(a, b, o)] = if_orders("我住在利兹。提醒我收衣服，要是下雨")
    assert "我住在利兹。提醒我收衣服，要是下雨"[a:b] == "提醒我收衣服，要是下雨" and o
    assert tell_me("房东要是回邮件了就告诉我") and not tell_me("要是下雨就把车挪到 C4") and not conditional("对花生过敏")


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
    """模型说新的一条换掉了不许的那条：他自己没清楚说可以了，不换，问他。"""
    conv, mid = banned(lh)
    for n, (said, line) in enumerate((("给房东打电话的时候先说我是 5B 的", "给房东打电话先说是 5B 的"), ("可以给房东打电话吗，漏水了", "可以给房东打电话"), ("要是漏水了可以给房东打电话了", "可以给房东打电话")), 2):
        note = turn(lh, conv, n, said, remember=True, heard=[{**habit(line), "replaces": mid}])
        assert heads(env)[mid]["status"] == "active" and "换掉了" not in note, (said, note)
    conv = uid()
    note = turn(lh, conv, 1, "给房东打电话先说我是 5B 的", remember=True, heard=[habit("给房东打电话先说是 5B 的")])          # 别的对话里，模型也没说换掉
    assert active(heads(env)) == [f"以后{CALL}"] and "要放开的话，说一声那一条不要了" in note
    for n, said in enumerate(("好", "对", "继续吧", "都行"), 2):                                      # 随口答应，放不开它
        turn(lh, conv, n, said)
        assert active(heads(env)) == [f"以后{CALL}"], said


@pytest.mark.parametrize("found", [True, False])
def test_he_lifts_it_himself(lh, env, found):  # noqa: F811
    """他清楚说可以了：换掉，模型没摘出来也一样。"""
    conv, mid = banned(lh)
    note = turn(lh, conv, 2, "可以给房东打电话了", remember=found, heard=[habit("可以给房东打电话了")] if found else [])
    assert active(heads(env)) == ["可以给房东打电话了"] and heads(env)[mid]["status"] == "replaced" and f"换掉了以前记的「以后{CALL}」" in note


def test_something_else_he_allows_does_not_lift_it(lh, env):  # noqa: F811
    conv, mid = banned(lh)
    for n, said in enumerate(("可以给房东的律师打电话了", "房东可以给我打电话了"), 2):
        note = turn(lh, conv, n, said, remember=True, heard=[{**habit(said), "replaces": mid}])
        assert heads(env)[mid]["status"] == "active" and "换掉了" not in note, (said, note)


def test_a_model_that_points_at_it_does_not_take_it_away(lh, env):  # noqa: F811
    """认改动的模型说他是在撤那一条：他没说不要了，不撤；他自己说那一条不要了，才撤。"""
    conv, mid = banned(lh)
    for n, said in enumerate(("帮我给房东打个电话", "房东的电话是多少", "好的，继续吧", "这次给房东打个电话吧"), 2):
        turn(lh, conv, n, said, points=[{"target": mid, "action": "undo"}])
        assert heads(env)[mid]["status"] == "active", said
    turn(lh, conv, 6, "别给房东打电话那条不要了", points=[{"target": mid, "action": "undo"}])
    assert heads(env)[mid]["status"] == "removed"


def test_asked_and_he_says_yes(lh, env):  # noqa: F811
    conv, mid = banned(lh, "以后别给房东和中介打电话")
    note = turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}])
    assert active(heads(env)) == ["以后别给房东和中介打电话"] and "只放开一部分的，请他把还不许的再说一遍" in note
    turn(lh, conv, 3, "对", heard=[])
    assert active(heads(env)) == ["可以给房东打电话"]


@pytest.mark.parametrize("said", ["都行", "好的，继续", "你定吧"])
def test_asked_and_he_does_not_really_say_yes(lh, env, said):  # noqa: F811
    conv, mid = banned(lh, "以后别给房东和中介打电话")
    turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}])
    turn(lh, conv, 3, said, heard=[])
    assert active(heads(env)) == ["以后别给房东和中介打电话"]


def test_asked_and_he_says_what_is_still_forbidden(lh, env):  # noqa: F811
    conv, mid = banned(lh, "以后别给房东和中介打电话")
    turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}])
    turn(lh, conv, 3, "别给中介打电话", remember=True, heard=[habit("别给中介打电话")])
    assert active(heads(env)) == ["别给中介打电话"]


def test_what_he_did_not_mention_stays_forbidden(lh, env):  # noqa: F811
    """三样不许，他说一样可以了、一样还不许：第三样他没说，那一条留着。"""
    conv, mid = banned(lh, "以后别给房东、中介和律师打电话")
    turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}])
    turn(lh, conv, 3, "别给中介打电话", remember=True, heard=[habit("别给中介打电话")])
    assert active(heads(env)) == ["以后别给房东、中介和律师打电话", "别给中介打电话"]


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
    assert active(heads(env)) == [f"以后{CALL}"]
    for said in ("以后别给中介打电话好不好？", "我以后不要熬夜了", "以后别这样了", "以后别忘了提醒我吃药"):
        turn(lh, uid(), 1, said)
    assert active(heads(env)) == [f"以后{CALL}"]


def test_every_later_talk_is_told(lh, env):  # noqa: F811
    """不许的每一轮都带着，写明没有例外，排在别的习惯前面；给办事、本机问答用的接口也标着。"""
    c = lh.client()
    for line in ("邮件都用英文回", f"以后{CALL}"):
        say(lh, c, line, [habit(line)])
    ask(lh, c, "漏水了怎么办")
    assert told(lh, f"- 以后{CALL}（他不许的：没有例外）\n- 邮件都用英文回"), cloud_user(lh)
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
    assert heartbeat.limits(lh.app, lh.app.now().date()).daily == heartbeat.DAILY and active(heads(env)) == ["可以主动找我了"]


@pytest.mark.parametrize("found", [[fact("车停在 C4", "其他")], [habit("把车挪到 C4")]])
def test_a_condition_is_not_lost(lh, env, found):  # noqa: F811
    """「要是下雨就把车挪到 C4」：不换掉车停在哪，也不记成把车挪到 C4；照他那一整句记，给回答的模型写明条件到了才算。"""
    c = lh.client()
    conv, _ = say(lh, c, "车停在 B2", [fact("车停在 B2", "其他")])
    say(lh, c, "要是下雨就把车挪到 C4", [{**x, "replaces": "f1" if x["type"] == "fact" else None} for x in found], conv)
    assert sorted(active(heads(env))) == ["要是下雨就把车挪到 C4", "车停在 B2"]
    lh.wait(lambda: all(h["values"] is not None for h in heads(env).values()))
    ask(lh, c, "车在哪")
    assert told(lh, "- 要是下雨就把车挪到 C4（条件到了才算）"), cloud_user(lh)


def test_his_own_maybe_is_not_kept(lh, env):  # noqa: F811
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
    assert "这一件到时候也不会主动告诉他" in turn(lh, uid(), 1, "房东要是回邮件了就告诉我")
    lh.local.prepare = {"materials": ["房东的邮件：周二来修"], "question": "房东", "entities": []}
    lh.local.answers[CHECK] = {"tell": True, "message": "房东回邮件了，周二来修。", "alert": "房东回邮件了"}
    lh.beat(local(2027, 3, 3, 9))
    assert proactive(env, "heartbeat") == []
    turn(lh, uid(), 1, "可以主动找我了", remember=True, heard=[habit("可以主动找我")])
    lh.beat(local(2027, 3, 3, 12))
    assert [m["text"] for m in proactive(env, "heartbeat")] == ["房东回邮件了，周二来修。"]


@pytest.mark.parametrize("said,ban", [("可以给我打电话了", "以后别打电话"), ("可以发给我了", "以后别发"), ("可以给我妈打电话了", "以后别打电话")])
def test_letting_him_be_called_is_not_letting_anybody_be_called(said, ban):
    """不许的那条比他放开的宽：不放开。"""
    assert not rules.frees(said, ban)


@pytest.mark.parametrize("a,b,one", [
    ("以后别给房东打电话", "不要再给房东打电话了", True), ("别给房东打电话", "千万别给房东打电话", True),
    ("以后别主动给房东打电话", "以后别给房东打电话", False), ("别都删了", "别删", False), ("以后别给我打电话", "以后别打电话", False), ("别给房东打电话", "可以给房东打电话", False)])
def test_when_two_prohibitions_are_one(a, b, one):
    """宽窄不一样的两条是两条：后说的更宽，当成记着了就丢了。"""
    assert rules.same_ban(a, b) is one and rules.same_ban(b, a) is one
