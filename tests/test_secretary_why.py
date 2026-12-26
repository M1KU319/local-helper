"""为什么这样做、怎么没做（secretary/why.py，docs/秘书后台.md「它为什么这样做」）：理由只从总账的记录里来，当时的和后来的分开说，没留下的说没留下；
写下理由的几处照实写（自己收起来的不说成办完了、压着没说的不说成还没到点）；这样的一轮只在本机答。真的 uvicorn + 真的数据库 + 参考客户端，
本地模型、云端是假服务。话全是编的。"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from conftest import note
from test_consent_sources import step
from test_secretary import ASKED, CORRECT, FILL, HUSH, INFERRED, JUDGE, LOCAL_ANSWER, MEMO, REMEMBER, WHICH, Lh, uid
from test_secretary_decisions import rows
from test_secretary_learn import explain, fill_rules, head, read, remind, talk
from test_secretary_memory import fact, habit, say
from test_secretary_memos import screened, transcribe_all, upload
from test_secretary_names import answers, seen
from test_agent_kernel import create, plan
from test_secretary_proactive import Listing, inferred, reminders
from test_voice import FakeAsr

from local_helper import erase, gateway, sensitive
from local_helper.secretary import AUDIT_CHECK, FACT, INBOX, MESSAGE, PROACTIVE, correct, corrections, decisions, ledger, memory, plain, rules, when, why
from local_helper.secretary.client import follow
from local_helper.secretary.why import NONE, ONE, SEVERAL


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def listed(env, now: datetime) -> list[str]:
    with env.pool.connection() as conn:
        return [line for _, line, *_ in corrections.reminders(conn, now)]


def put_away(lh, env, rid: str, read: list[tuple[str, str]]) -> None:
    """一条跟进到点，看了后来的消息，悄悄收起来。"""
    (p,) = [x for x in reminders(env) if x["reminder_id"] == rid]
    lh.app.write([ledger.record("chat.reminder", rid, {**p, "status": "done", "done_by": "followup"}, ledger.now_ms()),
                  decisions.closed(p, read, "m", "followup-1", ledger.now_ms())], since=None)


# ───────────── 提醒清单照实写 ─────────────

def test_closed_by_the_secretary_is_not_done(lh, env):
    """它自己收起来的跟进：清单上写「秘书自己收起来的，他没说办完」；他自己点了完成的才写「办完了」；重复的响完最后一次的，办没办他没说。
    谁要提醒的写「他」「秘书」，不写「我」；为什么这样不在清单里写。"""
    c, now = lh.client(), datetime.now().astimezone()
    mute, his, last = (inferred(env, x, now) for x in ("体检约了没有", "房租交了没有", "药吃完了没有"))
    put_away(lh, env, mute, [("chat.message", "m1")])
    c.reminder(his, status="done")
    (p,) = [x for x in reminders(env) if x["reminder_id"] == last]
    lh.app.write([ledger.record("chat.reminder", last, {**p, "status": "done", "done_by": "repeat_end", "fired_ms": ledger.now_ms()}, ledger.now_ms())], since=None)
    got = listed(env, now + timedelta(minutes=1))
    assert any(x.startswith("秘书自己收起来的，他没说办完：体检约了没有（本来定在 ") and x.endswith("；他没叫提醒，是秘书自己要回头问他的跟进）") for x in got)
    assert [x.split("（")[0] for x in got if x.startswith("办完了")] == ["办完了：房租交了没有"]
    assert any(x.startswith("到点提醒过：药吃完了没有（最后一次是 ") for x in got)
    assert "我" not in str(got) and not any("我" in x for x in (*corrections.STATES, *corrections.WHOSE.values()))


def test_held_is_not_still_to_come(lh, env):
    """到点了还压着没说的：不写「还没到点」，写该在什么时候说。为什么压着，他问了才说。"""
    c = lh.client()
    morning = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    rid = inferred(env, "体检约了没有", morning - timedelta(hours=1))
    (p,) = reminders(env)
    lh.app.write([decisions.held(p, "quota", morning, 3)], since=None)
    (line,) = listed(env, morning + timedelta(days=1))
    assert re.fullmatch(r"到点了还没说：体检约了没有（该在 .+）09:00 说；他没叫提醒，是秘书自己要回头问他的跟进）", line), line
    lh.app.cloud = None
    (told,), rec = ask(lh, c, "体检约了没有那条，怎么没跟我说", of="提醒「体检约了没有」")
    assert rec["answer"].startswith("提醒「体检约了没有」：我自己要回头问你的跟进；")         # 建它的那一条决定没留下的：谁要提醒的，照提醒自己记着的说
    assert "这条 09:00 就该说，今天已经说满 3 条，按“每天最多说 3 条”的默认规矩" in told
    assert listed(env, morning - timedelta(hours=3))[0].startswith("还没到点：体检约了没有（定在 ")


def test_what_was_remembered_reads_as_it_did(lh, env):
    """那一轮记下的一条，后来改了、去掉了：过程里写当时的字，后面写后来怎么了。"""
    c = lh.client()
    conv, _ = say(lh, c, "记住，我对花生过敏", [fact("对花生过敏", "健康")])
    c.rewrite("f1", "对核桃过敏", "对花生过敏")
    lines = {s["title"]: s["lines"] for s in c.turn(conv, 1)["explain"]}["记住"]
    assert lines[1].startswith("记下了（关于你）：对花生过敏（") and lines[1].endswith("你改成了「对核桃过敏」）"), lines


# ───────────── 他问为什么 ─────────────

def ask(lh, c, text: str, conv: str | None = None, of: tuple | str = (), *, how: str | None = None) -> tuple[list[str], dict]:
    """问一句。of：模型从给它看的几件里挑中的，写它那一行里有的字，没给它看过就报错；一件都没写的：他没问这些。how：挑了几件、说的是分不出。
    返回（给本机模型看的「我当时的依据」那几行，那一轮的留底）；没在本机答的，那几行是空的。"""
    conv, n = conv or uid(), len(lh.local.asked(LOCAL_ANSWER))
    if lh.app.cloud:
        lh.cloud.answers.append(["云端答的。"])
    lh.local.answers[WHICH] = pick((of,) if isinstance(of, str) else of, how)
    got = follow(c.send(conv, uid(), text))
    lh.local.answers[WHICH] = {"is": NONE, "n": []}
    assert got["end"]["type"] == "done", got["end"]
    seen = lh.local.asked(LOCAL_ANSWER)[n:]
    rec = c.turn(conv, got["end"]["turn"]["turn"])["record"]
    if rec["answered_by"] == "local" and lh.app.cloud:
        lh.cloud.answers.pop()
    return [m[1] for m in re.finditer(r"(?m)^\[\d+\] 我当时的依据｜(.*)$", seen[-1])] if seen else [], rec


def pick(of: tuple, how: str | None = None):
    """假模型从给它看的几件里挑：每样写它那一行里有的字（开头就是的先算），没有这一行就报错。"""
    def answer(prompt: str) -> dict:
        rows = given(prompt)
        assert all(any(o in x for x in rows.values()) for o in of), (of, rows)
        return {"is": how or (ONE if of else NONE), "n": [min((n for n, x in rows.items() if o in x), key=lambda n: (not rows[n].startswith(o), n)) for o in of]}
    return answer


def given(prompt: str) -> dict[int, str]:
    """问「是哪一件」的提示词里，给它看的几件：编号到那一行。"""
    return {int(n): x for n, x in re.findall(r"(?m)^(\d+)：(.*)$", prompt.split("助手这边的（编号：是什么）：\n<<<\n", 1)[1].split("\n>>>", 1)[0])}


def ids(rec: dict) -> list[str]:
    return [x["id"] for x in rec["why_of"]["of"]]


def test_every_decision_says_how_to_change_it_or_nothing():
    """每一处、每一种依据都说得出怎样会变，或者没有这一句。"""
    def says(point: str, basis: str, **detail) -> str | None:
        return decisions.change({"point": point, "basis": basis, "by": decisions.CODE, "detail": detail})
    points = (decisions.REMIND, decisions.HEARD, decisions.FOLLOWUP, decisions.TIME, decisions.UNCLEAR, decisions.LATE, decisions.CLOSED,
              decisions.TOLD, decisions.REMEMBER, decisions.FILL, decisions.NAME)
    assert all(says(point, basis) for point in points for basis in (decisions.SAID, decisions.ABOUT_ME, decisions.HABIT, decisions.SELF))
    assert all(says(point, decisions.FOUND) for point in (decisions.CLOSED, decisions.TOLD, decisions.FILL, decisions.NAME)) and says(decisions.FILL, decisions.PAGE)
    assert not any(says(x, decisions.SELF, do="click") for x in (decisions.ACT, decisions.ASK, decisions.GEMINI, decisions.QUIET))
    assert says(decisions.CLOUD, decisions.SAID) is None and says("以后加的", decisions.FOUND) is None
    assert decisions.CHANGE_STAY.keys() == sensitive.STAY.keys() and says(decisions.CLOUD, decisions.SELF, stay="以后加的") is None


def test_what_would_change_it_is_what_was_missing():
    """怎样会变，说的是定的时候看了、没有的那几样：他没说的，管得着它的习惯。举的例子，程序都读得成那一样的规矩；举得出习惯的，真记着那一条，定出来就照它。"""
    for kind, line in decisions.EXAMPLE.items():
        ((_, rule),) = rules.told(line)
        assert rule == rules.read(line) and rule["kind"] == kind.split("_")[0]
    now = datetime(2026, 12, 23, 10, 0).astimezone()

    def time(said: str, **habits) -> dict:
        hs = [{"id": f"h{i}", "changed_ms": i, "line": decisions.EXAMPLE[k], "rule": rules.read(decisions.EXAMPLE[k])} for i, k in enumerate(habits, 1)]
        w = when.parse(said, now, clocks=rules.clocks(hs))
        assert w.due, w.why
        (_, r) = decisions.of_reminder({"text": "交报告", "due_ms": ledger.ms(w.due), "created_ms": ledger.ms(now), "tz": when.local_zone(), "how": w.how, "repeat": w.repeat, "when": said,
                                        "origin": "asked", "conversation_id": "c", "turn": 1, "reminder_id": "r", "model": "m", "prompt": "p"}, message_id="m", said_ms=ledger.ms(now), habits=hs)
        return r["payload"]
    for said, missing, habit in (("明天", "说了几点", "time"), ("明天晚上", "说了几点", "evening"), ("明天下午", "说了几点", "afternoon"), ("明天上午", "说了几点", "morning"),
                                 ("明天早上", "说了几点", None), ("明天下午五点前", "说了提前多久", "lead"), ("每周六", "说了几点", "time")):
        p = time(said)
        says = decisions.change(p)
        assert p["basis"] == decisions.SELF and says.startswith(f"告诉我哪天几点，就改这一条。以后你{missing}，就照你说的"), (said, says)
        assert ("跟我说一句" in says) == bool(habit) and (not habit or f"「{decisions.EXAMPLE[habit]}」" in says), (said, says)
        if habit:
            q = time(said, **{habit: True})
            assert q["basis"] == decisions.HABIT and q["detail"]["due_ms"] != p["detail"]["due_ms"] and decisions.change(q) == "这一条告诉我哪天几点就改；往后的，" + decisions.CHANGE[decisions.HABIT]
    assert decisions.change(time("周五以前")).count("「") == 2                             # 截止的那天：提前几天、几点，两样都没有
    assert decisions.change(time("明天下午三点")) == "说错了，告诉我哪天几点就改"


def test_the_way_to_change_it_is_the_default_that_was_used_not_the_hour_it_rings(lh, env, monkeypatch):
    """每周三下午的事，提前六小时提醒：补的是「下午」的 15 点，响在早上 9 点。怎样会变说的是下午的习惯，和没提前的那条一样，不看响的钟点；真记着那条习惯，就照它。
    给人看的字怎么写都不影响；补了什么没记下的，说没记下。"""
    c, conv = lh.client(), uid()
    ids = {"开组会": remind(lh, c, conv, "每周三下午开组会，提前六小时提醒我", "开组会", "下午", repeat="每周三"),
           "浇花": remind(lh, c, conv, "每周三下午提醒我浇花", "浇花", "下午", repeat="每周三")}
    hours = {p["text"]: datetime.fromtimestamp(p["due_ms"] / 1000).hour for p in reminders(env)}
    assert hours == {"开组会": 9, "浇花": 15}
    ds = {what: next(d for d in c.decisions(reminder_id=i)["decisions"] if d["point"] == "time") for what, i in ids.items()}
    filled = [{"what": "part", "part": "afternoon", "hm": "15:00"}]
    assert [d["detail"]["filled"] for d in ds.values()] == [filled, filled] and {d["basis"] for d in ds.values()} == {"self"}
    assert all(d["why"].endswith("没说几点，我按这个时段常用的钟点定了 15:00") for d in ds.values()), [d["why"] for d in ds.values()]
    says = decisions._missing("说了几点", ["afternoon"])
    assert {d["change"] for d in ds.values()} == {f"告诉我哪天几点，就改这一条。{says}"} and decisions.EXAMPLE["morning"] not in says
    (line,) = [x for x in ask(lh, c, "开组会那条为什么定在九点", of="提醒「开组会」")[0] if x.startswith("提醒「开组会」。")]
    assert says in line and decisions.EXAMPLE["morning"] not in line
    # 给人看的字换个写法：依据、怎样会变都不变
    now = datetime(2026, 12, 23, 10, 0).astimezone()
    p = next(p for p in reminders(env) if p["text"] == "开组会")
    for how in ({**p["how"], "rule": "上午按习惯提前的，截止只说了时段；约数"}, {**p["how"], "rule": ""}):
        r = decisions.of_reminder({**p, "how": how}, message_id="m", said_ms=ledger.ms(now))[1]["payload"]
        assert (r["basis"], r["why"], decisions.change(r)) == ("self", ds["开组会"]["why"], ds["开组会"]["change"])
    with env.pool.connection() as conn:
        old, real, named = why._line(conn, why.Matter("gateway.turn", f"{conv}/1"), now), decisions.explain, {}

        def renamed(*a, **k) -> list[dict]:
            out = real(*a, **k)
            named.update({f"第 {i} 节：": f"{x['title']}：" for i, x in enumerate(out)})
            return [{**x, "title": f"第 {i} 节"} for i, x in enumerate(out)]
        monkeypatch.setattr(decisions, "explain", renamed)
        new = why._line(conn, why.Matter("gateway.turn", f"{conv}/1"), now)
    assert "节：" in new.text and re.sub("第 \\d+ 节：", lambda m: named[m[0]], new.text) == old.text and new.refs == old.refs
    # 没记下补了什么：说没记下，不猜是哪一样
    d = {**ds["开组会"], "detail": {k: v for k, v in ds["开组会"]["detail"].items() if k != "filled"}, "by": decisions.CODE}
    assert decisions.change(d) == "告诉我哪天几点，就改这一条。那时补了哪一样没记下，往后怎样会变说不出"
    # 说的那条习惯真管用：下午 4 点的事，提前六小时是 10 点；照的是哪一条、定在几点也说得对
    e = {"id": "h1", "changed_ms": 1, "line": decisions.EXAMPLE["afternoon"], "rule": rules.read(decisions.EXAMPLE["afternoon"])}
    w = when.repeating("每周三", "下午", None, now, clocks=rules.clocks([e]))
    assert (w.due.hour, w.how["filled"]) == (16, [{"what": "part", "part": "afternoon", "hm": "16:00", "habit": "h1"}])


def test_a_habit_that_was_not_used_says_so(lh, env):
    """条件只记原文，未用于定时。问起时只提供真实决定，不捏造习惯的引用或猜测原因。"""
    c, line = lh.client(), "没说几点的提醒都定在晚上 8 点，我妈来住的那阵子"
    say(lh, c, f"以后{line}", [habit(line)])
    with env.pool.connection() as conn:
        (h,) = memory.habits(conn)
    assert h["line"] == line and not h.get("rule")
    conv = uid()
    lh.local.plan = plan(create("给自行车打气", at="2040-06-02T09:00:00")).model_dump()
    lh.cloud.answers.append(["好的。"])
    assert follow(c.send(conv, uid(), "周六提醒我给自行车打气"))["end"]["type"] == "done"
    lh.local.plan = plan().model_dump()
    (time_decision,) = rows(env, point=decisions.TIME)
    assert time_decision["basis"] == decisions.SELF and time_decision["by"] == decisions.MODEL
    assert all(r["id"] != h["id"] for r in time_decision["refs"])
    for question, where in (("给自行车打气那条为什么定在九点", None), ("我说过没说几点的定在晚上八点，你刚才怎么没照着定", conv)):
        (tire,) = [x for x in ask(lh, c, question, where, "提醒「给自行车打气」")[0] if x.startswith("提醒「给自行车打气」。")]
        assert time_decision["why"] in tire and line not in tire
    (kept,), _ = ask(lh, c, "没说几点的提醒都定在晚上 8 点，你为什么没照这条", of=f"{line}」")
    (d,) = rows(env, point=decisions.REMEMBER)
    assert kept.startswith(f"你的习惯：「{line}」。") and d["why"] in kept and "我没读准" not in kept


def test_why_at_that_hour(lh, env):
    """「为什么定在八点」：当时照的习惯、他后来改的，各是各的一句，各带日子；最后是现在怎样、怎样能改。整轮只在本机答，下一轮照常问云端。"""
    c = lh.client()
    Path(lh.settings.habits).write_text("- 没说几点的提醒都定在早上 8 点\n")
    lh.local.answers[FILL] = fill_rules({"没说几点的提醒都定在早上 8 点": {"kind": "time", "at": "08:00", "start": None, "end": None, "n": None}})
    read(lh)
    conv = uid()
    remind(lh, c, conv, "明天提醒我交报告", "交报告", "明天")
    t = [d for d in rows(env, conversation_id=conv) if d["point"] == "time"][0]
    calls = lh.cloud.calls
    (made, line), rec = ask(lh, c, "为什么定在八点", conv, ("他说「明天提醒我交报告」", "提醒「交报告」"))
    assert line.startswith(f"{decisions.day_time(datetime.now(), datetime.now())[:10]}") and "你说「明天提醒我交报告」，那一轮：提醒：看了有没有要建的提醒" in line
    assert made.startswith("提醒「交报告」。") and f"（当时的依据：{t['why']}）" in made and "没说几点的提醒都定在" in t["why"] and made.endswith("说错了说一声就改，不要了说一声就取消。这一条告诉我哪天几点就改；往后的，" + decisions.CHANGE[decisions.HABIT] + f"。{why.APART}")
    assert rec["stay"] == "why" and lh.cloud.calls == calls and rec.get("outgoing") is None
    assert {x["kind"] for x in rec["found"] if x["n"] in rec["why"]} >= {"chat.decision", "chat.reminder", "gateway.turn"}
    (stayed,) = lh.wait(lambda: [d for d in c.decisions()["decisions"] if d["point"] == "cloud"])
    assert (stayed["why"], stayed["basis"], stayed["change"]) == ("问的是我自己怎么定的，依据里有你的原话，就在本机答", "self", "问的不是我自己怎么定的，才会发")
    # 他改了时间：当时的和后来的是两句
    talk(lh, c, conv, "交报告改成明天上午 10 点", [{"target": "r1", "action": "retime", "when": "明天上午 10 点"}])
    got, rec = ask(lh, c, "交报告那个你为什么定在八点", of="提醒「交报告」")
    assert re.match(r"提醒「交报告」：建了提醒：交报告（你说的，我照做）；定成 .+（我，照你的习惯）；.+ 你改了：时间从 .+08:00 改到 .+10:00，在对话里说的，你说的是「交报告改成明天上午 10 点」。\n", rec["answer"])         # 后来是他改的，也写在前面
    (made,) = [x for x in got if x.startswith("提醒「交报告」")]
    assert made.index("当时的依据：") < made.index("你改了：") < made.index("现在：还没到点（定在 ") and "你说的是「交报告改成明天上午 10 点」" in made
    # 只管那一轮：别的照常问云端
    calls = lh.cloud.calls
    lines, rec = ask(lh, c, "今天天气怎么样", conv)
    assert lines == [] and rec["why_of"] == {"is": NONE, "of": []} and rec.get("stay") is None and lh.cloud.calls == calls + 1


def test_why_it_was_not_done(lh, env):
    """「怎么没提醒我取快递」：那一轮没查成的，说没查成；他取消了的，说哪天、照他哪一句取消的；总账里一件都没有的，不去问模型。"""
    c = lh.client()
    lines, rec = ask(lh, c, "怎么没提醒我取快递")
    assert (lines, lh.local.asked(WHICH), rec["why_of"], rec["why"], rec.get("stay")) == ([], [], None, [], None)
    lh.local.remind, lh.local.answers[ASKED] = True, "写坏了"
    lh.cloud.answers.append(["好的。"])
    follow(c.send(uid(), uid(), "明天下午三点提醒我取快递"))
    lh.local.remind, lh.local.answers[ASKED] = False, {"reminders": []}
    (line,), _ = ask(lh, c, "怎么没提醒我取快递", of="他说「明天下午三点提醒我取快递」")
    assert "你说「明天下午三点提醒我取快递」，那一轮：" in line and "没能检查（出错了），没建提醒" in line
    conv = uid()
    remind(lh, c, conv, "后天下午三点提醒我取快递", "取快递", "后天下午三点")
    talk(lh, c, conv, "取快递不用提醒了", [{"target": "r1", "action": "cancel"}])
    (first, second), _ = ask(lh, c, "怎么没提醒我取快递", of=("提醒「取快递」（取消了", "他说「明天下午三点提醒我取快递」，助手那一轮：没建、没记、没改什么"))
    assert first.startswith("提醒「取快递」。") and "你改了：取消了" in first and "你说的是「取快递不用提醒了」" in first and "现在：取消了（" in first
    assert "没能检查" in second and "改掉" not in first and "说一声" not in first


def test_what_he_may_be_asking_about(lh, env):
    """沿用同会话引用，跨会话按实际展示的目录挑选。换一种提问不改变目录顺序。"""
    c, conv = lh.client(), uid()
    lh.app.cloud = None

    def add(where, text, *titles):
        when = (datetime.now() + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
        lh.local.plan = plan(*(create(title, at=when.isoformat()) for title in titles)).model_dump()
        result = follow(c.send(where, uid(), text))
        lh.local.plan = plan().model_dump()
        assert result["end"]["type"] == "done"
        return lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", titles[0])

    rid = add(conv, "后天提醒我交报告", "交报告")
    food = add(uid(), "后天上午 9 点提醒我买菜", "买菜")
    say(lh, c, "记住，我对花生过敏", [fact("对花生过敏", "健康")])
    for text in ("交报告为什么定在九点", "为什么不是晚上", "那要怎样你才会改到晚上"):
        lines, rec = ask(lh, c, text, conv, "提醒「交报告」")
        assert [x.split("。")[0] for x in lines] == ["提醒「交报告」"] and ids(rec) == [rid]
        assert "本机模型根据你的话选定时刻" in lines[0] and lines[0].endswith(why.APART)
    rows = given(lh.local.asked(WHICH)[-1])
    assert rows[1].startswith("提醒「交报告」（还没到点，定在 ") and rows[1].endswith("，刚说到的")
    assert "那要怎样" not in str(rows) and "为什么不是晚上" not in str(rows)
    assert {"提醒「买菜」", "记着的关于他的事「对花生过敏」"} <= {re.match(r"[^」]*」", x)[0] for x in rows.values()}
    _, rec = ask(lh, c, "你为什么提醒我买菜", conv, "提醒「买菜」")
    assert ids(rec) == [food]
    assert given(lh.local.asked(WHICH)[-1])[1].startswith("提醒「交报告」")
    with env.pool.connection() as conn:
        near = [m.line for m, _ in why.candidates(conn, uid(), 1)]
    assert any("我对花生过敏" in x for x in near) and not any("为什么" in x or "那要怎样" in x for x in near)

    limit = lh.app.assistant.policy.why_candidates
    titles = [f"办第{i}件事" for i in range(limit)]
    add(uid(), "后天提醒我" + "、".join(titles), *titles)
    _, rec = ask(lh, c, "你为什么提醒我买菜", conv, "提醒「买菜」")
    assert ids(rec) == [food] and len(given(lh.local.asked(WHICH)[-1])) == limit
    for bad in ({"is": ONE, "n": []}, {"is": SEVERAL, "n": []}, {"is": NONE, "n": [1]}):
        lh.local.answers[WHICH] = bad
        result = follow(c.send(uid(), uid(), "你为什么提醒我买菜"))
        assert result["end"]["type"] == "error" and "invalid_reference" in result["end"]["detail"]
        assert not result["text"] and not lh.cloud.calls
    assert head(env, food)["status"] == head(env, rid)["status"] == "active"


def test_two_that_fit_are_asked_and_none_is_told_plainly(lh, env):
    """分不出是哪一件的：把那几件写出来问他，不说为什么；那件事不在里面的：什么都不加，不提像的那一件，照平常答。"""
    c = lh.client()
    remind(lh, c, uid(), "明天上午 9 点提醒我给房东打电话", "给房东打电话", "明天上午 9 点")
    remind(lh, c, uid(), "后天上午 9 点提醒我给房东转钱", "给房东转钱", "后天上午 9 点")
    two = ("提醒「给房东打电话」", "提醒「给房东转钱」")
    (line,), rec = ask(lh, c, "房东那条你为什么定在九点", of=two, how=SEVERAL)
    assert line.startswith("问的是哪一件，分不出：像是提醒「给房东打电话」（") and "，或者提醒「给房东转钱」（" in line and "依据：" not in line and "各为什么还没去拿（不是没有留下）" in line
    assert (rec["why_of"]["is"], len(rec["why_of"]["of"]), rec["stay"]) == (SEVERAL, 2, "why") and {x["kind"] for x in rec["found"] if x["n"] in rec["why"]} == {"chat.reminder"}
    # 那几件由程序写给他看，写着哪天几点（同名的也分得开）；写着的就是 displayed
    assert re.match(r"分不出你问的是哪一件，像的有：提醒「给房东打电话」（定在 .+09:00 提醒）；提醒「给房东转钱」（定在 .+09:00 提醒）。你说的是哪一件？\n", rec["answer"]) and rec["displayed"] == ids(rec)
    lines, rec = ask(lh, c, "房东的事为什么提醒我两次", of=two)
    assert rec["displayed"] == ids(rec) and rec["answer"].count("不是你叫我") == 0 and rec["answer"].count("你说的，我照做") == 4
    assert [x.split("。")[0] for x in lines] == ["提醒「给房东打电话」", "提醒「给房东转钱」"]
    lines, rec = ask(lh, c, "怎么没提醒我给房东的猫剪指甲")
    assert (lines, rec["why"], rec["why_of"], rec.get("stay")) == ([], [], {"is": NONE, "of": []}, None)


def test_what_he_tells_after_asking_is_looked_at_again(lh, env):
    """问过为什么，接着说了一件事（「那天我十点才起」）：照平常的提示词再看一次那一条，写上他问的是哪一条；看不出要不要动它的，不动、问他一句；他说了改到几点才改。
    他答不用改的，照旧；说的是别的事，那一问不再自己起作用。再问，当时的、后来的各是各的。没问过为什么的，不多看，提示词一个字不多。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "后天提醒我交报告", "交报告", "后天")
    was, unsure = head(env, rid), {"target": "r1", "action": "unclear", "reason": "十点才起"}
    talk(lh, c, conv, "那天我十点才起", plan=False)
    assert lh.local.asked(CORRECT) == []
    talk(lh, c, conv, "交报告那天我十点才起", [unsure])
    assert last_fix(env)["error"] and last_fix(env)["prompt"] == correct.PROMPT_VERSION and "unclear" not in lh.local.asked(CORRECT)[-1] and head(env, rid) == was      # 没问过为什么：没有这一种答法

    def why_nine() -> None:
        assert ids(ask(lh, c, "交报告那条为什么定在九点", conv, "提醒「交报告」")[1]) == [rid]
    why_nine()
    ask(lh, c, "为什么不是晚上", conv, "提醒「交报告」")                 # 接着问的也看一次：问为什么不挡他叫改的话。没叫改，什么也不动
    assert (last_fix(env)["because"], last_fix(env)["found"], last_fix(env)["local_note"]) == ("why", [], None) and head(env, rid) == was
    for plan, changes in ((False, [unsure]), (True, [unsure]), (False, [{"target": "r1", "action": "retime", "when": "十点"}, unsure])):
        why_nine()
        talk(lh, c, conv, "那天我十点才起", changes, plan=plan)
        r = last_fix(env)
        assert (r["prompt"], r["made"], r["because"]) == (f"{correct.PROMPT_VERSION}+{correct.WHY_VERSION}", [], "plan" if plan else "why")
        assert [(u["action"], u["needs"], u["ids"], u["turns"]) for u in r["unclear"]] == [("unclear", "要改、不要了，还是照旧", [rid], [r["turn"]])]
        assert "上一轮他问的是 r1 为什么这样定" in lh.local.asked(CORRECT)[-1] and head(env, rid) == was
        assert r["reminder_ids"] == [rid] and r["local_note"].startswith("- 「交报告」没动：看不出") and "09:00" in r["local_note"] and r["local_note"].count("\n") == 0
        assert explain(c, conv, r["turn"])["改"][1] == "看不出要不要动它，没动，先问你"
        reply, note = (correct.NO, "- 前面问他要改、不要了，还是照旧，他说不改了") if plan else (correct.OTHER, correct.NOTHING_DONE)
        lh.local.answers[CORRECT] = {"reply": reply, "changes": []}      # 正问着他：他说不用改的，照旧，说一声；说的是别的，不再问，备注写这一轮什么都没改
        talk(lh, c, conv, "不用改" if plan else "今天天气不错", plan=False)
        r, prompt = last_fix(env), lh.local.asked(CORRECT)[-1]
        assert "那一轮看不出他要不要改，没动" in prompt and "- 看不出要不要动它。问他要改、不要了，还是照旧：r1" in prompt and "上一轮他问的是" not in prompt
        assert r["unclear"] == [] and r["local_note"].startswith(note) and r["local_note"].count("\n") == 0
        n = len(lh.local.asked(CORRECT))
        talk(lh, c, conv, "今天真冷", plan=False)                        # 答过了、隔了别的话：不再多看
        assert len(lh.local.asked(CORRECT)) == n and head(env, rid) == was
    why_nine()
    talk(lh, c, conv, "哦，知道了", plan=False)
    assert (last_fix(env)["unclear"], last_fix(env)["local_note"]) == ([], None)
    why_nine()
    talk(lh, c, conv, "那天我十点才起", [{**unsure, "target": None}], plan=False)
    assert (last_fix(env)["unclear"][0]["action"], last_fix(env)["reminder_ids"]) == ("unclear", [rid]) and head(env, rid) == was
    replies(lh, c, conv, "改到十点半吧", correct.YES, [{"target": "r1", "action": "retime", "when": "十点半"}])
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).strftime("%H:%M") == "10:30"
    (made,), _ = ask(lh, c, "交报告那条为什么是十点半", conv, "提醒「交报告」")
    assert made.index("没说几点，我定了上午 9:00") < made.index("你改了：") < made.index("你说的是「改到十点半吧」") < made.index("现在：还没到点")


def test_what_he_says_of_himself_is_kept_whether_or_not_it_is_changed(lh, env):
    """问他要不要改，他说不用改、顺口说了他自己的一件事：提醒不动，那件事照记。他叫改的，改了，说的那件事也照记。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "后天提醒我交报告", "交报告", "后天")
    was, kept = head(env, rid), []
    for text, line, reply, change, made in (
            ("不用改，我每天七点就起", "每天七点就起", correct.NO, [], 0),
            ("不用改，我最近不上夜班了", "最近不上夜班了", correct.NO, [], 0),
            ("那改到十点半吧，我搬到利兹了", "搬到利兹了", correct.YES, [{"target": "r1", "action": "retime", "when": "十点半", "what": None, "once": False, "reason": None}], 1)):
        ask(lh, c, "交报告那条为什么定在九点", conv, "提醒「交报告」")
        talk(lh, c, conv, "那天我十点才起", [{"target": "r1", "action": "unclear", "reason": "十点才起"}], plan=False)
        assert last_fix(env)["reminder_ids"] == [rid] and not last_fix(env)["made"]
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [fact(line, "其他")]}
        lh.local.answers[CORRECT] = {"reply": reply, "changes": change}
        talk(lh, c, conv, text)
        lh.local.remember = False
        r = last_fix(env)
        assert (r["reply"], r["reminder_ids"], len(r["made"]), r["unclear"]) == (reply, [rid], made, []), text
        assert (head(env, rid) == was) == (not made)
        with env.pool.connection() as conn:
            assert [e["line"] for e in memory.active(conn, (FACT,))] == (kept := [*kept, plain.dated(line, datetime.now().date())])
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).strftime("%H:%M") == "10:30"


def test_an_order_right_after_the_reason_is_carried_out(lh, env):
    """问完为什么，接着叫改、没说是哪一条：模型写了是他问的那一条，就照着改，不再问他是哪一条；再问，原来的、后来的分开说。程序照样查他说的话：
    说的是别的事、说到别的一条、收回了的、反着说的、问着说的，模型写了要改也不动。"""
    c, conv = lh.client(), uid()
    remind(lh, c, uid(), "大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    rid = remind(lh, c, uid(), "后天提醒我交车险", "交车险", "后天")                      # 别的对话里定的，在这里问的
    remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")                                 # 这个对话里还有一条
    first = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000)

    def why_so() -> str:
        ask(lh, c, "交车险那条为什么是这个时间", conv, "提醒「交车险」")
        with env.pool.connection() as conn:
            shown = correct.targets(conn, conv, "", ledger.now_ms(), just=[rid])
        return next(k for k, x in shown.items() if x["p"]["reminder_id"] == rid)
    for text, when_said in (("我的课改到下午两点了", "下午两点"), ("看牙改到下午两点", "下午两点"), ("洗车改到下午两点", "下午两点"), ("改到下午两点，算了还是别改", "下午两点"),
                            ("要不要改到下午两点", "下午两点"), ("别改到下午两点", "下午两点")):
        talk(lh, c, conv, text, [{"target": why_so(), "action": "retime", "when": when_said}])
        assert not last_fix(env)["made"] and last_fix(env)["unclear"] and datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == first, text
    for text, when_said, to in (("不对，那天我上午要上课，改到下午两点", "下午两点", first.replace(hour=14)), ("不行，两点我有课，提前到十一点", "十一点", first.replace(hour=11)),
                                ("那天晚上有事，挪到前一天吧", "前一天", first.replace(hour=11) - timedelta(days=1))):
        talk(lh, c, conv, text, [{"target": why_so(), "action": "retime", "when": when_said, "reason": "有事"}], plan=False)
        assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == to, text
    # 问了他要不要动：他答的几点，说的还是那一条；没在问、没在答的，照旧不多看
    k = why_so()
    talk(lh, c, conv, "那天我一早就出门", [{"target": k, "action": "unclear", "reason": "一早就出门"}], plan=False)
    replies(lh, c, conv, "晚上八点吧", correct.YES, [{"target": k, "action": "retime", "when": "晚上八点"}], plan=False)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == (last := first.replace(hour=20) - timedelta(days=1))
    n = len(lh.local.asked(CORRECT))
    talk(lh, c, conv, "晚上七点", [{"target": k, "action": "retime", "when": "晚上七点"}], plan=False)
    assert len(lh.local.asked(CORRECT)) == n and datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == last
    (line,), _ = ask(lh, c, "交车险那条为什么改了，原来为什么是九点", conv, "提醒「交车险」")
    assert "没说几点，我定了上午 9:00" in line and line.count("你改了：") == 4 and "你说的是「不对，那天我上午要上课，改到下午两点」" in line


def replies(lh, c, conv: str, text: str, how: str, changes: list[dict] = (), plan: bool = True) -> None:
    """程序正问着他的时候说的一句：how 是认改动的那一步怎么看它（correct.YES、NO、OTHER）。"""
    lh.local.answers[CORRECT] = {"reply": how, "changes": [{"what": None, "when": None, "once": False, "reason": None, **x} for x in changes]}
    talk(lh, c, conv, text, plan=plan)


def last_fix(env) -> dict:
    return env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")


def test_not_wanted_after_a_reason(lh, env):
    """问完为什么，他说不要了、算了：看得出不要的是这一条的（模型写取消），取消他问的那一条，别的不动；看不出是不想问了还是不要它了的（unclear），不动、问他；答了不要的才取消。
    看过以后那一条又变了、已经不在等了的，不动。"""
    c, conv = lh.client(), uid()
    other = remind(lh, c, conv, "大后天下午三点提醒我交报告", "交报告", "大后天下午三点")

    def asks() -> str:
        rid = remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")
        ask(lh, c, "你为什么把买菜那条定在九点", conv, "提醒「买菜」（还没到点")
        return rid
    for plan in (True, False):
        rid = asks()
        talk(lh, c, conv, "算了", [{"target": "r1", "action": "unclear", "reason": "算了"}], plan=plan)
        assert head(env, rid)["status"] == "active" and last_fix(env)["local_note"].startswith("- 「买菜」没动：") and last_fix(env)["reminder_ids"] == [rid]
        lh.local.answers[CORRECT] = {"reply": correct.YES, "changes": []}          # 只说了一声对：还是看不出，还是不动，再问
        talk(lh, c, conv, "对", plan=plan)
        assert head(env, rid)["status"] == "active" and last_fix(env)["local_note"].startswith("- 「买菜」没动：") and len(last_fix(env)["unclear"][0]["turns"]) == 2
        for text in ("不用了", "算了", "不要了吗"):                          # 说的是不要改了，还是不要它了，两样都说得通；在问：还是不动，再问
            replies(lh, c, conv, text, correct.YES, [{"target": "r1", "action": "cancel"}])
            assert head(env, rid)["status"] == "active" and len(last_fix(env)["unclear"]) == 1, text
        rid = asks()
        talk(lh, c, conv, "算了", [{"target": "r1", "action": "unclear", "reason": "算了"}], plan=plan)
        replies(lh, c, conv, "不要了", correct.YES, [{"target": "r1", "action": "cancel"}])
        assert head(env, rid)["status"] == "cancelled" and last_fix(env)["unclear"] == [] and head(env, other)["status"] == "active"
    for text in ("买菜那条不用了", "算了，不用提醒了", "别提醒我了", "算了，把它取消吧", "删了吧"):
        rid = asks()
        talk(lh, c, conv, text, [{"target": "r1", "action": "cancel"}])
        assert head(env, rid)["status"] == "cancelled" and last_fix(env)["unclear"] == [] and head(env, other)["status"] == "active", text
    rid = asks()
    c.reminder(rid, status="cancelled")                                  # 他在 App 里先取消了：没有他问的那一条了，指着别的一条的，照旧要他说清
    talk(lh, c, conv, "那不用了", [{"target": "r1", "action": "cancel"}])
    assert last_fix(env)["prompt"] == correct.PROMPT_VERSION and last_fix(env)["made"] == [] and head(env, other)["status"] == "active"


@pytest.mark.parametrize("target", [None, "r1"])
@pytest.mark.parametrize("text, change", [("那不用了", {"action": "cancel"}), ("改到下午两点", {"action": "retime", "when": "下午两点"})])
def test_after_a_why_about_something_else_nothing_moves(lh, env, target, text, change):
    """问的是别的（刚才为什么推荐这家），或者都不是的（没提醒他给鹦鹉剪指甲）：对话里早先定的提醒不算他问的，接着说的话动不到它们。"""
    c, conv = lh.client(), uid()
    mine = [remind(lh, c, conv, "明天上午十点提醒我交报告", "交报告", "明天上午十点"), remind(lh, c, conv, "后天下午三点提醒我给猫剪指甲", "给猫剪指甲", "后天下午三点")]
    was = [head(env, r) for r in mine]
    lh.app.cloud = None
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "可以去老灶火锅。"}
    ask(lh, c, "晚上想吃辣的，去哪家好", conv)
    for question, of, says, how in (("你刚才为什么推荐这家", "他说「晚上想吃辣的，去哪家好」", "那一轮：", None),
                                    ("你怎么没提醒我给鹦鹉剪指甲", (), None, correct.YES), ("你怎么没提醒我给鹦鹉剪指甲", (), None, correct.OTHER)):          # how：上一遍问他的「是哪一条」还开着，这一句看成在答、不在答
        lines, rec = ask(lh, c, question, conv, of)
        assert (says in lines[0] if says else not lines) and not any("剪指甲" in x or "交报告" in x for x in lines) and not {x["kind"] for x in rec["why_of"]["of"]} & {"chat.reminder"}
        if how is None:
            talk(lh, c, conv, text, [{"target": target, **change}], plan=text == "改到下午两点")
        else:
            replies(lh, c, conv, text, how, [{"target": target, **change}])
        r = last_fix(env)
        assert [head(env, x) for x in mine] == was and r["made"] == [] and r["error"] is None and r.get("reply") == how
        assert r["prompt"] == (f"{correct.PROMPT_VERSION}+{correct.ASKED_VERSION}" if how else correct.PROMPT_VERSION)


def test_why_it_stayed_here(lh, env):
    """「刚才为什么没去问云端」：上一轮发不发云端那几句。"""
    c, conv = lh.client(), uid()
    lh.app.cloud = None
    ask(lh, c, "我这周有什么安排", conv)
    (line,), rec = ask(lh, c, "刚才为什么没去问云端", conv, "他说「我这周有什么安排」")
    assert "你说「我这周有什么安排」，那一轮：" in line and "发不发云端：没配云端的 key：这一轮只在本机答" in line and line.endswith("。配上云端的 key 以后才会发。" + why.APART) and rec["no_cloud"]


def test_without_a_cloud(lh, env):
    """没配云端的：照样给当时的依据；不是在问秘书自己的，不给，也不说没有留下。"""
    c = lh.client()
    remind(lh, c, uid(), "明天上午 9 点提醒我去银行问那笔钱", "去银行问那笔钱", "明天上午 9 点")
    lh.app.cloud = None
    (line,), rec = ask(lh, c, "你为什么提醒我去银行问那笔钱", of="提醒「去银行问那笔钱」")
    assert line.startswith("提醒「去银行问那笔钱」。") and rec["local_materials"].startswith("[1] 我当时的依据｜")
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "各家不一样。"}
    assert "是哪一件、是谁定的，程序已经写在你的回答最前面" in lh.local.asked(LOCAL_ANSWER)[-1] and gateway.WHY_NOT not in lh.local.asked(LOCAL_ANSWER)[-1]
    # 没认出他问的是哪一件的：提示词里写明这一轮没有拿到，不许说成没有留下
    lines, rec = ask(lh, c, "银行怎么老这样")
    assert (lines, rec["why"], rec["why_of"]) == ([], [], {"is": NONE, "of": []})
    assert gateway.WHY_NOT in lh.local.asked(LOCAL_ANSWER)[-1] and "程序已经写在你的回答最前面" not in lh.local.asked(LOCAL_ANSWER)[-1]


def test_the_answer_to_which_one_is_looked_up(lh, env):
    """正问着他是哪一件的，他答的那一句（「转钱那条」）也看一次，那几件排在最前面；他说的是别的，不加。"""
    c, conv = lh.client(), uid()
    remind(lh, c, uid(), "明天上午 9 点提醒我给房东打电话", "给房东打电话", "明天上午 9 点")
    remind(lh, c, uid(), "后天上午 9 点提醒我给房东转钱", "给房东转钱", "后天上午 9 点")
    two = ("提醒「给房东打电话」", "提醒「给房东转钱」")
    ask(lh, c, "房东那条你为什么定在九点", conv, of=two, how=SEVERAL)
    (line,), rec = ask(lh, c, "转钱那条", conv, of=two[1:])
    assert line.startswith("提醒「给房东转钱」。谁定的：") and rec["stay"] == "why" and rec["why_of"]["is"] == ONE
    rows = given(lh.local.asked(WHICH)[-1])
    assert {rows[1].split("（")[0], rows[2].split("（")[0]} == set(two) and rows[1].endswith("，刚说到的")
    lines, rec = ask(lh, c, "今天天气怎么样", conv)
    assert (lines, rec["why"], rec["why_of"]) == ([], [], {"is": NONE, "of": []})


def test_it_is_asked_beside_the_planning_step(lh, env):
    """是不是在问为什么，和定查什么同时问：定查什么还没答，它已经问到了。"""
    c, conv, there = lh.client(), uid(), threading.Event()
    lh.app.cloud = None
    remind(lh, c, uid(), "明天上午 9 点提醒我给房东打电话", "给房东打电话", "明天上午 9 点")
    which = pick(("提醒「给房东打电话」",))
    lh.local.hold = ("定下怎么查", there)
    lh.local.answers[WHICH] = lambda prompt: (there.set(), which(prompt))[1]
    t0 = time.monotonic()
    got = follow(c.send(conv, uid(), "给房东打电话那条你为什么定在九点"))
    assert time.monotonic() - t0 < 4 and got["end"]["type"] == "done" and "定在九点" in lh.local.asked("定下怎么查")[-1]
    assert c.turn(conv, 1)["record"]["why_of"]["is"] == ONE


def test_a_stop_cuts_both(env, tmp_path):
    """定查什么和这一问都还没答，点停止：两个请求马上都断开。"""
    came, cuts = [], []

    class Both(Listing):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            text = json.loads(raw)["messages"][0]["content"][0]["text"]
            if HUSH in text:                                                # 最先问的一句（说没说别往外发）：照答
                self.send_response(200)
                self.end_headers()
                self.wfile.write(lh.local.handle(httpx.Request("POST", "http://x" + self.path, content=raw)).content)
                return
            came.append("定查什么" if "定下怎么查" in text else "为什么" if WHICH in text else text)
            self.connection.settimeout(20)
            cuts.append(self.connection.recv(1))                            # 对面断开时马上读到空

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Both)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lh = Lh(env, tmp_path, local_url=f"http://127.0.0.1:{srv.server_address[1]}/v1")
    try:
        c, conv = lh.client(), uid()
        inferred(env, "体检约了没有", datetime.now().astimezone() + timedelta(hours=1))
        env.project()
        stream = c.send(conv, uid(), "随便问一句")
        assert next(stream)["type"] == "accepted"
        lh.wait(lambda: len(came) == 2)
        assert c.cancel(conv, 1)["turn"]["error_code"] == "cancelled"
        lh.wait(lambda: len(cuts) == 2)
        assert (sorted(came), cuts) == (["为什么", "定查什么"], [b"", b""]) and follow(stream)["end"]["error"] == "cancelled"
    finally:
        lh.stop()
        srv.shutdown()

def test_every_line_says_who_decided_from_the_record(lh, env):
    """谁定的照记录里的 point、basis、by、detail 写，每一种都有；他说的、照他的习惯的、秘书自己的，一条里各写各的。"""
    points = ("remind", "heard", "followup", "time", "unclear", "late", "held", "closed", "told", "quiet", "remember", "name", "fill", "act", "ask", "gemini", "cloud")
    for point in points:
        for basis in decisions.BASES:
            for by in (decisions.CODE, decisions.MODEL):
                said = decisions.who({"point": point, "basis": basis, "by": by})
                own = "不是你叫我" in said
                assert point in decisions.WHO_AT or own == (basis in (decisions.FOUND, decisions.PAGE, decisions.SELF)), (point, basis, by)
    c = lh.client()
    lh.app.cloud = None
    remind(lh, c, uid(), "后天提醒我交报告", "交报告", "后天")
    (line,), _ = ask(lh, c, "交报告那条你为什么定在九点", of="提醒「交报告」")
    made, at = line.split("谁定的：")[1:]
    assert made.startswith("你说的，我（秘书）照做。") and "建了提醒：交报告" in made and at.startswith(f"{decisions.WHO_FILLED.format(me=why.ME)}。") and "没说几点，我定了上午 9:00" in at
    rid = inferred(env, "体检约了没有", datetime.now().astimezone() + timedelta(hours=1))
    lh.app.write(decisions.of_reminder(head(env, rid), message_id=None, said_ms=ledger.now_ms()), since=None)
    (line,), _ = ask(lh, c, "体检约了没有这条你为什么记着", of="提醒「体检约了没有」")
    assert [x.split("。")[0] for x in line.split("谁定的：")[1:]] == ["我（秘书）自己判断的，不是你叫我这样的"] * 2 and "你说的，我" not in line


def test_the_program_writes_which_one_and_who_decided(lh, env):
    """是哪一件、是谁定的、有没有比过别的，程序照记录写在回答最前面，模型只接着说：它把「你」「我」写反了，这一句也不会错。写着的提醒记进 displayed，不从回答的字里找。"""
    c = lh.client()
    lh.app.cloud = None
    remind(lh, c, uid(), "后天提醒我交报告", "交报告", "后天")
    remind(lh, c, uid(), "明天上午十点提醒我浇花", "浇花", "明天上午十点")
    rid = {p["text"]: p["reminder_id"] for p in reminders(env)}
    report = {d["point"]: d["chose"] for d in c.call("GET", "/v1/decisions", {})["decisions"] if d["reminder_id"] == rid["交报告"]}
    first = (f"提醒「交报告」：{report['remind']}（你说的，我照做）；{report['time']}（你说了一部分，没说的那一样是我自己照程序里的默认规矩补的，不是你叫我补成这样的）。")

    def told(text: str, **ans) -> tuple[str, dict]:
        conv = uid()
        lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "other": False, **ans}
        lh.local.answers[WHICH] = pick(("提醒「交报告」",))
        got = follow(c.send(conv, uid(), text))
        lh.local.answers[WHICH] = {"is": NONE, "n": []}
        rec = c.turn(conv, 1)["record"]
        assert "".join(e["text"] for e in got["events"] if e["type"] == "delta") == got["text"] == rec["answer"]         # 边写边吐的和最后存下的一样
        return rec["answer"], rec
    answer, rec = told("交报告那条你为什么定在九点", answer="你只说了后天。浇花那条另说。")
    assert answer == f"{first}\n你只说了后天。浇花那条另说。" and rec["displayed"] == [rid["交报告"]]
    assert told("交报告那条为什么不定在下午", other=True, answer="你只说了后天。")[0] == f"{first}\n{why.COMPARED}\n你只说了后天。"
    assert told("交报告那条是谁定的", answer="")[0] == first          # 这一段已经答完了
    assert first in lh.local.asked(LOCAL_ANSWER)[-1]
    # 那条提醒和说起它的那一轮是同一件（决定记录里写着）：只说一遍，说成分不出的也是认准了；他的原话照样给模型看
    for how in (ONE, SEVERAL):
        lines, rec = ask(lh, c, "交报告那条怎么来的", of=("提醒「交报告」", "他说「后天提醒我交报告」"), how=how)
        assert rec["why_of"]["is"] == ONE and rec["displayed"] == [rid["交报告"]] and rec["answer"] == first
        assert len(lines) == 2 and "你说「后天提醒我交报告」，那一轮：" in lines[1] and "谁定的：" not in lines[1]
    # 挑中的只有那一轮：那一轮定下的几处，当时的依据也在
    (line,), rec = ask(lh, c, "后天那句你怎么定成九点了", of="他说「后天提醒我交报告」")
    assert all(f"定的：{d['chose']}（当时的依据：{d['why']}）" in line for d in c.decisions(reminder_id=rid["交报告"])["decisions"]) and line.count("谁定的：") == 2
    # 改了它的那一轮程序断了、什么留底都没有：不说成这一件没有留下；单问那一句，照实说没有留下
    cut, t = uid(), ledger.now_ms()
    with env.pool.connection() as conn, conn.transaction():
        ledger.append(conn, env.ctx.blobs, c.device_id, [ledger.record("chat.conversation", cut, {"conversation_id": cut, "title": "改"}, t), ledger.record(MESSAGE, uid(), {
            "conversation_id": cut, "message_id": uid(), "text": "交报告改成晚上八点", "turn": 1, "tz": "Europe/London"}, t)], lh.settings.max_batch_bytes)
    lh.app.write([corrections.record(None, corrections.RETIME, {"kind": "chat.reminder", "id": rid["交报告"], "line": "交报告"}, "九点", "八点", {"by": "chat", "conversation_id": cut, "turn": 1}, None, {}, {}, t, True,
                                     {"conversation_id": None, "turn": None, "memo": None})], since=None)
    lines, rec = ask(lh, c, "交报告那条怎么来的", of=("提醒「交报告」", "他说「交报告改成晚上八点」"))
    assert len(lines) == 1 and rec["displayed"] == [rid["交报告"]] and "没有留下记录" not in rec["answer"]
    (line,), rec = ask(lh, c, "交报告改成晚上八点那句你怎么没理", of="他说「交报告改成晚上八点」")
    assert line.endswith("你说「交报告改成晚上八点」：这件事没有留下为什么的记录") and rec["answer"].endswith("当时为什么这样，没有留下记录。")
    # 什么理由都没留下的：谁要提醒的照说，为什么这样说没有留下
    inferred(env, "体检约了没有", datetime.now().astimezone() + timedelta(hours=1))
    (line,), rec = ask(lh, c, "体检约了没有这条哪来的", of="提醒「体检约了没有」")
    assert rec["answer"] == "提醒「体检约了没有」：我自己要回头问你的跟进；当时为什么这样，没有留下记录。" and line == "提醒「体检约了没有」：这件事没有留下为什么的记录"


def test_asking_why_what_he_said_in_a_memo_was_not_built(lh, env):
    """备忘里要提醒、没说清什么时候的：没建，说了一句。问起来，给的就是「它替你定的」那一页的那一条，不说没有留下。"""
    c, lh.asr = lh.client(), FakeAsr()
    lh.local.answers[MEMO] = {"reminders": [{"type": 1, "what": "交物业费", "when": "过几天", "repeat": None, "until": None}]}
    ext, _ = upload(lh, c, ["过几天提醒我交物业费"], datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    screened(lh, ext)
    assert reminders(lh) == [] and lh.scalar("SELECT count(*) FROM records WHERE kind = %s", PROACTIVE) == 1
    (d,) = c.call("GET", "/v1/decisions", {})["decisions"]
    assert (d["point"], d["memo"]["ext_id"]) == (decisions.UNCLEAR, ext)
    (line,), _ = ask(lh, c, "交物业费你怎么没提醒我？", of="主动跟他说的「")
    assert f"{d['chose']}（当时的依据：{d['why']}）" in line and line.endswith(f"{d['change']}。{why.APART}") and "谁定的：你没说清，我（秘书）没替你定。" in line


def test_a_why_about_somebody_else_is_answered_from_what_was_found(lh, env):
    """问的是别人（「小王怎么没提醒我交表」）：不是问秘书自己的，照查到的资料答，配了云端的照常发。"""
    c, cloud = lh.client(), lh.app.cloud
    env.w.upload([note("n1", "小王说他没提醒我交表，是因为以为我已经交了。", "2026-12-24T11:00:00")])
    env.project()
    lh.local.keywords, lh.app.cloud = ["小王", "交表"], None
    lines, rec = ask(lh, c, "小王怎么没提醒我交表")
    assert lines == [] and "以为我已经交了" in rec["local_materials"]
    lh.app.cloud = cloud
    _, rec = ask(lh, c, "小王怎么没提醒我交表")
    assert (rec["why"], rec.get("stay"), rec["answered_by"]) == ([], None, "cloud")


def test_a_failed_look_is_not_told_as_a_quiet_one(lh, env):
    """清单上的一条，最近几次没看成：说没看成，不拿以前那次「没什么要说」当原因。后来看成了的，不再提。"""
    c, t = lh.client(), ledger.now_ms()
    lh.app.cloud = None
    ok = {"item_id": "i1", "item": "快递到了没有", "tell": False, "found": [], "found_total": 0, "model": "m", "prompt": "check-4", "error": None, "message_id": None}
    bad = {**ok, "tell": None, "found": None, "error": "BadAnswer: 看清单的回答不对"}
    lh.app.write([ledger.record(AUDIT_CHECK, "i1/1", ok, t - 86_400_000)], since=None)
    lh.app.write([ledger.record(AUDIT_CHECK, f"i1/{n}", bad, t - ago) for n, ago in ((2, 7_200_000), (3, 3_600_000))], since=None)
    (line,), rec = ask(lh, c, "快递到了没有，你今天怎么没告诉我", of="定时替他看的「快递到了没有」")
    assert re.match(".*起看「快递到了没有」的 2 次出错了，没看成，所以没告诉你：不是看了没事。", line) and line.index("没看成") < line.index("没什么要说") and "BadAnswer" not in line
    lh.app.write([ledger.record(AUDIT_CHECK, "i1/4", ok, t)], since=None)
    (line,), _ = ask(lh, c, "快递到了没有，你今天怎么没告诉我", of="定时替他看的「快递到了没有」")
    assert "没看成" not in line and "没什么要说" in line


def test_a_forgotten_line_leaves_the_reasons_too(lh, env):
    """彻底删一条记住的事：问为什么时依据里引过它的那几轮，预演里列出来，删完那几条不在了；别的那几条、他问的话留着。"""
    c, conv, asked_in = lh.client(), uid(), uid()
    line, now = "没说几点的提醒都定在早上 8 点", "没说几点的提醒都定在中午 12 点，那时候我在吃药"
    lh.app.cloud, lh.local.answers[FILL] = None, fill_rules({line: {"kind": "time", "at": "08:00", "start": None, "end": None, "n": None}})
    Path(lh.settings.habits).write_text(f"- {line}\n")
    read(lh)
    remind(lh, c, uid(), "明天上午十点提醒我买菜", "买菜", "明天上午十点")
    remind(lh, c, conv, "明天提醒我交报告", "交报告", "明天")
    (h,) = c.call("GET", "/v1/memory")["memory"]
    c.rewrite(h["id"], now, line)
    lh.local.answers[LOCAL_ANSWER] = {"points": [{"ask": "为什么", "said": now}], "open": [], "answer": "照你的习惯定的。"}
    ask(lh, c, "买菜和交报告这两条为什么这么定", asked_in, ("提醒「买菜」", "提醒「交报告」"))
    with env.pool.connection() as conn:
        assert f"{asked_in}/1" in erase.report(erase.plan(conn, erase.Scope(memory=h["id"]), env.ctx.blobs))["scrubbed"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=h["id"]), by="测试", screenpipe=None)
    assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND (strpos(payload::text, %s) > 0 OR strpos(payload::text, %s) > 0)", line, "吃药") == 0
    rec = c.turn(asked_in, 1)["record"]
    assert "提醒「买菜」" in rec["local_materials"] and "提醒「交报告」" not in rec["local_materials"] and rec["question"] == "买菜和交报告这两条为什么这么定" and rec["points"] == []


def test_erasing_a_short_line_leaves_other_reasons(lh, env):
    """删的那句很短，别的一件事里碰巧有这几个字：那件事的依据留着，只删引着它的。"""
    c, there = lh.client(), uid()
    lh.app.cloud = None
    Path(lh.settings.habits).write_text("- 早睡\n")
    read(lh)
    (h,) = c.call("GET", "/v1/memory")["memory"]
    remind(lh, c, uid(), "明天上午十点提醒我给早睡群发通知", "给早睡群发通知", "明天上午十点")
    ask(lh, c, "给早睡群发通知那条为什么定在十点", there, "提醒「给早睡群发通知」")
    ask(lh, c, "你为什么记着早睡", there, "他的习惯「早睡」")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=h["id"]), by="测试", screenpipe=None)
    group, his = (c.turn(there, n)["record"]["local_materials"] for n in (1, 2))
    assert "提醒「给早睡群发通知」" in group and "「早睡」" not in group + his


def test_what_is_over_has_nothing_to_change(lh, env):
    """取消了的提醒，那一页和对话里都不再写怎样能改；它自己收起来的，写没办完可以再提醒。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")
    assert all(d["change"] for d in c.decisions(reminder_id=rid)["decisions"])
    c.reminder(rid, status="cancelled")
    assert [d["change"] for d in c.decisions(reminder_id=rid)["decisions"]] == [None, None]
    mute = inferred(env, "体检约了没有", datetime.now().astimezone())
    put_away(lh, env, mute, [("chat.message", "m1")])
    env.project()
    (closed,) = [d for d in c.decisions(reminder_id=mute)["decisions"] if d["point"] == decisions.CLOSED]
    assert closed["change"] == "还没办完的，跟我说哪天再提醒"
    (line,), _ = ask(lh, c, "体检约了没有那条，你为什么收起来了", of="提醒「体检约了没有」")
    assert line.endswith("还没办完的，跟我说哪天再提醒。" + why.APART)


def test_a_why_about_the_world_is_an_ordinary_question(lh, env):
    c = lh.client()
    lines, rec = ask(lh, c, "为什么银行要收这笔钱")
    assert (lines, rec.get("stay"), rec["answered_by"], rec["why"]) == ([], None, "cloud", [])
    remind(lh, c, uid(), "明天上午 9 点提醒我去银行问那笔钱", "去银行问那笔钱", "明天上午 9 点")
    lines, rec = ask(lh, c, "为什么银行要收这笔钱")
    assert (lines, rec.get("stay"), rec["answered_by"]) == ([], None, "cloud")
    assert "当时的依据" not in str(lh.cloud.bodies[-1])


def test_a_reason_erased_while_he_waits(lh, env):
    """问和答之间，那条决定所在的对话彻底删了：这一轮作废，不拿删了的理由答。"""
    c, made_in, asked_in = lh.client(), uid(), uid()
    remind(lh, c, made_in, "明天上午 9 点提醒我交报告", "交报告", "明天上午 9 点")
    erased = []

    def erase_then_answer(prompt: str) -> dict:
        assert "说的那句话里要我提醒你" in prompt
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=made_in), by="测试", screenpipe=None)
        erased.append(True)
        return {"points": [], "open": [], "answer": "你让我提醒的。"}
    lh.local.answers[LOCAL_ANSWER] = erase_then_answer
    lh.local.answers[WHICH] = pick(("提醒「交报告」",))
    got = follow(c.send(asked_in, uid(), "你为什么提醒我交报告"))
    assert erased and got["end"]["type"] == "error" and got["end"]["error"] != "internal", got["end"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND ext_id = %s AND payload->>'status' = 'done'", f"{asked_in}/1") == 0


def test_a_line_changed_later_is_quoted_as_it_was(lh, env):
    c = lh.client()
    say(lh, c, "记住，我对花生过敏", [fact("对花生过敏", "健康")])
    c.rewrite("f1", "对核桃过敏")
    lines, _ = ask(lh, c, "谁让你记我对花生过敏的", of="关于他的事「对核桃过敏」")
    line = next(x for x in lines if x.startswith("关于你：「对花生过敏」"))
    assert line.index("记下了（关于你）：对花生过敏") < line.index("你改成了「对核桃过敏」")


def test_the_same_one_he_cancelled_is_said(lh, env):
    """当成他取消过的同一件、没再记的跟进：问起来说得出。"""
    c, conv = lh.client(), uid()
    lh.cloud.answers.append(["好。"])
    lh.local.answers[INFERRED] = {"followups": []}
    follow(c.send(conv, uid(), "下周要去体检"))
    h = lh.wait(lambda: env.scalar("SELECT payload FROM records WHERE kind = 'audit.inferred' AND ext_id = %s", f"{conv}/1"))
    lh.app.write([ledger.record("audit.inferred", f"{conv}/1", {**h, "same": {"dropped": ["体检约了没有"], "usage": None}}, ledger.now_ms())], since=None)
    lines, _ = ask(lh, c, "你怎么没问我体检的事", of="他说「下周要去体检」")
    assert "没再记跟进「体检约了没有」：你取消过同一件" in lines[0]


def test_each_kind_of_thing_says_its_own(lh, env):
    """清单上的一条、名字、办的事、压着没说的跟进、秘书自己说的一句：各从各的记录里说。没说是哪件的（「为什么跟我说这个」）：它最后说的那一句。"""
    c, t = lh.client(), ledger.now_ms()
    lh.app.write([ledger.record(AUDIT_CHECK, f"i1/{t}", {"item_id": "i1", "item": "快递到了没有", "tell": False, "found": [], "found_total": 0, "model": "m", "prompt": "check-1",
                                                         "error": None, "message_id": None}, t)], since=None)
    (line,), _ = ask(lh, c, "快递到了没有，你怎么没告诉我", of="定时替他看的「快递到了没有」")
    assert "看了「快递到了没有」，没什么要说（" in line and line.endswith(f"没有你还不知道的新情况）。{why.APART}") and line.startswith("谁定的：要看这一条是你写在检查清单上的，看了说不说是我（秘书）自己判断的。")

    seen(env, "青栎", "青栎是我们自己的群")
    lh.local.answers[JUDGE] = answers({"青栎": {"what": "你们自己的群", "kind": "机构", "verdict": "隐私"}})
    lh.judge()
    (line,), _ = ask(lh, c, "你为什么把青栎当成我的隐私", of="「青栎」算不算他的隐私")
    assert "（当时的依据：你们自己的群。见过 " in line and line.endswith(f"不对的，在词典里改。{why.APART}")

    eid = step(env, "帮我填签证表")
    cell = {"cell": "c1", "exact": False, "site": "forms.test", "title": "签证表", "asked": None, "agreed": None, "do": "fill", "kind": None}
    lh.app.write([decisions.record(decisions.FILL, "「停留多久」填了 14 天", decisions.SELF, "你没说几天，照机票算的", by=decisions.MODEL, conversation_id=None,
                                   errand={"id": eid, "step": f"{eid}/t1"}, refs=[{"kind": "errand.step", "id": f"{eid}/t1"}], detail=cell)], since=None)
    (line,), _ = ask(lh, c, "签证表那件事你凭什么填 14 天", of="替他办的「帮我填签证表」")
    assert line.startswith("你让我办的那件事。") and "「停留多久」填了 14 天（当时的依据：你没说几天，照机票算的）" in line

    rid = inferred(env, "体检约了没有", datetime.now().astimezone() - timedelta(hours=1))
    (p,) = [x for x in reminders(env) if x["reminder_id"] == rid]
    lh.app.write([decisions.held(p, "quota", datetime.now().astimezone(), 3)], since=None)
    (line,), _ = ask(lh, c, "体检约了没有，你怎么没问我", of="提醒「体检约了没有」")
    assert "今天已经说满 3 条，按“每天最多说 3 条”的默认规矩" in line and "现在：到点了还没说（该在 " in line and line.endswith("以后你跟我说一句「每天最多找我 5 次」这样的，我记着，往后就照那个数。那时没有，才照默认的 3 条。你说了几点的提醒，到点就说，不占这几条。" + why.APART)

    lh.app.write([ledger.record(PROACTIVE, "p9", {"conversation_id": INBOX, "message_id": "p9", "text": "你的包裹到前台了。", "alert": "包裹", "reason": "check", "seen": []}, ledger.now_ms()),
                  decisions.told("i2", "包裹到了没有", [{"kind": "email", "seq": 1, "t": "2026-12-01T08:00:00+00:00"}], "i2/1", "p9", "m", "check-1", t)], since=None)
    (line,), rec = ask(lh, c, "为什么跟我说这个", INBOX, "主动跟他说的「你的包裹到前台了。」")
    assert "我说的「你的包裹到前台了。」" in line and "从你的资料里找到的：邮件 1 条" in line and line.endswith("这样的不用告诉你，说一声。" + why.APART) and rec["stay"] == "why"


def test_the_reason_shows_as_evidence(lh, env):
    """「答的过程」里用到的资料：写着是我当时的依据。"""
    c, conv = lh.client(), uid()
    remind(lh, c, conv, "明天上午 9 点提醒我交报告", "交报告", "明天上午 9 点")
    lh.local.answers[LOCAL_ANSWER] = lambda prompt: {"points": [{"ask": "为什么", "said": "建了提醒：交报告"}], "open": [], "answer": "你让我提醒的。"}
    _, rec = ask(lh, c, "你为什么提醒我交报告", of="提醒「交报告」")
    lines = {s["title"]: s["lines"] for s in c.turn(rec["conversation"], rec["turn"])["explain"]}
    assert any(x.startswith("我当时的依据 ") for x in lines["查资料"]) and lines["发不发云端"][0] == "问的是我自己怎么定的，依据里有你的原话，就在本机答"
