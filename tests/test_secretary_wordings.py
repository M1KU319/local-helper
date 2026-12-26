"""冻结旧例的文字及预期，以结构化模拟决定验证作用范围、原文保存和无多余确认。"""

import json
from datetime import date
from pathlib import Path

import pytest
from test_agent_kernel import accepted, commit, create, lh, plan
from test_secretary_memory import heads
from test_secretary_orders_kept import ban
from test_secretary_rules import at, filled

from local_helper.secretary import memory, rules, standing

SAID = json.loads((Path(__file__).parent / "vectors/clock-wordings.json").read_text())


@pytest.mark.parametrize("case", SAID, ids=[f"{n}-{x['how']}" for n, x in enumerate(SAID)])
def test_scope_and_evidence_for_each_frozen_example(case):
    line = case["text"]
    expected = case["want"]
    if isinstance(expected, dict):
        item = filled(expected)
        terms, rule = standing.check(item, line)
        assert rule == expected and rules.known(rule) == expected
        if rule["kind"] in ("hours", "daily"):
            assert terms["enforcement"] == "enforced"
        if "on" in rule:
            e = {"id": "h1", "rule": rule, "line": line}
            for weekday in range(7):
                day = date(2040, 1, 2 + weekday)
                result = rules.choose([e], day, {"h1": rules.YES})
                assert (result.habit == e) == (day.weekday() in rules.weekdays(expected["on"]))
    elif expected:
        # 只有待核实原文时，完整保留引文，不让不确定的条件变成无条件规则。
        terms, value = standing.check({"rule": rules.NONE, "terms": {**standing.NONE, "kind": standing.DO}}, line)
        assert value is None and all(word in line for word in expected)
        assert not terms.get("enforcement")
    else:
        assert case["how"] == "不记"
        assert not plan().actions


def test_only_selected_scope_applies_to_existing_and_future_reminders(lh):
    device = lh.client().device_id
    commit(lh, accepted(lh, device), plan(create("已有", at="2040-06-01T11:00")))
    text = SAID[0]["text"]
    c = lh.client()
    from test_secretary import FILL
    item = {"id": "h1", "values": [], **filled(SAID[0]["want"])}
    lh.local.answers[FILL] = {"lines": [item]}
    key = c.remember("habit", text)["id"]
    lh.app.fill_memory()
    h = heads(lh.env)[key]
    assert h["line"] == text and h["rule"] == SAID[0]["want"]
    turn = accepted(lh, device)
    assert next(e for e in turn[1].context["memory"] if e["id"] == key)["rule"] == h["rule"]
    result = commit(lh, turn, plan(create("倒厨余垃圾", at="2040-06-03T09:30"),
                                   create("倒厨余垃圾", at="2040-06-06T08:30"), create("其他", at="2040-06-03T08:30")))
    assert not result.evidence["question"] and len(result.evidence["effects"]) == 3
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 4


@pytest.mark.parametrize("topic", ["上班的时候", "他来那天", "周五", "缴费", "周三", "我不上班的时候", "出差那几天", "练琴"])
def test_an_unrepresented_condition_does_not_become_global(topic):
    with pytest.raises(ValueError, match="missing_scope"):
        standing.check(filled(at("time", "09:00"), on=topic), f"{topic}没说几点的提醒定九点")


@pytest.mark.parametrize("topic", ["周末", "学习", "周一", "练琴", "周日"])
def test_fabricated_quotes_do_not_authorize_a_rule(topic):
    with pytest.raises(ValueError, match="invalid_quote"):
        standing.check(filled(at("time", "09:30"), about=topic), "我没说几点的话就九点半")


def test_unresolved_ban_is_shown_and_never_silently_executed(lh):
    text = "出差的时候晚上九点以后别找我"
    result = commit(lh, accepted(lh, lh.client().device_id, text), plan(ban(text, enforcement="recorded")))
    [h] = heads(lh.env).values()
    assert h["line"] == text and memory.banned(h) and "未自动执行" in memory.told(h)
    assert result.evidence["effects"][0]["enforcement"] == "recorded" and h["rule"] is None
