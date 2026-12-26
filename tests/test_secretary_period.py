"""事情变了（local_helper/secretary/period.py，docs/秘书后台.md「它记住什么」）：从哪天起才这样、从哪天起不是了，以前的留着、写明是以前的。人和事全是编的。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from test_secretary import SWAP, uid
from test_secretary_learn import heads
from test_secretary_memory import fact, habit, lh  # noqa: F401
from test_secretary_remembered import active, turn

from local_helper import erase
from local_helper.secretary import correct, corrections, memory, period, remember, rules

DAY = date(2026, 12, 25)                        # 星期五
STILL = {"same": "是", "one": "是", "old": "还对"}
APP = {"by": "app", "device_id": "k1"}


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
    """他说了以后的哪天起的，读得出是哪天；那几个字拿掉，剩下的是改成什么样。"""
    assert period.begins(said, DAY)[::2] == (day, "") and (rest is None or period.cut(said, DAY) == rest)


@pytest.mark.parametrize("said", [
    "从今天起戒烟", "我搬到曼城了", "钢琴课从周三改到周四", "钢琴课改到下周四", "房租从1号改到3号交", "我每周四上钢琴课", "每周三起得早", "从周一到周五我在家办公", "我以后都坐靠窗",
    "我上个月搬到曼城了", "今年九月起改成周四了", "九月份就已经改到周四了", "我从三月住到现在", "我生日是 3 月 5 日", "我 9 点以后不接电话", "从小在利兹长大", "不是下周起", "下个月搬去伦敦",
    "周末的提醒以后推迟到十点", "周三的课以后改到晚上"])
def test_what_is_not_a_day_it_starts(said):
    """就是今天、是过去的、日子是改成的那个值、只是打算：不算从以后哪天起。"""
    assert period.begins(said, DAY) is None and period.cut(said, DAY) == said


@pytest.mark.parametrize("said,guess", [
    ("九月起改成周四", date(2027, 9, 1)), ("下学期起换到周四", None), ("过两三天后开始", None), ("已经定了，三月起改成周四", date(2027, 3, 1))])
def test_a_day_that_could_be_two_is_asked_about(said, guess):
    begin = period.begins(said, DAY)
    assert begin.why and begin.day == guess


@pytest.mark.parametrize("said,guess,want", [
    ("明年", date(2027, 9, 1), date(2027, 9, 1)), ("对", date(2027, 9, 1), date(2027, 9, 1)), ("嗯，明年九月", date(2027, 9, 1), date(2027, 9, 1)),
    ("不是今年，是明年", date(2027, 9, 1), date(2027, 9, 1)), ("不是，是今年的", date(2027, 9, 1), DAY), ("已经改了", None, DAY), ("从二月十五号起", None, date(2027, 2, 15)),
    ("对", None, None), ("我不知道", None, None), ("不是", date(2027, 9, 1), None), ("明天去看牙", None, None), ("对了，明天提醒我买菜", date(2027, 9, 1), None)])
def test_the_answer_about_the_day(said, guess, want):
    """整句是在答从哪天起的才算；说别的事提到一个日子，不算。"""
    assert period.answered(said, guess, DAY) == want


def test_the_mark_at_the_end():
    line = period.mark("钢琴课每周四", date(2027, 9, 1))
    assert line == "钢琴课每周四（2027 年 9 月 1 日起）" and period.spans(line) == (date(2027, 9, 1), None)
    both = period.mark(line, date(2027, 9, 1), date(2027, 10, 1))
    assert period.spans(both) == (date(2027, 9, 1), date(2027, 10, 1)) and period.unmarked(both) == "钢琴课每周四" and memory.undated(both) == "钢琴课每周四"
    assert period.spans("钢琴课（2027 年 2 月 30 日起）") == (None, None)
    assert rules.read("没说几点的提醒定在早上 8 点（2027 年 9 月 1 日起）") == {"kind": "time", "at": "08:00"}
    assert rules.forbids("晚上十点以后别给我发消息（2027 年 9 月 1 日起）")


# ───────────── 真的入口、真的数据库 ─────────────

def keep(lh, line: str, kind=fact) -> tuple[str, str]:
    """他说了一句，记下。返回（对话，编号）。"""
    conv, was = uid(), set(heads(lh.env))
    turn(lh, conv, 1, line, remember=True, heard=[kind(line, "其他") if kind is fact else kind(line)])
    [mid] = set(heads(lh.env)) - was
    return conv, mid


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


def moved(lh) -> tuple[str, str, str, str]:
    """记着每周三，他说从明天起改成周四。返回（对话，旧的编号，新的编号，备注）。"""
    conv, old = keep(lh, "钢琴课每周三")
    lh.local.answers[SWAP] = STILL
    note = turn(lh, conv, 2, "钢琴课从明天起改成周四", remember=True, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    assert len(heads(lh.env)) == 2, note
    assert f"<<<\n钢琴课每周四（{later()}起）\n>>>" in lh.local.asked(SWAP)[-1]          # 问的那一句写着从哪天起：不写，看着像现在就是这样了
    [new] = set(heads(lh.env)) - {old}
    return conv, old, new, note


def test_a_change_that_starts_later(lh, env, days):  # noqa: F811
    """到那天以前旧的照旧，那天起换成新的；旧的留着，写明是以前的。"""
    at, today = later(), later(0)
    _, old, new, note = moved(lh)
    assert active(heads(env)) == [f"钢琴课每周三（{at}起不是了）", f"钢琴课每周四（{at}起）"] == lines(lh)
    assert f"记下了（关于你）：钢琴课每周四（{at}起）。以前记的「钢琴课每周三」到那天以前照旧。" in note
    days(1)
    assert lines(lh) == [f"钢琴课每周四（{at}起）", f"钢琴课每周三（以前的：{today}记下，{at}起不是了）"]
    assert [e["id"] for e in memory.listing(lh.app.memory_files())] == [new, old] and "钢琴课每周三" not in lh.app.memory_files().about_me.read_text()


@pytest.mark.parametrize("how", ["undo", "drop", "edit"])
def test_the_change_is_called_off_or_put_off(lh, env, how):  # noqa: F811
    """还没到日子：撤销、去掉新的，旧的回来，不再有到哪天；改了从哪天起，旧的跟着改。"""
    _, old, new, _ = moved(lh)
    files, line = lh.app.memory_files(), heads(env)[new]["line"]
    if how == "undo":
        memory.undo(files, new, APP, APP)
    else:
        memory.edit(files, new, None if how == "drop" else line.replace(later(), later(3)), APP, line)
    want = [f"钢琴课每周三（{later(3)}起不是了）", f"钢琴课每周四（{later(3)}起）"] if how == "edit" else ["钢琴课每周三"]
    assert active(heads(env)) == want and heads(env)[old]["replaced_by"] == (new if how == "edit" else None)


def test_the_new_one_is_erased(lh, env, days):  # noqa: F811
    """彻底删掉新的那条：旧的照旧，不再有到哪天；变了以后再删也一样。"""
    for n in (0, 2):
        _, old, new, _ = moved(lh)
        days(n)
        assert erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=new), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
        assert active(heads(env)) == ["钢琴课每周三"] == lines(lh) and heads(env)[old]["replaced_by"] is None
        assert erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=old), by="测试", screenpipe=None, memory_files=lh.app.memory_files())


def test_sent_twice(lh, env):  # noqa: F811
    """同一句话在同一个对话里又发了一遍：不另记一条，也不把刚记下的那条当成旧的换掉。"""
    conv, old, new, _ = moved(lh)
    turn(lh, conv, 3, "钢琴课从明天起改成周四", remember=True, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] and len(heads(env)) == 2


def test_changed_again_before_it_started(lh, env, days):  # noqa: F811
    """说了从明天起改成周四，又说不对、是周五：还是明天起；周四从来没有过，不算以前的。"""
    conv, old, new, _ = moved(lh)
    turn(lh, conv, 3, "不对，是周五", points=[{"target": new, "action": "undo"}], heard=[fact("钢琴课每周五", "其他", replaces=new)])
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
    _, old, new, _ = moved(lh)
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
    conv, old, new, _ = moved(lh)
    turn(lh, conv, 3, "不对，是周五", points=[{"target": new, "action": "undo"}], heard=[fact("钢琴课每周五", "其他", replaces=new)])
    files, [third] = lh.app.memory_files(), set(heads(env)) - {old, new}
    before = active(heads(env))
    if how == "undo":
        memory.undo(files, third, APP, APP)
        assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] and heads(env)[old]["replaced_by"] == new
        with env.pool.connection() as conn:
            [c] = corrections.heads(conn)[-1:]
        correct.undo(lh.app, c["ext_id"], "k1")
        assert active(heads(env)) == before and heads(env)[old]["replaced_by"] == heads(env)[new]["replaced_by"] == third
        return
    if how == "said":
        note = turn(lh, conv, 4, "刚才那条不要了", points=[{"target": third, "action": "undo"}])
        assert "「钢琴课每周三」照旧。它换掉过的「钢琴课每周四」没有回来" in note, note
    elif how == "drop":
        memory.edit(files, third, None, APP, heads(env)[third]["line"])
    else:
        saved(lh, lambda t: "\n".join(x for x in t.split("\n") if "每周五" not in x))
    assert active(heads(env)) == ["钢琴课每周三"] and heads(env)[old]["replaced_by"] is None

GONE = {"same": "是", "one": "是", "old": "不对了"}


@pytest.mark.parametrize("said,points", [("钢琴课不改了，还是每周三", True), ("钢琴课不改了，还是每周三", False), ("不对，钢琴课还是每周三", True)])
def test_the_coming_change_is_called_off(lh, env, days, said, points):  # noqa: F811
    """说好了从明天起改成周四，他说不改了、还是周三：周四那条不算了，周三没有到哪天，明天也还是它；不另记一条。"""
    conv, old, new, _ = moved(lh)
    lh.local.answers[SWAP] = GONE
    note = turn(lh, conv, 3, said, remember=True, points=[{"target": new, "action": "undo"}] if points else [], heard=[fact("钢琴课每周三", "其他", replaces=new)])
    assert active(heads(env)) == ["钢琴课每周三"] and len(heads(env)) == 2 and f"以前记的「钢琴课每周四（{later()}起）」不算了" in note, note
    days(1)
    assert lines(lh) == ["钢琴课每周三"]


@pytest.mark.parametrize("said,points,day", [
    ("不对，是从后天起改成周四", True, 2), ("钢琴课是从后天起改成周四", False, 2), ("不对，钢琴课从今天起就改成周四了", True, None)])
def test_the_day_it_starts_is_moved(lh, env, days, said, points, day):  # noqa: F811
    """内容照旧，说的是另一天起：改那一天，旧的跟着改；不另记一条，也不当成没说清。"""
    conv, old, new, _ = moved(lh)
    lh.local.answers[SWAP] = GONE
    before = heads(env)
    note = turn(lh, conv, 3, said, remember=True, points=[{"target": new, "action": "undo"}] if points else [], heard=[fact("钢琴课每周四", "其他", replaces=new)])
    if day is None:                                                                      # 「今天起」不是以后的一天，读不出是哪天：问他一句，不猜，什么都不动，也不多记一条
        assert note.count("？") == 1 and heads(env) == before, note
        return
    assert active(heads(env)) == [f"钢琴课每周三（{later(day)}起不是了）", f"钢琴课每周四（{later(day)}起）"] and len(heads(env)) == 2, note
    assert "请问" not in note


@pytest.mark.parametrize("points", ["old", "new", None])
def test_the_same_change_said_again_elsewhere(lh, env, points):  # noqa: F811
    """在另一个对话里又说了一遍同一次改动：还是那两条，不问他改成什么。"""
    conv, old, new, _ = moved(lh)
    lh.local.answers[SWAP] = GONE
    note = turn(lh, uid(), 1, "钢琴课从明天起改成周四", remember=True, heard=[fact("钢琴课每周四", "其他", replaces={"old": old, "new": new, None: None}[points])])
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] and len(heads(env)) == 2
    assert "以前就记着" in note and "请问" not in note, note


@pytest.mark.parametrize("points", ["old", "new", None])
def test_a_finished_change_said_again_elsewhere(lh, env, points):  # noqa: F811
    conv, old = keep(lh, "钢琴课每周三")
    lh.local.answers[SWAP] = GONE
    turn(lh, conv, 2, "钢琴课改成周四了", remember=True, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    [new] = set(heads(env)) - {old}
    note = turn(lh, uid(), 1, "钢琴课改成周四了", remember=True, heard=[fact("钢琴课每周四", "其他", replaces={"old": old, "new": new, None: None}[points])])
    assert active(heads(env)) == ["钢琴课每周四"] and len(heads(env)) == 2 and "以前就记着" in note and "请问" not in note, note


def test_changed_now_while_another_change_is_coming(lh, env, days):  # noqa: F811
    """说好了从明天起改成周四，又记下现在是周五（换掉的是现在的那条）：周五到明天为止，明天照说好的换；不会明天起两条都算数。告诉他说好的那条还在。"""
    conv, old, new, _ = moved(lh)
    lh.local.answers[SWAP] = GONE
    note = turn(lh, uid(), 1, "这周钢琴老师打来电话，每周三那节挪走了，现在每周五上", remember=True, heard=[fact("钢琴课每周五", "其他", replaces=old)])
    [third] = set(heads(env)) - {old, new}
    assert period.spans(heads(env)[third]["line"])[1] == period.today() + timedelta(days=1) and heads(env)[third]["replaced_by"] == new and heads(env)[old]["replaced_by"] == third
    assert active(heads(env))[0] == f"钢琴课每周四（{later()}起）" and f"以前说好的「钢琴课每周四（{later()}起）」照旧" in note, note
    days(1)
    assert [x for x in lines(lh) if "以前的" not in x] == [f"钢琴课每周四（{period.day_text(period.today())}起）"]


@pytest.mark.parametrize("how", ["undo", "said", "drop", "file"])
def test_the_coming_one_is_taken_back_after_another_change(lh, env, days, how):  # noqa: F811
    """说好了从明天起改成周四，又记下现在是周五（一写下来就到明天为止，没有更早的样子）：不要周四那条了，周五没有到哪天，周三不回来。以后照常能记。"""
    conv, old, new, _ = moved(lh)
    lh.local.answers[SWAP] = GONE
    turn(lh, uid(), 1, "这周钢琴老师打来电话，每周三那节挪走了，现在每周五上", remember=True, heard=[fact("钢琴课每周五", "其他", replaces=old)])
    [third] = set(heads(env)) - {old, new}
    assert heads(env)[third]["replaced_by"] == new
    files = lh.app.memory_files()
    if how == "undo":
        memory.undo(files, new, APP, APP)
    elif how == "said":
        turn(lh, conv, 3, "刚才那条不要了", points=[{"target": new, "action": "undo"}])
    elif how == "drop":
        memory.edit(files, new, None, APP, heads(env)[new]["line"])
    else:
        saved(lh, lambda t: "\n".join(x for x in t.split("\n") if "每周四" not in x))
    line = heads(env)[third]["line"]
    assert "每周五" in line and active(heads(env)) == [line] and heads(env)[third]["replaced_by"] is None
    days(1)
    turn(lh, uid(), 1, "我住在约克", remember=True, heard=[fact("住在约克", "其他")])
    assert active(heads(env)) == [line, "住在约克"]


def test_the_coming_one_is_asked_about_after_other_talk(lh, env):  # noqa: F811
    """同上，中间隔了一句不相干的，他再说「刚才那条不要了」：没有哪一处写着他说的是周四那条。都不动，问他一次；他答「对」才撤。"""
    conv, old, new, _ = moved(lh)
    turn(lh, conv, 3, "今天真冷")
    was = heads(env)
    note = turn(lh, conv, 4, "刚才那条不要了", points=[{"target": new, "action": "undo"}])
    assert heads(env) == was and f"要不要撤销「{was[new]['line']}」" in note and "改了：" not in note, note
    turn(lh, conv, 5, "对")
    assert heads(env)[new]["status"] != "active" and heads(env)[old]["status"] == "active", active(heads(env))


def test_the_middle_change_is_taken_back(lh, env):  # noqa: F811
    """周三，明天起周四，大后天起周五：去掉周四，周三到大后天为止。又是周三了（App 里点的）也一样，到大后天照换。"""
    conv, old, new, _ = moved(lh)
    turn(lh, conv, 3, "钢琴课从大后天起改成周五", remember=True, heard=[fact("钢琴课每周五", "其他", replaces=new)])
    assert active(heads(env)) == [f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）（{later(3)}起不是了）", f"钢琴课每周五（{later(3)}起）"]
    memory.edit(lh.app.memory_files(), new, None, APP, heads(env)[new]["line"])
    assert active(heads(env)) == [f"钢琴课每周三（{later(3)}起不是了）", f"钢琴课每周五（{later(3)}起）"]

@pytest.mark.parametrize("answer,day", [("明天", 1), ("已经改了", 0)])
def test_not_clear_from_which_day(lh, env, answer, day):  # noqa: F811
    """没说准从哪天起：不记，旧的不动，问他；他答了哪天，照那天记；已经是这样了的，就换掉。"""
    conv, old = keep(lh, "钢琴课每周三")
    note = turn(lh, conv, 2, "钢琴课下学期起改成周四", remember=True, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    assert active(heads(env)) == ["钢琴课每周三"] and "没说准是哪一天。是从哪天起？" in note and "记下了" not in note
    note = turn(lh, conv, 3, answer, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    assert active(heads(env)) == ([f"钢琴课每周三（{later()}起不是了）", f"钢琴课每周四（{later()}起）"] if day else ["钢琴课每周四"]), note


def test_he_does_not_say_which_day(lh, env):  # noqa: F811
    """问了从哪天起，他说的是别的：那一句不记，也不当成现在就这样了。"""
    conv, old = keep(lh, "钢琴课每周三")
    turn(lh, conv, 2, "钢琴课下学期起改成周四", remember=True, heard=[fact("钢琴课每周四", "其他", replaces=old)])
    note = turn(lh, conv, 3, "还没定", heard=[fact("钢琴课每周四", "其他", replaces=old)])
    assert active(heads(env)) == ["钢琴课每周三"] and "还不知道是从哪天起" in note


def test_what_was_so_before_and_what_never_was(lh, env):  # noqa: F811
    """搬走了：以前住哪答得出，写明是以前的；说记错了的，不是以前的样子。给办事的工具读的只有现在的。"""
    conv, old = keep(lh, "住在利兹")
    turn(lh, conv, 2, "我搬到曼城了", remember=True, heard=[fact("住在曼城", "住处和联系方式", replaces=old)])
    before = f"住在利兹（以前的：{later(0)}记下，{later(0)}改掉）"
    assert active(heads(env)) == ["住在曼城"] and lines(lh) == ["住在曼城", before]
    assert [f["line"] for f in env.r.get("/v1/memory/facts")["facts"]] == ["住在曼城"]                  # 办事的关卡照它认依据：以前的不给
    assert env.r.get("/v1/memory/facts", q="利兹")["facts"] == []
    new = next(k for k, h in heads(env).items() if h["status"] == "active")
    turn(lh, conv, 3, "不对，是搬到约克了", points=[{"target": new, "action": "undo"}], heard=[fact("住在约克", "住处和联系方式", replaces=new)])
    assert lines(lh) == ["住在约克", before]


def test_the_page_shows_what_was_and_takes_it_back(lh, env, days):  # noqa: F811
    """App 那一页：以前的排在在用的后面，写着从什么时候到什么时候。去掉、撤回，还是以前的；「又是这样了」：回到在用，后来那条从今天起不是了，不会两条都当现在的。"""
    c, (conv, f1) = lh.client(), keep(lh, "住在利兹")
    for n, (said, line, old) in enumerate((("我搬到曼城了", "住在曼城", "f1"), ("我又搬到约克了", "住在约克", "f2")), 2):
        turn(lh, conv, n, said, remember=True, heard=[fact(line, "住处和联系方式", replaces=old)])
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
    rule = {"kind": "time", "at": "08:00", "part": None, "start": None, "end": None, "n": None}
    conv, _ = keep(lh, "没说几点的提醒定在早上 9 点", lambda x: {**habit(x), "rule": {**rule, "at": "09:00"}})
    turn(lh, conv, 2, "从明天起没说几点的提醒定在早上 8 点", remember=True, heard=[{**habit("没说几点的提醒定在早上 8 点"), "rule": rule}])
    clock = lambda: [e["rule"]["at"] for e in read_habits(lh)]          # noqa: E731
    assert clock() == ["09:00"], active(heads(env))
    days(1)
    assert clock() == ["08:00"]


def read_habits(lh) -> list[dict]:  # noqa: F811
    with lh.env.pool.connection() as conn:
        return memory.habits(conn)


@pytest.mark.parametrize("before,said,line,want", [
    ("我住在利兹的 Headingley", "我上周搬到谢菲尔德了", "搬到谢菲尔德了", ["我上周搬到谢菲尔德了"]),
    ("我在 Penbrook 做软件测试", "我跳槽了，去 Marlow Labs 上班了", "在 Marlow Labs 上班", ["在 Marlow Labs 上班"]),
    ("姐住在巴斯", "我搬到谢菲尔德了", "搬到谢菲尔德了", ["姐住在巴斯", "搬到谢菲尔德了"]),
    ("姐姐住在巴斯", "我搬到谢菲尔德了", "搬到谢菲尔德了", ["姐姐住在巴斯", "搬到谢菲尔德了"])])
def test_the_model_did_not_point_at_the_old_one(lh, env, before, said, line, want):  # noqa: F811
    """摘出来的时候没说换掉哪一条：字不一样，程序认得搬家对着住在哪、换工作对着在哪上班，问一次，是就换掉。别人住在哪不动。"""
    turn(lh, uid(), 1, before, remember=True, heard=[fact(before.removeprefix("我"), "住处")])
    note = turn(lh, uid(), 1, said, remember=True, heard=[fact(line, "住处")])
    assert sorted(remember.undated(x) for x in active(heads(env))) == sorted(want), (active(heads(env)), note)


def test_two_old_ones_fit_the_new_one(lh, env):  # noqa: F811
    """两条都像是被换掉的：不知道是哪一条，都留着，说一声。"""
    for i, line in enumerate(("住在利兹", "住在河边街 12 号")):
        turn(lh, uid(), 1, f"我{line}", remember=True, heard=[fact(line, "住处")])
    lh.local.answers[SWAP] = lambda text: {"same": "是", "one": "是", "old": "不对了"}
    note = turn(lh, uid(), 1, "我搬到谢菲尔德了", remember=True, heard=[fact("搬到谢菲尔德了", "住处")])
    assert len(active(heads(env))) == 3 and "也还留着" in note, note
