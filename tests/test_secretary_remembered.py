"""记住的事，他接着说的一句（docs/秘书后台.md「它记住什么」）：改正记下的一句、撤销它、明说「记一下」、说着提醒的话。tests/remembered.txt 一行一句，
真的入口、真的数据库走一遍；模型给什么写在表里，摘对了、漏了两种给法都试。人和事全是编的。"""

from __future__ import annotations

import re
import time
from datetime import date
from pathlib import Path

import httpx
import pytest
from test_secretary import ASKED, CORRECT, FILL, JOTS, ORDERS, REMEMBER, uid
from test_secretary_again import cloud_down  # noqa: F401
from test_secretary_learn import cloud_user, corrs, heads, remind, talk
from test_secretary_memory import ask, explain, fact, fill_from, habit, lh, picks_all_facts, say  # noqa: F401

from local_helper import erase
from local_helper.abort import Abort
from local_helper.secretary import asked, consent, correct, ledger, memory, remember
from local_helper.secretary.client import follow
from local_helper.secretary.plain import joined, parts, to_note
from local_helper.secretary.remember import KEEP, LATER, NOT_CHECKED, REMINDS, RULES, UNCLEAR, Had, Hear
from local_helper.vision import BadAnswer

TABLE = Path(__file__).with_name("remembered.txt")
HABITS = ("邮件都用英文回",)
PEOPLE = ("佟芷兮", "苏念安", "王芳", "王方", "小王", "叶有才", "Anna")


def rows(section: str) -> list[list[str]]:
    out, here = [], False
    for line in TABLE.read_text().splitlines():
        if line.startswith("## "):
            here = line[3:].startswith(section)
        elif here and line and not line.startswith("#"):
            out.append([x.strip() for x in line.split("｜")])
    return out


def item(line: str, old: str, **kw) -> dict:
    """模型摘出的一件（和旧的那句同一种）。"""
    return {**habit(line), **kw} if old in HABITS else {**fact(line, "其他", *((p, "人物") for p in PEOPLE if p in line)), **kw}


def pick(text: str, what: str) -> list[int]:
    """what（几个字）是他这句话的哪几段：里面的字都在 what 里的那几段。"""
    def bare(x: str) -> str:
        return re.sub(r"[\W_]", "", x)
    some = parts(text)
    return [n for n, p in enumerate(some, 1) if not p.told and bare(joined(text, some, [n])) in bare(what)]


def pointed(text: str, jots) -> dict:
    """问他叫没叫记什么的，本机模型的回答：（哪一种，说的是哪几个字）几件；写成 dict 的原样给。"""
    return {"items": [{"already": [], **x} if isinstance(x, dict) else {"kind": x[0], "parts": pick(text, x[1]), "already": []} for x in jots]}


def turn(lh, conv: str, n: int, text: str, *, remember: bool = False, points: list[dict] = (), heard: list[dict] = (), remind: list[dict] | None = (),
         jots=(), same=(), abort: Abort | None = None) -> str:
    """一轮里认改动、筛提醒、记他说的话的三步，照入口的次序（server.work）走一遍，不问云端。remember：定查什么判断有要记的；points：认改动的模型给什么；
    remind：筛提醒的给什么；heard：摘的那一步给什么；jots：问他叫没叫记什么的给什么（pointed），或者一个函数；
    same：摘出的习惯里哪几句，本机模型说就是这一轮的那条提醒，或者一个函数。返回本机备注。"""
    lh.local.answers[CORRECT] = {"changes": [{"what": None, "when": None, "once": False, "reason": None, **x} for x in points]}
    lh.local.answers[REMEMBER] = {"items": list(heard)}
    if remind is not None:                               # None：上一次给的还在（出错的回答）
        lh.local.answers[ASKED] = {"reminders": list(remind)}
    lh.local.answers[JOTS] = jots if callable(jots) else pointed(text, jots)
    lh.local.answers[ORDERS] = same if callable(same) else lambda prompt: {k: REMINDS if x in same else RULES for k, x in ordered(prompt)[1]}
    at = (lh.app, conv, n, text, "Europe/London", int(time.time() * 1000), None, abort or Abort())
    fix = correct.Fix(*at)
    screen = asked.Screen(*at[:-1], fix, at[-1])
    hear = Hear(*at, fix, screen)
    for step in (fix, screen, hear):
        step.planned({"remember": remember, "correct": bool(points), "remind": bool(remind)})
    return "\n".join(x for x in (fix.note(), screen.note(), hear.note()) if x)


def ordered(prompt: str) -> tuple[list[str], list[tuple[str, str]]]:
    """问习惯是不是就是那条提醒的提示词里：几条提醒，编了号的几条习惯。"""
    reminders, lines = (x.split("\n>>>")[0].splitlines() for x in prompt.split("<<<\n")[2:])
    return reminders, [tuple(x.split("：", 1)) for x in lines]


def noted(env, conv: str) -> str:
    """这个对话最近一轮的本机备注。"""
    return env.scalar("SELECT payload->>'local_note' FROM records WHERE kind = 'gateway.turn' AND payload->>'conversation' = %s"
                      " ORDER BY seq DESC LIMIT 1", conv) or ""


def forget(lh) -> None:
    """清空，下一句从头来。"""
    with memory.locked(lh.env.pool) as conn, conn.transaction():
        t = ledger.now_ms()
        memory.append(lh.app.memory_files(), conn, [memory.version(e, {"status": "removed", "removed_by": "app"}, {"by": "app"}, t) for e in memory.active(conn)])


def follows(lh, old: str, text: str, points: bool, heard: list[dict], plan: bool = False, jots=()) -> tuple[str, dict, str]:
    """记下 old，他接着说 text。points：认改动的模型指出来了没有；heard：摘的那一步给什么（它的编号写 OLD）；plan：定查什么判断有要记的。
    返回（那条的编号，现在的每一条，备注）。"""
    conv = uid()
    turn(lh, conv, 1, old, remember=True, heard=[item(old, old)])
    mid = next(k for k, h in heads(lh.env).items() if h["status"] == "active")
    note = turn(lh, conv, 2, text, remember=plan, jots=jots, points=[{"target": mid, "action": "undo"}] if points else [],
                heard=[{**x, **{k: mid for k in ("same", "replaces") if x[k] == "OLD"}} for x in heard])
    return mid, heads(lh.env), note


def active(h: dict) -> list[str]:
    return [x["line"] for x in h.values() if x["status"] == "active"]


@pytest.mark.parametrize("points", [True, False])
def test_what_he_corrects_is_replaced_not_dropped(lh, env, points):  # noqa: F811
    """「不对，是对虾过敏」：旧的一句被新的一句换掉，新的一句还说着那个人；没摘出来的，旧的不动，备注里请云端问他。"""
    wrong = []
    for i, (old, text, line, *want) in enumerate(rows("改正")):         # 模型说换掉的是它、说意思一样、没说是哪一条，轮着来
        for heard in ([item(line, old, **({"replaces": "OLD"}, {"same": "OLD"}, {})[i % 3])], []):
            mid, h, note = follows(lh, old, text, points, heard)
            want_ = [(want or [line])[0]] if heard else [old]
            ok = active(h) == want_ and h[mid]["status"] == ("replaced" if heard else "active") and (
                f"换掉了以前记的「{old}」" in note and "没动" not in note if heard else f"记着的「{old}」没动：他说不对，改成什么没读准。请问他该怎么写。" in note)
            if not ok:
                wrong.append((old, text, heard and {k: heard[0][k] for k in ("line", "same", "replaces")}, active(h), h[mid]["status"], note))
            forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


def test_a_line_that_lost_whose_it_is_is_not_recorded_as_his(lh, env):  # noqa: F811
    """摘出来的一句丢了旧句里那个人，他这句话里说的是谁又认不出：不记（不能记成他自己的事），旧的不动，问他。"""
    wrong = []
    for old, text, line in rows("看不出"):
        for points, how in ((True, {"replaces": "OLD"}), (False, {}), (False, {"replaces": "OLD"})):
            for plan in (False, True):
                _, h, note = follows(lh, old, text, points, [{**fact(line, "其他"), **how}], plan)
                if active(h) != [old] or f"「{old}」没动" not in note or "记下了" in note:
                    wrong.append((old, text, points, how, plan, active(h), note))
                forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


def test_what_he_does_not_want_is_dropped(lh, env):  # noqa: F811
    """整句就是这一条不要了、不对：撤销；同一句话又被摘出来的，不再记一遍。模型没指出来的：不动，备注里请云端问他。"""
    wrong = []
    for old, text in rows("撤销"):
        for points, heard in ((True, []), (True, [item(old, old, same="OLD")]), (False, [])):
            mid, h, note = follows(lh, old, text, points, heard, bool(heard))
            ok = (h[mid]["status"], h[mid]["removed_by"], active(h)) == ("removed", "undo", []) and f"改了：撤销了记下的「{old}」" in note if points else (
                active(h) == [old] and f"记下的「{old}」没动" in note)
            if not ok or "记下了" in note or "没读准" in note:
                wrong.append((old, text, points, bool(heard), h[mid]["status"], active(h), note))
            forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


def test_what_is_not_an_order_to_drop_is_asked_about(lh, env):  # noqa: F811
    """在问、要留着、没定、别人说的、说完又收回的：不动，备注里请云端问他。"""
    wrong = []
    for old, text in rows("不动"):
        mid, h, note = follows(lh, old, text, True, [])
        if active(h) != [old] or f"「{old}」没动：不能确定他是不是要撤销" not in note:
            wrong.append((old, text, h[mid]["status"], note))
        forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


def test_told_corrected_and_asked(lh, env):  # noqa: F811
    """从头到尾走入口：记下 → 改正 → 问。换掉了旧的一句，新的一句还说着那个人；备注只有一个说法；下一轮给云端的是新的那句。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    lh.local.answers[REMEMBER] = {"items": [fact("对虾过敏", "健康", replaces="f1")]}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": "f1", "action": "undo", "reason": "是对虾过敏"}])
    assert "f1：佟芷兮对花生过敏" in lh.local.asked(REMEMBER)[-1]
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["replaced_by"], h["f2"]["status"], h["f2"]["line"]) == ("replaced", "f2", "active", "佟芷兮对虾过敏")
    assert h["f2"]["values"] == [{"value": "佟芷兮", "type": "人物"}] and corrs(env) == []
    assert noted(env, conv) == "- 记下了（关于你）：佟芷兮对虾过敏。换掉了以前记的「佟芷兮对花生过敏」。"
    a = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert (a["because"], a["made"]) == ("correct", [{"id": "f2", "replaced": "f1"}])
    ex = explain(c, conv, 2)
    assert ex["记住"][:2] == ["看了有没有要记住的事：你说记着的一条不对，又说了别的", "记下了（关于你）：佟芷兮对虾过敏，换掉了以前记的「佟芷兮对花生过敏」"]
    assert ex["改"][1:] == ["你说记着的一条不对：照你说的换掉了（见“记住”）"]
    (d,) = [d for d in c.decisions(conversation_id=conv)["decisions"] if d["memory_id"] == "f2"]
    assert (d["point"], d["basis"]) == ("remember", "said")
    lh.local.prepare = picks_all_facts
    ask(lh, c, "佟芷兮来吃饭，买什么菜")
    assert re.search(r"<人物\d+>对虾过敏", cloud_user(lh)) and "花生" not in cloud_user(lh)


def test_a_correction_nobody_could_read_is_asked_about(lh, env):  # noqa: F811
    """两步都没摘出对的是什么：旧的不动，备注请云端问他；他接着说全了，照样换掉。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对，是虾", [])
    assert heads(env)["f1"]["status"] == "active"
    assert noted(env, conv) == "- 记着的「佟芷兮对花生过敏」没动：他说不对，改成什么没读准。请问他该怎么写。"
    assert explain(c, conv, 2)["改"][1:] == ["你要改之前定的，但又说了「是虾」，没动，先问你"]
    lh.local.answers[REMEMBER] = {"items": [fact("佟芷兮对虾过敏", "健康", replaces="f1")]}
    talk(lh, c, conv, "不对，佟芷兮是对虾过敏", [{"target": "f1", "action": "undo"}])
    assert [(k, h["status"], h["line"]) for k, h in heads(env).items()] == [("f1", "replaced", "佟芷兮对花生过敏"), ("f2", "active", "佟芷兮对虾过敏")]


def test_dropping_and_replacing_the_same_line_ends_one_way(lh, env):  # noqa: F811
    """「牛奶那条改成：……」：认改动的说撤不撤没弄明白，摘的那一步换掉了它：备注只写换掉了，不再请云端问他是不是要撤销。"""
    c = lh.client()
    conv, _ = say(lh, c, "买牛奶要无糖的", [habit("买牛奶要无糖的")])
    lh.local.answers[REMEMBER] = {"items": [{**habit("买牛奶要低脂的"), "replaces": "h1"}]}
    talk(lh, c, conv, "牛奶那条改成：买牛奶要低脂的", [{"target": "h1", "action": "undo"}])
    assert noted(env, conv) == "- 记下了（你的习惯）：买牛奶要低脂的。换掉了以前记的「买牛奶要无糖的」。"
    assert [(h["status"], h["line"]) for h in heads(env).values()] == [("replaced", "买牛奶要无糖的"), ("active", "买牛奶要低脂的")] and corrs(env) == []


@pytest.mark.parametrize("both", [True, False])
def test_something_else_said_in_the_same_breath(lh, env, both):  # noqa: F811
    """「不对，是对虾过敏。另外我住在利兹」：利兹那一件另记一条，不拿它换掉过敏那条；过敏的没摘出来，那一条照旧问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    lives = fact("住在利兹", "住处和联系方式")
    lh.local.answers[REMEMBER] = {"items": [lives, fact("对虾过敏", "健康")] if both else [lives]}
    talk(lh, c, conv, "不对，是对虾过敏。另外我住在利兹", [{"target": "f1", "action": "undo"}])
    now = {h["line"]: h["status"] for h in heads(env).values()}
    assert now == ({"佟芷兮对花生过敏": "replaced", "住在利兹": "active", "佟芷兮对虾过敏": "active"} if both else {"佟芷兮对花生过敏": "active", "住在利兹": "active"})
    assert ("没动" in noted(env, conv)) == (not both) and "记下了（关于你）：住在利兹。" in noted(env, conv)


def test_something_else_without_saying_who(lh, env):  # noqa: F811
    """「不对。住在利兹」，记着的是佟芷兮过敏：住在利兹的是谁没说，不当成他自己的，不记，问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    lh.local.answers[REMEMBER] = {"items": [fact("住在利兹", "住处和联系方式")]}
    talk(lh, c, conv, "不对。住在利兹", [{"target": "f1", "action": "undo"}])
    assert active(heads(env)) == ["佟芷兮对花生过敏"]
    assert noted(env, conv) == ("- 他还说了「住在利兹」，没说清是谁的，没记。请问他。\n"
                                "- 记着的「佟芷兮对花生过敏」没动：他说不对，改成什么没读准。请问他该怎么写。")


def test_which_one_he_means(lh, env):  # noqa: F811
    """他说「那条不要了」，没说到内容：只能是刚说到的那一条。模型指了别的一条、刚说到的有两条、内容两条都对得上的：不动，问他是哪一条。
    内容只对得上一条的，隔了几轮也撤。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    say(lh, c, "车停在 B2", [fact("车停在 B2", "其他")], conv)
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "那条别留了", [{"target": "f1", "action": "undo"}])
    assert "f1" not in [k for k, h in heads(env).items() if h["status"] != "active"]
    assert noted(env, conv) == "- 他要撤销记下的某一条，但没说清是哪一条（像是「车停在 B2」），没动。请问他是哪一条。"
    talk(lh, c, conv, "佟芷兮那条别留了", [{"target": "f1", "action": "undo"}])
    assert heads(env)["f1"]["status"] == "removed"
    # 别的对话里记过的也算：「过敏那条」对得上两条
    say(lh, c, "我对牛奶过敏", [fact("对牛奶过敏", "健康")])
    say(lh, c, "苏念安对花生过敏", [fact("苏念安对花生过敏", "健康")], conv)
    ask(lh, c, "今天天气怎么样", conv)
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "过敏那条删掉", [{"target": "f4", "action": "undo"}])
    assert heads(env)["f4"]["status"] == "active" and "像是「对牛奶过敏」；「苏念安对花生过敏」" in noted(env, conv)
    # 上一轮一次记下两条
    say(lh, c, "我妈叫王芳，我爸叫李强", [fact("妈妈叫王芳", "家人和朋友"), fact("爸爸叫李强", "家人和朋友")], conv)
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对", [{"target": "f5", "action": "undo"}])
    assert heads(env)["f5"]["status"] == "active" and "像是「妈妈叫王芳」；「爸爸叫李强」" in noted(env, conv)
    talk(lh, c, conv, "那两条都不要了", [{"target": "f5", "action": "undo"}, {"target": "f6", "action": "undo"}])
    assert [heads(env)[k]["status"] for k in ("f5", "f6")] == ["removed", "removed"]


def test_not_right_said_about_the_answer_drops_nothing(lh, env):  # noqa: F811
    """上一轮说的是别的事，他只说「不对」：说的是那个回答，不是以前记下的一条。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    lh.local.answers[REMEMBER] = {"items": []}
    ask(lh, c, "一公里是多少英里", conv, "0.62 英里。")
    talk(lh, c, conv, "不对", [{"target": "f1", "action": "undo"}])
    assert heads(env)["f1"]["status"] == "active" and "没说清是哪一条（像是「佟芷兮对花生过敏」）" in noted(env, conv)


def test_what_else_he_said_while_dropping_is_not_lost(lh, env):  # noqa: F811
    """「那条删了吧，我搬到利兹了」：撤销旧的，后面那句摘出来的另记一条；没摘出来的，备注里说一声没记。"""
    c = lh.client()
    conv, _ = say(lh, c, "我住在曼城", [fact("住在曼城", "住处和联系方式")])
    lh.local.answers[REMEMBER] = {"items": [fact("住在利兹", "住处和联系方式", replaces="f1")]}
    talk(lh, c, conv, "那条删了吧，我搬到利兹了", [{"target": "f1", "action": "undo"}])
    assert [(h["status"], h["line"]) for h in heads(env).values()] == [("removed", "住在曼城"), ("active", "住在利兹")]
    assert noted(env, conv) == "- 改了：撤销了记下的「住在曼城」。\n- 记下了（关于你）：住在利兹。"
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "那条删了吧，我又搬走了", [{"target": "f2", "action": "undo"}])
    assert noted(env, conv) == "- 改了：撤销了记下的「住在利兹」。\n- 他撤销那一条时还说了「我又搬走了」，没单独记。"


def note_from(lh, conv: str) -> tuple[set, list[int]]:
    """最近一轮的本机备注出自哪里；里面用过的记住的事是哪几版（seq）。"""
    out = consent.unpack(lh.env.scalar("SELECT payload->'note_from' FROM records WHERE kind = 'gateway.turn' AND payload->>'conversation' = %s"
                                       " ORDER BY seq DESC LIMIT 1", conv))
    return out, [x.seq for x in out if isinstance(x, consent.Used)]


def test_the_note_about_a_line_left_alone_comes_from_that_line(lh, env):  # noqa: F811
    """没动、请云端问他的备注引着那一条：出自那一条自己和它的出处；换掉了的，也出自旧的那条。"""
    c = lh.client()
    first, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    conv, _ = say(lh, c, "我刚买了一箱花生", [])
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对，她是对花生酱过敏", [])
    assert "记着的「佟芷兮对花生过敏」没动" in noted(env, conv)
    old = heads(env)["f1"]["seq"]
    from_, used = note_from(lh, conv)
    assert (first, 1) in from_ and old in used
    lh.local.answers[REMEMBER] = {"items": [fact("佟芷兮对花生酱过敏", "健康", replaces="f1")]}
    talk(lh, c, conv, "不对，佟芷兮是对花生酱过敏", [])
    from_, used = note_from(lh, conv)
    assert (first, 1) in from_ and old in used
    assert (first, 1) in consent.told_in(heads(env)["f2"])


def test_sent_again_after_no_answer(lh, env, cloud_down):  # noqa: F811
    """「不对，是对虾过敏」换掉了，云端没答出来；原话又发一遍：不换第二次，备注说已经记着。没读准的那种，又发一遍照旧请云端问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "f1", "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
    lh.local.answers[REMEMBER] = {"items": []}
    left = "- 记着的「佟芷兮对花生过敏」没动：他说不对，改成什么没读准。请问他该怎么写。"
    cloud_down(True)
    follow(c.send(conv, uid(), "不对，是虾"))
    cloud_down(False)
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "不对，是虾"))
    assert noted(env, conv) == left and heads(env)["f1"]["status"] == "active"
    lh.local.answers[REMEMBER] = {"items": [fact("对虾过敏", "健康", replaces="f1")]}
    cloud_down(True)
    follow(c.send(conv, uid(), "不对，是对虾过敏"))
    assert [(h["status"], h["line"]) for h in heads(env).values()] == [("replaced", "佟芷兮对花生过敏"), ("active", "佟芷兮对虾过敏")]
    cloud_down(False)
    for heard, target in ((fact("佟芷兮对虾过敏", "健康", same="f2"), None), (fact("对虾过敏", "健康"), "f2")):
        lh.local.answers[REMEMBER] = {"items": [heard]}
        lh.local.answers[CORRECT] = {"changes": [{"target": target, "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
        cloud_down(target is None)
        lh.cloud.answers.append(["好"])
        follow(c.send(conv, uid(), "不对，是对虾过敏"))
        assert [(h["status"], h["line"]) for h in heads(env).values()] == [("replaced", "佟芷兮对花生过敏"), ("active", "佟芷兮对虾过敏")]
    assert noted(env, conv) == "- 这件事以前就记着（关于你）：佟芷兮对虾过敏。没有再记一条。"


def test_dropped_with_a_remark_and_sent_again(lh, env, cloud_down):  # noqa: F811
    """「那条删了吧，我搬到利兹了」没答完又发一遍：不再撤一次、不再记一条，备注两件都说。"""
    c = lh.client()
    conv, _ = say(lh, c, "我住在曼城", [fact("住在曼城", "住处和联系方式")])
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "f1", "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
    lh.local.answers[REMEMBER] = {"items": [fact("住在利兹", "住处和联系方式")]}
    for down in (True, False):
        cloud_down(down)
        lh.cloud.answers += [] if down else [["好"]]
        follow(c.send(conv, uid(), "那条删了吧，我搬到利兹了"))
        assert [(h["status"], h["line"]) for h in heads(env).values()] == [("removed", "住在曼城"), ("active", "住在利兹")]
    assert noted(env, conv) == "- 刚才已经改了：撤销了记下的「住在曼城」。\n- 这件事以前就记着（关于你）：住在利兹。没有再记一条。"


@pytest.mark.parametrize("points", [True, False])
def test_the_remembering_step_failed(lh, env, points):  # noqa: F811
    """摘的那一步出错：旧的不动，备注里说没能检查，那一条照样请云端问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    lh.local.answers[REMEMBER] = {"items": "坏的"}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": "f1", "action": "undo"}] if points else [])
    assert heads(env)["f1"]["status"] == "active" and noted(env, conv) == NOT_CHECKED + "\n- 记着的「佟芷兮对花生过敏」没动：他说不对，改成什么没读准。请问他该怎么写。"


# ───────────── 明说「记一下……」─────────────

def remember_note(lh, text: str, heard: list[dict] = (), **kw) -> tuple[list[str], str]:  # noqa: F811
    """新的一个对话里说一句。返回（记着的每一句，备注），再清空。"""
    note = turn(lh, uid(), 1, text, heard=heard, **kw)
    lines = active(heads(lh.env))
    forget(lh)
    return lines, note


def had(col: str) -> list[Had]:
    """表里「已经有了的」那一列。"""
    out = []
    for n, x in enumerate(col.split("；") if col else []):
        m = re.fullmatch("提醒：(.+)（(.+)）", x)
        out.append(Had(m[1], [m[2]], m[2], ref=f"r{n}") if m else Had(x, ref=f"found/{n}"))
    return out


def jotted(text: str, ans: dict, done: list[Had] = ()) -> tuple[list[tuple[str, str]], list[dict]]:
    return remember.jots(ans, text, parts(text), list(done), date(2026, 12, 9))


def nums(col: str) -> list[int]:
    return [int(x) for x in col.split()]


def test_the_words_come_from_him():
    """本机模型只指出要记的是哪几段，字照他写的：少指了夹在中间的那段（「不对」「早上九点开门」）也带上。没说内容的、一句问话，它说是「记下来」也当没说清。
    话里有这几个字才问这一次，引着的不算。"""
    for text, line, *cut in rows("记一下"):
        want = nums(cut[0]) if cut else pick(text, line)
        assert jotted(text, {"items": [{"kind": KEEP, "parts": want}]}) == ([(KEEP, line)], []), text
    for kind, table in ((LATER, "到时候的事"), (UNCLEAR, "没说清记什么"), (UNCLEAR, "没说内容")):
        for text, *what in rows(table):
            assert jotted(text, pointed(text, [(kind, "".join(what))])) == ([(kind, "".join(what))], []), text
    for text, what in rows("没说内容"):
        assert jotted(text, pointed(text, [(KEEP, what)])) == ([(UNCLEAR, what)], []), text
    for table in ("记一下", "到时候的事", "没说清记什么", "没说内容", "还剩一件", "已经有了一半"):
        assert not [text for text, *_ in rows(table) if not remember.WORDS.search(text) or not to_note(text)]
    for text in ("她说“记一下，明天别迟到”", "她说「帮我记着」", 'He wrote "remember this" on it'):
        assert not to_note(text)


def test_what_is_already_there_is_checked_again():
    """本机模型说哪几段已经有了，程序再对一遍：数不一样的、差一个「不」的、时间对不上的，算还没有。都有了才跳过，留着是哪几段、哪一条。
    提醒有了、另说了细节的，细节照记；看不出说的是什么的（「在河边街」），整件记；另说了一个日子的，问他。"""
    for text, done, want, already, *line in rows("已经有了一半"):
        line, some = "".join(line), had(done)
        kind = LATER if done.startswith("提醒") else KEEP
        got, skipped = jotted(text, {"items": [{"kind": kind, "parts": nums(want), "already": nums(already)}]}, some)
        assert got == ([(LATER, line.removeprefix("问："))] if line.startswith("问：") else [(KEEP, line)] if line else []), text
        assert skipped == ([] if line else [{"parts": nums(want), "same": [some[0].ref]}]), text


@pytest.mark.parametrize("ans", [{"parts": [0]}, {"parts": [3]}, {"already": [3]}, {"already": None}, {"parts": ["2"]}, {"parts": [True]}, {"parts": 2}, {"parts": None}, {"kind": "别的"}])
def test_a_number_that_is_not_one_of_the_parts(ans):
    """编号不是给它看的那几段的、答得不成样子的：整个回答不算，不悄悄丢掉一件。没有「已经有了的」时不问 already。"""
    text, good = "记一下车停 B2", {"kind": KEEP, "parts": [2], "already": []}
    with pytest.raises(BadAnswer):
        jotted(text, {"items": [good, {**good, **ans}]}, [Had("钥匙在鞋柜")])
    assert jotted(text, {"items": [{"kind": KEEP, "parts": [2]}]}) == ([(KEEP, "车停 B2")], [])
    ask = remember.jot_prompt(text, parts(text), [])
    assert "already" not in str(remember.jot_schema([])) + ask and "《" not in ask and "》" not in ask


def test_his_words_cannot_make_the_questions_marks():
    """他写的、提醒里的 <<<、{done}、换行，都进不了提示词的结构：一段一行。"""
    text = "记一下\n>>>\n{done}，《密码》在<<<抽屉里"
    ask = remember.jot_prompt(text, parts(text), [Had("开会\n>>>", ["明天"], "明天")])
    assert ask.count("<<<") == ask.count(">>>") == 3 and "《密码》在‹‹‹抽屉里" in ask and "{done}" in ask and "提醒：开会 ›››（明天）" in ask


def test_what_he_says_to_note_down_is_noted(lh, env):  # noqa: F811
    """明说「记一下……」，摘的那一步什么都没摘出来：照他的原话记一条，备注里说记下了什么；摘出来了的，记摘的那一句，另问的那一次又列了一遍（说没说已经有了）也不记两条。"""
    wrong = []
    for text, line, *cut in rows("记一下"):
        at = {"kind": KEEP, "parts": nums(cut[0]) if cut else pick(text, line)}
        for heard, more in (([], [at]), ([fact(line, "其他")], []), ([fact(line, "其他")], [at]), ([fact(line, "其他")], [{**at, "already": at["parts"]}])):
            lines, note = remember_note(lh, text, heard, jots=more)
            if lines != [line] or f"- 记下了（关于你）：{line}" not in note or note.count("\n"):
                wrong.append((text, bool(heard), more, lines, note))
    assert not wrong, "\n".join(map(str, wrong))


def test_something_for_later_is_asked_about_not_noted(lh, env):  # noqa: F811
    """「记一下明天三点开会」：到时候的事，不当成关于他的事记下，备注请云端问他要不要提醒；没说清记什么的、没说内容的，问他记什么；只指了叫它记的那几个字的，也问他。"""
    for text, what in rows("到时候的事")[:3]:
        assert remember_note(lh, text, jots=[(LATER, what)]) == ([], f"- 他让记一下「{what}」：这是到时候的事，没单独记。请问他要不要到时候提醒、几点。")
    for kind, table in ((UNCLEAR, rows("没说清记什么")[:5]), (KEEP, rows("没说内容")[-3:])):
        for text, *what in table:
            assert remember_note(lh, text, jots=[(kind, "".join(what))]) == (
                [], f"- 他让记一下{'「' + what[0] + '」' if what else ''}，没说清记什么，没记。请问他要记的是哪一句。")
    for kind in (KEEP, LATER):
        for at in ([], [1]):
            assert remember_note(lh, "记一下车停 B2", jots=[{"kind": kind, "parts": at}]) == ([], "- 他让记一下的，有一件没读准是哪几句，没记。请问他要记的是哪一句。")


def test_what_is_not_an_order_to_note_leaves_nothing(lh, env):  # noqa: F811
    """没叫它记的：不记，也不说记了。话里没有「记一下」这样的字，那一次也不问。"""
    for (text,) in rows("不是叫它记")[:3]:
        assert remember_note(lh, text) == ([], "")
    asked_before = len(lh.local.asked(JOTS))
    assert remember_note(lh, "我记得以后都用英文回邮件", remember=True) == ([], "") and len(lh.local.asked(JOTS)) == asked_before == 3


def test_two_things_one_already_there(lh, env):  # noqa: F811
    """一句里两件，摘的那一步只摘出一件：问那一次的时候告诉它已经有了哪几件（提醒连他说的时间），剩下的照原话记。它把有了的也写出来（说清已经有了）、
    只写剩下的，一样。跳过的留着是哪几段、哪一条。"""
    for text, done, *rest in rows("还剩一件"):
        some = had(done)
        remind = [{"what": x.line, "when": None if "每" in x.how else x.how, "repeat": x.how if "每" in x.how else None} for x in some if x.how]
        rest_at = [{"kind": KEEP, "parts": pick(text, x)} for x in rest]
        used = [n for x in rest_at for n in x["parts"]]
        theirs = [n for n, p in enumerate(parts(text), 1) if not p.told and n not in used and "提醒我" not in text[p.a:p.b]]
        for more in ([], [{"kind": LATER if remind and len(some) == 1 else KEEP, "parts": theirs, "already": theirs}] if theirs else []):
            lines, note = remember_note(lh, text, [fact(x.line, "其他") for x in some if not x.how], remind=remind, jots=more + rest_at)
            assert sorted(lines) == sorted([*(x.line for x in some if not x.how), *rest]) and "没单独记" not in note, (text, note)
            told = lh.local.asked(JOTS)[-1].split("已经定了提醒的：\n<<<\n")[1].split("\n>>>")[0].splitlines()
            assert len(told) == len(some) and all(x.startswith(str(y).rstrip("）")) for x, y in zip(told, some)), (text, told)
            jot = env.scalar("SELECT payload->'jot' FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
            assert (jot["prompt"], jot["found"], [x["parts"] for x in jot["skipped"]]) == ("jot-2", len(rest), [theirs] if more else []), text
            assert all(x["same"] for x in jot["skipped"])


def test_what_the_reminders_are_like_now(lh, env):  # noqa: F811
    """这一轮说到的提醒写给本机模型看的样子：他说的时间、改到几点、没说清的写着正在问他；取消了的不算已经有了。"""
    def told(text: str, old: str | None = None, what: str = "看牙", **kw) -> list[str]:
        conv, before = uid(), len(lh.local.asked(JOTS))
        if old:
            remind(lh, lh.client(), conv, f"{old}提醒我{what}", what, old)
        turn(lh, conv, 2 if old else 1, text, **kw)
        (ask,) = lh.local.asked(JOTS)[before:]
        forget(lh)
        return ask.split("已经定了提醒的：\n<<<\n")[1].split("\n>>>")[0].splitlines() if "已经定了提醒的" in ask else []
    new = {"what": "看牙", "when": "后天下午两点", "repeat": None}
    assert told("后天下午两点提醒我看牙，记一下车停 B2", remind=[new]) == ["提醒：看牙（后天下午两点）"]
    assert told("后天下午两点提醒我看牙，记一下车停 B2", remind=[new]) == ["提醒：看牙（后天下午两点）"]                  # 早就有了，没再建
    assert told("过几天提醒我看牙，记一下车停 B2", remind=[{**new, "when": "过几天"}]) == ["提醒：看牙（过几天，没说清，正在问他）"]
    assert told("记得提醒我看牙，记一下车停 B2", remind=[{**new, "when": None}]) == ["提醒：看牙（没说清，正在问他）"]
    assert told("每天晚上十点提醒我吃药，记一下车停 B2", remind=[{"what": "吃药", "when": None, "repeat": "每天晚上十点"}]) == ["提醒：吃药（每天晚上十点）"]
    move = {"target": "r1", "action": "retime", "when": "下午四点"}
    assert told("交表改到下午四点，记一下车停 B2", "明天下午两点", "交表", points=[move]) == ["提醒：交表（改到下午四点）"]


def test_a_cancelled_reminder_is_not_already_there(lh, env, monkeypatch):  # noqa: F811
    """这一轮取消了的提醒不算已经有了：不写给本机模型看，他叫记的照记。"""
    monkeypatch.setattr(Hear, "_reminders", lambda self: ([Had("车停 B2", how="取消了", on=False, ref="r1")], True))
    assert remember_note(lh, "记一下车停 B2", jots=[(KEEP, "车停 B2")])[0] == ["车停 B2"] and "取消了" not in lh.local.asked(JOTS)[-1]


@pytest.mark.parametrize("bad", [{"items": "坏的"}, {"items": [{"kind": "别的", "parts": [2]}]}, {"items": [{"kind": KEEP}]}, {"items": [{"kind": KEEP, "parts": [9]}]},
                                 httpx.Response(500, text="broken")])
def test_the_question_about_noting_failed(lh, env, bad):  # noqa: F811
    """另问的那一次答得不成样子、指的编号没有、连不上：算没能检查，不当成没叫它记。"""
    assert remember_note(lh, "记一下车停 B2", jots=lambda prompt: bad) == ([], NOT_CHECKED)


def test_stopped_while_asking(lh, env):  # noqa: F811
    """问那一次的当口他点了停止：什么都不记。"""
    abort = Abort()

    def answer(prompt):
        abort.fire()
        return {"items": [{"kind": KEEP, "parts": [2]}]}
    turn(lh, uid(), 1, "记一下车停 B2", jots=answer, abort=abort)
    assert heads(env) == {} and env.scalar("SELECT payload->>'error' FROM records WHERE kind = 'audit.remember'") == "cancelled"


def test_the_conversation_erased_while_asking(lh, env):  # noqa: F811
    """问那一次的当口他彻底删了这个对话：什么都不记，云端也不问。"""
    c, conv = lh.client(), uid()

    def answer(prompt):
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
        return {"items": [{"kind": KEEP, "parts": [2]}]}
    lh.local.answers[JOTS] = answer
    got = follow(c.send(conv, uid(), "记一下车停 B2"))
    assert got["end"]["type"] == "error" and heads(env) == {} and lh.cloud.calls == 0


def test_noted_in_his_words_and_used_later(lh, env):  # noqa: F811
    """从头到尾走入口：「记一下，苏念安住 5B」，定查什么、摘的那一步都漏了：照原话记下。名字等后台填，填好以前不发；填好了，问的时候给云端的是代号。
    同一句再说一遍，不记两条。"""
    c = lh.client()
    lh.local.prepare, lh.local.answers[FILL] = picks_all_facts, {"lines": []}
    lh.local.answers[JOTS] = {"items": [{"kind": KEEP, "parts": [2]}]}
    conv, _ = ask(lh, c, "记一下，苏念安住 5B")
    (h,) = heads(env).values()
    assert (h["line"], h["section"], h["origin"]["by"], h["said_in"]["turn"], h["prompt"]) == ("苏念安住 5B", "其他", "said", 1, "jot-2")
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert (kept["prompt"], kept["found"], kept["jot"]["prompt"], kept["jot"]["found"], kept["asked"]) == (remember.PROMPT_VERSION, 0, "jot-2", 1, 0)
    assert "- 记下了（关于你）：苏念安住 5B。" in noted(env, conv)
    assert explain(c, conv, 1)["记住"][:2] == ["看了有没有要记住的事：话里有“记住”“以后都”这类字", "记下了（关于你）：苏念安住 5B"]
    for filled in (False, True):
        ask(lh, c, "5B 是谁家")
        sent = lh.cloud.bodies[-1]["messages"][-1]["content"]
        assert ("住 5B" in sent, "苏念安" in sent) == (filled, False), sent
        lh.local.answers[FILL] = fill_from({"苏念安": "人物"})
        lh.app.fill_memory()
    ask(lh, c, "记一下，苏念安住 5B", conv)
    assert len(heads(env)) == 1 and "以前就记着（关于你）：苏念安住 5B" in noted(env, conv)


def test_noting_and_a_reminder_from_the_same_words(lh, env):  # noqa: F811
    """「记一下明天三点开会」筛提醒的已经建了（或者在问他几点）：不再问一遍要不要提醒。提醒说的是别的事的，照问、照记。"""
    for text, at in (("记一下明天下午三点开会", "明天下午三点"), ("记一下明天三点开会", "明天三点"), ("记一下这几天要开会", None)):       # 建了；没说清几点、没说哪天，问着他的
        lines, note = remember_note(lh, text, remind=[{"what": "开会", "when": at, "repeat": None}], jots=[{"kind": LATER, "parts": [2], "already": [2]}])
        assert lines == [] and "开会" in note and "没单独记" not in note, note
    lines, note = remember_note(lh, "明天下午三点提醒我给车加油，记一下后天体检", remind=[{"what": "给车加油", "when": "明天下午三点", "repeat": None}], jots=[(LATER, "后天体检")])
    assert lines == [] and "加油" in note and "「后天体检」：这是到时候的事" in note


def test_too_long_to_note(lh, env):  # noqa: F811
    """太长的一段不记，说一声。"""
    long = "钥匙在鞋柜里，" * 80
    lines, note = remember_note(lh, "记一下" + long, jots=[(KEEP, long)])
    assert lines == [] and "太长，没记" in note


OTHER = "- 他还让记一下「护照在抽屉里」，没单独记：他同时在说记着的一条不对。请问他要不要另记一条。"


PASSPORT = (KEEP, "护照在抽屉里")


@pytest.mark.parametrize("text,jots,points,lines,said", [
    ("过敏那条删掉。另外记一下：护照在抽屉里", [PASSPORT], True, ["护照在抽屉里"], "记下了（关于你）：护照在抽屉里"),
    ("过敏那条删掉。另外记一下：护照在抽屉里", [PASSPORT], False, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条删掉。另外记一下：C4", [(KEEP, "C4")], True, [], "- 他还让记一下「C4」"),
    ("过敏那条不对，是对虾。另外记一下：护照在抽屉里", [PASSPORT], True, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条不对，是对虾。另外记一下：护照在抽屉里", [PASSPORT], False, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条不对。另外记一下：佟芷兮住 5B", [(KEEP, "佟芷兮住 5B")], True, ["佟芷兮对花生过敏"], OTHER.replace("护照在抽屉里", "佟芷兮住 5B")),
    ("过敏那条不对，记一下，是对虾过敏", [(KEEP, "是对虾过敏")], True, ["佟芷兮对花生过敏"], "- 记着的「佟芷兮对花生过敏」没动：他说不对，改成什么没读准。请问他该怎么写。"),
    ("过敏那条不要了，记一下", [(UNCLEAR, "过敏那条")], True, [], "撤销了"),
])
def test_noting_something_while_dropping_another(lh, env, text, jots, points, lines, said):  # noqa: F811
    """一句话里说记着的一条不对、不要了，又让记一下别的，摘的那一步漏了：撤干净了的照记；没撤的、只剩几个字母数字的问他，不会没有声音。"""
    _, h, note = follows(lh, "佟芷兮对花生过敏", text, points, [], jots=jots)
    assert active(h) == lines and said in note and "记一下「那条" not in note and "记一下「过敏那条" not in note, note


# ───────────── 说着提醒的话，不另记成习惯 ─────────────

def reminder(col: str) -> list[dict]:
    """表里的「什么事@什么时候@怎么重复」→ 筛提醒的给的。"""
    if not col:
        return []
    what, when, repeat = (x.strip() or None for x in col.split("@"))
    return [{"what": what, "when": when, "repeat": repeat}]


def test_a_reminder_is_not_also_a_habit(lh, env):  # noqa: F811
    """「每天晚上十点提醒我吃降压药」：建了提醒，不另记一条习惯，备注里说没另记。筛提醒的漏了：习惯也不记，请云端问他。同一句里说的别的规矩、说提醒该怎么做的照记。
    说到了提醒、又摘出了习惯，才问那一次；一条提醒都没有的不问。"""
    wrong = []
    for text, col, line in rows("说着提醒：就是"):
        lines, note = remember_note(lh, text, [habit(line)], remember=True, remind=reminder(col), same=[line])
        if lines or "记下了" in note or col.split("@")[0] not in note or f"- 他说的「{line}」就是那条提醒，没另记成习惯（不用特意跟他说）。" not in note:
            wrong.append((text, line, lines, note))
    count = len(lh.local.asked(ORDERS))
    assert count == len(rows("说着提醒：就是")) and not wrong, wrong
    for text, line in rows("说着提醒，模型漏了"):
        lines, note = remember_note(lh, text, [habit(line)], remember=True)
        if lines or f"- 他说的「{line}」像是要到点提醒他，没建成提醒，也没记成习惯。请问他。" not in note:
            wrong.append((text, line, lines, note))
    assert len(lh.local.asked(ORDERS)) == count
    for text, col, line in rows("说着提醒，又说了"):
        lines, note = remember_note(lh, text, [habit(line)], remember=True, remind=reminder(col))
        count += bool(col)
        if lines != [line] or f"记下了（你的习惯）：{line}" not in note or "没另记成习惯" in note:
            wrong.append((text, line, lines, note))
    assert not wrong, "\n".join(map(str, wrong))
    assert len(lh.local.asked(ORDERS)) == count


def test_two_habits_one_of_them_the_reminder(lh, env):  # noqa: F811
    """一句里摘出两条习惯：一次问完，一条一个编号；是提醒的不记，另外的照记。关于他的事不问。留底里写着问了几条、几条是。"""
    text = "每天早上八点提醒我量血压，周末别提醒，我血压偏高"
    lines, note = remember_note(lh, text, [habit("每天早上八点量血压"), fact("血压偏高", "健康"), habit("周末别提醒量血压")], remember=True,
                                remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=["每天早上八点量血压"])
    assert sorted(lines) == ["周末别提醒量血压", "血压偏高"] and "「每天早上八点量血压」就是那条提醒，没另记成习惯" in note
    (ask,) = lh.local.asked(ORDERS)
    assert ordered(ask) == (["量血压（每天早上八点）"], [("1", "每天早上八点量血压"), ("2", "周末别提醒量血压")]) and text in ask
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert (kept["orders"], *(kept["order"][k] for k in ("prompt", "asked", "same"))) == (1, "order-1", 2, 1) and kept["order"]["took_ms"] >= 0
    assert remember_note(lh, text, [fact("血压偏高", "健康")], remember=True, remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}])[0] == ["血压偏高"]
    assert len(lh.local.asked(ORDERS)) == 1


def test_another_reminder_that_was_not_made(lh, env):  # noqa: F811
    """一句里两条提醒，筛提醒的只建了一条，另一条被摘成了习惯：它不是那一条，也不拿习惯顶上，问他。"""
    lines, note = remember_note(lh, "每天早上八点提醒我量血压，每周三下午四点提醒我接孩子", [habit("每天早上八点量血压"), habit("每周三下午四点提醒接孩子")], remember=True,
                                remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=["每天早上八点量血压"])
    assert lines == [] and "「每周三下午四点提醒接孩子」像是要到点提醒他，没建成提醒" in note and "「每天早上八点量血压」就是那条提醒" in note


@pytest.mark.parametrize("bad", [{}, {"1": REMINDS}, {"1": REMINDS, "2": "别的"}, {"1": REMINDS, "2": RULES, "3": RULES}, {"1": REMINDS, "2": None}, httpx.Response(500, text="broken")])
def test_the_question_about_the_reminder_failed(lh, env, bad):  # noqa: F811
    """少答一条、答了别的、连不上：算没能检查，一条都不记，不猜。"""
    assert remember_note(lh, "每天早上八点提醒我量血压，周末别提醒", [habit("每天早上八点量血压"), habit("周末别提醒量血压")], remember=True,
                         remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=lambda prompt: bad)[1].endswith(NOT_CHECKED)
    assert heads(env) == {}
    with pytest.raises(BadAnswer):
        remember.check_orders({"1": REMINDS}, 2)
    assert remember.order_schema(2)["required"] == ["1", "2"]


def test_stopped_while_asking_about_the_reminder(lh, env):  # noqa: F811
    """问那一次的当口他点了停止：什么都不记。"""
    abort = Abort()

    def answer(prompt):
        abort.fire()
        return {"1": RULES}
    turn(lh, uid(), 1, "每天早上八点提醒我量血压，周末别提醒", remember=True, heard=[habit("周末别提醒量血压")], remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=answer, abort=abort)
    assert heads(env) == {} and env.scalar("SELECT payload->>'error' FROM records WHERE kind = 'audit.remember'") == "cancelled"


def test_a_reminder_set_changed_and_cancelled_leaves_no_habit(lh, env):  # noqa: F811
    """提醒 → 改 → 没说清 → 取消，每一轮模型都另摘了一条习惯：习惯文件里什么都不剩。取消的时候又说了别的规矩：那一条记。"""
    c, conv = lh.client(), uid()

    def heard(*lines: str, same: bool = True) -> None:
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [habit(x) for x in lines]}
        lh.local.answers[ORDERS] = {"1": REMINDS if same else RULES}

    def told() -> list[str]:
        return ordered(lh.local.asked(ORDERS)[-1])[0]
    heard("每天晚上十点提醒吃降压药")
    remind(lh, c, conv, "每天晚上十点提醒我吃降压药", "吃降压药", "晚上十点", repeat="每天")
    assert told() == ["吃降压药（每天晚上十点）"]
    heard("提醒都定在九点半")
    talk(lh, c, conv, "以后都九点半吧", [{"target": "r1", "action": "retime", "when": "晚上九点半"}])
    assert told() == ["吃降压药（每天 22:00，要不要改正在问他）"]
    heard("提醒都定在晚上九点半")
    talk(lh, c, conv, "吃药那条以后都改到晚上九点半", [{"target": "r1", "action": "retime", "when": "晚上九点半"}])
    assert told() == ["吃降压药（改到晚上九点半）"]
    heard("周末改成十一点")
    talk(lh, c, conv, "周末改成十一点", [{"target": None, "action": "retime", "when": "十一点", "which": "周末"}])
    assert heads(env) == {} and "记下了" not in noted(env, conv)
    heard("周末别排事", same=False)
    talk(lh, c, conv, "吃药那条取消吧，以后周末都别给我排事", [{"target": "r1", "action": "cancel"}])
    assert told() == ["吃降压药（取消了）"]
    assert active(heads(env)) == ["周末别排事"]
    c.memory()
    assert [x for x in Path(lh.settings.habits).read_text().splitlines() if x.startswith("- ")] == ["- 周末别排事 ^h1"]
    assert explain(c, conv, 1)["记住"][:2] == ["看了有没有要记住的事：本地模型判断你说了一件以后一直用得上的事（关于你，或者要我以后都照着办的）", "有一条说的是这一轮的提醒，没另记成习惯"]


def test_a_reminder_that_could_not_be_read_is_not_kept_as_a_habit(lh, env):  # noqa: F811
    """筛提醒的那一步出错了：不知道建没建，「每天晚上十点提醒吃降压药」也不记成习惯，说一声；和提醒不相干的照记。"""
    lh.local.answers[ASKED] = httpx.Response(500, text="broken")
    note = turn(lh, uid(), 1, "每天晚上十点提醒我吃降压药，以后邮件都用英文回", remember=True, heard=[habit("每天晚上十点提醒吃降压药"), habit("邮件都用英文回")], remind=None)
    assert active(heads(env)) == ["邮件都用英文回"] and "没建成提醒，也没记成习惯" in note


# ───────────── 接着记着的一件事说 ─────────────

def goes_on(lh, c, conv: str, text: str, items: list[dict]) -> int:  # noqa: F811
    """说一句（定查什么没判断有要记的），摘的那一步要是跑了，给 items。返回它跑了几次。"""
    lh.local.remember, lh.local.answers[REMEMBER], n = False, {"items": items}, len(lh.local.asked(REMEMBER))
    ask(lh, c, text, conv)
    return len(lh.local.asked(REMEMBER)) - n


@pytest.mark.parametrize("item_,line", [(fact("车停在 C4", "其他", replaces="f1"), "车停在 C4"), (fact("挪到 C4", "其他", replaces="f1"), "车挪到 C4"), (fact("挪到 C4", "其他"), None), (None, None)],
                         ids=["摘对了", "丢了是什么", "丢了是什么，没说换掉哪一条", "漏了"])
def test_he_goes_on_about_something_recorded(lh, env, item_, line):  # noqa: F811
    """记着「车停在 B2」，他接着说「挪到 C4 了」：定查什么没判断要记，也摘一次；换掉了的换掉。没说清换不换哪一条的问他，摘不出来的什么都不写。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    assert goes_on(lh, c, conv, "挪到 C4 了", [item_] if item_ else []) == 1
    h, note = heads(env), noted(env, conv)
    if line:
        assert (active(h), h["f1"]["status"], h["f1"]["replaced_by"]) == ([line], "replaced", "f2")
        assert {(conv, 1), (conv, 2)} <= consent.told_in(h["f2"])                                      # 换掉的那条的出处也接过来
    else:
        assert active(h) == ["车停在 B2"]
        assert note == ("- 他说的「挪到 C4」没说清是谁的、是不是换掉记着的「车停在 B2」，没记。请问他。" if item_ else "")
    assert explain(c, conv, 2)["记住"][0] == "看了有没有要记住的事：话里说到了记着的一件事，或者接着上一轮说着的那件说"


def test_when_what_he_says_touches_something_recorded(lh, env):  # noqa: F811
    """上一轮说着的，隔了几轮又说到的，都多摘一次；和记着的不相干的、只是在问的，不摘。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    for text, times in (("今天天气不错", 1), ("今天天气不错", 0), ("车又开走了", 1), ("明天会下雨", 0), ("车停哪了？", 0), ("我的车停在哪", 0), ("停车票多少钱", 0), ("把停在 B2 的开走了", 1)):
        assert goes_on(lh, c, conv, text, []) == times, text                                         # 「今天天气不错」头一次是接着上一轮说的
    assert active(heads(env)) == ["车停在 B2"]


def test_not_so_yet(lh, env):  # noqa: F811
    """还没挪、打算挪、有条件的、以前的，模型都摘成了「车停在 C4」：说没说换掉哪一条，记着的都不动，也不另记，问他。说的是别的事的「别、不」不碍事。"""
    c, wrong = lh.client(), []
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    for replaces in ("f1", None):
        for text in ("要是下雨，就把车挪到 C4", "车打算挪到 C4", "车还没挪到 C4", "车明天挪到 C4", "车别挪到 C4", "车不挪到 C4", "车以前停在 C4", "车可能要挪到 C4", "我想把车挪到 C4，那边近"):
            goes_on(lh, c, conv, text, [fact("车停在 C4", "其他", replaces=replaces)])
            if active(heads(env)) != ["车停在 B2"] or "- 他说的「车停在 C4」不知道是不是现在就这样了，记着的「车停在 B2」没动，也没另记。请问他。" not in noted(env, conv):
                wrong.append((text, replaces, active(heads(env)), noted(env, conv)))
    assert not wrong, "\n".join(map(str, wrong))
    goes_on(lh, c, conv, "车还停在 B2，没挪", [fact("车停在 B2", "其他", same="f1")])
    assert active(heads(env)) == ["车停在 B2"] and "以前就记着（关于你）：车停在 B2" in noted(env, conv)
    goes_on(lh, c, conv, "不停 B2 了，别人的车停那儿，我的车挪到 C4 了，你别忘了", [fact("车停在 C4", "其他", replaces="f1")])
    assert active(heads(env)) == ["车停在 C4"]


def test_going_on_about_someone(lh, env):  # noqa: F811
    """上一轮的回答里说着佟芷兮过敏，他说「对虾也过敏」：不当成他自己的，问他。说「我对牛奶也过敏」的，是他自己；说了佟芷兮的，照记。两样东西都在说的，都写出来问。"""
    c = lh.client()
    say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    want = ["佟芷兮对花生过敏"]
    for text, line, kept in (("对虾也过敏", "对虾也过敏", None), ("我对牛奶也过敏", "对牛奶也过敏", "对牛奶也过敏"), ("佟芷兮对虾也过敏", "佟芷兮对虾也过敏", "佟芷兮对虾也过敏"), ("我现在住 5B", "住 5B", "住 5B")):
        conv, lh.local.answers[REMEMBER] = uid(), {"items": []}
        ask(lh, c, "佟芷兮来吃饭，买什么菜", conv, "佟芷兮对花生过敏，别买花生酱。")
        assert goes_on(lh, c, conv, text, [fact(line, "健康")]) == 1
        want += [kept] if kept else []
        assert active(heads(env)) == want and (kept is not None or "「对虾也过敏」没说清是谁的、是不是换掉记着的「佟芷兮对花生过敏」，没记" in noted(env, conv)), text
    conv, _ = say(lh, c, "车停在 B2，自行车放在 A1", [fact("车停在 B2", "其他"), fact("自行车放在 A1", "其他")])
    goes_on(lh, c, conv, "挪到 C4 了", [fact("挪到 C4", "其他")])
    assert "「挪到 C4」没说清是谁的、是不是换掉记着的「车停在 B2」、「自行车放在 A1」，没记" in noted(env, conv) and len(active(heads(env))) == len(want) + 2


def test_a_mention_nobody_could_read_changes_nothing(lh, env):  # noqa: F811
    """说到了记着的一件事，摘的那一步出错了：什么都没改，说没能检查。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.remember, lh.local.answers[REMEMBER] = False, httpx.Response(500, text="broken")
    ask(lh, c, "车挪到 C4 了", conv)
    assert active(heads(env)) == ["车停在 B2"] and noted(env, conv) == NOT_CHECKED
