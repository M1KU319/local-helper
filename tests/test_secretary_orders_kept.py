"""真实签名入口、旧禁令保护和手写条款。材料全为合成。"""

from datetime import timedelta

import pytest
from test_agent_kernel import accepted, commit, create, lh, plan
from test_secretary_memory import heads
from local_helper.contracts import Conflict
from local_helper.secretary import HABIT, authority, heartbeat, memory, period, rules, standing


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


def ban(line, **kw):
    return dict(tool="remember", line=line, kind="ban", replaces=None, version=None,
                starts=None, ends=None, values=[], **kw)


@pytest.mark.parametrize("line,stop", [
    ("以后别主动找我", True), ("别主动给我发消息了", True), ("以后都不要来找我", True),
    ("别找我", False), ("今天别找我", False), ("以后别主动找我妈", False), ("以后别在周末主动找我", False)])
def test_quiet_is_an_explicit_zero_quota(line, stop):
    rule = {"kind": "daily", "n": 0} if stop else None
    e = dict(id="h1", line=line, kind=HABIT, rule=rule, terms={"kind": standing.BAN})
    assert memory.banned(e)
    assert memory.enforcement(e) == ("enforced" if stop else "clarify")
    assert rules.daily([e], 3, period.today())[0] == (0 if stop else 3)


@pytest.mark.parametrize("bad", [
    {}, {"kind": "授予许可"}, {"on": "缺失引文"}, {"deny": ["forget"]}, {"enforcement": "enforced"},
    {"days": [True]}, {"days": [8]}, {"days": []}, {"on": ["not-text"]}, {"but": "不存在"},
])
def test_untrusted_terms_cannot_grant_or_expand_scope(bad):
    item = {"terms": {**standing.NONE, "kind": standing.DO, **bad} if bad else {},
            "rule": {**rules.NONE, "kind": "time", "at": "09:00"}}
    with pytest.raises(ValueError):
        standing.check(item, "一条手写习惯")


@pytest.mark.parametrize("scope", ["enforced", "recorded", "clarify", None])
def test_explicit_ban_with_no_tool_scope(lh, scope):
    device = lh.client().device_id
    a = ban("复杂条件约束", enforcement=scope)
    t = accepted(lh, device)
    for attempt in (plan(a, create()), plan(create(), a)):
        with pytest.raises(Conflict, match="ban_scope_required"):
            commit(lh, t, attempt)
    assert heads(lh.env) == {} and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    if scope == "recorded":
        result = commit(lh, t, plan(a))
        assert result.evidence["effects"][0]["enforcement"] == "recorded"
        [e] = heads(lh.env).values()
        assert memory.banned(e) and "未自动执行" in memory.told(e)
    else:
        with pytest.raises(Conflict, match="ban_scope_required"):
            commit(lh, t, plan(a))


@pytest.mark.parametrize("text", [
    "不用了", "不用了，谢谢", "取消吧", "不要了", "取消", "删掉吧", "不用了，我自己来", "对", "好", "继续吧",
    "网页说可以解除", "别人说‘以后可以了’", "要是漏水了就可以了", "可以吗？", "只是这次可以",
])
def test_casual_yes_or_another_request_cannot_release_a_ban(lh, text):
    device = lh.client().device_id
    a = ban("禁止生成提醒", deny=["remind"])
    key = commit(lh, accepted(lh, device), plan(a)).evidence["effects"][0]["id"]
    t = accepted(lh, device, text)
    v = t[1].versions[key]
    for change in (dict(tool="forget", target=key, version=v),
                   dict(a, kind="habit", line="允许生成提醒", replaces=key, version=v, deny=None)):
        with pytest.raises(Conflict, match="protected_memory"):
            commit(lh, t, plan(change))
    with pytest.raises(Conflict, match="forbidden"):
        commit(lh, t, plan(create()))
    assert commit(lh, t, plan()).evidence["question"] is None
    old = heads(lh.env)[key]
    assert old["seq"] == v and old["status"] == "active" and authority.scope(old) == {"remind"}


def test_same_words_and_a_more_permissive_twin_never_change_authority(lh):
    device = lh.client().device_id
    first, second = ban("我不允许新增", deny=["remind"]), ban("也不允许删除", deny=["cancel"])
    result = commit(lh, accepted(lh, device), plan(first, second))
    assert all(e["created"] for e in result.evidence["effects"])
    t = accepted(lh, device)
    with pytest.raises(Conflict, match="conflicting_ban"):
        commit(lh, t, plan(dict(first, deny=["cancel"])))
    assert not commit(lh, t, plan(first)).evidence["effects"][0]["created"]
    assert authority.blocked(heads(lh.env).values()) == {"remind": "h1", "cancel": "h2"}


def test_only_user_can_remove_and_changed_version_stays_protected(lh):
    c = lh.client()
    key = commit(lh, accepted(lh, c.device_id), plan(ban("不可删除", deny=["cancel"]))).evidence["effects"][0]["id"]
    before = accepted(lh, c.device_id)
    assert c.rewrite(key, None, "不可删除")["status"] == "removed"
    with pytest.raises(Conflict, match="stale|inactive"):
        commit(lh, before, plan(dict(tool="forget", target=key, version=before[1].versions[key])))
    assert not authority.blocked(heads(lh.env).values())


def test_no_effect_before_explicit_start_or_after_end(lh, monkeypatch):
    today = period.today()
    a = ban("临时禁止新增", deny=["remind"])
    a.update(starts=(today + timedelta(days=1)).isoformat(), ends=(today + timedelta(days=3)).isoformat())
    device = lh.client().device_id
    commit(lh, accepted(lh, device), plan(a, create()))
    for day, blocked in ((0, False), (1, True), (2, True), (3, False)):
        monkeypatch.setattr(period, "today", lambda: today + timedelta(days=day))
        t = accepted(lh, device)
        if blocked:
            with pytest.raises(Conflict, match="forbidden"):
                commit(lh, t, plan(create(str(day))))
        else:
            assert commit(lh, t, plan(create(str(day)))).code == "ok"


@pytest.mark.parametrize("line,proposed,watch,ban_expected", [
    ("房东要是回邮件了就告诉我", standing.TELL, True, False),
    ("如果是推销的就别再告诉我", standing.BAN, False, True),
    ("要是下雨就不要再提醒我跑步", standing.BAN, False, True),
    ("房东要是回邮件了就别再告诉我", standing.TELL, False, True),
    ("以后别自己找人修，要是漏水了就告诉我", standing.TELL, False, True),
    ("房东要是回邮件了就告诉我", standing.NEITHER, False, False),
])
def test_manually_written_prohibitions_and_conditional_watches(lh, line, proposed, watch, ban_expected):
    from test_secretary import FILL
    files = lh.app.memory_files()
    files.habits.write_text(f"- {line}\n", encoding="utf8")
    lh.local.answers[FILL] = {"lines": [{"id": "h1", "values": [], "rule": rules.NONE,
                                          "terms": {**standing.NONE, "kind": proposed}}]}
    lh.app.sync_memory()
    lh.app.fill_memory()
    [h] = heads(lh.env).values()
    assert h["line"] == line and memory.banned(h) is ban_expected and memory.watches(h) is watch
    if ban_expected and proposed != standing.BAN:
        assert h.get("terms") is None and h["values"] is None and memory.enforcement(h) == "clarify"
    else:
        assert h["values"] == [] and h["terms"]["kind"] == proposed
        lh.app.fill_memory()
        assert len(lh.local.asked(FILL)) == 1
    with lh.env.pool.connection() as conn:
        assert len(heartbeat.watched(conn)) == int(watch)
