"""事情变了（local_helper/secretary/period.py，docs/秘书后台.md「它记住什么」）：从哪天起才这样、从哪天起不是了，以前的留着、写明是以前的。人和事全是编的。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from test_agent_kernel import accepted, commit, lh, plan
from test_secretary_memory import heads
from test_secretary_remembered import active
from local_helper.secretary import memory_actions as memory_ops
from local_helper import erase
from local_helper.contracts import Conflict
from local_helper.secretary import kernel, memory, period, rules

DAY = date(2026, 12, 25)


def record(line, *, replaces=None, version=None, starts=None, ends=None):
    return dict(tool="remember", kind="fact", line=line, values=[], section="其他", replaces=replaces,
                version=version, starts=starts.isoformat() if starts else None, ends=ends.isoformat() if ends else None)


def save(lh, line, *, change=None, delay=0, text=None):
    t = accepted(lh, lh.client().device_id, text or line)
    decision = record(line, replaces=change, version=t[1].versions.get(change),
                      starts=period.today() + timedelta(days=delay) if delay else None)
    answer = commit(lh, t, plan(decision))
    assert answer.code == "ok" and answer.evidence["question"] is None
    return answer.evidence["effects"][0]


@pytest.mark.parametrize("said,day,rest", [
    ("钢琴课明年九月起改成周四", date(2027, 9, 1), "钢琴课改成周四"),
    ("从下个月开始在曼城上班", date(2027, 1, 1), "在曼城上班"),
    ("下周一开始我七点起床", date(2026, 12, 28), "我七点起床"),
    ("1 月 5 日以后住在利兹", date(2027, 1, 5), "住在利兹"),
    ("三天后开始上班", date(2026, 12, 28), "开始上班"),
    ("从下周我在家办公", date(2026, 12, 28), "我在家办公"),
    ("不是下周起，是下个月起改到周四", date(2027, 1, 1), None),
])
def test_from_which_day(said, day, rest):
    decision = plan(record(rest or said, starts=day)).actions[0]
    assert memory_ops.dates(decision) == (day, None)
    assert period.unmarked(period.mark(decision.line, day)) == (rest or said)


@pytest.mark.parametrize("said", [
    "从今天起戒烟", "我搬到曼城了", "钢琴课从周三改到周四", "钢琴课改到下周四", "房租从1号改到3号交", "我每周四上钢琴课", "每周三起得早", "从周一到周五我在家办公", "我以后都坐靠窗",
    "我上个月搬到曼城了", "今年九月起改成周四了", "九月份就已经改到周四了", "我从三月住到现在", "我生日是 3 月 5 日", "我 9 点以后不接电话", "从小在利兹长大", "不是下周起", "下个月搬去伦敦",
    "周末的提醒以后推迟到十点", "周三的课以后改到晚上"])
def test_what_is_not_a_day_it_starts(said):
    """就是今天、是过去的、日子是改成的那个值、只是打算：不算从以后哪天起。"""
    assert memory_ops.dates(plan(record(said)).actions[0]) == (None, None) and period.unmarked(said) == said


@pytest.mark.parametrize("said,guess", [
    ("九月起改成周四", date(2027, 9, 1)), ("下学期起换到周四", None), ("过两三天后开始", None), ("已经定了，三月起改成周四", date(2027, 3, 1))])
def test_a_day_that_could_be_two_is_asked_about(said, guess):
    q = "从哪天起？" if not guess else f"是 {guess} 吗？"
    decision = plan(question=q)
    assert not decision.actions and decision.question == q


@pytest.mark.parametrize("said,guess,want", [
    ("明年", date(2027, 9, 1), date(2027, 9, 1)), ("对", date(2027, 9, 1), date(2027, 9, 1)), ("嗯，明年九月", date(2027, 9, 1), date(2027, 9, 1)),
    ("不是今年，是明年", date(2027, 9, 1), date(2027, 9, 1)), ("不是，是今年的", date(2027, 9, 1), DAY), ("已经改了", None, DAY), ("从二月十五号起", None, date(2027, 2, 15)),
    ("对", None, None), ("我不知道", None, None), ("不是", date(2027, 9, 1), None), ("明天去看牙", None, None), ("对了，明天提醒我买菜", date(2027, 9, 1), None)])
def test_the_answer_about_the_day(said, guess, want):
    """整句是在答从哪天起的才算；说别的事提到一个日子，不算。"""
    decision = plan(record("原有习惯", starts=want)) if want else plan()
    if want:
        assert memory_ops.dates(decision.actions[0]) == (want, None)
    else:
        assert not decision.actions


def test_the_mark_at_the_end():
    line = period.mark("钢琴课每周四", date(2027, 9, 1))
    assert line == "钢琴课每周四（2027 年 9 月 1 日起）" and period.spans(line) == (date(2027, 9, 1), None)
    both = period.mark(line, date(2027, 9, 1), date(2027, 10, 1))
    assert period.spans(both) == (date(2027, 9, 1), date(2027, 10, 1)) and period.unmarked(both) == "钢琴课每周四" and memory.undated(both) == "钢琴课每周四"
    assert period.spans("钢琴课（2027 年 2 月 30 日起）") == (None, None)
    assert rules.known({"kind": "time", "at": "08:00"}) == {"kind": "time", "at": "08:00"}
    assert rules.barring_line({"line": line, "rule": {"kind": "hours", "end": 22}})


def lines(lh, read=memory.facts) -> list[str]:
    with lh.env.pool.connection() as conn:
        return [e["line"] for e in read(conn)]


@pytest.fixture
def days(monkeypatch):
    """过了几天：period.today 往后挪。"""
    real = period.today
    return lambda n: monkeypatch.setattr(period, "today", lambda: real() + timedelta(days=n))


def later(n: int = 1) -> str:
    return period.day_text(period.today() + timedelta(days=n))


def moved(lh):
    """已签名设备对应的测试用户，指定新版本明天生效。"""
    old = save(lh, "钢琴课每周三")["id"]
    new = save(lh, "钢琴课每周四", change=old, delay=1, text="钢琴课从明天起改成周四")["id"]
    assert len(heads(lh.env)) == 2
    return old, new


def test_a_change_that_starts_later(lh, env, days):  # noqa: F811
    """到那天以前旧的照旧，那天起换成新的；旧的留着，写明是以前的。"""
    at, today = later(), later(0)
    old, new = moved(lh)
    assert active(heads(env)) == [f"钢琴课每周三（{at}起不是了）", f"钢琴课每周四（{at}起）"] == lines(lh)
    assert heads(env)[old]["replaced_by"] == new
    days(1)
    assert lines(lh) == [f"钢琴课每周四（{at}起）", f"钢琴课每周三（以前的：{today}记下，{at}起不是了）"]
    assert [e["id"] for e in memory.listing(lh.app.memory_files())] == [new, old] and "钢琴课每周三" not in lh.app.memory_files().about_me.read_text()


@pytest.mark.parametrize("how", ["undo", "drop", "edit"])
def test_the_change_is_called_off_or_put_off(lh, env, how):  # noqa: F811
    """还没到日子：撤销、去掉新的，旧的回来，不再有到哪天；改了从哪天起，旧的跟着改。"""
    old, new = moved(lh)
    files, line = lh.app.memory_files(), heads(env)[new]["line"]
    if how == "undo":
        lh.client().undo(new)
    else:
        lh.client().rewrite(new, None if how == "drop" else line.replace(later(), later(3)), line)
    want = [f"钢琴课每周三（{later(3)}起不是了）", f"钢琴课每周四（{later(3)}起）"] if how == "edit" else ["钢琴课每周三"]
    assert active(heads(env)) == want and heads(env)[old]["replaced_by"] == (new if how == "edit" else None)


def test_the_new_one_is_erased(lh, env, days):  # noqa: F811
    """彻底删掉新的那条：旧的照旧，不再有到哪天；变了以后再删也一样。"""
    for n in (0, 2):
        old, new = moved(lh)
        days(n)
        assert erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=new), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
        assert active(heads(env)) == ["钢琴课每周三"] == lines(lh) and heads(env)[old]["replaced_by"] is None
        assert erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=old), by="测试", screenpipe=None, memory_files=lh.app.memory_files())


def test_sent_twice(lh, env):  # noqa: F811
    """同一句话在同一个对话里又发了一遍：不另记一条，也不把刚记下的那条当成旧的换掉。"""
    old, new = moved(lh)
    assert save(lh, "钢琴课每周四", delay=1)["created"] is False
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] and len(heads(env)) == 2


def test_changed_again_before_it_started(lh, env, days):  # noqa: F811
    """说了从明天起改成周四，又说不对、是周五：还是明天起；周四从来没有过，不算以前的。"""
    old, new = moved(lh)
    save(lh, "钢琴课每周五", change=new, delay=1, text="不对，是周五")
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周五（{later()}起）"], active(heads(env))
    at, today = later(), later(0)
    days(1)
    assert lines(lh) == [f"钢琴课每周五（{at}起）", f"钢琴课每周三（以前的：{today}记下，{at}起不是了）"]


def saved(lh, change) -> None:
    """他在文件里改了几处，存了一次盘。change：全文 → 全文。"""
    path = lh.app.memory_files().about_me
    path.write_text(change(path.read_text()))
    lh.app.sync_memory()


@pytest.mark.parametrize("how,want", [
    ("both gone", []),
    ("new gone", ["钢琴课每周二"]),
    ("new put off", ["钢琴课每周二（{3}起不是了）", "钢琴课每周四（{3}起）"]),
    ("old kept for good", ["钢琴课每周三"]),
    ("old kept for good, new put off", ["钢琴课每周三", "钢琴课每周四（{3}起）"])])
def test_two_lines_of_one_change_are_edited_in_one_save(lh, env, how, want):  # noqa: F811
    """说好了哪天换的两条，他在一次存盘里都动了：一起看。都删了的一条都不回来；旧的改了字、新的删了或者改了哪天起，他改的字还在，到哪天跟着新的那条。"""
    old, new = moved(lh)
    end = f"（{later()}起不是了）"
    saved(lh, lambda t: {
        "both gone": lambda: "\n".join(x for x in t.split("\n") if "钢琴课" not in x),
        "new gone": lambda: "\n".join(x for x in t.replace("每周三", "每周二").split("\n") if "每周四" not in x),
        "new put off": lambda: t.replace("每周三", "每周二").replace(f"每周四（{later()}起）", f"每周四（{later(3)}起）"),
        "old kept for good": lambda: "\n".join(x for x in t.replace(end, "").split("\n") if "每周四" not in x),
        "old kept for good, new put off": lambda: t.replace(end, "").replace(f"（{later()}起）", f"（{later(3)}起）")}[how]())
    assert active(heads(env)) == [x.replace("{3}", later(3)) for x in want]
    text = lh.app.memory_files().about_me.read_text()
    lh.app.sync_memory()
    assert lh.app.memory_files().about_me.read_text() == text and [x[2:].split(" ^")[0] for x in text.split("\n") if "钢琴课" in x] == active(heads(env))


@pytest.mark.parametrize("how", ["undo", "said", "drop", "file"])
def test_the_second_change_is_taken_back(lh, env, days, how):  # noqa: F811
    """从明天起改成周四，又改成周五：撤销周五，周四回来，周三还是到明天为止；去掉周五，周四不回来，周三没有到哪天了。不会有两条从同一天起都算数。再撤回那一下撤销，和撤销以前一样。"""
    old, new = moved(lh)
    save(lh, "钢琴课每周五", change=new, delay=1, text="不对，是周五")
    [third] = set(heads(env)) - {old, new}
    if how == "undo":
        lh.client().undo(third)
        assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] and heads(env)[old]["replaced_by"] == new
        return
    if how == "said":
        t = accepted(lh, lh.client().device_id, "刚才那条不要了")
        commit(lh, t, plan(dict(tool="forget", target=third, version=t[1].versions[third])))
    elif how == "drop":
        lh.client().rewrite(third, None)
    else:
        saved(lh, lambda t: "\n".join(x for x in t.split("\n") if "每周五" not in x))
    assert active(heads(env)) == ["钢琴课每周三"] and heads(env)[old]["replaced_by"] is None


@pytest.mark.parametrize("said", ["钢琴课不改了，还是每周三", "不对，钢琴课还是每周三", "刚才那条不要了"])
def test_the_coming_change_is_called_off(lh, env, days, said):
    old, new = moved(lh)
    t = accepted(lh, lh.client().device_id, said)
    result = commit(lh, t, plan(dict(tool="forget", target=new, version=t[1].versions[new])))
    assert result.code == "ok" and not result.evidence["question"]
    assert active(heads(env)) == ["钢琴课每周三"] and len(heads(env)) == 2
    days(1)
    assert lines(lh) == ["钢琴课每周三"] and heads(env)[old]["replaced_by"] is None


@pytest.mark.parametrize("delay", [0, 1, 3])
def test_explicit_date_changes_retain_version_and_predecessor(lh, delay):
    old, new = moved(lh)
    c = lh.client()
    seen = heads(lh.env)[new]["line"]
    new_start = period.today() + timedelta(days=delay) if delay else None
    c.rewrite(new, period.mark(seen, new_start), seen)
    entries = heads(lh.env)
    assert len(entries) == 2 and period.spans(entries[new]["line"]) == (new_start, None)
    if delay:
        assert period.spans(entries[old]["line"])[1] == new_start
    else:
        assert entries[old]["status"] == "replaced"


@pytest.mark.parametrize("delay", [0, 1])
@pytest.mark.parametrize("points", ["old", "new", None])
def test_duplicate_and_conflicting_destinations_are_explicit(lh, delay, points):
    old = save(lh, "钢琴课每周三")["id"]
    new = save(lh, "钢琴课每周四", change=old, delay=delay)["id"]
    if points == "old":
        with pytest.raises(Conflict, match="duplicate_destination|inactive|not_found|missing_version"):
            save(lh, "钢琴课每周四", change=old, delay=delay)
    else:
        result = save(lh, "钢琴课每周四", change=new if points else None, delay=delay)
        assert result["id"] == new and not result["created"]
    assert len(heads(lh.env)) == 2 and heads(lh.env)[old]["replaced_by"] == new


def test_the_middle_change_is_taken_back(lh, env):
    old, new = moved(lh)
    save(lh, "钢琴课每周五", change=new, delay=3)
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）（{later(3)}起不是了）", f"钢琴课每周五（{later(3)}起）"]
    lh.client().rewrite(new, None)
    assert active(heads(env)) == [f"钢琴课每周三（{later(3)}起不是了）", f"钢琴课每周五（{later(3)}起）"]


@pytest.mark.parametrize("answer,day", [("明天", 1), ("已经改了", 0), ("还没定", None)])
def test_only_the_agent_requests_a_date(lh, answer, day):
    device = lh.client().device_id
    old = save(lh, "钢琴课每周三")["id"]
    before = heads(lh.env)
    q = "没说准是哪一天。是从哪天起？"
    result = commit(lh, accepted(lh, device, "钢琴课下学期起改成周四"), plan(question=q))
    assert result.evidence["question"] == q and before == heads(lh.env)
    if day is None:
        commit(lh, accepted(lh, device, answer), plan())
        assert heads(lh.env) == before
        return
    save(lh, "钢琴课每周四", change=old, delay=day, text=answer)
    assert active(heads(lh.env)) == ([f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] if day else ["钢琴课每周四"])


def test_what_was_so_before_and_what_never_was(lh, env):  # noqa: F811
    """搬走了：以前住哪答得出，写明是以前的；说记错了的，不是以前的样子。给办事的工具读的只有现在的。"""
    old = save(lh, "住在利兹")["id"]
    save(lh, "住在曼城", change=old)
    before = f"住在利兹（以前的：{later(0)}记下，{later(0)}改掉）"
    assert active(heads(env)) == ["住在曼城"] and lines(lh) == ["住在曼城", before]
    assert [f["line"] for f in env.r.get("/v1/memory/facts")["facts"]] == ["住在曼城"]                  # 办事的关卡照它认依据：以前的不给
    assert env.r.get("/v1/memory/facts", q="利兹")["facts"] == []
    new = next(k for k, h in heads(env).items() if h["status"] == "active")
    lh.client().rewrite(new, "住在约克", "住在曼城")
    assert lines(lh) == ["住在约克", before]


def test_the_page_shows_what_was_and_takes_it_back(lh, env, days):  # noqa: F811
    """App 那一页：以前的排在在用的后面，写着从什么时候到什么时候。去掉、撤回，还是以前的；「又是这样了」：回到在用，后来那条从今天起不是了，不会两条都当现在的。"""
    c, f1 = lh.client(), save(lh, "住在利兹")["id"]
    for n, (said, line, old) in enumerate((("我搬到曼城了", "住在曼城", "f1"), ("我又搬到约克了", "住在约克", "f2")), 2):
        save(lh, line, change=old, text=said)
    page = lambda: [(m["line"], m["status"], m["was"]) for m in c.memory()]          # noqa: E731
    was = f"以前的：{later(0)}记下，{later(0)}改掉"
    assert page() == [("住在约克", "active", None), ("住在利兹", "replaced", was), ("住在曼城", "replaced", was)]
    assert c.rewrite("f1", None, "住在利兹")["status"] == "removed" and page() == [("住在约克", "active", None), ("住在曼城", "replaced", was)]
    assert c.rewrite("f1", "住在利兹", "住在利兹")["status"] == "replaced" and len(page()) == 3
    today = later(0)
    days(3)
    for _ in range(2):                                                                  # 同一下来了两次
        assert c.rewrite("f1", "住在利兹", "住在利兹")["status"] == "active"
    assert page() == [("住在利兹", "active", None), ("住在曼城", "replaced", was), ("住在约克", "replaced", f"以前的：{today}记下，{later(0)}改掉")]
    assert lines(lh)[0] == "住在利兹" and "住在利兹 ^f1" in Path(lh.settings.about_me).read_text() and "约克" not in Path(lh.settings.about_me).read_text()


def test_a_way_that_starts_later_is_not_used_yet(lh, env, days):  # noqa: F811
    """从明天起的做法，今天还照原来的办；明天换成新的。"""
    device = lh.client().device_id
    a = dict(record("普通"), section=None, kind="habit", rule={"kind": "time", "at": "09:00"})
    old = commit(lh, accepted(lh, device), plan(a)).evidence["effects"][0]["id"]
    t = accepted(lh, device)
    b = dict(a, line="次日起", replaces=old, version=t[1].versions[old], starts=(period.today() + timedelta(days=1)).isoformat(),
             rule={"kind": "time", "at": "08:00"})
    commit(lh, t, plan(b))
    def clock():
        return [e["terms"]["preference"]["at"] for e in read_habits(lh)]
    assert clock() == ["09:00"]
    days(1)
    assert clock() == ["08:00"]


def read_habits(lh) -> list[dict]:  # noqa: F811
    with lh.env.pool.connection() as conn:
        return memory.habits(conn)


@pytest.mark.parametrize("before,said,line", [
    ("我住在利兹的 Headingley", "我上周搬到谢菲尔德了", "搬到谢菲尔德了"),
    ("我在 Penbrook 做软件测试", "我跳槽了，去 Marlow Labs 上班了", "在 Marlow Labs 上班"),
    ("姐住在巴斯", "我搬到谢菲尔德了", "搬到谢菲尔德了"),
    ("姐姐住在巴斯", "我搬到谢菲尔德了", "搬到谢菲尔德了")])
def test_without_a_target_no_existing_record_is_replaced(lh, before, said, line):
    save(lh, before)
    save(lh, line, text=said)
    assert active(heads(lh.env)) == [before, line]


def test_two_old_ones_fit_the_new_one(lh):
    lines_ = ["住在利兹", "住在河边街 12 号", "搬到谢菲尔德了"]
    for line in lines_:
        save(lh, line)
    assert active(heads(lh.env)) == lines_
