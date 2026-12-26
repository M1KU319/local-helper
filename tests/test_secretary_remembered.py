"""记住的事，他接着说的一句（docs/秘书后台.md「它记住什么」）：改正记下的一句、撤销它、明说「记一下」、说着提醒的话。tests/remembered.txt 一行一句，
真的入口、真的数据库走一遍；模型给什么写在表里，摘对了、漏了两种给法都试。人和事全是编的。"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from conftest import note
from test_secretary import ASKED, CORRECT, FILL, HUSH, JOTS, LASTING, ORDERS, REMEMBER, SAID, STANDING, SWAP, TOLD, WORTH, all_answered, all_his, all_told, uid
from test_secretary_again import cloud_down  # noqa: F401
from test_secretary_consent import says as quiet
from test_secretary_learn import cloud_user, corrs, heads, remind, talk
from test_secretary_memory import ask, explain, fact, fill_from, habit, lh, picks_all_facts, say  # noqa: F401

from local_helper import erase
from local_helper.abort import Abort
from local_helper.projections.gateway_codes import SOURCE as GW_SOURCE
from local_helper.secretary import GATEWAY, asked, consent, correct, ledger, memory, period, phrase, remember, rules, standing
from local_helper.secretary.client import follow
from local_helper.secretary.plain import agrees, always, before_handed, borrowed, clauses_at, copied, dated, declines, denied, joined, missed, opened, owner, parts, that_day, to_note, undated
from local_helper.secretary.remember import (ANSWERED, ASKS, ELSEWHERE, HIS_OWN, NAMES, NOT_YET, REMINDS, RULES, TELLS, Had, Hear, Talk, linked)
from local_helper.vision import BadAnswer

TABLE = Path(__file__).with_name("remembered.txt")
HABITS = ("邮件都用英文回",)
NOT_CHECKED = f"- {remember.NOT_CHECKED}"                 # 备注里的那一行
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


def listed(prompt: str) -> list[tuple[int, str]]:
    """问他叫没叫记什么的提示词里，编了号的那几段。"""
    return [(int(m[1]), m[2]) for m in re.finditer(r"^(\d+) (.*)$", prompt.split("<<<\n")[2].split("\n>>>")[0], re.M)]


def points_at(*items):
    """问他叫没叫记什么的，本机模型的回答：说的是哪几个字（几件），照提示词里的编号指；那几个字不在里面的，一段都不指。写成 dict 的原样给。"""
    def bare(x: str) -> str:
        return re.sub(r"[\W_]", "", x)

    def answer(prompt: str) -> dict:
        return {"items": [{"already": [], **x} if isinstance(x, dict) else {"parts": [n for n, line in listed(prompt) if x and bare(line) in bare(x)], "already": []} for x in items]}
    return answer


def kinds(**said):
    """问那几句是不是说了一件事的，本机模型的回答：没写的都是说事。"""
    def answer(prompt: str) -> dict:
        lines = re.findall(r"^(\d+) (.*)$", prompt.split("<<<\n")[1].split("\n>>>")[0], re.M)
        return {n: said.get(re.sub(r"\W", "_", x), TELLS) for n, x in lines}
    return answer


def as_kinds(says: dict[str, str]):
    return kinds(**{re.sub(r"\W", "_", k): v for k, v in says.items()})


def how_he_answered(told: str | dict[str, str]):
    """问了他内容的几处，本机模型说他说出来了没有：一样的写一个；各不一样的，写问他的那几个字 → 哪一种，没写的是说了。"""
    def answer(prompt: str) -> dict:
        lines = re.findall(r"^(\d+) (.*)$", prompt.split("每件前面是编号：\n")[1].split("\n他回的：")[0], re.M)
        return {n: told if isinstance(told, str) else next((how for x, how in told.items() if x in line), ANSWERED) for n, line in lines}
    return answer


def turn(lh, conv: str, n: int, text: str, *, remember: bool = False, points: list[dict] = (), heard: list[dict] = (), remind: list[dict] | None = (),
         jots=(), says: dict[str, str] | None = None, same=(), told: str | dict[str, str] = ANSWERED, abort: Abort | None = None, answer: str | None = None, failed: bool = False, plan: bool | None = None) -> str:
    """一轮里认改动、筛提醒、记他说的话的三步，照入口的次序（server.work）走一遍，不问云端。remember：定查什么判断有要记的；points：认改动的模型给什么；
    remind：筛提醒的给什么；heard：摘的那一步给什么；jots：问他叫没叫记什么的给什么（points_at），或者一个函数；says：那几句里不是说事的是哪一种；
    same：摘出的习惯里哪几句，本机模型说就是这一轮的那条提醒，或者一个函数；told：上一轮问了他内容的，他说出来了没有（how_he_answered）；answer：这一轮答他的话（空的：不写这一轮的回答；
    回答末尾程序要问他一句的，照写，failed：没答完）；plan：定查什么判断是不是要提醒，不给的，筛提醒的给了几件就是。返回本机备注，连同由程序自己跟他说的几行。"""
    lh.local.answers[CORRECT] = {"changes": [{"what": None, "when": None, "once": False, "reason": None, **x} for x in points]}
    lh.local.answers[REMEMBER] = {"items": list(heard)}
    if remind is not None:                               # None：上一次给的还在（出错的回答）
        lh.local.answers[ASKED] = {"reminders": list(remind)}
    lh.local.answers[JOTS] = jots if callable(jots) else points_at(*jots)
    lh.local.answers[SAID] = says if callable(says) else as_kinds(says or {})
    lh.local.answers[TOLD] = told if callable(told) else how_he_answered(told)
    lh.local.answers[ORDERS] = same if callable(same) else lambda prompt: {k: REMINDS if x in same else RULES for k, x in ordered(prompt)[1]}
    at = (lh.app, conv, n, text, "Europe/London", int(time.time() * 1000), None, abort or Abort())
    fix = correct.Fix(*at)
    screen = asked.Screen(*at[:-1], fix, at[-1])
    hear = Hear(*at, fix, screen)
    for step in (fix, screen, hear):
        step.planned({"remember": remember, "correct": bool(points), "remind": bool(remind) if plan is None else plan})
    mine = hear.note()                                   # 照入口：先等它
    note = "\n".join(x for x in (fix.note(), screen.note(), mine, *(f"- {x}" for x in (hear.put or "").splitlines())) if x)          # put：不给回答的模型，程序自己跟他说的
    if answer is not None or hear.put:
        rec = {"conversation": conv, "turn": n, "question": text, "answer": (answer or "好的。") + (f"\n\n{hear.put}" if hear.put else ""), "status": "failed" if failed else "done", "answered_by": "local",
               **({"ask": {"said": hear.put, "t_ms": ledger.now_ms()}} if hear.put else {})}
        with lh.env.pool.connection() as conn, conn.transaction():
            ledger.append(conn, lh.env.ctx.blobs, GATEWAY, [ledger.record("gateway.turn", f"{conv}/{n}", rec, ledger.now_ms(), source=GW_SOURCE)], 1 << 20)
    return note


def ordered(prompt: str) -> tuple[list[str], list[tuple[str, str]]]:
    """问习惯是不是就是那条提醒的提示词里：几条提醒，编了号的几条习惯。"""
    reminders, lines = (x.split("\n>>>")[0].splitlines() for x in prompt.split("<<<\n")[2:])
    return reminders, [tuple(x.split("：", 1)) for x in lines]


def noted(env, conv: str) -> str:
    """这个对话最近一轮的本机备注，接着程序在回答末尾自己跟他说的几行。"""
    p = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'conversation' = %s ORDER BY seq DESC LIMIT 1", conv)
    note, own = ([x for x in (y or "").split("\n") if x] for y in (p.get("local_note"), (p.get("ask") or {}).get("said")))
    assert (remember.QUIET in note) == bool(own and note)
    return "\n".join([*(x for x in note if x != remember.QUIET), *(f"- {x}" for x in own)])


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
            ok = [undated(x) for x in active(h)] == want_ and h[mid]["status"] == ("replaced" if heard else "active") and (
                f"换掉了以前记的「{old}」" in note and "没动" not in note if heard else f"记着的「{old}」没动：你说不对，改成什么没读准。该怎么写？" in note)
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
        if active(h) != [old] or f"「{old}」没动：不能确定你是不是要撤销" not in note:
            wrong.append((old, text, h[mid]["status"], note))
        forget(lh)
    assert not wrong, "\n".join(map(str, wrong))


def test_asked_whether_to_drop_it_and_he_says_so(lh, env):  # noqa: F811
    """「过敏那条是不是可以删了」→ 问他要不要撤销 →「是的，撤销那条」：撤销。"""
    conv = uid()
    mid = recorded(lh, conv, "佟芷兮对花生过敏")
    points = [{"target": mid, "action": "undo"}]
    assert "要不要撤销「佟芷兮对花生过敏」？" in turn(lh, conv, 2, "佟芷兮过敏那条是不是可以删了", points=points) and active(heads(env))
    assert "改了：撤销了记下的「佟芷兮对花生过敏」" in turn(lh, conv, 3, "是的，撤销那条", points=points) and not active(heads(env))


def test_told_corrected_and_asked(lh, env):  # noqa: F811
    """从头到尾走入口：记下 → 改正 → 问。换掉了旧的一句，新的一句还说着那个人；备注只有一个说法；下一轮给云端的是新的那句。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    lh.local.answers[REMEMBER] = {"items": [fact("对虾过敏", "健康", replaces="f1")]}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": "f1", "action": "undo", "reason": "是对虾过敏"}])
    assert "f1：佟芷兮对花生过敏" in lh.local.asked(REMEMBER)[-1]
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["replaced_by"], h["f2"]["status"], h["f2"]["line"]) == ("replaced", "f2", "active", "佟芷兮对虾过敏")
    assert h["f2"]["values"] == [{"value": "佟芷兮", "type": "人物", "who": None}] and corrs(env) == []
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
    assert noted(env, conv) == "- 记着的「佟芷兮对花生过敏」没动：你说不对，改成什么没读准。该怎么写？"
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
    assert noted(env, conv) == ("- 你还说了「住在利兹」，没说清是谁的，没记。请你说一下。\n"
                                "- 记着的「佟芷兮对花生过敏」没动：你说不对，改成什么没读准。该怎么写？")


def test_which_one_he_means(lh, env):  # noqa: F811
    """他说「那条不要了」，没说到内容：只能是刚说到的那一条。模型指了别的一条、刚说到的有两条、内容两条都对得上的：不动，问他是哪一条。
    内容只对得上一条的，隔了几轮也撤。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    say(lh, c, "车停在 B2", [fact("车停在 B2", "其他")], conv)
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "那条别留了", [{"target": "f1", "action": "undo"}])
    assert "f1" not in [k for k, h in heads(env).items() if h["status"] != "active"]
    assert noted(env, conv) == "- 记下的「车停在 B2」没动：不能确定他是不是要撤销（没说清是哪一条）。请问他：要不要撤销「车停在 B2」？不要说已经撤销了。"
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
    assert heads(env)["f1"]["status"] == "active" and "记下的「佟芷兮对花生过敏」没动：不能确定他是不是要撤销（没说清是哪一条）。请问他：要不要撤销「佟芷兮对花生过敏」？不要说已经撤销了。" in noted(env, conv)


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
    left = "- 记着的「佟芷兮对花生过敏」没动：你说不对，改成什么没读准。该怎么写？"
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
    assert heads(env)["f1"]["status"] == "active" and noted(env, conv) == NOT_CHECKED + "\n- 记着的「佟芷兮对花生过敏」没动：你说不对，改成什么没读准。该怎么写？"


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


TODAY = date(2026, 12, 9)


def jotted(text: str, ans: dict, done: list[Had] = ()) -> tuple[list[str], list[dict]]:
    out, skipped = remember.jots(ans, linked([], text), list(done), TODAY)
    return [x.what for x in out], skipped


def nums(col: str) -> list[int]:
    return [int(x) for x in col.split()]


def test_the_words_come_from_him():
    """本机模型只指出要记的是哪几段，字照他写的：少指了夹在中间的那段（「不对」「早上九点开门」）也带上。话里有这几个字才问这一次，引着的不算。"""
    for table in ("记一下", "到时候的事", "没说清记什么", "没说内容", "说全了的"):
        for text, *line in rows(table):
            want = nums(line[1]) if table == "记一下" and len(line) > 1 else pick(text, "".join(line[:1]))
            assert jotted(text, {"items": [{"parts": want}]}) == (["".join(line[:1])], []), text
    for table in ("记一下", "到时候的事", "没说清记什么", "没说内容", "说全了的", "还剩一件", "已经有了一半"):
        assert not [text for text, *_ in rows(table) if not remember.WORDS.search(text) or not to_note(text)]
    for text in ("她说“记一下，明天别迟到”", "她说「帮我记着」", 'He wrote "remember this" on it'):
        assert not to_note(text)


def test_what_is_already_there_is_checked_again():
    """本机模型说哪几段已经有了，程序再对一遍：数不一样的、差一个「不」的、时间对不上的，算还没有。说的就是这一轮的那条提醒的，它没说也算有了。都有了才跳过，
    留着是哪几段、哪一条。提醒有了、另说了细节的，细节照记；看不出说的是什么的（「在河边街」），整件记。"""
    for text, done, want, already, *line in rows("已经有了一半"):
        line, some = "".join(line), had(done)
        got, skipped = jotted(text, {"items": [{"parts": nums(want), "already": nums(already)}]}, some)
        assert got == ([line] if line else []), text
        assert skipped == ([] if line else [{"parts": nums(want), "same": [some[0].ref]}]), text


def test_a_day_that_only_that_day_can_tell():
    """「昨天换了机油」：后面写上是哪天说的；「每周三有课」不写。"""
    for (line,) in rows("离了那天说不通"):
        assert dated(line, date(2026, 12, 24)) == f"{line}（2026 年 12 月 24 日说的）" and undated(dated(line, TODAY)) == line
    for (line,) in rows("哪天都说得通"):
        assert dated(line, TODAY) == line == undated(line) and not that_day(line)


def test_yes_and_no():
    """问了他，他整句只是答应，或者只是说不：别的都不算（「没有，停 D1 了」「对，不用」）。"""
    for table, want in (("答应了", (True, False)), ("说不用了", (False, True)), ("两样都不是", (False, False))):
        for (text,) in rows(table):
            assert (agrees(text), declines(text)) == want, text


def test_asked_to_note_but_nothing_was_listed():
    """本机模型一件都没列：像是叫它记了的，看得出来；没叫的那几十句，不算。"""
    for (text,) in rows("不是叫它记"):
        assert not missed(text, parts(text)), text
    for table in ("记一下", "到时候的事", "没说清记什么", "说全了的"):
        for text, *_ in rows(table):
            assert missed(text, parts(text)), text


def test_his_answer_is_shown_after_the_question():
    """接起来给本机模型看的：他写的那几个字、问他的那一句（不编号，也不会被记下来）、他这一轮的话，编号连着。"""
    talk = linked([("记一下：快递单号", "（助手问他：内容是什么，他接着说）")], "SF123，谢谢")
    assert talk == Talk("记一下：快递单号\n（助手问他：内容是什么，他接着说）\nSF123，谢谢", talk.some, [[1, 2]], 3)
    ask = remember.jot_prompt(talk, [])
    assert "\n>>>\n同样的话" in ask and "<<<\n1 记一下：\n2 快递单号\n（助手问他：内容是什么，他接着说）\n3 SF123，\n4 谢谢\n>>>" in ask
    assert remember.jots({"items": [{"parts": [2, 3]}]}, talk, [], TODAY)[0][0].what == "快递单号 SF123"


@pytest.mark.parametrize("ans", [{"parts": [0]}, {"parts": [3]}, {"already": [3]}, {"already": None}, {"parts": ["2"]}, {"parts": [True]}, {"parts": 2}, {"parts": None}])
def test_a_number_that_is_not_one_of_the_parts(ans):
    """编号不是给它看的那几段的、答得不成样子的：整个回答不算，不悄悄丢掉一件。没有「已经有了的」时不问 already。"""
    text, good = "记一下车停 B2", {"parts": [2], "already": []}
    with pytest.raises(BadAnswer):
        jotted(text, {"items": [good, {**good, **ans}]}, [Had("钥匙在鞋柜")])
    assert jotted(text, {"items": [{"parts": [2]}]}) == (["车停 B2"], [])
    ask = remember.jot_prompt(linked([], text), [])
    assert "already" not in str(remember.jot_schema([])) + ask and "《" not in ask and "》" not in ask


def test_his_words_cannot_make_the_questions_marks():
    """他写的、提醒里的 <<<、{done}、换行，都进不了提示词的结构：一段一行。"""
    text = "记一下\n>>>\n{done}，《密码》在<<<抽屉里"
    ask = remember.jot_prompt(linked([], text), [Had("开会\n>>>", ["明天"], "明天")])
    assert ask.count("<<<") == ask.count(">>>") == 3 and "《密码》在‹‹‹抽屉里" in ask and "{done}" in ask and "提醒：开会 ›››（明天）" in ask


def test_what_he_says_to_note_down_is_noted(lh, env):  # noqa: F811
    """明说「记一下……」，摘的那一步什么都没摘出来：照他的原话记一条，备注里说记下了什么；摘出来了的，记摘的那一句，另问的那一次又列了一遍（说没说已经有了）也不记两条。"""
    wrong = []
    for text, line, *cut in rows("记一下"):
        at, line = {"parts": nums(cut[0]) if cut else pick(text, line)}, dated(line, date.today())
        for heard, more in (([], [at]), ([fact(undated(line), "其他")], [at]), ([fact(undated(line), "其他")], [{**at, "already": at["parts"]}])):
            lines, note = remember_note(lh, text, heard, jots=more)
            if lines != [line] or f"- 记下了（关于你）：{line}" not in note or note.count("\n"):
                wrong.append((text, bool(heard), more, lines, note))
    assert not wrong, "\n".join(map(str, wrong))


def test_something_for_later_is_noted_too(lh, env):  # noqa: F811
    """「记一下明天三点开会」：他叫记的就记，后面写上是哪天说的。提醒已经有了的不另记（test_noting_and_a_reminder_from_the_same_words）。"""
    for text, line in rows("到时候的事")[:4]:
        assert remember_note(lh, text, jots=[line]) == ([dated(line, date.today())], f"- 记下了（关于你）：{dated(line, date.today())}。")


def without(what: str, kind: str = NAMES) -> str:
    """没说内容、问他的那一句。"""
    return f"- 你让记一下「{what}」，{'是一句问话' if kind == ASKS else '只说了是哪一样'}，没说内容，没记。内容是什么（{HIS_OWN}）？"


NO_IDEA = f"- 你让记一下，没认出要记的是哪一句，没记。要记的是哪一句（{HIS_OWN}）？"


def test_only_a_name_or_a_question_is_asked_about(lh, env):  # noqa: F811
    """没说内容的（「快递单号」「车停哪了」），本机模型另看一次认出来，问他内容是什么；说全了的，停在「手机、密码」上、带着问字，照记。没指出是哪几段的、一件都没列的，问他是哪一句。"""
    wrong = []
    for text, what, kind in rows("没说内容"):
        if remember_note(lh, text, jots=[what], says={what: kind}) != ([], without(what, kind)):
            wrong.append((text, noted_now(env)))
    for text, line in rows("说全了的"):
        if remember_note(lh, text, jots=[line])[0] != [dated(line, date.today())]:
            wrong.append((text, noted_now(env)))
    assert not wrong, "\n".join(map(str, wrong))
    for text in ("记一下", "这个记一下", "可以帮我记下来吗"):
        for listed_ in ([""], []):
            assert remember_note(lh, text, jots=listed_) == ([], NO_IDEA)
    assert remember_note(lh, "记一下车停 B2", jots=[]) == ([], NO_IDEA)                                 # 一件都没列：不会没有声音
    assert remember_note(lh, "记一下车停 B2", jots=[{"parts": [1]}]) == ([], NO_IDEA)


@pytest.mark.parametrize("text,heard,jots,want", [
    ("记一下：这个，护照在红色抽屉", ["护照在红色抽屉"], [{"parts": [2, 3], "already": [3]}], ["护照在红色抽屉"]),
    ("记一下：这个，护照在红色抽屉里", ["护照在红色抽屉"], [{"parts": [2, 3], "already": []}], ["护照在红色抽屉里"]),
    ("记一下老徐的电话，07700900123", ["老徐的电话是 07700900123"], [{"parts": [2, 3], "already": [3]}], ["老徐的电话是 07700900123"]),
    ("记一下老徐的电话 07700900123", ["老徐的手机号是 07700900123"], [{"parts": [2], "already": []}], ["老徐的电话 07700900123"]),
    ("记一下她的电话 07700900123", ["佟芷兮的手机号是 07700900123"], [{"parts": [2], "already": []}], ["佟芷兮的手机号是 07700900123"]),
    ("记一下电话号码 07700900123", ["佟芷兮的手机号是 07700900123"], [{"parts": [2], "already": []}], ["佟芷兮的手机号是 07700900123"]),
    ("记一下左眼 200，右眼 150", ["左眼 200 度", "右眼 150 度"], [{"parts": [2, 3], "already": []}], ["右眼 150 度", "左眼 200 度"]),
    ("记一下护照在红色抽屉，第二层", ["护照在红色抽屉"], [{"parts": [2, 3], "already": [2]}], ["护照在红色抽屉，第二层"]),
    ("记一下我对虾不过敏", ["对虾不过敏"], [{"parts": [2], "already": []}], ["对虾不过敏"]),
    # 不是一件的，都记
    ("我住 5B，记一下车停 B2", ["住 5B"], [{"parts": [3], "already": []}], ["住 5B", "车停 B2"]),
])
def test_one_thing_is_kept_once(lh, env, text, heard, jots, want):  # noqa: F811
    """摘的那一步和「记一下」另问的那一次都写了同一件：只留一条，字以全的那一条为准，说清是谁的不丢。"""
    lh.local.answers[REMEMBER] = {"items": []}
    conv = uid()
    turn(lh, conv, 1, "佟芷兮对猫毛过敏", remember=True, heard=[item("佟芷兮对猫毛过敏", "")])
    noted_ = turn(lh, conv, 2, text, remember=True, heard=[item(x, "") for x in heard], jots=jots)
    assert sorted(active(heads(env))) == sorted(["佟芷兮对猫毛过敏", *want]), noted_


def test_a_condition_said_with_note_it_down_stays(lh, env):  # noqa: F811
    """「记住：以后邮件都用英文回，给我妈的除外」：摘的那一步丢了后半句，留他的话，还是一条习惯；管得到程序的，他的话里还有别的，就不当规矩。"""
    text = "记住：以后邮件都用英文回，给我妈的除外"
    turn(lh, uid(), 1, text, remember=True, heard=[habit("邮件都用英文回")], jots=[{"parts": [2, 3], "already": [2]}])
    assert [(h["line"], h["kind"]) for h in heads(env).values()] == [("以后邮件都用英文回，给我妈的除外", "chat.habit")]


def test_what_was_picked_up_is_not_called_missed(lh, env):  # noqa: F811
    """「记一下我对花生过敏」：摘的那一步记了，另问的那一次一件都没列：不说没认出来。只记了半句（住在利兹），车停 B2 没着落的，照样说。"""
    assert remember_note(lh, "记一下我对花生过敏", [fact("对花生过敏", "健康")], jots=[]) == (["对花生过敏"], "- 记下了（关于你）：对花生过敏。")
    lines, note = remember_note(lh, "我住在利兹，记一下车停 B2", [fact("住在利兹", "其他")], jots=[])
    assert lines == ["住在利兹"] and note == f"- 记下了（关于你）：住在利兹。\n{NO_IDEA}"


def noted_now(env) -> dict:
    return env.scalar("SELECT payload->'jot' FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")


@pytest.mark.parametrize("bad", [{}, {"1": TELLS}, {"1": TELLS, "2": "别的"}, {"1": TELLS, "2": TELLS, "3": TELLS}, httpx.Response(500, text="broken")])
def test_whether_it_says_something_could_not_be_read(lh, env, bad):  # noqa: F811
    """「是说事还是名目」那一次少答一句、答了别的、连不上：整个不算，说没能检查。"""
    lh.local.answers[SAID] = lambda prompt: bad
    text, conv = "记一下车停 B2，再记一下老徐的邮箱", uid()
    note = turn(lh, conv, 1, text, jots=["车停 B2", "老徐的邮箱"], says=lambda prompt: bad)
    assert note == NOT_CHECKED and heads(env) == {}
    assert not env.scalar("SELECT payload->'open' FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")


def test_what_is_not_an_order_to_note_leaves_nothing(lh, env):  # noqa: F811
    """没叫它记的：不记，也不说记了。话里没有「记一下」这样的字的、问它记下没有的（「记下了吗」），那一次也不问。"""
    for (text,) in rows("不是叫它记")[:3]:
        assert remember_note(lh, text) == ([], "")
    asked_before = len(lh.local.asked(JOTS))
    assert remember_note(lh, "我记得以后都用英文回邮件", remember=True) == ([], "") and len(lh.local.asked(JOTS)) == asked_before == 2


def test_two_things_one_already_there(lh, env):  # noqa: F811
    """一句里两件，摘的那一步只摘出一件：问那一次的时候告诉它已经有了哪几件（提醒连他说的时间），剩下的照原话记。它把有了的也写出来（说清已经有了）、
    只写剩下的，一样。跳过的留着是哪几段、哪一条。"""
    for text, done, *rest in rows("还剩一件"):
        some = had(done)
        remind = [{"what": x.line, "when": None if "每" in x.how else x.how, "repeat": x.how if "每" in x.how else None} for x in some if x.how]
        rest_at = [{"parts": pick(text, x)} for x in rest]
        used = [n for x in rest_at for n in x["parts"]]
        theirs = [n for n, p in enumerate(parts(text), 1) if not p.told and n not in used and "提醒我" not in text[p.a:p.b]]
        for more in ([], [{"parts": theirs, "already": theirs}] if theirs else []):
            if not more and not rest:
                continue
            lines, note = remember_note(lh, text, [fact(x.line, "其他") for x in some if not x.how], remind=remind, jots=more + rest_at)
            assert sorted(lines) == sorted([*(x.line for x in some if not x.how), *rest]) and "没单独记" not in note, (text, note)
            told = lh.local.asked(JOTS)[-1].split("已经定了提醒的：\n<<<\n")[1].split("\n>>>")[0].splitlines()
            assert len(told) == len(some) and all(x.startswith(str(y).rstrip("）")) for x, y in zip(told, some)), (text, told)
            jot = env.scalar("SELECT payload->'jot' FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
            assert (jot["prompt"], jot["found"], [x["parts"] for x in jot["skipped"]]) == ("jot-3", len(rest), [theirs] if more else []), text
            assert all(x["same"] for x in jot["skipped"])


def test_what_the_reminders_are_like_now(lh, env):  # noqa: F811
    """这一轮说到的提醒写给本机模型看的样子：他说的时间、改到几点、没说清的写着正在问他；取消了的不算已经有了。"""
    def told(text: str, old: str | None = None, what: str = "看牙", **kw) -> list[str]:
        conv, before = uid(), len(lh.local.asked(JOTS))
        if old:
            remind(lh, lh.client(), conv, f"{old}提醒我{what}", what, old)
        turn(lh, conv, 2 if old else 1, text, **kw)
        ask, *_ = lh.local.asked(JOTS)[before:]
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
    assert remember_note(lh, "记一下车停 B2", jots=["车停 B2"])[0] == ["车停 B2"] and "取消了" not in lh.local.asked(JOTS)[-1]


@pytest.mark.parametrize("bad", [{"items": "坏的"}, {"items": [{}]}, {"items": [{"parts": [9]}]},
                                 httpx.Response(500, text="broken")])
def test_the_question_about_noting_failed(lh, env, bad):  # noqa: F811
    """另问的那一次答得不成样子、指的编号没有、连不上：算没能检查，不当成没叫它记。"""
    assert remember_note(lh, "记一下车停 B2", jots=lambda prompt: bad) == ([], NOT_CHECKED)


def test_stopped_while_asking(lh, env):  # noqa: F811
    """问那一次的当口他点了停止：什么都不记。"""
    abort = Abort()

    def answer(prompt):
        abort.fire()
        return {"items": [{"parts": [2]}]}
    turn(lh, uid(), 1, "记一下车停 B2", jots=answer, abort=abort)
    assert heads(env) == {} and env.scalar("SELECT payload->>'error' FROM records WHERE kind = 'audit.remember'") == "cancelled"


def test_the_conversation_erased_while_asking(lh, env):  # noqa: F811
    """问那一次的当口他彻底删了这个对话：什么都不记，云端也不问。"""
    c, conv = lh.client(), uid()

    def answer(prompt):
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
        return {"items": [{"parts": [2]}]}
    lh.local.answers[JOTS] = answer
    got = follow(c.send(conv, uid(), "记一下车停 B2"))
    assert got["end"]["type"] == "error" and heads(env) == {} and lh.cloud.calls == 0


def test_noted_in_his_words_and_used_later(lh, env):  # noqa: F811
    """从头到尾走入口：「记一下，苏念安住 5B」，定查什么、摘的那一步都漏了：照原话记下。名字等后台填，填好以前不发；填好了，问的时候给云端的是代号。
    同一句再说一遍，不记两条。"""
    c = lh.client()
    lh.local.prepare, lh.local.answers[FILL] = picks_all_facts, {"lines": []}
    lh.local.answers[JOTS] = {"items": [{"parts": [2]}]}
    conv, _ = ask(lh, c, "记一下，苏念安住 5B")
    (h,) = heads(env).values()
    assert (h["line"], h["section"], h["origin"]["by"], h["said_in"]["turn"], h["prompt"]) == ("苏念安住 5B", "其他", "said", 1, "jot-3")
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert (kept["prompt"], kept["found"], kept["jot"]["prompt"], kept["jot"]["found"], kept["asked"]) == (remember.PROMPT_VERSION, 0, "jot-3", 1, 0)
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
    """「记一下明天三点开会」筛提醒的已经建了（或者在问他几点）：不另记一条，本机模型没说已经有了也一样。提醒说的是别的事的，照记。"""
    for text, at in (("记一下明天下午三点开会", "明天下午三点"), ("记一下明天三点开会", "明天三点")):                       # 建了；没说清是上午下午，问着他的
        for already in ([2], []):
            lines, note = remember_note(lh, text, remind=[{"what": "开会", "when": at, "repeat": None}], jots=[{"parts": [2], "already": already}])
            assert lines == [] and "开会" in note and "记下了（关于你）" not in note, note
    lines, note = remember_note(lh, "明天下午三点提醒我给车加油，记一下后天体检", remind=[{"what": "给车加油", "when": "明天下午三点", "repeat": None}], jots=["后天体检"])
    assert lines == [dated("后天体检", date.today())] and "加油" in note


def test_too_long_to_note(lh, env):  # noqa: F811
    """太长的一段不记，说一声。"""
    long = "钥匙在鞋柜里，" * 80
    lines, note = remember_note(lh, "记一下" + long, jots=[{"parts": [2, 81]}])
    assert lines == [] and "太长，没记" in note


# ───────────── 问了他，下一句接着他的回答看 ─────────────

def kept(env) -> dict:
    """最近一轮记他说的话的留底。"""
    return env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")


def answered(lh, conv: str, n: int, text: str, line: str | None, *, asks: int = 1, **kw) -> str:  # noqa: F811
    """他答的那一轮（第 n 轮）：记成 line（None：什么都没多记），照接起来的话看的，出处两轮都算；再下一轮不再接着那一问。返回备注。"""
    before, asked_ = set(heads(lh.env)), len(lh.local.asked(JOTS))
    note = turn(lh, conv, n, text, **kw)
    new = [h for k, h in heads(lh.env).items() if k not in before]
    assert [h["line"] for h in new] == ([line] if line else []), (text, note)
    assert len(lh.local.asked(JOTS)) == asked_ + asks, text
    for h in new:
        assert {(conv, n - 1), (conv, n)} <= consent.told_in(h), text
    return note


@pytest.mark.parametrize("text,jots,line,told", [(*x, ANSWERED) if len(x) == 3 else x for x in [
    ("SF1234567", ["快递单号 SF1234567"], "快递单号 SF1234567"),
    ("SF1234567", ["SF1234567"], "快递单号 SF1234567"),                                  # 只指了他答的那一段：接在问他的那几个字后面
    ("是 SF1234567，谢谢", ["快递单号 是 SF1234567"], "快递单号 是 SF1234567"),
    ("记一下，SF1234567", ["快递单号 SF1234567"], "快递单号 SF1234567"),
    ("就记我把单号弄丢了", ["就记我把单号弄丢了"], "就记我把单号弄丢了"),
    ("就这么记", ["快递单号"], "快递单号"),
    ("就记这个", [], "快递单号"),
    ("今天天气不错", ["快递单号"], None, ELSEWHERE),                                     # 说的是别的事：放下，不再问
]])
def test_he_says_what_it_is(lh, env, text, jots, line, told):  # noqa: F811
    """「记一下快递单号」→ 内容是什么 → 他答了：接起来记一条，不再问是不是说了一件事；说的是别的事，放下。只问一回。"""
    conv = uid()
    assert turn(lh, conv, 1, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES}) == without("快递单号")
    (open_,) = kept(env)["open"]
    assert (open_["piece"], open_["lack"], open_["of"], open_["jot"]) == ("快递单号", "内容", [], True)
    note = answered(lh, conv, 2, text, line, jots=jots, told=told, asks=int(bool(line)), says=lambda prompt: {n: NAMES for n in all_told(prompt)} if text != "记一下，SF1234567" else all_told(prompt))
    assert note == (f"- 记下了（关于你）：{line}。" if line else "")
    assert not line or "<<<\n1 记一下：\n2 快递单号\n（助手问他：内容是什么，他接着说）\n3 " in lh.local.asked(JOTS)[-1]
    assert len(lh.local.asked(TOLD)) == (text != "记一下，SF1234567" and (not text.startswith("就") or "单号弄丢" in text))        # 整句答应的、又说了「记一下」的，照字认，不问模型
    assert f"<<<\n记一下：快递单号\n（助手问他：内容是什么，他接着说）\n{text}\n>>>" in lh.local.asked(REMEMBER)[-1]
    assert (kept(env)["because"], kept(env)["open"]) == ("answer", [])
    count = len(lh.local.asked(JOTS))
    assert turn(lh, conv, 3, "SF999") == "" and len(lh.local.asked(JOTS)) == count and len(active(heads(env))) == bool(line)         # 再下一轮，不接了


def test_he_says_never_mind(lh, env):  # noqa: F811
    """他说不用了：是答那一问，放下，什么都不问。早先记的一条、建的一条提醒都不动，哪怕认改动的模型会指到那上面；说出是哪一条的，照常。"""
    conv = uid()
    turn(lh, conv, 1, "我对花生过敏", remember=True, heard=[item("对花生过敏", "")])
    turn(lh, conv, 2, "每天晚上十点提醒我吃药", remind=reminder("吃药@@每天晚上十点"))
    n = 3
    for text in ("不用了", "算了，谢谢", "不用记了", "算了"):
        turn(lh, conv, n, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES})
        note = answered(lh, conv, n + 1, text, None, asks=0, points=[{"target": "f1", "action": "undo"}])
        assert note == "- 他说不用了，是答上一轮问的「快递单号」：问的那一样还是原来的样子，什么都没有改动、取消、放开，不要说已经取消了、放开了。" and lh.local.asked(CORRECT) == [], text
        n += 2
    assert active(heads(env)) == ["对花生过敏"] and env.scalar("SELECT count(*) FROM chat_reminders WHERE status = 'active'") == 1
    turn(lh, conv, n, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES})
    note = turn(lh, conv, n + 1, "花生过敏那条不用记了", points=[{"target": "f1", "action": "undo"}], told=ELSEWHERE)
    assert active(heads(env)) == [] and "撤销" in note
    note = turn(lh, conv, n + 2, "不用了", points=[{"target": "f1", "action": "undo"}])                      # 上一轮没在等他答：照常看
    assert "是答上一轮问的" not in note and len(lh.local.asked(CORRECT)) == 2


def test_he_says_never_mind_about_a_recorded_line(lh, env):  # noqa: F811
    """「车打算挪到 C4」问了他要不要改成这一句，他说「不用了」：记着的不撤；备注里不写出那几个字，那一条彻底删了也不会还留着。再说一句「不用了」，上一轮没在等他答，照常看。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[LASTING] = {"how": "看不出"}
    goes_on(lh, c, conv, "车打算挪到 C4", [fact("车停在 C4", "其他", replaces="f1")])
    lh.local.answers[CORRECT] = {"changes": [{"target": "f1", "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
    goes_on(lh, c, conv, "不用了", [])
    assert active(heads(env)) == ["车停在 B2"] and noted(env, conv) == "- 他说不用了，是答上一轮问的那一处：问的那一样还是原来的样子，什么都没有改动、取消、放开，不要说已经取消了、放开了。"
    assert (conv, 2) in note_from(lh, conv)[0]
    goes_on(lh, c, conv, "不用了", [])
    assert "是答上一轮问的" not in noted(env, conv)


@pytest.mark.parametrize("text", ["等一下我找找", "我忘了，回头告诉你", "我也不知道", "好的", "嗯", "你帮我查一下"])
def test_he_has_not_said_it_yet(lh, env, text):  # noqa: F811
    """问了他内容，他还没说出来：不记，再等他一轮，不再问一遍；连着两轮还没说、第三轮说了的，记上，日子是头一轮那天，每一轮都算出处。"""
    c, conv, waits = lh.client(), uid(), "- 他还没说「老徐今天的单号」是什么，没记；他说了就记（不用再问）。"
    noting(lh, c, conv, "记一下老徐今天的单号", ["老徐今天的单号"], {"老徐今天的单号": NAMES})
    for n in (2, 3):
        lh.local.answers[TOLD] = how_he_answered(NOT_YET)
        assert noting(lh, c, conv, text, ["老徐今天的单号 " + text]) == waits and heads(env) == {}
        (x,) = kept(env)["open"]
        assert (x["piece"], x["lack"], x["turn"] if "turn" in x else None) == ("老徐今天的单号", "内容", None) and [conv, 1] in x["seen"]["turns"]
    lh.local.answers[TOLD] = all_answered
    assert "记下了" in noting(lh, c, conv, "SF1234567", ["老徐今天的单号 SF1234567"]) and kept(env)["open"] == []
    assert active(heads(env)) == [dated("老徐今天的单号 SF1234567", datetime.now().astimezone().date())]
    assert consent.told_in(heads(env)["f1"]) == {(conv, n) for n in (1, 3, 4)} | {(conv, 2)}


def test_not_yet_and_erased(lh, env):  # noqa: F811
    """等了一轮才说出来的一条，从原来那一轮起彻底删，跟着删。"""
    c, conv = lh.client(), uid()
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    noting(lh, c, conv, "记一下快递单号", ["快递单号"], {"快递单号": NAMES})
    lh.local.keywords, lh.local.answers[TOLD] = [], how_he_answered(NOT_YET)
    noting(lh, c, conv, "等一下我找找")
    lh.local.answers[TOLD] = all_answered
    noting(lh, c, conv, "SF1234567", ["快递单号 SF1234567"])
    assert active(heads(env)) == ["快递单号 SF1234567"]
    t = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(minutes=1), source="iphone:notes", turns=True), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert heads(env) == {}


def test_not_yet_then_something_else(lh, env):  # noqa: F811
    """还没说以后说起别的事：放下。再下一轮说「xu@a.com」，不知道是什么的，不记。这一轮又叫记另一样的，照记，原来那一样接着等。"""
    conv = uid()
    turn(lh, conv, 1, "记一下老徐的邮箱", jots=["老徐的邮箱"], says={"老徐的邮箱": NAMES})
    answered(lh, conv, 2, "等一下我找找", None, asks=0, told=NOT_YET)
    note = turn(lh, conv, 3, "还没找到。另外记一下车停 B2", jots=["车停 B2"], told=NOT_YET, heard=[item("老徐的邮箱还没找到", "")])
    assert active(heads(env)) == ["车停 B2"] and "他还没说「老徐的邮箱」是什么" in note and len(kept(env)["open"]) == 1
    assert answered(lh, conv, 4, "今天天气不错", None, asks=0, told=ELSEWHERE) == "" and kept(env)["open"] == []
    assert turn(lh, conv, 5, "xu@a.com") == "" and active(heads(env)) == ["车停 B2"]


def test_two_asked_and_one_told(lh, env):  # noqa: F811
    """问了他两样，他只说了一样：认得出是哪一样的，就按那一样记，另一样接着等；下一轮再说另一样。"""
    conv = uid()
    turn(lh, conv, 1, "记一下快递单号，再记一下小王的生日", jots=["快递单号", "小王的生日"], says={"快递单号": NAMES, "小王的生日": NAMES})
    note = answered(lh, conv, 2, "5 月 3 号", "小王的生日 5 月 3 号", jots=["5 月 3 号"], told={"快递单号": NOT_YET})
    assert "他还没说「快递单号」是什么" in note and [x["piece"] for x in kept(env)["open"]] == ["快递单号"]
    answered(lh, conv, 3, "SF1234567", "快递单号 SF1234567", jots=["SF1234567"])


def test_said_it_but_nobody_could_tell_which_words(lh, env):  # noqa: F811
    """他说出来了，要记的是哪几段却没认出来：说没认出，不会没有声音。摘的那一步记下了的，不说。"""
    for heard, want in (([], "没认出要记的是哪一句，没记"), ([item("老徐没有邮箱", "")], "记下了（关于你）：老徐没有邮箱。")):
        conv = uid()
        turn(lh, conv, 1, "记一下老徐的邮箱", jots=["老徐的邮箱"], says={"老徐的邮箱": NAMES})
        assert want in turn(lh, conv, 2, "老徐没有邮箱", heard=heard)


@pytest.mark.parametrize("bad", [{}, {"1": "也许"}, {"2": "说了"}, httpx.Response(500, text="broken")])
def test_whether_he_answered_could_not_be_read(lh, env, bad):  # noqa: F811
    """他说出来了没有，这一问没答好：什么都不记，说没能检查。"""
    conv = uid()
    turn(lh, conv, 1, "记一下老徐的邮箱", jots=["老徐的邮箱"], says={"老徐的邮箱": NAMES})
    note = turn(lh, conv, 2, "xu@a.com", jots=["老徐的邮箱 xu@a.com"], told=lambda prompt: bad)
    assert note == NOT_CHECKED and heads(env) == {}


def test_an_address_keeps_whose_it_is(lh, env):  # noqa: F811
    """「记一下老徐的邮箱」→「记一下，xu@example.com」：问是不是说了一件事的时候，给它看的是合起来的两段；记成一条带着「老徐的邮箱」的。"""
    for jots in (["老徐的邮箱 xu@example.com"], ["xu@example.com"]):
        conv = uid()
        turn(lh, conv, 1, "记一下老徐的邮箱", jots=["老徐的邮箱"], says={"老徐的邮箱": NAMES})
        answered(lh, conv, 2, "记一下，xu@example.com", "老徐的邮箱 xu@example.com", jots=jots, says={"xu@example.com": NAMES})
        assert "<<<\n1 老徐的邮箱 xu@example.com\n>>>" in lh.local.asked(SAID)[-1]
        forget(lh)


@pytest.mark.parametrize("jots", [["老徐的邮箱 xu@example.com"], ["xu@example.com"], [{"parts": [2, 3], "already": [2, 3]}], [{"parts": [3], "already": [3]}]])
def test_an_address_is_not_taken_for_his_own(lh, env, jots):  # noqa: F811
    """「记一下老徐的邮箱」→「xu@example.com」，摘的那一步写成了「邮箱是 xu@example.com」（丢了是谁的）：记的是他的原话，带着「老徐的」，那一句不另记。
    同一句里说的另一件（住在利兹）照记。"""
    conv = uid()
    turn(lh, conv, 1, "记一下老徐的邮箱", jots=["老徐的邮箱"], says={"老徐的邮箱": NAMES})
    note = turn(lh, conv, 2, "xu@example.com。另外我住在利兹", remember=True, heard=[item("邮箱是 xu@example.com", ""), item("住在利兹", "")], jots=jots)
    assert sorted(active(heads(env))) == ["住在利兹", "老徐的邮箱 xu@example.com"], note
    assert "记一下：老徐的邮箱\n（助手问他" in lh.local.asked(REMEMBER)[-1]


def test_another_thing_to_note_without_saying_what(lh, env):  # noqa: F811
    """问了他快递单号，他又叫记苏念安的电话，也没说内容：是新的一件，照平常再看、再问，不记成一条空的，单号接着等；下一句答的是电话。"""
    conv = uid()
    turn(lh, conv, 1, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES})
    note = answered(lh, conv, 2, "记一下苏念安的电话", None, jots=["苏念安的电话"], says={"苏念安的电话": NAMES})
    assert note == "- 他还没说「快递单号」是什么，没记；他说了就记（不用再问）。\n" + without("苏念安的电话") and [x["piece"] for x in kept(env)["open"]] == ["苏念安的电话", "快递单号"]
    waits = "- 他还没说「快递单号」是什么，没记；他说了就记（不用再问）。"
    assert waits in answered(lh, conv, 3, "07700900123", "苏念安的电话 07700900123", jots=["苏念安的电话 07700900123"], told={"快递单号": ELSEWHERE})          # 答的是电话：单号还等着
    note = turn(lh, conv, 4, "记一下车停 B2", jots=["车停 B2"])
    assert note == f"- 记下了（关于你）：车停 B2。\n{waits}" and consent.told_in(next(h for h in heads(env).values() if h["line"] == "车停 B2")) == {(conv, 4)}


def test_two_things_and_only_one_lacks(lh, env):  # noqa: F811
    """「记一下老徐的邮箱，再记一下车停 B2」：车位当场记，只问邮箱；他答了邮箱，车位不会再记一遍。"""
    conv = uid()
    note = turn(lh, conv, 1, "记一下老徐的邮箱，再记一下车停 B2", jots=["老徐的邮箱", "车停 B2"], says={"老徐的邮箱": NAMES})
    assert note == f"- 记下了（关于你）：车停 B2。\n{without('老徐的邮箱')}"
    answered(lh, conv, 2, "xu@example.com", "老徐的邮箱 xu@example.com", jots=["老徐的邮箱 xu@example.com"])
    assert "车停 B2" not in "".join(x for _, x in listed(lh.local.asked(JOTS)[-1])) and len(heads(env)) == 2


WHICH_OF_TWO = "- 你说的「4417」没认出是哪一样的，没记。是哪一样的：「快递单号」、「门禁密码」？"


def two_asked(lh) -> str:  # noqa: F811
    """叫它记两样，都没说内容：问了他两处。"""
    conv = uid()
    turn(lh, conv, 1, "记一下快递单号，再记一下门禁密码", jots=["快递单号", "门禁密码"], says={"快递单号": NAMES, "门禁密码": NAMES})
    return conv


@pytest.mark.parametrize("answer,line,left", [
    ("门禁的", "门禁密码 4417", ["快递单号"]), ("第二个", "门禁密码 4417", ["快递单号"]), ("是单号", "快递单号 4417", ["门禁密码"]), ("快递单号那个", "快递单号 4417", ["门禁密码"])])
def test_an_answer_that_fits_two_questions(lh, env, answer, line, left):  # noqa: F811
    """问了他两样，他只答了一个号，哪一样都像：不替他挑（本机模型接在哪一样后面也不算），问他是哪一样的；他指出来了，那个号接在那一样后面记，另一样接着等。"""
    for jots in (["4417"], ["快递单号 4417"]):
        conv = two_asked(lh)
        assert answered(lh, conv, 2, "4417", None, jots=jots, heard=[item("快递单号是 4417", "")]) == WHICH_OF_TWO
        assert [x["lack"] for x in kept(env)["open"]] == [remember.OF_WHICH, remember.CONTENT, remember.CONTENT]
        note = answered(lh, conv, 3, answer, line, asks=0)
        assert note == f"- 记下了（关于你）：{line}。\n- 他还没说「{left[0]}」是什么，没记；他说了就记（不用再问）。" and [x["piece"] for x in kept(env)["open"]] == left
        answered(lh, conv, 4, "SF99", f"{left[0]} SF99", jots=["SF99"])
        forget(lh)


def test_still_not_said_which_of_two(lh, env):  # noqa: F811
    """问了他是哪一样的，他说的是别的：那个号不记、说一声，不再问；那两样接着等。又说了一遍那个号的，不再问同一句。"""
    conv = two_asked(lh)
    answered(lh, conv, 2, "4417", None, jots=["4417"])
    note = answered(lh, conv, 3, "等一下我看看", None, asks=0, told=NOT_YET)
    assert "上一轮的「4417」还是没认出是哪一样的，没记。" in note and [x["piece"] for x in kept(env)["open"]] == ["快递单号", "门禁密码"]
    conv = two_asked(lh)
    answered(lh, conv, 2, "4417", None, jots=["4417"])
    assert "问过他一次了，不用再问" in answered(lh, conv, 3, "4417", None, jots=["4417"])


@pytest.mark.parametrize("jots", [["SF123", "4417"], ["4417", "SF123"], ["快递单号 SF123", "门禁密码 4417"]])
def test_two_values_for_two_questions(lh, env, jots):  # noqa: F811
    """问了他两样，他一口气答了两个号：本机模型接好了的照它的，没接的照问的先后，一样一个。"""
    turn(lh, conv := two_asked(lh), 2, "SF123，4417", jots=jots)
    assert sorted(active(heads(env))) == ["快递单号 SF123", "门禁密码 4417"] and kept(env)["open"] == []


def test_one_is_told_in_full_and_a_bare_value_is_the_other(lh, env):  # noqa: F811
    """说全了一样，另有一个光光的号：是剩下的那一样的。"""
    turn(lh, two_asked(lh), 2, "门禁密码是 4417，还有 SF123", jots=["门禁密码是 4417", "还有 SF123"])
    assert sorted(active(heads(env))) == ["快递单号 SF123", "门禁密码是 4417"] and kept(env)["open"] == []


def test_told_one_and_the_other_is_still_waited_for(lh, env):  # noqa: F811
    """问了他两样，他说全了一样，本机模型说两样都说了：没说的那一样接着等，不悄悄放下。"""
    note = turn(lh, two_asked(lh), 2, "门禁密码是 4417", jots=["门禁密码是 4417"])
    assert note == "- 记下了（关于你）：门禁密码是 4417。\n- 他还没说「快递单号」是什么，没记；他说了就记（不用再问）。" and [x["piece"] for x in kept(env)["open"]] == ["快递单号"]


def test_he_says_which_line(lh, env):  # noqa: F811
    """「记一下」→ 是哪一句 →「车停 B2」。他只应了一声「对」：再等一轮；又说一遍「记一下」、还是没说是哪一句的：不追着问。"""
    conv = uid()
    assert turn(lh, conv, 1, "记一下", jots=[""]) == NO_IDEA
    answered(lh, conv, 2, "车停 B2", "车停 B2", jots=["车停 B2"])
    conv = uid()
    turn(lh, conv, 1, "记一下", jots=[""])
    assert answered(lh, conv, 2, "对", None, jots=[], asks=0) == "- 他说「记一下」，还没说要记的是哪一句，没记；他说了就记（不用再问）。" and [x["lack"] for x in kept(env)["open"]] == [remember.WHICH]
    assert answered(lh, conv, 3, "记一下", None, jots=[]) == "- 他让记一下，没认出要记的是哪一句，没记。问过他一次了，不用再问。" and kept(env)["open"] == []


def test_he_says_which_part_of_a_long_one(lh, env):  # noqa: F811
    """太长的那一段 → 只记哪一句 →「就记钥匙在鞋柜」。他只说「对」：没说是哪一句，再等一轮，不再问。"""
    long = "钥匙在鞋柜里，" * 80
    for text, jots, line in (("就记钥匙在鞋柜", ["就记钥匙在鞋柜"], "就记钥匙在鞋柜"), ("对", [], None)):
        conv = uid()
        assert "太长，没记。只记哪一句？" in turn(lh, conv, 1, "记一下" + long, jots=[{"parts": [2, 81]}])
        assert ("还没说只记哪一句，没记；他说了就记（不用再问）。" in answered(lh, conv, 2, text, line, jots=jots, asks=int(bool(line)))) == (line is None)


def recorded(lh, conv: str, old: str) -> str:  # noqa: F811
    """第 1 轮记下一句，返回它的编号。"""
    turn(lh, conv, 1, old, remember=True, heard=[item(old, old)])
    return next(k for k, h in heads(lh.env).items() if h["line"] == old and h["status"] == "active")


@pytest.mark.parametrize("text,line", [("要", "护照在抽屉里"), ("记吧", "护照在抽屉里"), ("不用了", None), ("今天天气不错", None)])
def test_he_says_whether_to_note_it_too(lh, env, text, line):  # noqa: F811
    """「过敏那条不对。另外记一下：护照在抽屉里」→ 要不要另记一条 →「要」。过敏那条该怎么写也问了，他没答，不动。"""
    conv = uid()
    recorded(lh, conv, "佟芷兮对花生过敏")
    note = turn(lh, conv, 2, "过敏那条不对，是对虾。另外记一下：护照在抽屉里", jots=["护照在抽屉里"])
    assert OTHER in note and "该怎么写？" in note and [x["lack"] for x in kept(env)["open"]] == ["要不要另记", "该怎么写"]
    answered(lh, conv, 3, text, line, asks=int(text != "不用了"), jots=["护照在抽屉里"])
    assert "佟芷兮对花生过敏" in active(heads(env))


@pytest.mark.parametrize("text,heard,line", [
    ("我", "住在利兹", "住在利兹"), ("是我自己", "住在利兹", "住在利兹"), ("佟芷兮", "佟芷兮住在利兹", "佟芷兮住在利兹"), ("苏念安", "苏念安住在利兹", "苏念安住在利兹"),
    ("忘了", "住在利兹", None), ("今天天气不错", None, None)])
def test_he_says_who_it_is(lh, env, text, heard, line):  # noqa: F811
    """「不对。住在利兹」→ 是谁 →「苏念安」：接起来摘；答「我」的，是他自己。还是没说清的，说一声，不再问。"""
    conv = uid()
    mid = recorded(lh, conv, "佟芷兮对花生过敏")
    note = turn(lh, conv, 2, "不对。住在利兹", points=[{"target": mid, "action": "undo"}], heard=[item("住在利兹", "")])
    assert "- 你还说了「住在利兹」，没说清是谁的，没记。请你说一下。" in note
    note = answered(lh, conv, 3, text, line, asks=0, heard=[item(heard, "")] if heard else [])
    assert "住在利兹\n（助手问他：说的是谁" in lh.local.asked(REMEMBER)[-1] and heads(env)[mid]["status"] == "active"
    assert ("没说清是谁的，没记。问过他一次了，不用再问。" in note) == (text == "忘了") and kept(env)["open"] == []


@pytest.mark.parametrize("text,heard,want", [
    ("对", None, ["车停在 B2", "车挪到 C4"]), ("对", fact("挪到 C4", "其他"), ["车停在 B2", "车挪到 C4"]), ("对", fact("车挪到 C4", "其他", replaces="f1"), ["车挪到 C4"]),
    ("对，换掉", fact("挪到 C4", "其他", replaces="f1"), ["车挪到 C4"]), ("不是，是自行车", fact("自行车挪到 C4", "其他"), ["车停在 B2", "自行车挪到 C4"]), ("不是", None, ["车停在 B2"]),
    ("今天天气不错", None, ["车停在 B2"])])
def test_he_says_what_it_is_about(lh, env, text, heard, want):  # noqa: F811
    """「挪到 C4 了」→ 说的是谁、是什么（是不是车）→「对」：只补上是车，换不换掉「车停在 B2」看摘的那一步说没说；摘的那一步漏了的，另记一条。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    goes_on(lh, c, conv, "挪到 C4 了", [fact("挪到 C4", "其他")])
    assert noted(env, conv) == "- 你说的「挪到 C4」没说清是谁的，没记（记着的有「车停在 B2」）。说的是谁、是什么（是不是车）？"
    goes_on(lh, c, conv, text, [heard] if heard else [])
    assert sorted(active(heads(env))) == sorted(want), noted(env, conv)
    if "车挪到 C4" in want:
        assert "（助手问他：说的是谁（是不是车），他接着说）" in lh.local.asked(REMEMBER)[-1]
        assert {(conv, 1), (conv, 2), (conv, 3)} <= consent.told_in(heads(env)["f2"])
        assert explain(c, conv, 3)["记住"][0] == "看了有没有要记住的事：上一轮有没记清的问了你，这句话接着答"


def test_yes_it_is_her_and_the_old_line_stays(lh, env):  # noqa: F811
    """「佟芷兮对花生过敏」→「对虾也过敏」→ 说的是谁（是不是佟芷兮）→「对」：另记一条，花生那条还在。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    goes_on(lh, c, conv, "对虾也过敏", [fact("对虾也过敏", "健康")])
    assert "说的是谁、是什么（是不是佟芷兮）？" in noted(env, conv) and "换掉" not in noted(env, conv)
    goes_on(lh, c, conv, "对", [])
    assert active(heads(env)) == ["佟芷兮对花生过敏", "佟芷兮对虾也过敏"]


@pytest.mark.parametrize("text,heard,want", [
    ("对虾过敏", "对虾过敏", ["佟芷兮对虾过敏"]), ("是对虾", "佟芷兮对虾过敏", ["佟芷兮对虾过敏"]), ("算了", None, ["佟芷兮对花生过敏"]),
    ("今天天气不错", None, ["佟芷兮对花生过敏"]), ("我住在利兹", "住在利兹", ["佟芷兮对花生过敏", "住在利兹"])])
def test_he_says_how_it_should_read(lh, env, text, heard, want):  # noqa: F811
    """「不对，是虾」→ 该怎么写 →「对虾过敏」：换掉那一条，补上是谁的。他说的是别的事：那一条不动。"""
    conv = uid()
    mid = recorded(lh, conv, "佟芷兮对花生过敏")
    assert "该怎么写？" in turn(lh, conv, 2, "不对，是虾", points=[{"target": mid, "action": "undo"}])
    note = turn(lh, conv, 3, text, heard=[item(heard, "")] if heard else [])
    assert active(heads(env)) == want and "该怎么写" not in note
    if text != "算了":
        assert "（助手问他：记着的「佟芷兮对花生过敏」该怎么写，他接着说）" in lh.local.asked(REMEMBER)[-1]


def test_two_that_could_be_the_wrong_one(lh, env):  # noqa: F811
    """没说清是哪一条不对的，也等他答：说了对的是什么，换掉说的那一条。"""
    conv = uid()
    recorded(lh, conv, "佟芷兮对花生过敏")
    turn(lh, conv, 2, "车停在 B2", remember=True, heard=[item("车停在 B2", "")])
    with env.pool.connection() as conn:
        ids = [e["id"] for e in memory.active(conn)]
    note = turn(lh, conv, 3, "那条不对", points=[{"target": None, "action": "undo"}])
    if "是哪一条、该怎么写" in note:
        assert kept(env)["open"][0]["of"] == ids
        turn(lh, conv, 4, "车停在 C4", heard=[item("车停在 C4", "")])
        assert active(heads(env)) == ["佟芷兮对花生过敏", "车停在 C4"]


def test_stopped_or_failed_while_he_answers(lh, env):  # noqa: F811
    """他答的那一轮点了停止、本机模型出错：什么都没记，也不留着等他答的。"""
    conv, abort = uid(), Abort()
    turn(lh, conv, 1, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES})

    def stop(prompt):
        abort.fire()
        return {"items": [{"parts": [2, 3], "already": []}]}
    turn(lh, conv, 2, "SF1234567", jots=stop, abort=abort)
    assert heads(env) == {} and (kept(env)["error"], kept(env)["open"]) == ("cancelled", [])
    turn(lh, conv, 1, "记一下快递单号", jots=["快递单号"], says={"快递单号": NAMES})
    assert turn(lh, conv, 2, "SF1234567", jots=lambda prompt: {}) == NOT_CHECKED and kept(env)["open"] == []


# ───────────── 要记的在他上一轮说的话里 ─────────────

def noting(lh, c, conv: str, text: str, jots=(), says: dict | None = None) -> str:  # noqa: F811
    """走入口说一句，返回备注。"""
    lh.local.answers[REMEMBER], lh.local.answers[JOTS], lh.local.answers[SAID] = {"items": []}, points_at(*jots), as_kinds(says or {})
    ask(lh, c, text, conv)
    return noted(lh.env, conv)


@pytest.mark.parametrize("first,text,jots,says,line", [
    ("我的车停在 B2 了", "记一下", ["我的车停在 B2 了"], {}, "我的车停在 B2 了"),
    ("我的车停在 B2 了", "把刚才那条记一下", ["我的车停在 B2 了 把刚才那条"], {"把刚才那条": NAMES, "刚才那条": NAMES}, "我的车停在 B2 了"),
    ("老徐的邮箱是 xu@example.com", "把他的邮箱记一下", ["老徐的邮箱是 xu@example.com 把他的邮箱"], {"他的邮箱": NAMES}, "老徐的邮箱是 xu@example.com"),
    ("苏念安的门牌是多少", "记一下", ["苏念安的门牌是多少"], {"苏念安的门牌是多少": ASKS}, None),              # 内容在回答里的，不记回答里的字，问他
    ("今天天气不错", "记一下", [""], {}, None),
])
def test_what_he_said_just_before(lh, env, first, text, jots, says, line):  # noqa: F811
    """「我的车停在 B2 了」→（好的）→「记一下」：把上一轮他自己的话接在前面再问一次，照那几个字记，出处两轮都算；没有才问他。"""
    c, conv = lh.client(), uid()
    noting(lh, c, conv, first)
    note = noting(lh, c, conv, text, jots, says)
    assert active(heads(env)) == ([line] if line else []), note
    assert note == (f"- 记下了（关于你）：{line}。" if line else NO_IDEA)
    if line:
        assert {(conv, 1), (conv, 2)} <= consent.told_in(heads(env)["f1"])


def test_what_he_said_just_before_is_already_there(lh, env):  # noqa: F811
    """上一轮说的已经记下了：说以前就记着，不记两条。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2 了", [fact("车停在 B2", "其他")])
    lh.local.answers[REMEMBER] = {"items": []}
    lh.local.answers[JOTS] = lambda prompt: {"items": [{"parts": [n for n, x in listed(prompt) if "B2" in x], "already": [n for n, x in listed(prompt) if "B2" in x]}]}
    ask(lh, c, "记一下", conv)
    assert active(heads(env)) == ["车停在 B2"] and noted(env, conv) == "- 这件事以前就记着（关于你）：车停在 B2。没有再记一条。"


def test_the_day_is_when_he_said_it(lh, env, monkeypatch):  # noqa: F811
    """「今天跑了 5 公里」隔了两天又说一遍：是另一件，另记，本机模型说和前天那条是一回事的也另记；同一天又说的，还是那一条。"""
    first, real = 1_796_990_400_000, time.time                               # 2026-12-11
    text = "记一下今天跑了 5 公里"
    for days, count in ((0, 1), (0, 1), (2, 2), (2, 2)):
        monkeypatch.setattr(time, "time", lambda: (first + days * 86_400_000) / 1000)
        with env.pool.connection() as conn:
            old = next((e["id"] for e in memory.active(conn)), None)
        turn(lh, uid(), 1, text, heard=[{**item("今天跑了 5 公里", ""), "same": old}])
        monkeypatch.setattr(time, "time", real)
        assert len(active(heads(env))) == count
    assert active(heads(env)) == [dated("今天跑了 5 公里", date(2026, 12, 11)), dated("今天跑了 5 公里", date(2026, 12, 13))]


@pytest.mark.parametrize("what", ["问他的那一轮起", "他答的那一轮起", "整个对话"])
def test_a_line_from_two_turns_erased(lh, env, what):  # noqa: F811
    """出自两轮的一条（「记一下快递单号」→「SF1234567」）：从问他的那一轮起删、只删他答的那一轮、删整个对话，这一条都跟着删。"""
    c, conv = lh.client(), uid()
    ask(lh, c, "今天天气不错", conv)
    for name, text, jots in (("问他的那一轮起", "记一下快递单号", ["快递单号"]), ("他答的那一轮起", "SF1234567", ["快递单号 SF1234567"])):
        if name == what:                                                       # 那一轮用到了一条笔记，连同它一起删（--turns）
            env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
            env.project()
            lh.local.keywords = ["暗号甲乙丙"]
        noting(lh, c, conv, text, jots, {"快递单号": NAMES})
    assert active(heads(env)) == ["快递单号 SF1234567"]
    t = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    scope = erase.Scope(conversation=conv) if what == "整个对话" else erase.Scope(t, t + timedelta(minutes=1), source="iphone:notes", turns=True)
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert heads(env) == {}
    with env.pool.connection() as conn:
        assert [n for n in (1, 2, 3) if ledger.question(conn, conv, n)] == {"问他的那一轮起": [1], "他答的那一轮起": [1, 2], "整个对话": []}[what]


@pytest.mark.parametrize("gone,left", [("f1", "车停在 C4"), ("f2", "车停在 B2")])
def test_the_question_forgets_the_erased_line(lh, env, gone, left):  # noqa: F811
    """「车打算挪到 C4」问了他要不要改成这一句，备注里引着旧的、新的两句；他说「对」，换掉了。按编号删旧的、删新的那一条：问他的那一轮备注里那一行跟着去掉，
    等他答的那几个字也清掉。没删的那一条照旧。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[LASTING] = {"how": "看不出"}
    goes_on(lh, c, conv, "车打算挪到 C4", [fact("车停在 C4", "其他", replaces="f1")])
    goes_on(lh, c, conv, "对", [])
    assert [(h["status"], h["line"]) for h in heads(env).values()] == [("replaced", "车停在 B2"), ("active", "车停在 C4")]

    def asked_him() -> tuple[str, list]:
        with env.pool.connection() as conn:
            p = ledger.turn_head(conn, conv, 2)["payload"]
            return (p["ask"] or {}).get("said", ""), ledger.head(conn, "audit.remember", f"{conv}/2")["payload"]["open"]
    assert "记着的「车停在 B2」没动" in asked_him()[0] and asked_him()[1][0]["piece"] == "车停在 C4"
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=gone), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert asked_him() == ("", []) and [h["line"] for h in heads(env).values()] == [left]


def test_what_he_asked_to_keep_here_stays_here(lh, env):  # noqa: F811
    """上一轮说过别往外说的，接着答出来的那一条也不往外说。"""
    c, conv = lh.client(), uid()
    lh.local.answers[HUSH] = quiet("天知地知")
    noting(lh, c, conv, "天知地知，记一下快递单号", ["快递单号"], {"快递单号": NAMES})
    noting(lh, c, conv, "SF1234567", ["快递单号 SF1234567"])
    with env.pool.connection() as conn:
        (e,) = memory.active(conn)
        assert consent.held(conn, {0: consent.told_in(e)}) == {0}


def test_sent_again_while_answering(lh, env, cloud_down):  # noqa: F811
    """他答了，云端没答出来，原话又发一遍：不记两条；问他的那一句没答出来、又发一遍的，照旧问。"""
    c, conv = lh.client(), uid()
    lh.local.answers[REMEMBER] = {"items": []}
    lh.local.answers[JOTS], lh.local.answers[SAID] = points_at("快递单号"), as_kinds({"快递单号": NAMES})
    cloud_down(True)
    follow(c.send(conv, uid(), "记一下快递单号"))
    cloud_down(False)
    assert noting(lh, c, conv, "记一下快递单号", ["快递单号"], {"快递单号": NAMES}) == without("快递单号")
    lh.local.answers[JOTS] = points_at("快递单号 SF1234567")
    cloud_down(True)
    follow(c.send(conv, uid(), "SF1234567"))
    cloud_down(False)
    note = noting(lh, c, conv, "SF1234567", ["快递单号 SF1234567"])
    assert active(heads(env)) == ["快递单号 SF1234567"] and "以前就记着（关于你）：快递单号 SF1234567" in note


OTHER = "- 你还让记一下「护照在抽屉里」，没单独记：你同时在说记着的一条不对。要不要另记一条？"


PASSPORT = "护照在抽屉里"


@pytest.mark.parametrize("text,jots,points,lines,said", [
    ("过敏那条删掉。另外记一下：护照在抽屉里", [PASSPORT], True, ["护照在抽屉里"], "记下了（关于你）：护照在抽屉里"),
    ("过敏那条删掉。另外记一下：护照在抽屉里", [PASSPORT], False, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条删掉。另外记一下：C4", ["C4"], True, [], "- 你还让记一下「C4」"),
    ("过敏那条不对，是对虾。另外记一下：护照在抽屉里", [PASSPORT], True, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条不对，是对虾。另外记一下：护照在抽屉里", [PASSPORT], False, ["佟芷兮对花生过敏"], OTHER),
    ("过敏那条不对。另外记一下：佟芷兮住 5B", ["佟芷兮住 5B"], True, ["佟芷兮对花生过敏"], OTHER.replace("护照在抽屉里", "佟芷兮住 5B")),
    ("过敏那条不对，记一下，是对虾过敏", ["是对虾过敏"], True, ["佟芷兮对花生过敏"], "- 记着的「佟芷兮对花生过敏」没动：你说不对，改成什么没读准。该怎么写？"),
    ("过敏那条不要了，记一下", ["过敏那条"], True, [], "撤销了"),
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


# 程序读得出的两条，各是什么意思（手写的）：管的是哪一样、几点，哪几天、哪件事、谁、除了什么都没限，也没说从哪天、到哪天。
MEANT = {"没说几点的提醒都定在早上 8 点": {"kind": "time", "at": "08:00"}, "提醒在早上八点到晚上十点之间": {"kind": "hours", "start": 8, "end": 22}}


def means_as_said(got: str, line: str, text: str, reminder_: str, note: str) -> bool:
    """照他的原话记的一句（got）和该记的（line，MEANT）一样一样都是一个意思，不多一样范围，备注里也说从此照它办；他说的（text）除了要提醒的那一小句，一个字都没少。"""
    rest = [text[slice(*k)] for k in clauses_at(text)][bool(reminder_):]
    return rules.read(got) == MEANT[line] and rules.describe(MEANT[line]) in note and period.spans(got) == (None, None) and phrase.flat("".join(rest)) == phrase.flat(got)


def test_a_reminder_is_not_also_a_habit(lh, env):  # noqa: F811
    """「每天晚上十点提醒我吃降压药」：建了提醒，不另记一条习惯，备注里说没另记（找得到是从哪一小句来的，程序自己定；找不到的才问本机模型）。筛提醒的漏了：习惯也不记，请云端问他。同一句里说的别的规矩、说提醒该怎么做的照记。
    说到了提醒、又摘出了习惯，才问那一次；一条提醒都没有的不问。"""
    wrong = []
    for text, col, line in rows("说着提醒：就是"):
        lines, note = remember_note(lh, text, [habit(line)], remember=True, remind=reminder(col), same=[line])
        if lines or "记下了" in note or col.split("@")[0] not in note or f"- 他说的「{line}」就是那条提醒，没另记成习惯（不用特意跟他说）。" not in note:
            wrong.append((text, line, lines, note))
    count = len(lh.local.asked(ORDERS))
    assert count == sum(not standing.where(line, text, True) for text, _, line in rows("说着提醒：就是")) == 1 and not wrong, wrong
    for text, line in rows("说着提醒，模型漏了"):
        lines, note = remember_note(lh, text, [habit(line)], remember=True)
        if lines or f"- 他说的「{line}」像是要到点提醒他，没建成提醒，也没记成习惯。告诉他：要提醒，就把几点、提醒什么再说一遍。" not in note:
            wrong.append((text, line, lines, note))
    assert len(lh.local.asked(ORDERS)) == count
    for text, col, line in rows("说着提醒，又说了"):
        heard = {**habit(line), "rule": {**rules.NONE, **MEANT[line]}} if line in MEANT else habit(line)
        lines, note = remember_note(lh, text, [heard], remember=True, remind=reminder(col))
        kept = lines == [line] or line in MEANT and len(lines) == 1 and means_as_said(lines[0], line, text, col, note)          # 定几点、几条的照他的原话记
        if not kept or f"记下了（你的习惯）：{lines[0]}" not in note or "没另记成习惯" in note:
            wrong.append((text, line, lines, note))
    assert not wrong, "\n".join(map(str, wrong))
    assert len(lh.local.asked(ORDERS)) == count


def test_two_habits_one_of_them_the_reminder(lh, env):  # noqa: F811
    """一句里摘出两条习惯：是提醒的不记，另外的照记，从哪一小句来的程序自己定，不问；模型写得找不到是哪一小句的，才问，一次问完，一条一个编号。关于他的事不问。留底里写着哪一句归哪一步、
    问了几条、几条是。"""
    text = "每天早上八点提醒我量血压，周末别提醒，我血压偏高"
    lines, note = remember_note(lh, text, [habit("每天早上八点量血压"), fact("血压偏高", "健康"), habit("周末别提醒量血压")], remember=True,
                                remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=["每天早上八点量血压"])
    assert sorted(lines) == ["周末别提醒量血压", "血压偏高"] and "「每天早上八点量血压」就是那条提醒，没另记成习惯" in note
    rec = env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert lh.local.asked(ORDERS) == [] and rec["owners"] == {"rule": [], "made": [1], "changed": [], "wait": [], "dropped": [], "when": [], "placed": True}
    assert rec["theirs"] == [{"kind": "chat.habit", "clauses": [1], "why": "made", "kept": []}]
    lines, note = remember_note(lh, text, [habit("BP check at breakfast"), fact("血压偏高", "健康"), habit("no BP alarms at weekends")], remember=True,
                                remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=["BP check at breakfast"])
    assert sorted(lines) == ["no BP alarms at weekends", "血压偏高"] and "「BP check at breakfast」就是那条提醒，没另记成习惯" in note
    (ask,) = lh.local.asked(ORDERS)
    assert ordered(ask) == (["量血压（每天早上八点）"], [("1", "BP check at breakfast"), ("2", "no BP alarms at weekends")]) and text in ask
    rec = env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")
    assert (rec["orders"], *(rec["order"][k] for k in ("prompt", "asked", "same"))) == (1, "order-2", 2, 1) and rec["order"]["took_ms"] >= 0
    assert remember_note(lh, text, [fact("血压偏高", "健康")], remember=True, remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}])[0] == ["血压偏高"]
    assert len(lh.local.asked(ORDERS)) == 1


def test_another_reminder_that_was_not_made(lh, env):  # noqa: F811
    """一句里两条提醒，筛提醒的只建了一条，另一条被摘成了习惯：它不是那一条，也不拿习惯顶上，问他。"""
    lines, note = remember_note(lh, "每天早上八点提醒我量血压，每周三下午四点提醒我接孩子", [habit("每天早上八点量血压"), habit("每周三下午四点提醒接孩子")], remember=True,
                                remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=["每天早上八点量血压"])
    assert lines == [] and "「每周三下午四点提醒接孩子」像是要到点提醒他，没建成提醒" in note and "「每天早上八点量血压」就是那条提醒" in note


@pytest.mark.parametrize("bad", [{}, {"1": REMINDS}, {"1": REMINDS, "2": "别的"}, {"1": REMINDS, "2": RULES, "3": RULES}, {"1": REMINDS, "2": None}, httpx.Response(500, text="broken")])
def test_the_question_about_the_reminder_failed(lh, env, bad):  # noqa: F811
    """认不出是从哪一小句来的两条，问那一次少答一条、答了别的、连不上：算没能检查，一条都不记，不猜。"""
    assert remember_note(lh, "每天早上八点提醒我量血压，周末别提醒", [habit("BP check at breakfast"), habit("no BP alarms at weekends")], remember=True,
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
    turn(lh, uid(), 1, "每天早上八点提醒我量血压，周末别提醒", remember=True, heard=[habit("no BP alarms at weekends")], remind=[{"what": "量血压", "when": None, "repeat": "每天早上八点"}], same=answer, abort=abort)
    assert heads(env) == {} and env.scalar("SELECT payload->>'error' FROM records WHERE kind = 'audit.remember'") == "cancelled"


def test_a_reminder_set_changed_and_cancelled_leaves_no_habit(lh, env):  # noqa: F811
    """提醒 → 改 → 没说清 → 取消，每一轮模型都另摘了一条习惯：习惯文件里什么都不剩。取消的时候又说了别的规矩：那一条记。"""
    c, conv = lh.client(), uid()

    def heard(*lines: str, same: bool = True) -> None:
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [habit(x) for x in lines]}
        lh.local.answers[ORDERS] = {"1": REMINDS if same else RULES}

    def told() -> list[str]:
        return ordered(lh.local.asked(ORDERS)[-1])[0] if lh.local.asked(ORDERS) else []
    heard("每天晚上十点提醒吃降压药")
    remind(lh, c, conv, "每天晚上十点提醒我吃降压药", "吃降压药", "晚上十点", repeat="每天")
    assert told() == [] and kept(env)["owners"]["made"] == [1] and heads(env) == {}                 # 从哪一小句来的找得到：不问
    heard("提醒都定在九点半")
    talk(lh, c, conv, "以后都九点半吧", [{"target": "r1", "action": "retime", "when": "晚上九点半"}])
    assert told() == ["吃降压药（每天 22:00，要不要改正在问他）"]
    heard("提醒都定在晚上九点半")
    talk(lh, c, conv, "吃药那条以后都改到晚上九点半", [{"target": "r1", "action": "retime", "when": "晚上九点半"}])
    assert len(lh.local.asked(ORDERS)) == 1 and kept(env)["owners"]["changed"] == [1] and heads(env) == {}
    heard("周末改成十一点")
    talk(lh, c, conv, "周末改成十一点", [{"target": None, "action": "retime", "when": "十一点", "which": "周末"}])
    assert heads(env) == {} and "记下了" not in noted(env, conv)
    assert len(lh.local.asked(ORDERS)) == 2 and told() == ["吃降压药（每天 21:30，要不要改正在问他）"]                   # 只问了他、没改的一句不归那条提醒：是不是就是它，另问一次
    heard("周末别排事", same=False)
    talk(lh, c, conv, "吃药那条取消吧，以后周末都别给我排事", [{"target": "r1", "action": "cancel"}])
    assert len(lh.local.asked(ORDERS)) == 2 and kept(env)["owners"]["changed"] == [1]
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
        assert note == ("- 你说的「挪到 C4」没说清是谁的，没记（记着的有「车停在 B2」）。说的是谁、是什么（是不是车）？" if item_ else "")
    assert explain(c, conv, 2)["记住"][0] == "看了有没有要记住的事：话里说到了记着的一件事，或者接着上一轮说着的那件说"


def test_when_what_he_says_touches_something_recorded(lh, env):  # noqa: F811
    """上一轮说着的，隔了几轮又说到的，都多摘一次；和记着的不相干的、只是在问的，不摘。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    for text, times in (("今天天气不错", 1), ("今天天气不错", 0), ("车又开走了", 1), ("明天会下雨", 0), ("车停哪了？", 0), ("我的车停在哪", 0), ("停车票多少钱", 0), ("把停在 B2 的开走了", 1)):
        assert goes_on(lh, c, conv, text, []) == times, text                                         # 「今天天气不错」头一次是接着上一轮说的
    assert active(heads(env)) == ["车停在 B2"]


def test_not_so_yet(lh, env):  # noqa: F811
    """还没挪、打算挪的，模型都摘成了「车停在 C4」：说没说换掉哪一条，记着的都不动，也不另记，说一声，不问他（有条件的照他那一整句记，tests/test_secretary_orders_kept.py）。又说了一遍原来那句的，不问模型。"""
    c, wrong = lh.client(), []
    say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = verdict("写过头了")
    for replaces in ("f1", None):
        for text in ("车打算挪到 C4", "车还没挪到 C4", "车可能要挪到 C4"):
            goes_on(lh, c, conv := uid(), text, [fact("车停在 C4", "其他", replaces=replaces)])
            if active(heads(env)) != ["车停在 B2"] or not noted(env, conv).endswith("- 记着的还是「车停在 B2」，没改：他没说得这么定。真变了他说一声就改。") or kept(env)["open"]:
                wrong.append((text, replaces, active(heads(env)), noted(env, conv)))
    assert not wrong, "\n".join(map(str, wrong))
    n = len(lh.local.asked(SWAP))
    goes_on(lh, c, conv, "车还停在 B2，没挪", [fact("车停在 B2", "其他", same="f1")])
    assert active(heads(env)) == ["车停在 B2"] and "以前就记着（关于你）：车停在 B2" in noted(env, conv) and len(lh.local.asked(SWAP)) == n
    lh.local.answers[SWAP] = verdict()
    goes_on(lh, c, conv, "不停 B2 了，别人的车停那儿，我的车挪到 C4 了，你别忘了", [fact("车停在 C4", "其他", replaces="f1")])
    assert active(heads(env)) == ["车停在 C4"]


@pytest.mark.parametrize("how", ["没答完", "没读成"])
def test_going_on_and_sent_again(lh, env, cloud_down, how):  # noqa: F811
    """「挪到 C4 了」那一轮没答完，或者本机模型出了错、说没能检查，他原话又发一遍：「上一轮」是说车停在 B2 的那一轮，照样换掉。答上一轮问他的那一句，也一样。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])

    def twice(text: str, heard: list[dict]) -> None:
        lh.local.answers[REMEMBER] = httpx.Response(500, text="broken")
        cloud_down(how == "没答完")
        lh.cloud.answers += [["好的。"]] * (how == "没读成")
        follow(c.send(conv, uid(), text))
        cloud_down(False)
        goes_on(lh, c, conv, text, heard)
    twice("挪到 C4 了", [fact("挪到 C4", "其他", replaces="f1")])
    assert active(heads(env)) == ["车挪到 C4"], noted(env, conv)
    lh.local.answers[JOTS], lh.local.answers[SAID] = points_at("快递单号"), as_kinds({"快递单号": NAMES})
    goes_on(lh, c, conv, "记一下快递单号", [])
    lh.local.answers[JOTS] = points_at("快递单号 SF1234567")
    twice("SF1234567", [])
    assert active(heads(env)) == ["车挪到 C4", "快递单号 SF1234567"], noted(env, conv)


def test_replacing_a_habit_is_not_asked_about(lh, env):  # noqa: F811
    """话里说到了记着的一件事才摘的，摘出来的是换掉一条习惯：「要、别」就是吩咐，不问是不是现在就这样了，照平常换掉。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    say(lh, c, "邮件都用英文回", [habit("邮件都用英文回")], conv)
    goes_on(lh, c, conv, "车停在 B2 的事，邮件要用中文回", [{**habit("邮件都用中文回"), "replaces": "h1"}])
    assert active(heads(env)) == ["车停在 B2", "邮件都用中文回"], noted(env, conv)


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
        assert active(heads(env)) == want and (kept is not None or "「对虾也过敏」没说清是谁的，没记（记着的有「佟芷兮对花生过敏」）。说的是谁、是什么（是不是佟芷兮）？" in noted(env, conv)), text
    conv, _ = say(lh, c, "车停在 B2，自行车放在 A1", [fact("车停在 B2", "其他"), fact("自行车放在 A1", "其他")])
    goes_on(lh, c, conv, "挪到 C4 了", [fact("挪到 C4", "其他")])
    assert "「挪到 C4」没说清是谁的，没记（记着的有「车停在 B2」、「自行车放在 A1」）。说的是谁、是什么（是不是车、自行车）？" in noted(env, conv) and len(active(heads(env))) == len(want) + 2


def test_a_mention_nobody_could_read_changes_nothing(lh, env):  # noqa: F811
    """说到了记着的一件事，摘的那一步出错了：什么都没改，说没能检查。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.remember, lh.local.answers[REMEMBER] = False, httpx.Response(500, text="broken")
    ask(lh, c, "车挪到 C4 了", conv)
    assert active(heads(env)) == ["车停在 B2"] and noted(env, conv) == NOT_CHECKED


# ───────────── 前面说的（remember.said_before、_lost）─────────────

def seen_before(prompt: str) -> list[str]:
    """摘的提示词里，他前面几次说的。"""
    return prompt.split("（只用来弄清这次说的是谁、是什么；前面的不用再记）：\n<<<\n", 1)[1].split("\n>>>", 1)[0].split("\n") if "他前面几次说的" in prompt else []


def after(lh, c, said: list[str], text: str, items: list[dict], conv: str | None = None) -> tuple[str, str]:  # noqa: F811
    """先说几句（said，什么都没摘出来），再说 text（定查什么判断要记，摘出 items）。返回（对话，备注）。"""
    conv = conv or uid()
    for x in said:
        goes_on(lh, c, conv, x, [])
    say(lh, c, text, items, conv)
    return conv, noted(lh.env, conv)


def test_nothing_before_and_the_prompt_is_as_it_was():
    """前面没说过话的，提示词里没有那两截；说过的，一次一行，在「已经记着的」前面。他写的花括号照原样。"""
    now, known = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc), [{"id": "f1", "line": "住在{利兹}"}]
    bare, more = remember.prompt(now, "生日是 {5} 月 3 号", known), remember.prompt(now, "生日是 {5} 月 3 号", known, ["我妹妹{在}上学", "今天好冷"])
    assert "前面" not in bare and "\n\n\n" not in bare and seen_before(more) == ["我妹妹{在}上学", "今天好冷"]
    assert more.replace(remember.LAST.format(last="我妹妹{在}上学\n今天好冷"), "").replace(remember.WHOSE, "") == bare
    assert ">>>\n他前面几次说的" in more and ">>>\n已经记着的" in more and "拿不准就不记。\n这次的话没说是谁" in more


@pytest.mark.parametrize("said,text,heard,where", [
    (["我儿子明年上小学"], "对鸡蛋过敏", fact("儿子对鸡蛋过敏", "健康"), {1, 2}),
    (["帮我妈填个申请表"], "护照号是 E1234567", fact("妈妈的护照号是 E1234567", "证件"), {1, 2}),
    (["帮我妈填个申请表"], "护照号是 E1234567", fact("母亲的护照号是 E1234567", "证件"), {1, 2}),                  # 换了个称呼，也出自说到她的那一轮
    (["我老板姓尤"], "手机号 07700 900321", fact("老板手机号 07700 900321", "其他"), {1, 2}),
    (["公司换了 WiFi"], "密码是 desk99", fact("公司 WiFi 密码是 desk99", "其他"), {1, 2}),
    (["我爸血型是 AB"], "我是 O", fact("血型是 O", "健康"), {1, 2}),                                              # 换成说自己了；「血型」是前面说的
    (["今天好冷", "张三要来住两天", "我去车站接"], "对羽绒过敏", fact("张三对羽绒过敏", "健康", ("张三", "人物")), {2, 4}),
    (["我妹妹在利兹上学"], "我对羽绒过敏", fact("对羽绒过敏", "健康"), {2}),                                      # 他说了「我」：就是他自己
    (["今天好冷"], "对羽绒过敏", fact("对羽绒过敏", "健康"), {2}),                                                # 前面没说到过别人
    (["我妹妹在利兹上学"], "WiFi 密码是 desk99", fact("WiFi 密码是 desk99", "其他"), {2}),                        # 说的是一样东西
])
def test_whose_it_is_comes_from_what_he_said_before(lh, env, said, text, heard, where):  # noqa: F811
    """他这一句没说是谁的，摘的时候看得见他前面说的；写全了的照记，那几个字出自哪一轮，哪一轮也算出处。"""
    conv, note = after(lh, lh.client(), said, text, [heard])
    assert seen_before(lh.local.asked(REMEMBER)[-1]) == said[-3:]
    assert active(heads(env)) == [heard["line"]], note
    assert consent.told_in(heads(env)["f1"]) == {(conv, n) for n in where}


@pytest.mark.parametrize("said,text,line,note", [
    (["张三要来住两天", "我去车站接"], "对羽绒过敏", "对羽绒过敏", "是谁的"),                                    # 认得的人名：词典里的
    (["我妹妹在利兹上学"], "5 月 3 号生日", "5 月 3 日生日", "是谁的"),
    (["她要来住两天"], "对羽绒过敏", "对羽绒过敏", "是谁的"),
    (["我老板姓尤", "今天好冷", "明天开会"], "手机号 07700 900321", "手机号 07700 900321", "是谁的"),
    ([], "她住 5B", "她住 5B", "「她」是谁"),
    (["今天好冷"], "那个人对虾过敏", "那个人对虾过敏", "「那个人」是谁"),
    (["今天好冷"], "her birthday is May 3", "her birthday is May 3", "「her」是谁"),
    (["张三要来住两天"], "她搬到利兹了", "住在利兹", "「她」是谁"),                                             # 写出来的把「她」丢了：照他的原话
])
@pytest.mark.parametrize("answer,then,want", [("张三", "张三{}", "张三{}"), ("是我", "{}", "{}"), ("忘了", "{}", None), ("不用了", None, None)])
def test_whose_it_is_cannot_be_told(lh, env, said, text, line, note, answer, then, want):  # noqa: F811
    """看不出说的是谁：不当成他自己的，不记，问他；他答了是谁，照接起来的话记，两轮都算出处；还是没说清的说一声，不再问。"""
    c, bare = lh.client(), remember.SOMEONE.sub("", line).lstrip("'s ")
    conv, told = after(lh, c, said, text, [fact(line, "其他")])
    line = text if line == "住在利兹" else line
    assert heads(env) == {} and told == f"- 你说的「{line}」没说清{note}，没记。请你说一下。"
    items = [fact(then.format(bare if answer != "忘了" else line), "其他", *([("张三", "人物")] if answer == "张三" else []))] if then else []
    ran = goes_on(lh, c, conv, answer, items)
    assert ran == (0 if answer == "不用了" else 1) and active(heads(env)) == ([want.format(bare)] if want else []), noted(env, conv)
    if ran:
        assert f"{line}\n（助手问他：说的是谁，他接着说）\n{answer}" in lh.local.asked(REMEMBER)[-1]
        assert text != line or seen_before(lh.local.asked(REMEMBER)[-1]) == said[-3:]          # 问他的那几个字已经接在前面，不再放一遍
    if want:
        assert {(conv, len(said) + 1), (conv, len(said) + 2)} <= consent.told_in(heads(env)["f1"])
    if answer == "忘了":
        assert "没记。问过他一次了，不用再问。" in noted(env, conv) and kept(env)["open"] == []


@pytest.mark.parametrize("answer", ["忘了", "我姐姐", "谁知道呢", "对"])
def test_still_not_told_whose_it_is(lh, env, answer):  # noqa: F811
    """问了是谁，他答的那一句模型又写丢了：说到别人的那一次已经在三次以外了，也不当成他自己的。「我姐姐」里的「我」不是他自己。"""
    c = lh.client()
    conv, note = after(lh, c, ["张三要来住两天", "今天好冷", "明天开会"], "对羽绒过敏，今天真累", [fact("对羽绒过敏", "健康")])
    assert "「对羽绒过敏」没说清是谁的" in note
    goes_on(lh, c, conv, answer, [fact("对羽绒过敏", "健康")])
    assert seen_before(lh.local.asked(REMEMBER)[-1]) == ["今天好冷", "明天开会", "今天真累"]
    assert heads(env) == {} and "没说清是谁的，没记。问过他一次了，不用再问。" in noted(env, conv)


@pytest.mark.parametrize("heard,want", [("苏念安住 5B", "苏念安住 5B"), (None, None)])
def test_he_says_to_note_where_she_lives(lh, env, heard, want):  # noqa: F811
    """「苏念安搬家了」→「记一下她住 5B」：摘的那一步写全了的，照它的记一条，不再照原话记一条「她住 5B」；没摘出来的，问他「她」是谁。"""
    c, conv = lh.client(), uid()
    goes_on(lh, c, conv, "苏念安搬家了", [])
    lh.local.answers[JOTS] = points_at("她住 5B")
    say(lh, c, "记一下她住 5B", [fact(heard, "其他", ("苏念安", "人物"))] if heard else [], conv)
    assert active(heads(env)) == ([want] if want else [])
    assert noted(env, conv) == (f"- 记下了（关于你）：{want}。" if want else "- 你让记一下的「她住 5B」没说清「她」是谁，没记。请你说一下。")


@pytest.mark.parametrize("line,to,want", [("妈妈住在利兹", "f1", ["住在布里斯托", "妈妈住在利兹"]), ("住在利兹", "f1", ["住在布里斯托", "妈妈搬到利兹了"]),
                                          ("住在利兹", "f2", None), ("她住在利兹", "f2", None), ("住在利兹", None, None)])
def test_she_moved_and_he_did_not(lh, env, line, to, want):  # noqa: F811
    """记着妈妈住约克、他自己住布里斯托，「我去看了趟我妈」→「她搬到利兹了」：换掉的是妈妈的那一条；模型说换掉他自己的那一条、没说换哪一条的，两条都不动，问他。"""
    c, conv = lh.client(), uid()
    say(lh, c, "我妈住在约克，我住在布里斯托", [fact("妈妈住在约克", "家人"), fact("住在布里斯托", "住址")])
    _, note = after(lh, c, ["我去看了趟我妈"], "她搬到利兹了", [fact(line, "其他", replaces=to)], conv)
    assert active(heads(env)) == (want or ["妈妈住在约克", "住在布里斯托"]), note
    assert want or "没记。请你说一下" in note or "没另记。请你说一下" in note or "也没另记。请你说一下" in note


def test_what_he_said_before_is_not_recorded_again(lh, env):  # noqa: F811
    """本机模型把前面说的又列了一遍（没记下的、记下以后去掉了的）：不要。前面说过、这一句又说到的，照平常走；「我也是」说的就是前面那件，照记。"""
    c = lh.client()
    for said, text, items, want, copied in (
            ("我儿子对鸡蛋过敏", "在读小学", ["儿子对鸡蛋过敏", "儿子在读小学"], ["儿子在读小学"], 1),
            ("我爸血型是 AB", "我是 O", ["爸爸血型是 AB", "血型是 O"], ["血型是 O"], 1),
            ("我的车停在 B2", "车挪到 C4 了", ["车停在 C4"], ["车停在 C4"], 0),
            ("我妹妹对花生过敏", "我也是", ["对花生过敏"], ["对花生过敏"], 0)):
        forget(lh)
        after(lh, c, [said], text, [fact(x, "其他") for x in items])
        assert active(heads(env)) == want and kept(env)["copied"] == copied, text


def test_which_of_his_words_are_shown(lh, env, cloud_down):  # noqa: F811
    """最近三次，从早到晚，一次一行，太长的截掉；贴进来的、只有引用的不算一次；没答完又发了一遍的那几轮不算；回答里的字一个都不给。"""
    c, conv = lh.client(), uid()
    ask(lh, c, "头一句", conv, "回答里的字")
    ask(lh, c, "第二句\n第二行\n```\n贴进来的\n```", conv, "回答里的字")
    ask(lh, c, "> 引用别人的", conv, "回答里的字")
    ask(lh, c, "第三句" + "长" * 400, conv, "回答里的字")
    ask(lh, c, "第四句", conv, "回答里的字")
    cloud_down(True)
    follow(c.send(conv, uid(), "我对虾过敏"))
    cloud_down(False)
    say(lh, c, "我对虾过敏", [], conv)
    assert seen_before(lh.local.asked(REMEMBER)[-1]) == ["第二句 第二行", ("第三句" + "长" * 400)[:300], "第四句"]
    assert "回答里的字" not in lh.local.asked(REMEMBER)[-1]


def test_kept_here_because_of_what_he_said_before(lh, env):  # noqa: F811
    """「我儿子明年上小学，天知地知」→「对鸡蛋过敏」：写上了「儿子」的那一条，出自说过别往外说的那一轮，也不往外说。"""
    lh.local.answers[HUSH] = quiet("天知地知")
    conv, _ = after(lh, lh.client(), ["我儿子明年上小学，天知地知"], "对鸡蛋过敏", [fact("儿子对鸡蛋过敏", "健康")])
    with env.pool.connection() as conn:
        (e,) = memory.active(conn)
        assert consent.told_in(e) == {(conv, 1), (conv, 2)} and consent.held(conn, {0: {(conv, 1)}, 1: consent.told_in(e)}) == {0, 1}


def test_erased_with_what_he_said_before(lh, env):  # noqa: F811
    """从说到儿子的那一轮起删：接着说的「对鸡蛋过敏」记下的那一条里有「儿子」，跟着删；再早的那一轮还在。"""
    c, conv = lh.client(), uid()
    ask(lh, c, "今天天气不错", conv)
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    after(lh, c, ["我儿子明年上小学"], "对鸡蛋过敏", [fact("儿子对鸡蛋过敏", "健康")], conv)
    t = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(minutes=1), source="iphone:notes", turns=True), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert heads(env) == {}
    with env.pool.connection() as conn:
        assert [n for n in (1, 2, 3) if ledger.question(conn, conv, n)] == [1]


def test_whose_a_line_is():
    """一句说的是谁：写了的、说的是一样东西的，看得出；只有「她」这样的字的、谁都没写的，看不出。"""
    names = {"佟芷兮", "Al", "Grace Ng"}
    wrong = []
    for line, own, want in (
            ("对羽绒过敏", "对羽绒过敏", "没写"), ("手机号 07700 900321", "手机号 07700 900321", "没写"), ("5 月 3 日生日", "5 月 3 号生日", "没写"), ("住在利兹", "住利兹", "没写"),
            ("对 salmon 过敏", "对 salmon 过敏", "没写"), ("对虾过敏", "佟芷兮来吃饭，对虾过敏", "没写"),
            ("她住 5B", "她住 5B", "她"), ("那个人对虾过敏", "那个人对虾过敏", "她"), ("那人住 5B", "那人住 5B", "她"), ("对方的电话是 020", "对方电话是 020", "她"), ("昨天她搬家了", "昨天她搬家了", "她"),
            ("they live in Leeds", "they live in Leeds", "她"), ("有人说她住 5B", "有人说她住 5B", "她"), ("住在利兹", "她搬到利兹了", "她"), ("手机号是 077", "她的手机号是 077", "她"),
            ("对虾过敏", "我姐住 5B，她对虾过敏", "她"), ("对虾过敏", "我在外面，她对虾过敏", "没写"), ("对虾过敏", "我姐姐说的，她对虾过敏", "她"),
            ("佟芷兮住 5B", "她住 5B", ""), ("佟芷兮说她住 5B", "佟芷兮说她住 5B", ""), ("妈妈住在利兹", "她搬到利兹了", ""), ("我妈说她住 5B", "我妈说她住 5B", ""), ("小王生日 5 月 3 日", "5 月 3 号生日", ""),
            ("Al is allergic to nuts", "allergic to nuts", ""), ("grace ng lives in Leeds", "she lives in Leeds", ""), ("my mum lives in York", "she lives in York", ""),
            ("公司 WiFi 密码 desk99", "密码是 desk99", ""), ("车停在 B2", "他说车停在 B2", ""), ("密码是 desk99", "密码是 desk99", ""), ("其他钥匙在鞋柜", "其他钥匙在鞋柜", ""), ("吉他放在阁楼", "吉他放阁楼", ""),
            ("血型是 O", "我是 O", ""),
            ("钥匙在他那儿", "钥匙在他那儿", ""), ("物业不给他们的电话", "物业不给他们的电话", ""), ("物业的电话他们不给", "物业的电话他们不给", "")):
        if (got := owner(line, remember.subject(line, None), own, names)) != want:
            wrong.append((line, own, want, got))
    assert not wrong, "\n".join(map(str, wrong))


def test_copied_or_said_again():
    """摘出的一条是从前面抄来的，还是这一句也说到了；里面有没有前面说过、这一句没说的字。"""
    wrong = []
    for line, said, before_, is_copy, lent_ in (
            ("爸爸血型是 AB", "我是 O", "我爸血型是 AB", True, True), ("妹妹在利兹上学", "5 月 3 号生日", "我妹妹在利兹上学", True, True), ("老板姓尤", "手机号 07700 900321", "我老板姓尤", True, True),
            ("WiFi 密码是 desk99", "今天好冷", "WiFi 密码是 desk99", True, True), ("车停在 B2", "明天开会", "我的车停在 B2 了", True, True), ("likes tea", "born in May", "my wife likes tea", True, True),
            ("血型是 O", "我是 O", "我爸血型是 AB", False, True), ("儿子对鸡蛋过敏", "对鸡蛋过敏", "我儿子明年上小学", False, True), ("妹妹 5 月 3 日生日", "5 月 3 号生日", "我妹妹在利兹上学", False, True),
            ("老板手机号 07700 900321", "手机号 07700 900321", "我老板姓尤", False, True), ("车停在 C4", "挪到 C4 了", "我的车停在 B2", False, True), ("车停在 B2", "车还停在 B2", "我的车停在 B2", False, False),
            ("老板姓尤", "姓尤", "我老板来了", False, True), ("对花生过敏", "我也是", "我妹妹对花生过敏", False, True), ("对花生过敏", "me too", "我妹妹对花生过敏", False, True), ("妹妹养猫", "养猫", "我妹妹来了", False, True),
            ("职业是老师", "我换工作了，现在教书", "我妹妹在利兹上学", False, False), ("对虾过敏", "我对虾过敏", "今天好冷", False, False), ("住在利兹", "搬到利兹了", "今天好冷", False, False),
            ("30 岁", "我刚满三十", "今天好冷", False, False), ("妹妹也养猫", "也养了一只", "我妹妹来了，她家有猫", False, True), ("妹妹养猫", "养了一只", "我妹妹来了，她家有猫", False, True)):
        if (got := (copied(line, said, [before_]), borrowed(line, said, before_))) != (is_copy, lent_):
            wrong.append((line, said, before_, (is_copy, lent_), got))
    assert not wrong, "\n".join(map(str, wrong))
    assert not copied("车停在 B2", "明天开会", [])                                       # 前面什么都没说：不是抄的


# ───────────── 换掉记着的一条以前，单独问一次 ─────────────

def verdict(same: str = "是", one: str = "是", old: str = "不对了") -> dict:
    """换掉以前问的，本机模型的回答。"""
    return {"same": same, "one": one, "old": old}


def person(line: str, *names: str) -> dict:
    return {"kind": "chat.fact", "line": line, "values": [{"value": n, "type": "人物", "who": None} for n in names]}


@pytest.mark.parametrize("a,b,want", [
    ("爸爸的手机是 077", "手机是 066", True), ("公司 WiFi 密码是 x1", "WiFi 密码是 y2", True), ("眼镜店约在周五", "牙医约在周三", True), ("妈妈对花粉过敏", "对花生过敏", True),
    ("老婆的生日是 8 月 2 日", "生日是 3 月 9 日", True), ("自行车停在 A1", "车停在 B2", True), ("楼下那家的房东电话是 1", "房东的电话是 2", True), ("我妈的车停在 B2", "车停在 C4", True),
    ("老徐的女儿叫糖糖", "老徐叫徐建国", True), ("表姐住在利兹", "姐姐住在布里斯托", True), ("老徐搬到河边街了", "住在港口路", True), ("my phone number is 077", "my mum's phone number is 066", True),
    ("备用钥匙在姐姐那儿", "备用钥匙在抽屉里", False), ("妈妈对花生过敏", "对花生过敏", False), ("妈妈生日是 3 月 9 日", "生日是 3 月 9 日", False), ("住在利兹", "住在布里斯托", False),
    ("我的车停在 C4", "车停在 B2", False), ("车还没挪到 C4", "车停在 B2", False), ("车可能要挪到 C4", "车停在 B2", False), ("自行车还没挪到 C4", "车停在 B2", True), ("在国贸上班", "公司在望京", False), ("现在的老板是李总", "老板叫王总", False), ("房东换成老周了", "房东是老李", False),
    ("我姐对虾过敏", "姐姐对花生过敏", False), ("母亲的电话是 1", "妈妈的电话是 2", False), ("新手机号是 077", "手机号是 066", False),
    ("my sister is allergic to shrimp", "my sister is allergic to peanuts", False),
    # 没有动词的：打头到值为止
    ("妈妈的护照号 E9034", "护照号 E5521", True), ("老婆的鞋码 38", "鞋码 43", True), ("女儿的血型 A", "血型 O", True), ("仓库每月 1020 镑", "房租每月 950 镑", True),
    ("储物柜密码 4417", "门禁密码 2580", True), ("公司 WiFi 密码 desk99", "WiFi 密码 lime2020", True), ("老徐的邮箱 xu@a.com", "邮箱 li@b.com", True), ("停车证 8812", "停车位 C4", True),
    ("用户名 lemon", "WiFi 密码 lime2020", True), ("邮箱 li@b.com", "手机号 07700 900111", True), ("mum's passport number E9034", "passport number E5521", True),
    ("护照号 E9034", "护照号 E5521", False), ("新护照号 E9034", "护照号 E5521", False), ("护照是 E9034", "护照号 E5521", False), ("WiFi 密码 lemon2027", "WiFi 密码是 lime2020", False),
    ("房租每月 1000 镑", "房租每月 950 镑", False), ("房租 1000 镑", "每月房租 950 镑", False), ("妈妈的手机号 07700 900222", "妈妈的手机 07700 900111", False), ("鞋码 43", "鞋码 42", False),
    ("手机 07700 900222", "手机号码 07700 900111", False), ("电话 07700 900222", "手机号是 07700 900111", False), ("电话 07700 900222", "手机 07700 900111", False), ("血型 AB", "血型 O", False),
    ("周二 9 点瑜伽课", "周四晚上 7 点瑜伽课", False), ("换了新号码 07700 900222", "手机号 07700 900111", False),
    ("健身卡明年 3 月到期", "健身卡 3 月到期", False), ("租约到后年 6 月", "租约到明年 6 月", False), ("护照明年到期", "护照 2030 年到期", False), ("合同签到明年 3 月", "合同签到年底", False),
    ("租约到下个月 5 号", "租约是 6 月到期", False), ("会员三月底到期", "会员下周 2 号到期", False), ("健身卡明年 3 月到期", "租约明年 6 月到期", True), ("lives at 12 Oak Road", "moved to 5 Elm Road", False),
    ("does not eat meat", "eats meat twice a week", False), ("shoe size 42", "door code 2580", True), ("shoe size 42", "shoe size 41", False), ("停车位 D1", "停车位 C4", False)])
def test_whose_and_what_two_lines_are_about(a, b, want):
    """两句打头说的是谁、是什么对不上的，不是同一样；只有是谁不同、后面全一样的，是在改是谁的。"""
    assert remember.apart(person(a), person(b)) == remember.apart(person(b), person(a)) == want


@pytest.mark.parametrize("line,values,want", [
    ("招行卡号 6222 1111", [("招行", "机构"), ("6222 1111", "银行卡")], "招行卡号"), ("老徐的招行卡号 6222 1111", [("老徐", "人物"), ("招行", "机构"), ("6222 1111", "银行卡")], "老徐的招行卡号"),
    ("开户行 招行", [("招行", "机构")], "开户行"), ("护照号 E5521，2030 年到期", None, "护照号"), ("鞋码 43", [], "鞋码"), ("血型 O", [], "血型"), ("护照号没变", [], ""), ("住在 5B", [], ""), ("5B", [], ""), ("不吃辣", [], "")])
def test_where_the_value_starts(line, values, want):
    """没有动词的一句，打头那一截到值为止：带数字的值先算，打头的「招行」是说哪张卡的。"""
    assert remember._name(line, values and [{"value": v, "type": t} for v, t in values]) == want


def test_two_names_for_one_person():
    assert not remember.apart({**person("佟芷兮对虾过敏"), "values": None}, person("佟芷兮对花生过敏", "佟芷兮"))
    assert not remember.apart(person("芷兮对虾过敏", "芷兮"), person("佟芷兮对花生过敏", "佟芷兮"))
    assert remember.apart(person("苏念安对虾过敏", "苏念安"), person("佟芷兮对花生过敏", "佟芷兮"))
    assert not remember.apart(person("苏念安对花生过敏"), person("佟芷兮对花生过敏", "佟芷兮"))                  # 不认得的名字，后面一字不差：是在改是谁的
    assert remember.apart(person("苏念安对虾过敏"), person("佟芷兮对花生过敏", "佟芷兮"))


@pytest.mark.parametrize("bad", [{}, {"same": "是", "one": "是"}, verdict("对"), verdict(one="写过头了"), verdict(old="是"), {**verdict(), "why": "x"}])
def test_a_verdict_that_does_not_fit(bad):
    with pytest.raises(BadAnswer):
        remember.check_swap(bad)


@pytest.mark.parametrize("answer,want,note", [
    (verdict(), ["车停在 C4"], "换掉了以前记的「车停在 B2」。"),
    (verdict(one="不是"), ["车停在 B2", "车停在 C4"], "记下了（关于你）：车停在 C4。以前记着的「车停在 B2」也还留着，他要去掉说一声就行。"),
    (verdict(old="还对"), ["车停在 B2", "车停在 C4"], "记下了（关于你）：车停在 C4。"),
    (verdict("写过头了"), ["车停在 B2"], "- 记着的还是「车停在 B2」，没改：他没说得这么定。真变了他说一声就改。"),
    (verdict("不是"), ["车停在 B2"], "- 你说的「车停在 C4」没记，记着的「车停在 B2」没动：没看准你是不是要改。要把记着的「车停在 B2」改成「车停在 C4」吗？")])
@pytest.mark.parametrize("how", ["replaces", "same"])
def test_a_replacement_is_asked_about_first(lh, env, answer, want, note, how):  # noqa: F811
    """要换掉记着的一条，不管为什么摘的，换以前都单独问一次；三样都对得上才换。留底里写答了什么，不抄原文。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = answer
    say(lh, c, "车停 C4 那边", [fact("车停在 C4", "其他", **{how: "f1"})], conv)
    assert active(heads(env)) == want and noted(env, conv).endswith(note), noted(env, conv)
    (asked_,), rec = lh.local.asked(SWAP), kept(env)
    assert "<<<\n我的车停在 B2\n车停 C4 那边\n>>>" in asked_ and "<<<\n车停在 C4\n>>>" in asked_ and "<<<\n车停在 B2\n>>>" in asked_
    assert [{k: x[k] for k in ("of", "same", "one", "old")} for x in rec["swaps"]] == [{"of": "f1", **answer}] and "B2" not in str(rec["swaps"])
    assert [x["lack"] for x in rec["open"]] == ([remember.INSTEAD] if answer["same"] == "不是" else [])
    if "也还留着" in note or answer["same"] != "是":                    # 备注里引着的那一条，按编号删得到
        assert rec["quoted"] == ["f1"]


@pytest.mark.parametrize("how", ["replaces", "none"])
def test_something_else_that_is_not_so_yet(lh, env, how):  # noqa: F811
    """说的是另外一件事，还没定：不记，说的是这一句没记，不提旧的那条，留底里也不带它；旧的不动。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = verdict("写过头了", one="不是")
    say(lh, c, "车位想在 C4 再租一个", [fact("车停在 C4", "其他", **({"replaces": "f1"} if how == "replaces" else {}))], conv)
    assert active(heads(env)) == ["车停在 B2"] and lh.local.asked(SWAP) and not kept(env)["quoted"] and not kept(env)["open"]
    assert noted(env, conv).endswith("- 「车停在 C4」没记：他没说得这么定。是这样的话他说一声就记。") and "B2" not in noted(env, conv)


@pytest.mark.parametrize("how", ["这一次", "看不出"])
@pytest.mark.parametrize("answer,want", [("对", "车停在 C4"), ("不用了", "车停在 B2"), ("往后都停 C4 了", "车停在 C4")])
def test_only_this_once(lh, env, how, answer, want):  # noqa: F811
    """三样都说该换的，再问一次是不是从此就变了：只这一次的、看不出的，旧的不动，新的不记，问他要不要改成这一句；他答应了直接换，两问都不再问。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[LASTING] = {"how": how}
    say(lh, c, "车停 C4 了", [fact("车停在 C4", "其他", replaces="f1")], conv)
    (asked_,), rec = lh.local.asked(LASTING), kept(env)
    assert active(heads(env)) == ["车停在 B2"] and noted(env, conv).endswith("要把记着的「车停在 B2」改成「车停在 C4」吗？"), noted(env, conv)
    assert "<<<\n车停在 B2\n>>>" in asked_ and "<<<\n我的车停在 B2\n车停 C4 了\n>>>" in asked_
    assert rec["swaps"][0]["lasting"]["how"] == how and rec["open"][0]["lack"] == remember.INSTEAD and rec["quoted"] == ["f1"]
    lh.local.answers[LASTING] = {"how": "变了"}
    goes_on(lh, c, conv, answer, [fact("车停在 C4", "其他", replaces="f1")] if len(answer) > 3 else [])
    assert active(heads(env)) == [want] and len(lh.local.asked(LASTING)) == 1 + (len(answer) > 3), noted(env, conv)


@pytest.mark.parametrize("answer", [verdict(one="不是"), verdict(old="还对"), verdict("写过头了"), verdict("不是")])
def test_once_or_for_good_is_asked_only_when_it_would_be_replaced(lh, env, answer):  # noqa: F811
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = answer
    say(lh, c, "车停 C4 那边", [fact("车停在 C4", "其他", replaces="f1")], conv)
    assert not lh.local.asked(LASTING) and "lasting" not in kept(env)["swaps"][0]


def test_once_or_for_good_could_not_be_read(lh, env):  # noqa: F811
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[LASTING] = {"how": "换"}
    say(lh, c, "车停 C4 了", [fact("车停在 C4", "其他", replaces="f1")], conv)
    assert active(heads(env)) == ["车停在 B2"] and NOT_CHECKED in noted(env, conv) and kept(env)["error"]


def test_not_so_yet_and_then_it_is(lh, env):  # noqa: F811
    """「打算挪」没改，也没问他；下一句「挪过去了」，前面那句还看得到：换掉。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = verdict("写过头了")
    goes_on(lh, c, conv, "车打算挪到 C4", [fact("车停在 C4", "其他", replaces="f1")])
    lh.local.answers[SWAP] = verdict()
    assert goes_on(lh, c, conv, "挪过去了", [fact("车停在 C4", "其他", replaces="f1")]) == 1
    assert "车打算挪到 C4\n挪过去了\n>>>" in lh.local.asked(SWAP)[-1] and active(heads(env)) == ["车停在 C4"]


@pytest.mark.parametrize("first,text,heard", [
    ("佟芷兮对花生过敏", "另外我妈对芒果也过敏", fact("妈妈对芒果过敏", "健康", replaces="f1")), ("我住在港口路", "老徐搬到河边街了", fact("老徐住在河边街", "住处和地址", replaces="f1")),
    ("牙医约在周三", "眼镜店约在周五", fact("眼镜店约在周五", "其他", same="f1")), ("手机号是 07700 900111", "我妈的手机号是 07700 900222", fact("妈妈的手机号是 07700 900222", "其他", replaces="f1"))])
def test_someone_else_or_something_else_is_another_line(lh, env, first, text, heard):  # noqa: F811
    """说的是别的人、别的东西，模型写了换掉：不问它，就是另外一条，旧的不动。"""
    c = lh.client()
    conv, _ = say(lh, c, first, [fact(first.removeprefix("我"), "其他", *((("佟芷兮", "人物"),) if "佟芷兮" in first else ()))])
    say(lh, c, text, [heard], conv)
    assert [undated(x) for x in active(heads(env))] == [first.removeprefix("我"), heard["line"]] and not lh.local.asked(SWAP), noted(env, conv)


def test_someone_elses_number_does_not_replace_his(lh, env):  # noqa: F811
    """记着他自己的护照号，他说了妈妈的，两句都没有动词，模型写了换掉、问它也都说该换：不问，妈妈的另记一条，他自己的不动。"""
    c = lh.client()
    conv, _ = say(lh, c, "记住，护照号 E5521", [fact("护照号 E5521", "其他", ("E5521", "证件"))])
    say(lh, c, "我妈的护照是 E9034", [fact("妈妈的护照号 E9034", "其他", ("E9034", "证件"), replaces="f1")], conv)
    assert active(heads(env)) == ["护照号 E5521", "妈妈的护照号 E9034"] and not lh.local.asked(SWAP), noted(env, conv)


def test_someone_else_said_while_one_is_wrong(lh, env):  # noqa: F811
    """「佟芷兮过敏那条不对」没说对的是什么，隔了一轮、同一轮说起妈妈的过敏：佟芷兮那条不换，妈妈的另记一条。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对，是虾", [{"target": "f1", "action": "undo"}])
    assert kept(env)["open"][0]["lack"] == remember.HOW
    say(lh, c, "我妈对花粉过敏", [fact("妈妈对花粉过敏", "健康")], conv)
    assert active(heads(env)) == ["佟芷兮对花生过敏", "妈妈对花粉过敏"] and not lh.local.asked(SWAP)


def test_the_line_he_says_is_wrong_is_replaced(lh, env):  # noqa: F811
    """他明说那一条不对的：新的一句是他说的就换，不看模型说是不是同一样、旧的还对不对；不是他说的，不换，照旧问他该怎么写。
    换的那一次问一声是后来变了还是一开始就记错了。"""
    for answer, want in ((verdict(one="不是", old="还对"), "佟芷兮对虾过敏"), (verdict("写过头了"), "佟芷兮对花生过敏"), (verdict("不是"), "佟芷兮对花生过敏")):
        c = lh.client()
        conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
        mid = next(k for k, e in heads(env).items() if e["status"] == "active")
        lh.local.answers[REMEMBER], lh.local.answers[SWAP] = {"items": [fact("对虾过敏", "健康")]}, answer
        talk(lh, c, conv, "不对，是对虾过敏", [{"target": mid, "action": "undo"}])
        assert active(heads(env)) == [want] and "<<<\n佟芷兮对虾过敏\n>>>" in lh.local.asked(SWAP)[-1] and len(lh.local.asked(LASTING)) == 1, noted(env, conv)
        assert ("该怎么写" in noted(env, conv)) == (want == "佟芷兮对花生过敏") and "要把" not in noted(env, conv)
        forget(lh)


@pytest.mark.parametrize("text,heard,answer,want,asked_", [
    ("对", None, verdict(), ["车停在 C4"], 0), ("对", "车停在 C4", verdict("不是"), ["车停在 C4"], 0), ("不用了", None, verdict(), ["车停在 B2"], 0), ("还没", None, verdict(), ["车停在 B2"], 0),
    ("挪过去了", "车停在 C4", verdict(), ["车停在 C4"], 1), ("今晚挪", "车停在 C4", verdict("写过头了"), ["车停在 B2"], 1), ("停 D1 了", "车停在 D1", verdict(), ["车停在 D1"], 1),
    ("怎么说呢", "车停在 C4", verdict("不是"), ["车停在 B2"], 1), ("明天几点开会", None, verdict(), ["车停在 B2"], 0)])
def test_asked_whether_to_change_it(lh, env, text, heard, answer, want, asked_):  # noqa: F811
    """问了他要不要改成这一句：整句答应的直接换，不再问模型；说了别的，照平常走，那一问写在给它看的话里；还是没看准的，不再问他。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = verdict("不是")
    goes_on(lh, c, conv, "车 C4", [fact("车停在 C4", "其他", replaces="f1")])
    lh.local.answers[SWAP], before_ = answer, len(lh.local.asked(SWAP))
    goes_on(lh, c, conv, text, [fact(heard, "其他", replaces="f1")] if heard else [])
    assert active(heads(env)) == want and len(lh.local.asked(SWAP)) - before_ == asked_, noted(env, conv)
    if asked_:
        assert "车停在 C4\n（助手问他：要把记着的「车停在 B2」改成「车停在 C4」吗，他接着说）\n" + text in lh.local.asked(SWAP)[-1]
    assert ("问过他一次了，不用再问" in noted(env, conv)) == (text == "怎么说呢")
    if text == "怎么说呢":
        assert "请问" not in noted(env, conv) and not kept(env)["open"]


def test_at_most_three_at_once(lh, env):  # noqa: F811
    """一轮里要换掉四条：问三次，第四条不换、不记，说一声。"""
    c, lines = lh.client(), ("车停在 B2", "备用钥匙在抽屉里", "健身卡是 5 月到期", "邻居叫老周")
    conv, _ = say(lh, c, "，".join(lines), [fact(x, "其他") for x in lines])
    new = ("车停在 C4", "备用钥匙在门口", "健身卡是 9 月到期", "邻居叫老吴")
    say(lh, c, "，".join(new), [fact(x, "其他", replaces=f"f{n}") for n, x in enumerate(new, 1)], conv)
    assert active(heads(env)) == ["邻居叫老周", *new[:3]] and len(lh.local.asked(SWAP)) == 3
    assert "- 你说的「邻居叫老吴」没来得及看是不是改「邻居叫老周」，没记，请你再说一遍。" in noted(env, conv)


def test_two_lines_for_one_old_line(lh, env):  # noqa: F811
    """两件都说换掉同一条（一句里说了两样）：头一件换掉它，后一件另记，不会一直从头来。"""
    c = lh.client()
    conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康", ("佟芷兮", "人物"))])
    say(lh, c, "佟芷兮查清楚了，对虾过敏，对芒果也过敏", [fact(f"佟芷兮对{x}过敏", "健康", ("佟芷兮", "人物"), replaces="f1") for x in ("虾", "芒果")], conv)
    assert active(heads(env)) == ["佟芷兮对虾过敏", "佟芷兮对芒果过敏"], noted(env, conv)


def test_the_old_line_changes_while_asking(lh, env):  # noqa: F811
    """问着的时候，他在 App 里把旧的那一条改了：从头看一遍，换掉的是改过的那一句，新的只记一次。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])

    def answer(prompt: str) -> dict:
        if len(lh.local.asked(SWAP)) == 1:
            memory.edit(lh.app.memory_files(), "f1", "车停在 B3", {"by": "app", "device_id": "d"}, "车停在 B2")
        return verdict()
    lh.local.answers[SWAP] = answer
    say(lh, c, "车停 C4 了", [fact("车停在 C4", "其他", replaces="f1")], conv)
    assert ["车停在 B3" in x for x in lh.local.asked(SWAP)] == [False, True]
    assert active(heads(env)) == ["车停在 C4"] and "换掉了以前记的「车停在 B3」" in noted(env, conv) and noted(env, conv).count("记下了") == 1


def test_the_old_line_changes_before_it_is_said_again(lh, env, monkeypatch):  # noqa: F811
    """又说了一遍记着的那句，写以前他在 App 里把那一条改了：不会不问就把他改的换掉，从头来，问过了才换。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    aimed, times = Hear._aimed, []

    def then_edited(self, *a):
        out = aimed(self, *a)
        if not times:
            memory.edit(lh.app.memory_files(), "f1", "车停在 B3", {"by": "app", "device_id": "d"}, "车停在 B2")
        times.append(len(lh.local.asked(SWAP)))
        return out
    monkeypatch.setattr(Hear, "_aimed", then_edited)
    say(lh, c, "车还停在 B2", [fact("车停在 B2", "其他", same="f1")], conv)
    assert times == [0, 1] and active(heads(env)) == ["车停在 B2"] and "换掉了以前记的「车停在 B3」" in noted(env, conv), noted(env, conv)


def test_the_question_about_replacing_failed(lh, env):  # noqa: F811
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    lh.local.answers[SWAP] = {"same": "是", "one": "是"}
    say(lh, c, "车停 C4 了", [fact("车停在 C4", "其他", replaces="f1")], conv)
    assert active(heads(env)) == ["车停在 B2"] and NOT_CHECKED in noted(env, conv) and kept(env)["error"]


# ───────────── 摘出来的丢了他说的东西：用他自己的那一小句 ─────────────

@pytest.mark.parametrize("line,want", [
    ("我妈住在河边街", "妈"), ("她对虾过敏", "她"), ("我现在住利兹", ""), ("把车停到 C4", "车"), ("昨天我妈住院了", "妈"), ("医生说我对青霉素过敏", ""), ("我车停在 C4 了", "车"), ("我们公司在望京", "公司"),
    ("my sister is allergic to nuts", "sister"), ("I'm allergic to nuts", ""), ("I have a cat", ""), ("以后我都住利兹", ""), ("5 月 3 号生日", ""), ("新手机号是 077", ""), ("现在车停 C4", "车"),
    ("我对虾也过敏", ""), ("我老家在成都", "老家"), ("Priya 对虾过敏", "priya"), ("不过我对虾过敏", ""), ("不过敏了", "")])
def test_who_a_clause_starts_with(line, want):
    assert remember.led(line) == want


@pytest.mark.parametrize("text,want", [
    ("前不久搬到河边街了", False), ("没多久就搬到 C4 了", False), ("没想到停在 C4", False), ("不小心弄丢了", False), ("不得不搬走", False), ("离公司不远", False), ("没事，停 C4", False), ("没错，就是 C4", False),
    ("车不停 C4 了", True), ("没停 C4", True), ("不是我的", True), ("不是花生是虾", False), ("it isn't there", True), ("不吃虾，没问题", True), ("过敏那条不对", False), ("不对，是虾", False), ("她不对虾过敏", True)])
def test_whether_a_clause_says_not(text, want):
    assert denied(text) == want


@pytest.mark.parametrize("text,heard,want", [
    ("我妈住在河边街", "住在河边街", "我妈住在河边街"), ("另外我姐对芒果过敏，谢谢", "对芒果过敏", "我姐对芒果过敏"), ("我车停在 C4", "停在 C4", "我车停在 C4"),
    ("my sister is allergic to shrimp", "allergic to shrimp", "my sister is allergic to shrimp"), ("我现在对芒果不过敏了", "对芒果过敏", "我现在对芒果不过敏了"),
    ("I'm not allergic to nuts any more", "allergic to nuts", "I'm not allergic to nuts any more"), ("我早就戒了，咖啡能喝一点", "不能喝咖啡", "咖啡能喝一点"),
    ("我姐换号了，07700 900456", "手机号 07700 900456", "我姐换号了，07700 900456"), ("陪姑姑看房，周六有空", "周六有空", "陪姑姑看房，周六有空"),
    ("我对虾过敏", "对虾过敏", "对虾过敏"), ("我什么海鲜都不吃，就吃虾", "什么海鲜都不吃，就吃虾", "什么海鲜都不吃，就吃虾"), ("我妈对花生过敏，我对虾过敏", "对虾过敏", "对虾过敏"), ("我妈说我对青霉素过敏", "对青霉素过敏", "对青霉素过敏"), ("我妈和我都对尘螨过敏", "对尘螨过敏", "对尘螨过敏"),
    ("I'm vegetarian", "吃素", "吃素"), ("不过车停 C4 了", "车停在 C4", "车停在 C4"), ("我女儿上小学", "女儿在上小学", "女儿在上小学")])
def test_what_got_lost_is_taken_from_his_own_words(lh, env, text, heard, want):  # noqa: F811
    """丢了是谁、是什么的，丢了「不」的，是谁写在另一小句里的：记他自己的那一小句（那几小句）；没丢的照摘的记。"""
    lh.local.answers[FILL] = {"values": []}
    conv, _ = say(lh, lh.client(), text, [fact(heard, "其他")])
    assert [undated(x) for x in active(heads(env))] == [want], noted(env, conv)


def test_said_of_himself_is_not_written_as_someone_else(lh, env):  # noqa: F811
    """前面说着别人，这一句说的是他自己，摘的那一步写成了那个人：记他自己的那一小句。他这一句也说到那个人的、「我记得是」的，照摘的记。"""
    lh.local.answers[FILL] = {"values": []}
    for text, want in (("我住在河边街", "我住在河边街"), ("我记得是住在河边街", "佟芷兮住在河边街"), ("佟芷兮住在河边街，我也住在那条街", "佟芷兮住在河边街")):
        c = lh.client()
        conv, _ = say(lh, c, "佟芷兮在利兹上班", [fact("佟芷兮在利兹上班", "其他", ("佟芷兮", "人物"))])
        say(lh, c, text, [fact("佟芷兮住在河边街", "住处和地址", ("佟芷兮", "人物"))], conv)
        assert active(heads(env)) == ["佟芷兮在利兹上班", want], noted(env, conv)
        forget(lh)


def test_his_own_words_do_not_replace_his_line(lh, env):  # noqa: F811
    """记着他自己住在哪，他说妈妈住在哪，摘的那一步丢了妈妈、写了换掉：不换，另记一条。说不过敏了、丢了「不」的：不说「以前就记着」，问过了换掉。"""
    c = lh.client()
    say(lh, c, "我住在港口路", [fact("住在港口路", "住处和地址")])
    say(lh, c, "我妈住在河边街", [fact("住在河边街", "住处和地址", replaces="f1")])
    assert active(heads(env)) == ["住在港口路", "我妈住在河边街"] and not lh.local.asked(SWAP)
    say(lh, c, "我对芒果过敏", [fact("对芒果过敏", "健康")])
    conv, _ = say(lh, c, "我现在对芒果不过敏了", [fact("对芒果过敏", "健康", same="f3")])
    assert [undated(x) for x in active(heads(env))] == ["住在港口路", "我妈住在河边街", "我现在对芒果不过敏了"] and "以前就记着" not in noted(env, conv)


@pytest.mark.parametrize("text,heard", [("她对虾也过敏", "对虾过敏"), ("我姐和我妈来了，对虾过敏", "对虾过敏"), ("我姐来了。对虾过敏", "对虾过敏")])
def test_said_about_others_and_nobody_knows_whom(lh, env, text, heard):  # noqa: F811
    """这一句里说着别人、说的是谁又看不出（只有「她」、说到两个人、隔了一句）：不当成他自己的，问他。"""
    conv, _ = say(lh, lh.client(), text, [fact(heard, "健康")])
    assert not active(heads(env)) and kept(env)["open"][0]["lack"] == remember.WHO_IS, noted(env, conv)


# ───────────── 答的那一轮里另说的、又叫记的 ─────────────

def test_another_thing_said_while_answering(lh, env):  # noqa: F811
    """答的时候另说了一件，也说着那个人：照记；和答的是一回事的不另记。"""
    for more, want in (("小王下个月去柏林", ["小王的工号 A-1024", "小王下个月去柏林"]), (None, ["小王的工号 A-1024"])):
        conv = uid()
        turn(lh, conv, 1, "记一下小王的工号", jots=["小王的工号"], says={"小王的工号": NAMES})
        turn(lh, conv, 2, f"A-1024。{more or ''}", jots=["小王的工号A-1024"], heard=[fact("工号是 A-1024", "其他"), *([fact(more, "其他")] if more else [])])
        assert sorted(undated(x) for x in active(heads(lh.env))) == sorted(want)
        forget(lh)


@pytest.mark.parametrize("text,jots,says,want,open_", [
    ("记一下小王的分机", ["小王的分机"], {"小王的分机": NAMES}, [], ["小王的工号", "小王的分机"]),                      # 又一样，也没说内容：问它，原来那一问再等一轮
    ("记一下小王的工号是 A-1024", ["小王的工号是 A-1024"], {}, ["小王的工号是 A-1024"], []),                       # 那几个字和值都在这一句里：答了
    ("记一下 A-1024", ["A-1024"], {}, ["小王的工号 A-1024"], []), ("记一下车停 B2", ["车停 B2"], {}, ["车停 B2"], ["小王的工号"]),
    ("记一下小王的工号", ["小王的工号"], {"小王的工号": NAMES}, [], ["小王的工号"])])
def test_told_to_note_again_instead_of_answering(lh, env, text, jots, says, want, open_):  # noqa: F811
    """问了他内容，他又说「记一下……」：照平常看，不算在答；原来那一问还没答的，再等一轮。"""
    conv = uid()
    turn(lh, conv, 1, "记一下小王的工号", jots=["小王的工号"], says={"小王的工号": NAMES})
    note = turn(lh, conv, 2, text, jots=jots, says=says)
    assert active(heads(lh.env)) == want and sorted(x["piece"] for x in kept(env)["open"]) == sorted(open_) and not lh.local.asked(TOLD), note
    assert note.count("小王的工号") <= 1 + ("记下了" in note)


def test_the_number_after_another_thing_to_note(lh, env):  # noqa: F811
    """「记一下小王的工号」→「记一下小王的分机，工号先不管」……两样都在等，说了是哪一样的，就记哪一样，另一样接着等。"""
    conv = uid()
    turn(lh, conv, 1, "记一下小王的工号", jots=["小王的工号"], says={"小王的工号": NAMES})
    turn(lh, conv, 2, "记一下小王的分机", jots=["小王的分机"], says={"小王的分机": NAMES})
    turn(lh, conv, 3, "分机 8021", jots=["小王的分机分机 8021"], told={"工号": ELSEWHERE})
    assert [undated(x) for x in active(heads(env))] == ["小王的分机 分机 8021"]


# ───────────── 「记一下」不是在叫它记的；开头没用的字 ─────────────

@pytest.mark.parametrize("text,want", [
    ("你有没有帮我记一下停车位", False), ("你是不是帮我记过门禁码", False), ("昨天让你记一下的那个是哪", False), ("门禁码记下了吗", False), ("记下来了没", False), ("护士给我记一下就走了", False),
    ("她让我记一下她的分机", False), ("老师让我记一下作业", False), ("小王帮我记一下就行", False), ("我妈说“记一下，明天别迟到”", False),
    ("你能帮我记一下门禁码是 2580 吗", True), ("你有没有空帮我记一下车停 B2", True), ("你是不是可以帮我记一下 B2", True), ("小王的分机帮我记一下 8021", True), ("把小王记一下", True),
    ("老师让他们记一下作业", False), ("我妈帮我记一下就好", False), ("今天的日记一下子写完了", False), ("把日记下载一份", False),
    ("给我妈记一下生日 3 月 9 日", True), ("帮我妈记一下，她的降压药一天一片", True), ("替我老婆记一下她的鞋码 38", True), ("帮孩子记一下，他对牛奶过敏", True), ("为我们家的老师记一下", True), ("你帮我姐姐记一下门牌 6A", True),
    ("帮我爸妈记一下", True), ("帮我妈妈记一下药名", True), ("帮我女朋友记一下", True), ("帮我同事小王记一下", True), ("替我老公的妈妈记一下", True), ("我妈给我记一下", False), ("让我大女儿记一下", False),
    ("我妈生日记一下，3 月 9 日", True), ("纪念日记住，6 月 2 日", True), ("9 日记一下，交房租", True),
    ("她让我记一下她的分机，你帮我记着 8021", True), ("上次的药帮我记一下", True), ("记一下医生开的药是布洛芬", True)])
def test_who_is_told_to_note(text, want):
    assert to_note(text) == want


def test_asking_whether_it_was_noted_leaves_nothing(lh, env):  # noqa: F811
    for text in ("你有没有帮我记一下停车位", "护士给我记一下就走了", "昨天让你记一下的那个是哪"):
        note = turn(lh, uid(), 1, text, jots=[text])
        assert not note and not active(heads(env)) and not lh.local.asked(JOTS), (text, note)


@pytest.mark.parametrize("line,want", [
    ("点，车停 B2", "车停 B2"), ("这个：车停 B2", "车停 B2"), ("东西吗？门禁码 2580", "门禁码 2580"), ("两件事：车停 B2", "车停 B2"), ("对了，车停 B2", "车停 B2"), ("还有，车停 B2", "车停 B2"),
    ("停车那条：换到 C4 了", "停车：换到 C4 了"), ("个东西", ""), ("这个", ""), ("东西 车停 B2", "车停 B2"),
    ("这个月房租 1200", "这个月房租 1200"), ("还有三天到期", "还有三天到期"), ("点心在柜子里", "点心在柜子里"), ("一个 B2 的车位", "一个 B2 的车位"), ("另外两个人叫什么", "另外两个人叫什么")])
def test_the_start_of_a_line_in_his_words(line, want):
    assert opened(line) == want


def test_the_start_is_left_out_when_noted(lh, env):  # noqa: F811
    """叫它记的一句，开头的「对了」「这个」不记进去；问过他的那几个字只是「这个东西」的，他答的那一句不接在它后面。"""
    turn(lh, uid(), 1, "对了，车停 B2，记一下", jots=["对了车停 B2"])
    conv = uid()
    turn(lh, conv, 1, "记一下这个东西", jots=["这个东西"], says={"这个东西": NAMES})
    turn(lh, conv, 2, "门禁码 2580", jots=["这个东西门禁码 2580"])
    assert active(heads(env)) == ["车停 B2", "门禁码 2580"]


# ───────────── 在对话里撤一条：哪个对话记的都能撤；问了他是哪一条，听他答 ─────────────

def drops(lh, c, conv: str, text: str, *ids: str) -> str:  # noqa: F811
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, text, [{"target": i, "action": "undo"} for i in ids])
    return noted(lh.env, conv)


def test_dropped_from_another_conversation(lh, env):  # noqa: F811
    """在别的对话里记下的、他亲手写进文件的，说到了内容，也撤得掉；没说到的不给模型看。"""
    c = lh.client()
    say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
    say(lh, c, "健身卡 5 月到期", [fact("健身卡 5 月到期", "其他")])
    conv, _ = ask(lh, c, "今天天气怎么样")
    note = drops(lh, c, conv, "佟芷兮对花生过敏那条删了吧", "f1")
    shown = lh.local.asked(CORRECT)[-1]
    assert "f1：记下的关于你（别的对话里记的）：佟芷兮对花生过敏" in shown and "健身卡" not in shown
    assert active(heads(env)) == ["健身卡 5 月到期"] and note == "- 改了：撤销了记下的「佟芷兮对花生过敏」。"


def test_told_to_say_it_and_he_says_it(lh, env):  # noqa: F811
    """问他要不要撤销这一条，他说撤、说对：撤，不管是在哪个对话里记下的，不再问模型。说留着、不用了、说别的：不动。"""
    for text, want in (("撤销那条", []), ("对", []), ("嗯，去掉吧", []), ("不用了", 1), ("留着吧", 1), ("那条", 1), ("明天几点开会", 1)):
        c = lh.client()
        say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
        conv, _ = ask(lh, c, "今天天气怎么样")
        (one,) = [k for k, e in heads(env).items() if e["status"] == "active"]
        note = drops(lh, c, conv, "佟芷兮对花生过敏那条是不是该删", one)
        assert note.startswith("- 记下的「佟芷兮对花生过敏」没动：") and note.endswith("）。要不要撤销「佟芷兮对花生过敏」？")
        n = len(lh.local.asked(CORRECT))
        note = drops(lh, c, conv, text)
        assert active(heads(env)) == (["佟芷兮对花生过敏"] if want else []) and (want or len(lh.local.asked(CORRECT)) == n), (text, note)
        forget(lh)


@pytest.mark.parametrize("vague", [False, True])
@pytest.mark.parametrize("text,want", [("芒果那条", "花"), ("第二条", "花"), ("花生那条", "芒"), ("都不要了", ""), ("不用了", "花芒"), ("留着吧", "花芒"), ("对", "花芒"), ("那条", "花芒"), ("要芒果那条", "花芒")])
def test_nobody_pointed_at_the_line_to_drop(lh, env, text, want, vague):  # noqa: F811
    """「过敏那条去掉」，记着两条过敏，模型没说是哪一条：说到了内容的两条都列出来问他，不只列刚说着的；他答了哪一条，撤哪一条，不再问模型。"""
    c, lines = lh.client(), {"花": "对花生过敏", "芒": "对芒果过敏"}
    conv, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    say(lh, c, "我对芒果过敏", [fact("对芒果过敏", "健康")], conv)
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "过敏那条去掉", [{"target": None, "action": "undo"}] if vague else [])
    assert noted(env, conv) == "- 你要撤销记下的某一条，但没说清是哪一条（像是「对花生过敏」；「对芒果过敏」），没动。是哪一条？"
    n = len(lh.local.asked(CORRECT))
    note = drops(lh, c, conv, text)
    assert active(heads(env)) == [lines[x] for x in want], note
    assert len(want) == 2 or len(lh.local.asked(CORRECT)) == n and note.count("改了：撤销了记下的") == 2 - len(want), note


def test_not_sure_he_wants_it_dropped_and_two_are_alike(lh, env):  # noqa: F811
    """「过敏那条是不是可以删了」，模型指了刚说着的一条，说到了内容的有两条：两条都列出来问他。说全了是哪一条的，只问那一条。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    say(lh, c, "我对芒果过敏", [fact("对芒果过敏", "健康")], conv)
    for ids in (["f2"], ["f1", "f2"]):
        assert drops(lh, c, conv, "过敏那条是不是可以删了", *ids).count("（像是「对花生过敏」；「对芒果过敏」），没动。是哪一条？") == 1
    assert "。要不要撤销「对花生过敏」？" in drops(lh, c, conv, "花生过敏那条是不是可以删了", "f1")
    drops(lh, c, conv, "对")
    assert active(heads(env)) == ["对芒果过敏"]


def test_no_content_said_only_the_ones_just_talked_about(lh, env):  # noqa: F811
    """「那条去掉」：没说到内容的，只列刚记下的那几条。"""
    c = lh.client()
    conv, _ = say(lh, c, "健身卡 5 月到期", [fact("健身卡 5 月到期", "其他")])
    say(lh, c, "我对花生过敏，车停在 B2", [fact("对花生过敏", "健康"), fact("车停在 B2", "其他")], conv)
    assert "（像是「对花生过敏」；「车停在 B2」），没动。是哪一条？" in drops(lh, c, conv, "那条去掉")
    drops(lh, c, conv, "第二条")
    assert active(heads(env)) == ["健身卡 5 月到期", "对花生过敏"]


def test_it_was_replaced_so_nothing_was_asked(lh, env):  # noqa: F811
    """认不出是不是要撤的那一条，同一轮里他说了新的、换掉了它：没问，下一轮的「对」「芒果那条」不是在答它。"""
    for text in ("对", "撤销那条", "都不要了"):
        c = lh.client()
        conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
        (old,) = [k for k, e in heads(env).items() if e["status"] == "active"]
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [fact("车停在 C4", "其他", replaces=old)]}
        talk(lh, c, conv, "B2 那条是不是该删了，车停 C4 了", [{"target": old, "action": "undo"}])
        assert active(heads(env)) == ["车停在 C4"] and "要不要撤销" not in noted(env, conv), noted(env, conv)
        lh.local.remember = False
        drops(lh, c, conv, text)
        assert "车停在 B2" not in active(heads(env)) and not any(h["status"] == "removed" and h["line"] == "车停在 B2" for h in heads(env).values()), text
        forget(lh)


@pytest.mark.parametrize("text", ["花生那条", "第一条", "就是花生那条"])
@pytest.mark.parametrize("heard", [[fact("对虾过敏", "健康")], [fact("对虾过敏", "健康", replaces="f2")], [fact("对花生过敏", "健康", same="f1")], []], ids=["摘出来了", "说换的是另一条", "又摘了旧的", "没摘出来"])
def test_he_says_which_one_was_wrong(lh, env, text, heard):  # noqa: F811
    """「不对，是对虾过敏」，刚记下两条过敏：问他是哪一条、该怎么写；他只说是哪一条：照他上一句说的换掉那一条，不再问该怎么写。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏，对芒果也过敏", [fact("对花生过敏", "健康"), fact("对芒果过敏", "健康")])
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": None, "action": "undo"}])
    assert "（像是「对花生过敏」；「对芒果过敏」），没动。是哪一条、该怎么写？" in noted(env, conv), noted(env, conv)
    n = len(lh.local.asked(CORRECT))
    goes_on(lh, c, conv, text, heard)
    note = noted(env, conv)
    assert sorted(active(heads(env))) == ["对芒果过敏", "对虾过敏"] and heads(env)["f1"]["status"] == "replaced", note
    assert "换掉了以前记的「对花生过敏」" in note and "该怎么写" not in note and len(lh.local.asked(CORRECT)) == n


@pytest.mark.parametrize("target", [None, "f1", "f2"])
@pytest.mark.parametrize("replaces", [None, "f1", "f2"])
def test_which_of_two_was_wrong_is_not_picked_for_him(lh, env, target, replaces):  # noqa: F811
    """刚记下两条过敏，「不对，是对虾过敏」：两条都像，模型指了哪一条、说换掉哪一条都不算数，都不动，问他是哪一条。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏，对芒果也过敏", [fact("对花生过敏", "健康"), fact("对芒果过敏", "健康")])
    lh.local.remember, lh.local.answers[REMEMBER] = False, {"items": [fact("对虾过敏", "健康", replaces=replaces)]}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": target, "action": "undo"}])
    assert active(heads(env)) == ["对花生过敏", "对芒果过敏"], noted(env, conv)
    assert noted(env, conv).count("（像是「对花生过敏」；「对芒果过敏」），没动。是哪一条、该怎么写？") == 1, noted(env, conv)


def test_he_says_at_once_which_of_two_was_wrong(lh, env):  # noqa: F811
    """「花生那条不对，是对虾过敏」：两条过敏里说到了是哪一条，换掉那一条，不问。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏，对芒果也过敏", [fact("对花生过敏", "健康"), fact("对芒果过敏", "健康")])
    lh.local.remember, lh.local.answers[REMEMBER] = False, {"items": [fact("对虾过敏", "健康")]}
    talk(lh, c, conv, "花生那条不对，是对虾过敏", [{"target": "f1", "action": "undo"}])
    assert sorted(active(heads(env))) == ["对芒果过敏", "对虾过敏"] and "请问" not in noted(env, conv), noted(env, conv)


def test_the_wrong_one_is_to_be_dropped(lh, env):  # noqa: F811
    """问他说错了的是哪一条、该怎么写，他说「花生那条不要了」：是不要了，撤它；没换成别的。"""
    c = lh.client()
    conv, _ = say(lh, c, "我对花生过敏，对芒果也过敏", [fact("对花生过敏", "健康"), fact("对芒果过敏", "健康")])
    lh.local.answers[REMEMBER] = {"items": []}
    talk(lh, c, conv, "不对，是对虾过敏", [{"target": None, "action": "undo"}])
    assert "是哪一条、该怎么写？" in noted(env, conv)
    drops(lh, c, conv, "花生那条不要了", "f1")
    assert active(heads(env)) == ["对芒果过敏"]


@pytest.mark.parametrize("text,left", [
    ("花生那条", ["车停在 B2", "健身卡 5 月到期"]), ("第二条", ["佟芷兮对花生过敏", "健身卡 5 月到期"]), ("都不要了", ["健身卡 5 月到期"]), ("就是花生那条，谢谢", ["车停在 B2", "健身卡 5 月到期"]),
    ("留着吧", None), ("不用了", None), ("对", None), ("那条", None), ("花生那条别删", None), ("要花生那条", None), ("第一条要", None), ("健身卡那条", None), ("明天几点开会", None)])
def test_he_says_which_one_to_drop(lh, env, text, left):  # noqa: F811
    """问了他要撤的是哪一条：整句只是在指它的，照着撤，不再问模型；说留着的、说别的、认不准的，都不动。那一问只等一轮。"""
    c = lh.client()
    conv, _ = say(lh, c, "健身卡 5 月到期", [fact("健身卡 5 月到期", "其他")])
    say(lh, c, "佟芷兮对花生过敏，车停在 B2", [fact("佟芷兮对花生过敏", "健康"), fact("车停在 B2", "其他")], conv)
    note = drops(lh, c, conv, "那条不要了", "f2")
    assert "没动" in note and "是哪一条" in note
    before_ = len(lh.local.asked(CORRECT))
    note = drops(lh, c, conv, text)
    want = left or ["健身卡 5 月到期", "佟芷兮对花生过敏", "车停在 B2"]
    assert sorted(active(heads(env))) == sorted(want), note
    if left:
        assert len(lh.local.asked(CORRECT)) == before_ and "改了：撤销了记下的" in note
    drops(lh, c, conv, "花生那条")                                      # 隔了一轮，没在等他答
    assert sorted(active(heads(env))) == sorted(want)


def test_only_one_to_choose_from(lh, env):  # noqa: F811
    """只列了一条，他说「对」：撤它。上一轮还问了他别的，「对」不知道是答哪一问：不撤。"""
    for more in (False, True):
        c = lh.client()
        conv, _ = say(lh, c, "佟芷兮对花生过敏", [fact("佟芷兮对花生过敏", "健康")])
        say(lh, c, "车停在 B2", [fact("车停在 B2", "其他")], conv)
        first, second = [k for k, e in heads(env).items() if e["status"] == "active"]
        lh.local.answers[JOTS] = points_at("快递单号") if more else {"items": []}
        lh.local.answers[SAID] = as_kinds({"快递单号": NAMES})
        assert "要不要撤销「车停在 B2」？" in drops(lh, c, conv, "那条别留了" + ("。记一下快递单号" if more else ""), first)
        drops(lh, c, conv, "对")
        assert active(heads(env)) == (["佟芷兮对花生过敏", "车停在 B2"] if more else ["佟芷兮对花生过敏"]), more
        forget(lh)


@pytest.mark.parametrize("text,back", [("车那条删了吧，车卖了", False), ("车那条不要了", False), ("撤销车那条", True), ("车那条改回去", True)])
def test_whether_the_older_line_comes_back(lh, env, text, back):  # noqa: F811
    """他说不要了的，它换掉过的旧的一条不回来；说撤销、改回去的，回来。备注里都说明白。"""
    c = lh.client()
    conv, _ = say(lh, c, "我的车停在 B2", [fact("车停在 B2", "其他")])
    say(lh, c, "车停 C4 了", [fact("车停在 C4", "其他", replaces="f1")], conv)
    note = drops(lh, c, conv, text, "f2")
    if "改回去" in text:                                              # 认不出是不是要撤的，照旧先问
        assert active(heads(env)) == ["车停在 C4"]
        return
    assert active(heads(env)) == (["车停在 B2"] if back else [])
    assert ("它换掉过的「车停在 B2」又在用了。" if back else "它换掉过的「车停在 B2」没有回来，还要的话请他再说一遍。") in note
    assert "f1" in env.scalar("SELECT payload->'memory_ids' FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")


# ───────────── 一次的吩咐，不当成以后都这样 ─────────────

@pytest.mark.parametrize("text,want", [
    ("以后截止前一天提醒我", True), ("每次都提前半小时提醒我", True), ("从今以后别在九点前找我", True), ("平时别在晚上找我", True), ("always remind me a day before", True), ("whenever it is due", True),
    ("截止前一天提醒我", False), ("晚上十点以后别找我", False), ("从今晚十点到早上八点别找我", False), ("跟进改到 9 点", False), ("去成都前提醒我", False), ("过几天以后再说", False)])
def test_for_good_or_just_this_once(text, want):
    assert always(text) == want


LEAD = {**habit("截止前一天提醒我"), "rule": {"kind": "lead", "n": 24}}


@pytest.mark.parametrize("answer,kept_", [("以后都这样", True), ("对", True), ("每次都是", True), ("就这一次", False), ("不用每次", False), ("不用了", False), ("明天几点开会", False)])
def test_an_order_that_may_be_for_once(lh, env, answer, kept_):  # noqa: F811
    """「截止前一天提醒我」管得到程序，他没说以后都这样：不记，问他；答了是的才记、才管着。"""
    conv = uid()
    note = turn(lh, conv, 1, "截止前一天提醒我", remember=True, heard=[LEAD])
    assert note == "- 你说的「截止前一天提醒我」没说是不是以后都这样，没记。是以后都这样，还是只这一次？" and not active(heads(env))
    turn(lh, conv, 2, answer, heard=[])
    h = heads(env)
    assert active(h) == (["截止前一天提醒我"] if kept_ else []) and [e["rule"] for e in h.values()] == ([{"kind": "lead", "n": 24}] if kept_ else [])
    if kept_:                                                       # 问过了的那一问里有它，两轮都是出处
        with env.pool.connection() as conn:
            assert {(conv, 1), (conv, 2)} <= consent.told_in(memory.head(conn, "chat.habit", "h1"))


def test_an_order_for_good_is_recorded_at_once(lh, env):  # noqa: F811
    line = "以后有截止的事都提前一天提醒我"
    turn(lh, uid(), 1, line, remember=True, heard=[{**habit(line), "rule": {"kind": "lead", "n": 24}}])
    assert active(heads(env)) == [line]


def test_an_order_that_is_the_reminder(lh, env):  # noqa: F811
    """管得到程序的，说的就是这一轮的提醒的：也先问是不是就是那条提醒，是的不记、不问他。"""
    text = "签证 3 月 1 号截止，截止前一天提醒我"          # 问的、说的都是他整句话，不只是摘出来的那半句
    note = turn(lh, uid(), 1, text, remember=True, heard=[LEAD], same=[text],
                remind=[{"what": "签证截止", "when": "3 月 1 号", "repeat": None, "until": None, "deadline": True}])
    assert not active(heads(env)) and f"他说的「{text}」就是那条提醒，没另记成习惯" in note and not kept(env)["open"]


def test_what_he_says_about_somebody_is_asked_about_once(lh, env):  # noqa: F811
    """定查什么说不用记的，他又不是光在问：单独问一次有没有说一件以后还用得上的事，有才摘。光在问的、已经要摘的，不多问。"""
    line = [fact("爸爸有高血压", "健康")]
    for text, worth, plan, asked_, want in (
            ("我爸有高血压", True, False, 1, ["爸爸有高血压"]), ("我爸有高血压", False, False, 1, []), ("我爸有高血压，能吃这个药吗？", True, False, 1, ["爸爸有高血压"]),
            ("我爸有高血压吗", True, False, 0, []), ("翻译一下：我爸有高血压", True, False, 0, []), ("我爸有高血压", True, True, 0, ["爸爸有高血压"]), ("别忘了我爸有高血压", True, False, 0, ["爸爸有高血压"])):
        lh.local.answers[WORTH], lh.local.prompts[:] = {"tells": worth}, []
        lines, note = remember_note(lh, text, line, remember=plan)
        assert (sum(WORTH in p for p in lh.local.prompts), lines) == (asked_, want), text
        assert ("记下了" in note) == bool(want)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.remember' AND payload->>'because' = 'worth'") == 2


@pytest.mark.parametrize("text, left", [
    ("翻译一下：我爸有高血压", ""), ("我爸有高血压，翻译成英文", ""), ("我爸有高血压。帮我翻译一下", ""), ("这句话语法对吗，my wife is allergic to penicillin", ""),
    ("my wife is allergic to penicillin，这句话语法对吗？", ""), ("我对花生过敏，帮我检查一下菜单", "我对花生过敏"), ("我住 5B，帮我念一遍合同", "我住 5B"), ("帮我写封邮件给房东，说我对花生过敏", ""), ("把这句改通顺：我家的猫叫豆包很可爱", ""), ("用英文怎么说「我妈不吃香菜」", "用英文"), ("Translate: my sister lives in Leeds", ""),
    ("小王的邮箱是 wang@example.com，帮我给他写封信", "小王的邮箱是 wang@example.com"), ("我住 5B。给老徐回一句：我到了", "我住 5B"), ("替我跟房东说我对猫过敏", ""),
    *((x, x) for x in ("我姐给我发了新号码，07700 900456", "我是写代码的", "我老婆是翻译", "他回老家了，在湖南", "我给你发一下，房东的电话是 0117 496 0002", "my sister is a translator", "我女儿发烧了", "我妈让我告诉你她对虾过敏"))])
def test_what_he_hands_over_is_not_what_he_tells(text, left):
    assert before_handed(text) == left


def test_whether_it_is_worth_noting_could_not_be_read(lh, env):  # noqa: F811
    """单独问的那一次连不上：不当成没说，备注里说没能检查。"""
    lh.local.answers[WORTH] = httpx.Response(500, text="broken")
    assert remember_note(lh, "我爸有高血压", [fact("爸爸有高血压", "健康")]) == ([], NOT_CHECKED)


# ───────────── 说的是谁，照他这一句 ─────────────

BEFORE = ["佟芷兮对猫毛过敏", "Kwame is allergic to cats. 老徐 5B", "车位、血型都要填"]


@pytest.mark.parametrize("own,line,want", rows("说的是谁，照他这一句"))
def test_who_it_is_about_comes_from_his_own_sentence(own, line, want):
    """前面说着别人，这一句说的是自己、是另一个人的：不写成前面那个人。只有这一句谁都没说、只说了「他」的，才照前面说着的。模型列没列出人名都一样。"""
    for values in (None, [], [{"value": n, "type": "人物", "who": None} for n in ("佟芷兮", "Kwame", "老徐", "Rufus", "苏念安", "王芳") if n in line]):
        h = object.__new__(Hear)
        h.__dict__.update(text=own, asks=[], open=[], fix=None, left=[], talk=[], shown=([], [], 0), last=[remember.Said(x, {("c", n)}) for n, x in enumerate(BEFORE, 1)],
                          _names=lambda: {"游绍原"}, _lent=lambda x: None)
        got = h._in_his_words([{"kind": "chat.fact", "line": line, "values": values, "section": "其他", "same": None, "replaces": None, "rule": None, "unread": None}])
        assert [x["line"] for x in got][0] in want.split(" / "), values


@pytest.mark.parametrize("before,text,wrong,want", [
    ("佟芷兮对猫毛过敏", "我住在布里斯托", "佟芷兮住在布里斯托", "我住在布里斯托"), ("佟芷兮对猫毛过敏", "我妈住在布里斯托", "佟芷兮住在布里斯托", "我妈住在布里斯托"),
    ("佟芷兮对猫毛过敏", "她住在布里斯托", "佟芷兮住在布里斯托", "佟芷兮住在布里斯托")])
def test_he_talked_about_her_and_then_about_himself(lh, env, before, text, wrong, want):  # noqa: F811
    """刚说完佟芷兮，接着说自己：摘的那一步写成了佟芷兮的，记的是他自己的话，名字等后台填。"""
    conv = uid()
    turn(lh, conv, 1, before, remember=True, heard=[item(before, "")])
    turn(lh, conv, 2, text, remember=True, heard=[item(wrong, "")])
    assert active(heads(env)) == sorted([before, want], key=active(heads(env)).index) and next(h for h in heads(env).values() if h["line"] == want)["values"] == (
        None if want != wrong else [{"value": "佟芷兮", "type": "人物", "who": None}])


# ───────────── 问了他好几处要不要，他只说了一声「对」─────────────

def two_changes(lh) -> str:  # noqa: F811
    """两件都没看准是不是要改：问了他两处「要改成这一句吗」。"""
    conv = uid()
    turn(lh, conv, 1, "车停在 B2，钥匙在抽屉里", remember=True, heard=[item("车停在 B2", ""), item("钥匙在抽屉里", "")])
    ids = {h["line"]: k for k, h in heads(lh.env).items()}
    lh.local.answers[SWAP] = verdict("不是")
    note = turn(lh, conv, 2, "车 C4，钥匙门口", remember=True, heard=[item("车停在 C4", "", replaces=ids["车停在 B2"]), item("钥匙在门口", "", replaces=ids["钥匙在抽屉里"])])
    assert note.count("？") == 2 and note.count("要把记着的") == 2 and [x["lack"] for x in kept(lh.env)["open"]] == [remember.INSTEAD] * 2
    return conv


@pytest.mark.parametrize("answer,want", [
    ("车那条", ["车停在 C4", "钥匙在抽屉里"]), ("第二个", ["车停在 B2", "钥匙在门口"]), ("对", ["车停在 B2", "钥匙在抽屉里"]), ("都改", ["车停在 C4", "钥匙在门口"]), ("不用了", ["车停在 B2", "钥匙在抽屉里"])])
def test_yes_to_two_questions(lh, env, answer, want):  # noqa: F811
    """问了他两处要不要改，他只说「对」：不知道答的是哪一处，都不动，问他是哪一处；指出来了就改那一处，还是只说「对」的不猜、说一声、不再问。"""
    conv = two_changes(lh)
    note = turn(lh, conv, 3, "对")
    assert "没认准是答哪一处，都没动。是哪一处：要不要把记着的「车停在 B2」改成「车停在 C4」；要不要把记着的「钥匙在抽屉里」改成「钥匙在门口」？" in note
    assert sorted(active(heads(env))) == ["车停在 B2", "钥匙在抽屉里"]
    note = turn(lh, conv, 4, answer)
    assert sorted(active(heads(env))) == want, note
    assert (answer == "不用了" or kept(env)["open"] == []) and ("还是没认准是答哪一处，都没动" in note) == (answer == "对")


@pytest.mark.parametrize("answer", ["都改", "都对", "对，都改吧"])
def test_yes_to_both(lh, env, answer):  # noqa: F811
    turn(lh, two_changes(lh), 3, answer)
    assert sorted(active(heads(env))) == ["车停在 C4", "钥匙在门口"]


# ───────────── 几点以后别找我 ─────────────

@pytest.mark.parametrize("text,rule,told", [
    ("九点以后别找我", {"end": 21}, "以后 21 点以后不主动找你"), ("晚上十点以后别找我了", {"end": 22}, "以后 22 点以后不主动找你"), ("早上八点以前别打扰我", {"start": 8}, "以后 8 点以前不主动找你")])
@pytest.mark.parametrize("model", ["摘对了", "没说管着什么", "说错了钟点", "没摘", "没说要记"])
def test_not_after_nine_holds_at_once(lh, env, text, rule, told, model):  # noqa: F811
    """「九点以后别找我」：是一句不许，当场记、当场管着主动消息的时段，不先问是不是以后都这样；记到了什么说给他听。只说了一头的，另一头照默认的。
    程序自己读得出，本机模型没认出来、认错了，也照他说的。"""
    raw = {**remember.rules.NONE, "kind": "hours", **rule}
    note = turn(lh, uid(), 1, text, remember=model != "没说要记", heard=[] if model in ("没摘", "没说要记") else [{**habit(text), "rule": raw if model == "摘对了" else None if model == "没说管着什么" else {**raw, "end": 5}}])
    (h,) = heads(env).values()
    assert h["rule"] == {"kind": "hours", **rule} and note == f"- 记下了（你的习惯）：{text}（{told}）。"
    with env.pool.connection() as conn:
        window, by = remember.rules.window(memory.habits(conn), (9, 21), date.today())
    assert window == (rule.get("start", 9), rule.get("end", 21)) and by.habit["line"] == text


def test_not_after_nine_said_twice_is_one_line(lh, env):  # noqa: F811
    for _ in range(2):
        turn(lh, uid(), 1, "九点以后别找我")
    assert active(heads(env)) == ["九点以后别找我"]


@pytest.mark.parametrize("text,rule", [("邮件都用英文回", None), ("没说几点的提醒都定在早上 9 点", {"kind": "time", "at": "09:00"})])
def test_not_after_nine_is_not_lifted_on_the_models_word(lh, env, text, rule):  # noqa: F811
    """「九点以后别找我」记着，说了别的一句，摘的那一步说换掉它：不换，另记。"""
    conv = uid()
    turn(lh, conv, 1, "九点以后别找我")
    note = turn(lh, conv, 2, f"以后{text}", remember=True, heard=[{**habit(text), "replaces": "h1", "rule": {**remember.rules.NONE, **(rule or {})}}])
    assert active(heads(env)) == ["九点以后别找我", text], note


@pytest.mark.parametrize("text", ["晚上九点以后可以找我了", "随时可以找我"])
@pytest.mark.parametrize("how", ["不用守了", "说不准", "还照旧"])
def test_not_after_nine_is_lifted_by_the_reading(lh, env, text, how):  # noqa: F811
    """记着两条不许找他的，他说可以找他了：拿他整段话问，说不用守了的、说不准的都照旧，问他，他说对才一起撤；说的不是它们的照旧。都不记「可以找我」。"""
    conv = uid()
    turn(lh, conv, 1, "九点以后别找我")
    turn(lh, conv, 2, "早上八点以前别找我")
    lh.local.answers[STANDING] = lambda p: {**all_his(p), "bans": [{"no": n, "how": how, "by": [1]} for n in (1, 2)]}
    note = turn(lh, conv, 3, f"以后{text}", remember=True, heard=[{**habit(text), "replaces": "h1"}])
    assert active(heads(env)) == ["九点以后别找我", "早上八点以前别找我"], note
    if how != "还照旧":
        assert "「九点以后别找我」、「早上八点以前别找我」这几条从现在起都不算数了，对吗？" in note, note
        turn(lh, conv, 4, "对")
        assert active(heads(env)) == []


def test_a_strict_side_does_not_undo_the_whole_window(lh, env):  # noqa: F811
    """说全了两头的一条在用，又说「九点以后别找我」：两条一起管着，取严的；再说全一遍，换掉那两条。"""
    def said(text: str, **rule) -> tuple[list[str], tuple[int, int]]:
        turn(lh, uid(), 1, text, remember=True, heard=[{**habit(text), "rule": {**remember.rules.NONE, "kind": "hours", **rule}}])
        with env.pool.connection() as conn:
            return active(heads(env)), remember.rules.window(memory.habits(conn), (9, 21), date.today())[0]
    whole, late = "以后只在早上 8 点到晚上 10 点找我", "九点以后别找我"
    assert said(whole, start=8, end=22) == ([whole], (8, 22))
    assert said(late, end=21) == ([whole, late], (8, 21))
    assert said("晚上十点以后别找我", end=22) == ([whole, "晚上十点以后别找我"], (8, 22))
    assert said("以后只在早上 10 点到晚上 8 点找我", start=10, end=20) == (["以后只在早上 10 点到晚上 8 点找我"], (10, 20))
