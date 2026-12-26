"""条件、例外、期限、并列事项在一次结构化决策后的持久性。"""

from datetime import timedelta

import pytest
from test_agent_kernel import accepted, commit, create, lh, plan
from test_secretary import FILL
from test_secretary_memory import heads
from test_secretary_rules import at, filled, on, preference

from local_helper.inference import BadAnswer
from local_helper.secretary import learn, memory, period, rules, standing

EIGHT = "没说几点的提醒都定在晚上 8 点"


@pytest.mark.parametrize("beside", ["我妈的事", "我出差那几天", "我老婆的还是照旧", "我妈说太晚了", "我那边的", "先这么试几天"])
@pytest.mark.parametrize("sep", ["，", "。"])
@pytest.mark.parametrize("field", ["on", "but"])
def test_a_missing_condition_or_exception_never_widens_to_a_default(beside, sep, field):
    text = EIGHT + sep + beside
    raw = at("time", "20:00")
    item = filled(raw, **{field: beside})
    with pytest.raises(ValueError, match="missing_scope"):
        standing.check(item, text)
    scope = {"about": beside} if field == "on" else {"but": {"about": beside}}
    scoped = filled({**raw, "on": scope}, **{field: beside})
    terms, actual = standing.check(scoped, text)
    assert terms[field] == beside and actual == {**raw, "on": scope}
    ordinary = {"id": "h1", "line": "默认", "rule": at("time", "08:00")}
    special = {"id": "h2", "line": text, "rule": actual}
    for match in (rules.YES, rules.NO):
        result = rules.choose([ordinary, special], period.today(), {"h2": match})
        assert result.habit == (special if (field == "on") == (match == rules.YES) else ordinary)


@pytest.mark.parametrize("tail", ["因为我妈的药要饭后吃", "明天我要早起", "下周起我上早班", "先说这一件", "。明天几点开会", "\n把昨天的会议总结一下"])
def test_other_words_do_not_cancel_or_date_the_rule(lh, tail):
    device = lh.client().device_id
    turn = accepted(lh, device, EIGHT + tail)
    result = commit(lh, turn, plan(preference(EIGHT, "20:00"), create("独立任务")))
    assert result.code == "ok" and result.evidence["question"] is None
    assert [x["tool"] for x in result.evidence["effects"]] == ["remember", "remind"]
    [h] = heads(lh.env).values()
    assert h["line"] == EIGHT and h["terms"]["preference"] == at("time", "20:00")
    assert period.spans(h["line"]) == (None, None)


@pytest.mark.parametrize("scope", [
    {"about": "学习", "except_about": "考试"},
    {"days": [2, 4], "except_days": [2, 4]},
    {"except_days": [1, 1]}, {"days": [False]}, {"days": [7]}, {"except_days": []}])
def test_invalid_scope_is_not_dropped(scope):
    with pytest.raises(ValueError):
        standing.check(filled(at("time", "21:15"), **scope), "学习时，考试除外")


@pytest.mark.parametrize("about", ["我出差那几天", "我值夜班那几天"])
@pytest.mark.parametrize("rule", [{"kind": "daily", "n": 0}, {"kind": "hours", "start": 16, "end": 23}])
def test_conditional_ban_is_never_a_global_window(about, rule):
    item = filled(rule, on=about, about=about)
    with pytest.raises(ValueError, match="invalid_rule"):
        standing.check(item, about)
    item["rule"] = rules.NONE
    terms, value = standing.check(item, about)
    assert value is None and terms == {"kind": standing.BAN, "on": about, "but": None, "enforcement": "recorded"}


def test_days_and_exceptions_are_computed_without_changing_the_requested_hour():
    item = filled(at("time", "20:00"), days=[1, 3, 5], except_days=[1, 5], on="隔日", but="另两天")
    _, got = standing.check(item, "隔日，另两天除外")
    assert got == on(at("time", "20:00"), [3])


def test_manual_entry_one_decision_and_no_overwrite_by_subsequent_fill(lh):
    files = lh.app.memory_files()
    topic = "海潮"
    line = f"另一个写法 • {topic} ⌘"
    files.habits.write_text(f"- {line}\n")
    want = on(at("time", "13:37"), [1, 3, 6], topic)
    lh.local.answers[FILL] = {"lines": [{"id": "h1", "values": [], **filled(want, on=topic)}]}
    lh.app.sync_memory()
    lh.app.fill_memory()
    [entry] = heads(lh.env).values()
    assert entry["line"] == line and entry["rule"] == want and entry["terms"]["on"] == topic
    assert len(lh.local.asked(FILL)) == 1
    lh.local.answers[FILL] = {"lines": [{"id": "h1", "values": [], **filled(at("time", "08:15"))}]}
    lh.app.fill_memory()
    assert entry == heads(lh.env)["h1"] and len(lh.local.asked(FILL)) == 1


@pytest.mark.parametrize("bad", ["lost", "missing", "duplicate", "unknown"])
def test_invalid_fill_does_not_apply_a_partial_rule_or_make_memory_sendable(lh, bad):
    files = lh.app.memory_files()
    line = "训练以外，照前一天处理"
    files.habits.write_text(f"- {line}\n")
    item = {"id": "h1", "values": [], **filled(at("time", "08:15"))}
    if bad == "lost":
        item["terms"]["but"] = "训练"
    elif bad == "missing":
        del item["rule"]
    elif bad == "unknown":
        item["id"] = "h9"
    lh.local.answers[FILL] = {"lines": [item, item] if bad == "duplicate" else [item]}
    lh.app.sync_memory()
    lh.app.fill_memory()
    [entry] = heads(lh.env).values()
    assert entry["line"] == line and entry["rule"] is None and entry["values"] is None and entry["terms"] is None
    assert entry["tries"] == 1
    lh.local.answers[FILL] = {"lines": [{"id": "h1", "values": [], **filled(at("time", "08:15"), but="训练", except_about="训练")}]}
    lh.app.fill_memory()
    assert heads(lh.env)["h1"]["rule"]["on"] == {"but": {"about": "训练"}}


@pytest.mark.parametrize("rule", [{"kind": "daily", "n": 0}, {"kind": "daily", "n": 1}, at("time", "20:00")])
def test_until_a_day_is_not_every_week(lh, rule):
    device = lh.client().device_id
    end = period.today() + timedelta(days=7)
    new = dict(preference("限期的规则", "20:00", ends=end.isoformat()), rule=rule)
    if rule["kind"] == "daily":
        new["kind"] = "ban"
    commit(lh, accepted(lh, device), plan(new))
    [e] = heads(lh.env).values()
    assert period.spans(e["line"]) == (None, end)
    assert e["terms"]["preference"] == rule
    if rule["kind"] == "daily":
        assert rules.daily([e], 5, end - timedelta(days=1))[0] == rule["n"]
        assert rules.daily([e], 5, end)[0] == 5


def test_equal_titles_are_distinct_until_the_agent_selects_ids():
    def case(label):
        return learn.Case(label, "同名任务", "原决定", "理由", "改动", None, 1, at("time", "13:37"))
    me, a, b = map(case, ("a", "b", "c"))
    single = learn.offered(me, [a, b])
    assert single.cases == [me] and not single.kind
    selected = learn.offered(me, [a, b], {"same": ["c2"], "about": "先例 # 異構"})
    assert selected.cases == [b, me]
    line, rule, _, _ = learn.sentence(selected)
    assert rule == on(at("time", "13:37"), about="先例 # 異構")
    card = learn._card("rule:time", line, "示例", ["a", "c"], set(), rule=rule)
    assert card["payload"]["rule"] == rule

@pytest.mark.parametrize("same", [["c2", "d1"], ["c1", "c1"], ["c2", ["c1"]], ["c2", "c9"]])
def test_learn_selection_preserves_the_decision_or_rejects_it_in_full(same):
    answer = {"kind": "pattern", "about": "「原始主题」", "same": same, "on": None, "but": None, "until": None}
    shown = ["c1", "d1", "c2"]
    if same == ["c2", "d1"]:
        assert learn.check(answer.copy(), shown) == answer
    else:
        with pytest.raises(BadAnswer):
            learn.check(answer, shown)
