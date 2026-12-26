"""他用平常的话说「没说几点就定在几点」：照办、问一句他答「对」就照办，或者告诉他还没照着办、哪几个字没读准；没有一条一声不响，也不拿丢了条件的一句问他（remember.Hear._followed、rules.unfound）。
tests/vectors/clock-wordings.json：编的 24 句，found、orders 是本机模型（qwen4-35b-a3b，2026-12-26）真的回答，how、want 是手写的。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_secretary import STANDING, uid
from test_secretary_learn import heads
from test_secretary_memory import fact, habit, lh, say  # noqa: F401
from test_secretary_orders_kept import reads
from test_secretary_proactive import local, proactive  # noqa: F401
from test_secretary_remembered import active, kept, turn
from test_secretary_rules_beside import governs
from test_secretary_scope import at, remind

from local_helper.secretary import memory, rules

SAID = json.loads((Path(__file__).parent / "vectors/clock-wordings.json").read_text())
KITCHEN = SAID[0]


def hear(lh, x: dict, conv: str) -> str:  # noqa: F811
    """他说了那一句，本机模型两处都照当时的回答。"""
    reads(lh, *x["orders"], rest=x["rest"])
    note = turn(lh, conv, 1, x["text"], remember=True, heard=[{**(habit if f["kind"] == memory.HABIT else fact)(f["line"], *([] if f["kind"] == memory.HABIT else ["其他"])), **({"rule": f["rule"]} if f["rule"] else {})} for f in x["found"]])
    lh.local.answers.pop(STANDING)
    return note


@pytest.mark.parametrize("x", SAID, ids=[f"{n}-{x['how']}" for n, x in enumerate(SAID)])
def test_every_wording_ends_in_the_rule_a_question_or_a_word_to_him(lh, env, x):  # noqa: F811
    conv = uid()
    note, now = hear(lh, x, conv), governs(env)
    if x["how"] == "照办":
        assert [*now.values()] == [x["want"]] and "还没照着办" not in note, note
    elif x["how"] == "照这一句办":                    # 说清楚了、只是换了说法：不问，当场照办，两句都告诉他
        assert [*now.values()] == [x["want"]] and "吗？" not in note and "还没照着办" not in note, note
        assert f"：{[*now][0]}（" in note and f"你说的是「{x['text'].rstrip('。')}」，我照上面这一句办，不对就说一声。" in note, note
    elif x["how"] == "告诉":
        assert "还没照着办" in note and "对吗？" not in note and not any(now.values()) and all(w in "；".join(now) for w in x["want"]), (note, now)
    else:
        assert now == {} and "？" not in note and "没记成以后照办的" in note, note


def test_the_next_reminder_follows_a_clear_order_at_once(lh, env):  # noqa: F811
    """他说清楚了的：下一条周日倒厨余垃圾、没说几点的，九点半，中间不用他再答什么；周三的、别的事、以前建好的不归它管。"""
    conv, c, d = uid(), lh.client(), datetime.now().astimezone() + timedelta(days=1)
    sunday, wednesday = (f"{x.month}月{x.day}号" for x in (d + timedelta(days=(n - d.weekday()) % 7) for n in (6, 2)))
    same = {rules.topic(KITCHEN["want"]["on"]): "是"}
    (before,) = remind(lh, c, "倒厨余垃圾", sunday)
    hear(lh, KITCHEN, conv)
    after = [r for r in remind(lh, c, "把厨余垃圾倒了", sunday, same)]
    others = [*remind(lh, c, "倒厨余垃圾桶", wednesday, same), *remind(lh, c, "给狗剪指甲", sunday)]
    assert [at(env, r) for r in (before, *after)] == ["09:00", "09:30"] and {at(env, r) for r in others} == {"09:00"}


NARROWER = {**KITCHEN, "text": KITCHEN["text"].replace("周末", "")}


@pytest.mark.parametrize("answer,keeps", [("对", True), ("不对", False), ("不用了", False), ("对，但是九点", False), ("对吗", False), ("他说对", False)])
def test_a_scope_he_never_said_is_asked_not_followed(lh, env, answer, keeps):  # noqa: F811
    """模型替他写的一句多出了他没说的哪几天：不当场照办，问一句；他整句答「对」才记它、照着办。"""
    conv = uid()
    note = hear(lh, NARROWER, conv)
    assert governs(env) == {} and note.count("对吗？") == 1 and f"「{NARROWER['text']}」" in note and "周末" in note, note
    turn(lh, conv, 2, answer)
    assert (KITCHEN["want"] in governs(env).values()) == keeps


@pytest.mark.parametrize("his,line,more", [
    ("我没说几点的话就九点半", "没说几点的提醒都定在九点半", 0), ("我没说几点的话就九点半", "周末没说几点的提醒都定在九点半", 1), ("我没说几点的话就九点半", "学习的提醒，没说几点的都定在九点半", 1),
    ("以后周末练琴的，我没说几点就九点半", "周末练琴的提醒，没说几点的都定在九点半", 0), ("工作日我没说几点就九点半", "周一没说几点的提醒都定在九点半", 1), ("没说几点的默认十点，周日除外", "没说几点的提醒默认十点，周日除外", 0)])
def test_a_scope_he_never_said_is_seen(his, line, more):
    assert len(rules.added(his, line)) == more


@pytest.mark.parametrize("his,line,lost", [
    ("我在的时候没说几点的提醒定九点", "没说几点的提醒定九点", 1), ("他来那天没说几点就定九点", "没说几点就定九点", 1), ("除了周五，没说几点的定九点", "周五没说几点的提醒定九点", 1),
    ("提醒我缴费的没说几点就下午两点", "没说几点的提醒定在下午两点", 1), ("周三没说几点的定九点", "没说几点的提醒定在九点", 1), ("我不上班的时候没说几点就九点", "我上班的时候没说几点就九点", 1),
    ("没说几点的都定在早上", "没说几点的提醒都定在早上 8 点", 1), ("以后没说几点的提醒放到九点半，出差那几天别管", "没说几点的提醒定在九点半", 1), ("晚上练琴没说几点就九点", "练琴没说几点就九点", 1),
    ("以后没说几点的话，就定在九点", "没说几点的提醒都定在九点", 0), ("要是我没说几点，都放晚上七点吧", "没说几点的提醒定在晚上七点", 0)])
def test_a_lost_condition_is_seen(his, line, lost):
    assert len(rules.unfound(his, line)) == lost


def test_a_ban_with_a_condition_nobody_could_read_is_not_silent(lh, env):  # noqa: F811
    """不许的一句，带着程序认不出的条件：照他说的记着，也告诉他还没照着办。"""
    line = "出差的时候晚上九点以后别找我"
    note = turn(lh, uid(), 1, line, remember=True, heard=[{**habit(line), "rule": {**rules.NONE, "kind": "hours", "end": 21}}])
    assert active(heads(env)) == [line] and (kept(env)["made"] and governs(env)[line] is not None or "还没照着办" in note), note
