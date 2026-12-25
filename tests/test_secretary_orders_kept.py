"""他说「以后别……」的一直算数，「要是……就……」的不丢条件（docs/秘书后台.md「它记住什么」）。人和事全是编的。"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from test_secretary import CHECK, LASTING, STANDING, uid
from test_secretary_learn import cloud_user, heads
from test_secretary_memory import ask, fact, habit, lh, say  # noqa: F401
from test_secretary_proactive import local, proactive
from test_secretary_remembered import active, forget, kept, turn

from local_helper.pseudonym import normalize
from local_helper.secretary import heartbeat, memory, rules, standing
from local_helper.secretary.remember import NOT_CHECKED
from local_helper.vision import BadAnswer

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


@pytest.mark.parametrize("said,ban,want", [
    ("可以给房东打电话了", "以后别给房东打电话", True), ("现在又能给房东打电话了", "以后别给房东打电话", True), ("可以给房东和中介打电话了", "别给房东和中介打电话", True), ("邮件里可以写电话号码了", "邮件里不写电话号码", True),
    ("可以把地址告诉别人了", "绝不要把地址告诉别人", True), ("You can call my landlord again", "Never call my landlord", True), ("可以主动找我了", "以后别主动找我", True),
    ("可以给房东打电话了", "别给房东和中介打电话", False), ("可以给房东打电话了", "别给房东以外的人打电话", False), ("可以打扰我了", "开会的时候不要打扰我", False), ("可以给房东的律师打电话了", "以后别给房东打电话", False),
    ("房东可以给我打电话了", "以后别给房东打电话", False), ("我妹可以给房东打电话了", "以后别给房东打电话", False), ("you can mail Orla my clean landlord card again", "Never call my landlord", False),
    ("可以给房东打电话吗", "以后别给房东打电话", False), ("不能给房东打电话了", "以后别给房东打电话", False), ("「可以给房东打电话了」", "以后别给房东打电话", False), ("可以给房东打电话了吧", "以后别给房东打电话", False),
    ("要是他不回可以给房东打电话了", "以后别给房东打电话", False), ("这次可以给房东打电话了", "以后别给房东打电话", False), ("房东说可以给他打电话了", "以后别给房东打电话", False), ("给房东打电话", "以后别给房东打电话", False)])
def test_he_has_to_name_just_that(said, ban, want):
    """放开的是哪一条：说的和那一条一样才算；只说了一半的、多说了一样的、字一样先后不一样的，问着说的、反着说的、引着的，都不算。"""
    assert rules.frees(said, ban) is want


@pytest.mark.parametrize("line,want", [
    ("以后别主动找我", True), ("别主动给我发消息了", True), ("以后都不要来找我", True), ("别找我", False), ("今天别找我", False), ("以后别主动找我妈", False), ("以后别在周末主动找我", False)])
def test_never_on_its_own_is_a_rule(line, want):
    assert (rules.read(line) == {"kind": "daily", "n": 0}) is want


def item(*what: int, on=(), but=(), kind: str = standing.BAN, who: str = standing.HIS, now: str = standing.HOLDS, long: str = standing.ALWAYS) -> dict:
    """本机模型看他叫助手以后照办的一处，回答里的一件。"""
    return {"what": [*what], "on": [*on], "but": [*but], "kind": kind, "who": who, "now": now, "long": long}


def reads(lh, *items: dict, rest=()) -> None:
    lh.local.answers[STANDING] = {"items": [*items], "rest": [*rest]}


@pytest.mark.parametrize("text,found,known,want", [
    # 问的
    (f"今天好累。以后{CALL}，烦死了", [], [], {2}), ("医生说，以后别喝酒", [], [], {2}), (f"以后{CALL}，除非漏水", [f"以后{CALL}"], [], {1, 2}), (f"以后{CALL}", [], [], {1}),
    ("以后别给我推荐奶茶了，我只要咖啡", [], [], {1, 2}), ("房东说，要是周二不行就告诉我", [], [], {2}), ("中介刚才说，可以给房东打电话了", [], [CALL], {2}), ("可以给房东打电话了。算了，还是别打了", [], [CALL], {1, 3}),
    # 不问的：整段就是那一件、整段只说可以了、说的不是以后怎么办
    (f"以后{CALL}", [f"以后{CALL}"], [], set()), (f"以后{CALL}，谢谢", [CALL], [], set()), ("可以给房东打电话了", [], [CALL], set()), ("可以给房东打电话了，谢谢", [], [CALL], set()), ("九点以后别找我", [], [], set()),
    ("我爸主要是血压高，我得每个月陪他复查一次", [], [], set()), ("要是明天下雨怎么办？", [], [], set()), ("以后别这样了", [], [], set()), ("他的话很多，我住在约克", [], [], set()), ("邮件都用英文回", ["邮件都用英文回"], [], set())])
def test_where_it_has_to_ask(text, found, known, want):
    """词只找地方：标出来的几段才问；普通的一句话、清清楚楚只说了一件的，不多问。"""
    assert standing.find(text, [{"kind": "chat.habit", "line": x} for x in found], known) == want


@pytest.mark.parametrize("ans", [
    {}, {"items": [], "rest": [9]}, {"items": [item(3)], "rest": []}, {"items": [{**item(1), "kind": "别的"}], "rest": []}, {"items": [{k: v for k, v in item(1).items() if k != "who"}], "rest": []}, {"items": [item(True)], "rest": []},
    {"items": "没有", "rest": []}])
def test_an_answer_that_does_not_fit_is_no_answer(ans):
    with pytest.raises(BadAnswer):
        standing.check(ans, 2)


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
    note = turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}], answer="「以后别给房东和中介打电话」整条不要了，改成「可以给房东打电话」，对吗？")
    assert active(heads(env)) == ["以后别给房东和中介打电话"] and "只放开一部分的，请他把还不许的再说一遍" in note
    turn(lh, conv, 3, "对", heard=[])
    assert active(heads(env)) == ["可以给房东打电话"]


@pytest.mark.parametrize("said", ["都行", "好的，继续", "你定吧"])
def test_asked_and_he_does_not_really_say_yes(lh, env, said):  # noqa: F811
    conv, mid = banned(lh, "以后别给房东和中介打电话")
    turn(lh, conv, 2, "可以给房东打电话了", remember=True, heard=[{**habit("可以给房东打电话"), "replaces": mid}], answer="「以后别给房东和中介打电话」整条不要了，改成「可以给房东打电话」，对吗？")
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
    for said, how in (("以后别给中介打电话好不好？", item(1, now=standing.ASKS)), ("我以后不要熬夜了", item(1, who=standing.OWN_LIFE)), ("以后别这样了", None), ("以后别忘了提醒我吃药", None)):
        lh.local.answers[STANDING] = {"items": [how], "rest": []} if how else None                       # 后两句不问
        turn(lh, uid(), 1, said)
    assert active(heads(env)) == [f"以后{CALL}"]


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
    assert heartbeat.limits(lh.app, lh.app.now().date()).daily == heartbeat.DAILY and active(heads(env)) == ["可以主动找我了"]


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
    """摘的那一步丢了条件、例外，或者什么都没摘：照他那一整句记，哪几个字是条件、是例外记在旁边。模型漏了一段的：没看准，不记，问他，他说对才照那一整句记。"""
    reads(lh, ans)
    conv = uid()
    note = turn(lh, conv, 1, text, remember=found, heard=[habit(text.split("，")[0])] if found else [])
    if ans["on"] or ans["but"]:
        [h] = heads(env).values()
        assert h["line"] == line and h["terms"] == {"kind": "别做", "on": text.split("，")[1] if ans["on"] else None, "but": text.split("，")[1] if ans["but"] else None}
        return
    assert active(heads(env)) == [] and f"请问他：以后都照「{line}」办，对吗？" in note, note
    turn(lh, conv, 2, "对", heard=[habit(CALL)])
    assert active(heads(env)) == [line]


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
    assert active(heads(env)) == ["反正以后别接他电话"] and "太长，没记。请他单独说一遍" in note, note


NOT_LIFTED = [
    ("中介刚才说，可以给房东打电话了", item(2, kind=standing.MAY, who=standing.OTHERS)), ("别人都觉得，可以给房东打电话了", item(2, kind=standing.MAY, who=standing.OTHERS)), ("可以给房东打电话了，是不是？", item(1, kind=standing.MAY, now=standing.ASKS)),
    ("可以给房东打电话了，对吧？", item(1, kind=standing.MAY, now=standing.ASKS)), ("这次例外，可以给房东打电话了", item(2, kind=standing.MAY, long=standing.ONCE)), ("就这一次，可以给房东打电话了", item(2, kind=standing.MAY, long=standing.ONCE)),
    ("可以给房东打电话了，就今天", item(1, kind=standing.MAY, long=standing.ONCE)), ("可以给房东打电话了，不，还是别打", item(1, kind=standing.MAY, now=standing.TAKEN_BACK)), ("可以给房东打电话了。算了，还是别打了", item(1, kind=standing.MAY, now=standing.TAKEN_BACK)),
    ("等我签完字，可以给房东打电话了", item(2, on=[1], kind=standing.MAY)), ("除了周末，可以给房东打电话了", item(2, but=[1], kind=standing.MAY)), ("我没说过，可以给房东打电话了", item(2, kind=standing.MAY, now=standing.TAKEN_BACK)),
    ("你别以为，可以给房东打电话了", item(2, kind=standing.MAY, now=standing.TAKEN_BACK)), ("可以给房东打电话了，行吗", item(1, kind=standing.MAY, now=standing.ASKS)), ("可以给房东打电话了，开玩笑的", item(1, kind=standing.MAY, now=standing.TAKEN_BACK))]


@pytest.mark.parametrize("text,ans", NOT_LIFTED)
@pytest.mark.parametrize("model", ["答对了", "答成是他说的", "什么都没答", "摘成了换掉它"])
def test_a_ban_is_not_lifted_by_words_beside_it(lh, env, text, ans, model):  # noqa: F811
    """旁边还有话的一句「可以……了」：看对了的不放开，看错了、漏了的也不放开；照他的字问他一句。别的对话里、定查什么说不用记，也一样。"""
    conv, mid = banned(lh)
    n = text.split("，").index(next(x for x in text.replace("。", "，").split("，") if x == "可以给房东打电话了")) + 1 if "。" not in text else 1
    reads(lh, *([] if model == "什么都没答" else [ans] if model != "答成是他说的" else [item(n, kind=standing.MAY)]))
    note = turn(lh, conv if len(text) % 2 else uid(), 2, text, remember=model == "摘成了换掉它", heard=[{**habit("可以给房东打电话"), "replaces": mid}] if model == "摘成了换掉它" else [])
    assert heads(env)[mid]["status"] == "active" and "可以给房东打电话了」，以后都这样，对吗？" in note, note


@pytest.mark.parametrize("text,ans", [("可以给房东打电话了。对了，今天好累", item(1, kind=standing.MAY)), ("今天好累。可以给房东打电话了", item(2, kind=standing.MAY))])
def test_a_ban_is_lifted_when_the_sentence_says_only_that(lh, env, text, ans):  # noqa: F811
    """那一整句只说了可以了，别的几句说的是别的事：看过了是他的意思、现在就算、以后都这样，才放开。这一问没有答成：什么都不动，说没能检查。"""
    _, mid = banned(lh)
    lh.local.answers[STANDING] = httpx.Response(400, text="unknown parameter")
    assert turn(lh, uid(), 1, text) == NOT_CHECKED and heads(env)[mid]["status"] == "active"
    reads(lh, ans, rest={1, 2, 3} - {*ans["what"]} if "对了" in text else [1])
    turn(lh, uid(), 1, text)
    assert heads(env)[mid]["status"] == "replaced" and active(heads(env)) == ["可以给房东打电话了"]


@pytest.mark.parametrize("answer,want", [
    ("「可以给房东打电话了」，以后都这样，对吗？", True), ("好的，漏水的事我记下了。「可以给房东打电话了」，以后都这样，对吗？", True), ("那我以后就给房东打电话，对吗？", False), ("要不要我帮你约水管工？", False),
    ("「可以给房东打电话了」，以后都这样，对吗？要不要我现在就打？", False), ("好的。", False), (None, False)])
def test_a_bare_yes_answers_only_that_question(lh, env, answer, want):  # noqa: F811
    """他一声「对」：上一轮的回答里照原话问了那一句、没问别的，才放开；问的是别的、问了两件、没问，都不放开。"""
    conv, mid = banned(lh)
    reads(lh, item(2, kind=standing.MAY, who=standing.OTHERS), rest=[1])
    turn(lh, conv, 2, "中介刚才说，可以给房东打电话了", answer=answer)
    note = turn(lh, conv, 3, "对")
    assert active(heads(env)) == (["可以给房东打电话了"] if want else [f"以后{CALL}"]) and ("还照旧" in note) != want, note


def test_the_same_permission_said_again(lh, env):  # noqa: F811
    """「可以给房东打电话了」早就记着，后来又不许了：再说一遍，放开后来不许的那一条，不当成早就知道的。"""
    conv, _ = banned(lh)
    turn(lh, conv, 2, "可以给房东打电话了")
    turn(lh, conv, 3, "以后别给房东打电话了", remember=True, heard=[habit("以后别给房东打电话了")])
    assert sorted(active(heads(env))) == ["以后别给房东打电话了", "可以给房东打电话了"]
    turn(lh, conv, 4, "可以给房东打电话了")
    assert active(heads(env)) == ["可以给房东打电话了"]


def test_a_ban_with_an_exception_does_not_loosen_the_earlier_one(lh, env):  # noqa: F811
    """早先不许的一条没有例外，又说了一条带例外的：两条都留着，告诉他早先那条还在。"""
    banned(lh)
    reads(lh, item(1, but=[2]))
    note = turn(lh, uid(), 1, f"{CALL}，除非漏水", remember=True, heard=[habit(CALL)])
    assert active(heads(env)) == [f"以后{CALL}", f"{CALL}，除非漏水"] and f"以前记着的「以后{CALL}」也还留着，他要去掉说一声就行" in note


def test_an_order_not_understood_is_asked_about(lh, env):  # noqa: F811
    """没看准是谁的意思：不记，问他；他说对才记，说了条件的连着条件记。"""
    conv = uid()
    reads(lh, item(2, who=standing.UNCLEAR), rest=[1])
    note = turn(lh, conv, 1, "唉，以后别接他电话")
    assert active(heads(env)) == [] and "请问他：以后都照「" in note and kept(env)["open"]
    reads(lh, item(1, but=[3]), rest=[2])
    turn(lh, conv, 2, "对，除了周末")
    assert active(heads(env)) == ["以后别接他电话，除了周末"]


def test_a_marked_piece_left_out_is_asked_about(lh, env):  # noqa: F811
    """标出来要它说清楚的一段，它说不相干：没看准，不记，照那一整句问他。"""
    reads(lh, item(1), rest=[2])
    conv = uid()
    assert "请问他：以后都照「以后别给我发语音了，要是急就打电话」办，对吗？" in turn(lh, conv, 1, "以后别给我发语音了，要是急就打电话") and active(heads(env)) == []
    turn(lh, conv, 2, "对")
    assert active(heads(env)) == ["以后别给我发语音了，要是急就打电话"]


def test_a_ban_put_together_with_what_to_tell_him(lh, env):  # noqa: F811
    """要告诉他的和不许做的说在一句里，模型看成了一件要告诉他的：不许的那一段不能就这么没了，照整句问他；他说对，记下的是不许的，换不掉。看成两件的，各记一条。"""
    text = "要是漏水了就告诉我，以后别自己找人修"
    reads(lh, item(1, 2, on=[1], kind=standing.TELL))
    conv = uid()
    assert f"请问他：以后都照「{text}」办，对吗？" in turn(lh, conv, 1, text) and active(heads(env)) == []
    turn(lh, conv, 2, "对")
    [h] = [h for h in heads(env).values() if h["status"] == "active"]
    assert h["line"] == text and memory.banned(h)
    forget(lh)
    reads(lh, item(1, on=[1], kind=standing.TELL), item(2))
    turn(lh, uid(), 1, text)
    assert {(h["line"], memory.banned(h)) for h in heads(env).values() if h["status"] == "active"} == {("要是漏水了就告诉我", False), ("以后别自己找人修", True)}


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


def test_a_ban_goes_when_he_says_which(lh, env):  # noqa: F811
    """指着说「那条」、上一轮正好只说着它：撤。只说到那件事、没说是记着的那条：问他，回答里照着问了、他说对，才撤。"""
    conv, mid = banned(lh)
    turn(lh, conv, 2, "刚才那条不要了", points=[{"target": mid, "action": "undo"}])
    assert heads(env)[mid]["status"] == "removed"
    for answer, gone in ((f"要不要撤销「以后{CALL}」？", True), ("要不要我帮你约水管工？", False)):
        conv, mid = banned(lh)
        note = turn(lh, conv, 2, "给房东打电话的事取消吧", points=[{"target": mid, "action": "undo"}], answer=answer)
        assert heads(env)[mid]["status"] == "active" and "要不要撤销" in note, note
        note = turn(lh, conv, 3, "对")
        assert (heads(env)[mid]["status"] == "removed") == gone, note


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
