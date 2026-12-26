"""谁是谁（docs/秘书后台.md「它记住什么」，secretary/people.py）：记着「妹妹叫佟芷兮」，「我妹」和佟芷兮就是一个人。人和事全是编的。"""

from __future__ import annotations

import re

import pytest
from test_secretary import FILL, SWAP, uid
from test_secretary_learn import cloud_user, heads
from test_secretary_memory import ask, fact, fill_from, lh, picks_all_facts, say, vals  # noqa: F401
from test_secretary_remembered import active, person, turn

from local_helper.secretary import ledger, memory, remember
from local_helper.secretary.people import Who, said

SIS = "佟芷兮"


def known(*lines: tuple[str, ...], rows: list[list[str]] = ()) -> Who:
    """记着的几句：（那一句，里面的名字，本机模型说他是谁）。"""
    return Who([{"id": f"f{n}", "line": line, "values": vals((name, "人物", *who))} for n, (line, name, *who) in enumerate(lines, 1)], rows)


@pytest.mark.parametrize("line,who,want", [
    ("妹妹叫佟芷兮", "妹妹", [("妹妹", SIS)]), ("我妹是佟芷兮，在利兹读书", "妹", [("妹", SIS)]), ("佟芷兮是我妹妹", "妹妹", [("妹妹", SIS)]),
    # 没说是他的谁的、句子里没有那个称呼的：不算。从字里不猜（「老板是佟芷兮的老公」里她不是老板）
    ("老板是佟芷兮的老公", None, []), ("妹妹是佟芷兮的同学", None, []), ("导师是佟芷兮推荐的", None, []), ("女儿是佟芷兮的学生", None, []), ("房东是佟芷兮的舅舅", None, []), ("佟芷兮对虾过敏", "妹妹", []), ("妹妹叫佟芷兮", None, [])])
def test_who_a_line_says_someone_is(line, who, want):
    """谁是他的谁，照本机模型说的（values 里的 who）。"""
    got = memory.check_values(vals((SIS, "人物", who)), line)
    assert said({"line": line, "values": got}) == want


def test_one_person_under_every_name():
    w = known(("妹妹叫佟芷兮", SIS, "妹妹"), ("老婆叫张薇", "张薇", "老婆"), rows=[["张薇", "薇薇", "Wei Zhang"], ["刘建国", "刘叔"]])
    assert {w.of(x) for x in ("我妹", "妹妹", "我妹妹", SIS)} == {SIS} and {w.of(x) for x in ("太太", "老婆", "薇薇", "Wei Zhang")} == {"张薇"}
    assert w.also(["妹妹"]) == [SIS] and w.also(["薇薇"]) == ["老婆", "张薇", "Wei Zhang"] and w.also(["朋友"]) == []
    assert not w.same("我妈", "我妹") and not w.same("", "")


def test_two_of_them_and_it_is_not_said_which():
    """两个妹妹、大姐二姐：只说「我妹」「姐姐」，不知道是哪一个，不当成谁；还没到日子的、像的同一个人写了两样的，照实。"""
    two = known(("妹妹叫佟芷兮", SIS, "妹妹"), ("妹妹叫佟芷若", "佟芷若", "妹妹"))
    assert two.of("我妹") == "妹" and two.also(["妹妹"]) == []
    sisters = known(("大姐叫佟芷兮", SIS, "大姐"), ("二姐叫佟芷若", "佟芷若", "二姐"))
    assert (sisters.of("姐姐"), sisters.of("大姐"), sisters.of("二姐")) == ("姐", SIS, "佟芷若")
    assert known(("妹妹叫芷兮", "芷兮", "妹妹"), ("佟芷兮是我妹妹", SIS, "妹妹")).of("我妹") == SIS
    assert known(("老板是李明（2099 年 9 月 1 日起）", "李明", "老板")).of("老板") == "老板"


def test_the_same_thing_said_of_the_same_person():
    w = known(("妹妹叫佟芷兮", SIS, "妹妹"))
    for a, b, want in (("我妹对虾过敏", "佟芷兮对虾过敏", True), ("我妹也对虾过敏", "佟芷兮对虾过敏", True), ("我妹对虾过敏", "佟芷兮对花生过敏", False), ("对虾过敏", "佟芷兮对虾过敏", False), ("我妈对虾过敏", "佟芷兮对虾过敏", False)):
        assert remember.same_said(person(a), person(b, SIS), w) is want, (a, b)
    assert not remember.apart(person("我妹住在利兹"), person("佟芷兮住在布里斯托", SIS), w) and remember.apart(person("我妹住在利兹"), person("王芳住在布里斯托", "王芳"), w)
    assert remember.renamed("佟芷兮住在布里斯托", "我妹住在利兹", w) == "我妹住在布里斯托" and remember.renamed("我的妹妹住在布里斯托", "佟芷兮住在利兹", w) == "佟芷兮住在布里斯托"
    assert remember.renamed("王芳住在布里斯托", "我妹住在利兹", w) == "王芳住在布里斯托"


# ───────────── 真的入口、真的数据库 ─────────────

def sister(lh, more: str = "佟芷兮住在布里斯托") -> str:
    conv = uid()
    turn(lh, conv, 1, "我妹妹叫佟芷兮", remember=True, heard=[fact("妹妹叫佟芷兮", "家人和朋友", (SIS, "人物", "妹妹"))])
    turn(lh, conv, 2, more, remember=True, heard=[fact(more, "家人和朋友", (SIS, "人物"))])
    return conv


@pytest.mark.parametrize("found", ["f2", None])
def test_what_changed_for_her_replaces_what_was_known_under_her_name(lh, env, found):  # noqa: F811
    """记的是佟芷兮住在哪，他说的是「我妹」搬了：换掉那一条，模型没指出是哪一条，也问得到那一条；问模型的时候，两句里写成一个叫法。"""
    sister(lh)
    note = turn(lh, uid(), 1, "我妹搬到利兹了", remember=True, heard=[fact("妹妹住在利兹", "家人和朋友", replaces=found)])
    assert "妹妹住在布里斯托" in lh.local.asked(SWAP)[-1]
    if found:
        assert active(heads(env)) == ["妹妹叫佟芷兮", "妹妹住在利兹"] and "换掉了以前记的「佟芷兮住在布里斯托」" in note
    else:
        assert "佟芷兮住在布里斯托" in note


def test_the_same_thing_is_not_kept_twice(lh, env):  # noqa: F811
    sister(lh, "佟芷兮对虾过敏")
    note = turn(lh, uid(), 1, "我妹对虾过敏", remember=True, heard=[fact("妹妹对虾过敏", "健康")])
    assert active(heads(env)) == ["妹妹叫佟芷兮", "佟芷兮对虾过敏"] and "这件事以前就记着" in note


def test_someone_else_is_someone_else(lh, env):  # noqa: F811
    sister(lh, "佟芷兮对虾过敏")
    turn(lh, uid(), 1, "我妈对虾过敏", remember=True, heard=[fact("妈妈对虾过敏", "健康", replaces="f2")])
    assert sorted(active(heads(env))) == ["佟芷兮对虾过敏", "妈妈对虾过敏", "妹妹叫佟芷兮"]
    turn(lh, uid(), 1, "我也对虾过敏", remember=True, heard=[fact("对虾过敏", "健康", replaces="f2")])
    assert sorted(active(heads(env))) == ["佟芷兮对虾过敏", "妈妈对虾过敏", "妹妹叫佟芷兮", "对虾过敏"]
    turn(lh, uid(), 1, "不是我妈，是我爸对虾过敏", remember=True, heard=[fact("爸爸对虾过敏", "健康", replaces="f3")])
    assert sorted(active(heads(env))) == ["佟芷兮对虾过敏", "妹妹叫佟芷兮", "对虾过敏", "爸爸对虾过敏"]


def test_the_answer_is_told_who_she_is(lh, env):  # noqa: F811
    """挑中的只有「佟芷兮爱喝乌龙茶」：「妹妹叫佟芷兮」一起给，云端才知道说的是他妹妹。问起妹妹，查得到写着她名字的。"""
    c = lh.client()
    for line in ("妹妹叫佟芷兮", "佟芷兮爱喝乌龙茶"):
        say(lh, c, line, [fact(line, "家人和朋友", (SIS, "人物", "妹妹"))])
    lh.local.prepare = lambda text: {**picks_all_facts(text), "facts": ["f2"]}
    ask(lh, c, "我妹爱喝什么")
    got = cloud_user(lh)
    [code] = set(re.findall(r"妹妹叫(<人物\d+>)", got))
    assert f"{code}爱喝乌龙茶" in got
    assert [f["line"] for f in env.r.get("/v1/memory/facts", q="我妹")["facts"]] == ["妹妹叫佟芷兮", "佟芷兮爱喝乌龙茶"]


@pytest.mark.parametrize("line", ["老板是佟芷兮的老公", "妹妹是佟芷兮的同学", "房东是佟芷兮的舅舅"])
def test_somebody_else_of_hers_is_not_her(lh, env, line):  # noqa: F811
    """「老板是佟芷兮的老公」：老板和佟芷兮是两个人，说老板的事不当成说她的，她的那一条不动。"""
    role = line.split("是")[0]
    turn(lh, uid(), 1, line, remember=True, heard=[fact(line, "家人和朋友", (SIS, "人物"))])
    turn(lh, uid(), 1, "佟芷兮对虾过敏", remember=True, heard=[fact("佟芷兮对虾过敏", "健康", (SIS, "人物"))])
    turn(lh, uid(), 1, f"{role}对虾过敏", remember=True, heard=[fact(f"{role}对虾过敏", "健康", replaces="f2")])
    assert sorted(active(heads(env))) == sorted([line, "佟芷兮对虾过敏", f"{role}对虾过敏"])


def test_an_earlier_line_is_looked_at_once_more(lh, env):  # noqa: F811
    """以前记下的一句，没问过那个人是他的谁：后台再问一次，只补这一样；没答成的，填好的名字还在，也不去打扰他。"""
    line, old = "妹妹叫佟芷兮", [{"value": SIS, "type": "人物"}]
    with memory.locked(env.pool) as conn, conn.transaction():
        memory.append(lh.app.memory_files(), conn, [memory.new("chat.fact", "f1", line, "家人和朋友", old, {"by": "written"}, None, {"by": "written"}, ledger.now_ms(), hush=False)])
    lh.local.answers[FILL] = {"lines": []}
    assert memory.fill(lh.app.memory_files(), lh.app.assistant) == [] and heads(env)["f1"]["values"] == old
    lh.local.answers[FILL] = {"lines": [{"id": "f1", "values": vals((SIS, "人物", "妹妹"))}]}
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    assert heads(env)["f1"]["values"] == vals((SIS, "人物", "妹妹"))
    n = len(lh.local.asked(FILL))
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    assert len(lh.local.asked(FILL)) == n
