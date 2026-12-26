"""人名和称呼按明确索引补充检索，只用合成材料。"""

from __future__ import annotations

import re

import pytest
from test_secretary import FILL, SWAP, uid
from test_secretary_learn import cloud_user, heads
from test_secretary_memory import ask, fact, fill_from, lh, picks_all_facts, say, vals  # noqa: F401
from test_secretary_remembered import active, turn

from local_helper.secretary import ledger, memory
from local_helper.secretary.people import aliases, said

SIS = "佟芷兮"


@pytest.mark.parametrize("line,who,want", [
    ("妹妹叫佟芷兮", "妹妹", [("妹妹", SIS)]), ("我妹是佟芷兮，在利兹读书", "妹", [("妹", SIS)]), ("佟芷兮是我妹妹", "妹妹", [("妹妹", SIS)]),
    # 没说是他的谁的、句子里没有那个称呼的：不算。从字里不猜（「老板是佟芷兮的老公」里她不是老板）
    ("老板是佟芷兮的老公", None, []), ("妹妹是佟芷兮的同学", None, []), ("导师是佟芷兮推荐的", None, []), ("女儿是佟芷兮的学生", None, []), ("房东是佟芷兮的舅舅", None, []), ("佟芷兮对虾过敏", "妹妹", []), ("妹妹叫佟芷兮", None, [])])
def test_who_a_line_says_someone_is(line, who, want):
    """谁是他的谁，照本机模型说的（values 里的 who）。"""
    got = memory.check_values(vals((SIS, "人物", who)), line)
    assert said({"line": line, "values": got}) == want


def test_one_person_under_every_name():
    facts = [{"values": vals((SIS, "人物", "妹妹"), ("张薇", "人物", "老婆"))}]
    rows = [["张薇", "薇薇", "Wei Zhang"], ["刘建国", "刘叔"]]
    assert aliases(["妹妹"], facts, rows) == [SIS]
    assert aliases([SIS], facts, rows) == ["妹妹"]
    for word in ["老婆", "薇薇", "Wei Zhang"]:
        assert set(aliases([word], facts, rows)) == {"老婆", "张薇", "薇薇", "Wei Zhang"} - {word}
    assert aliases(["我妈", "我妹", "我妹妹", "朋友", "太太"], facts, rows) == []
    assert aliases(["我妹"], facts, [*rows, [SIS, "我妹", "我妹妹"]]) == [SIS, "我妹妹", "妹妹"]


def test_two_of_them_and_it_is_not_said_which():
    two = [{"values": vals((SIS, "人物", "妹妹"), ("佟芷若", "人物", "妹妹"))}]
    assert aliases(["我妹"], two, []) == []
    assert aliases(["妹妹"], two, []) == [SIS, "佟芷若"]
    assert aliases([SIS], two, []) == ["妹妹"]  # 不能沿同一称谓再扩到另一个人
    sisters = [{"values": vals((SIS, "人物", "大姐"), ("佟芷若", "人物", "二姐"))}]
    assert aliases(["姐姐"], sisters, []) == []
    assert aliases(["大姐"], sisters, []) == [SIS]
    assert aliases(["二姐"], sisters, []) == ["佟芷若"]
    assert aliases(["妹妹"], [*two, {"values": vals(("芷兮", "人物", "妹妹"))}], []) == [SIS, "佟芷若", "芷兮"]


def test_full_sentences_are_not_identity_claims():
    facts = [{"values": vals((SIS, "人物", "妹妹"))}]
    rows = [[SIS, "我妹"]]
    for word in ["我妹对虾过敏", "我妹也对虾过敏", "佟芷兮对虾过敏", "佟芷兮对花生过敏", "对虾过敏", "我妈对虾过敏",
                 "我妹住在利兹", "佟芷兮住在利兹", "佟芷兮住在布里斯托", "王芳住在布里斯托", "我的妹妹住在布里斯托"]:
        assert aliases([word], facts, rows) == []
    assert aliases(["我妹", "对虾过敏"], facts, rows) == [SIS, "妹妹"]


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
