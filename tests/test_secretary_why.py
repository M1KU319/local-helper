"""为什么这样做、怎么没做（secretary/why.py，docs/秘书后台.md「它为什么这样做」）：理由只从总账的记录里来，当时的和后来的分开说，没留下的说没留下；
写下理由的几处照实写（自己收起来的不说成办完了、压着没说的不说成还没到点）；这样的一轮只在本机答。真的 uvicorn + 真的数据库 + 参考客户端，
本地模型、云端是假服务。话全是编的。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from conftest import note
from test_consent_sources import step
from test_secretary import ASKED, CORRECT, FILL, FIT, INFERRED, JUDGE, LOCAL_ANSWER, MEMO, REMEMBER, Lh, uid
from test_secretary_decisions import rows
from test_secretary_learn import explain, fill_rules, head, read, remind, talk
from test_secretary_memory import fact, habit, say
from test_secretary_memos import screened, transcribe_all, upload
from test_secretary_names import answers, seen
from test_secretary_proactive import inferred, reminders
from test_voice import FakeAsr

from local_helper import erase, sensitive
from local_helper.secretary import AUDIT_CHECK, FACT, INBOX, PROACTIVE, correct, corrections, decisions, ledger, memory, plain, rules, when, why
from local_helper.secretary.client import follow


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def listed(env, now: datetime) -> list[str]:
    with env.pool.connection() as conn:
        return [line for _, line, _ in corrections.reminders(conn, now)]


def put_away(lh, env, rid: str, read: list[tuple[str, str]]) -> None:
    """一条跟进到点，看了后来的消息，悄悄收起来。"""
    (p,) = [x for x in reminders(env) if x["reminder_id"] == rid]
    lh.app.write([ledger.record("chat.reminder", rid, {**p, "status": "done", "done_by": "followup"}, ledger.now_ms()),
                  decisions.closed(p, read, "m", "followup-1", ledger.now_ms())], since=None)


# ───────────── 提醒清单照实写 ─────────────

def test_closed_by_the_secretary_is_not_done(lh, env):
    """它自己收起来的跟进：清单上写「我自己收起来的，你没说办完」，带着当时的依据；他自己点了完成的才写「办完了」；重复的响完最后一次的，办没办他没说。
    可能发给云端的资料里只有状态，没有原因。"""
    c, now = lh.client(), datetime.now().astimezone()
    mute, his, last = (inferred(env, x, now) for x in ("体检约了没有", "房租交了没有", "药吃完了没有"))
    put_away(lh, env, mute, [("chat.message", "m1")])
    c.reminder(his, status="done")
    (p,) = [x for x in reminders(env) if x["reminder_id"] == last]
    lh.app.write([ledger.record("chat.reminder", last, {**p, "status": "done", "done_by": "repeat_end", "fired_ms": ledger.now_ms()}, ledger.now_ms())], since=None)
    got = listed(env, now + timedelta(minutes=1))
    assert any(x.startswith("我自己收起来的，你没说办完：体检约了没有（") and "记下的原因：我看了这以后的 1 条消息（你说的 1 条" in x for x in got)
    assert [x.split("（")[0] for x in got if x.startswith("办完了")] == ["办完了：房租交了没有"]
    assert any(x.startswith("到点提醒过：药吃完了没有（最后一次是 ") for x in got)
    with env.pool.connection() as conn:
        assert "原因" not in str([line for _, line, _ in corrections.reminders(conn, now, why=False)])


def test_held_is_not_still_to_come(lh, env):
    """到点了还压着没说的：不写「还没到点」，写该在什么时候说、哪天记下的原因；改过时间的，以前压过的那一次不算。"""
    morning = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    rid = inferred(env, "体检约了没有", morning - timedelta(hours=1))
    (p,) = reminders(env)
    lh.app.write([decisions.held(p, "quota", morning, 3)], since=None)
    (line,) = listed(env, morning + timedelta(days=1))
    assert line.startswith("到点了还没说：体检约了没有（该在 ") and "记下的原因：这条 09:00 就该说，今天已经说满 3 条，按“每天最多说 3 条”的默认规矩" in line
    lh.app.write([ledger.record("chat.reminder", rid, {**p, "due_ms": p["due_ms"] + 3_600_000}, ledger.now_ms())], since=None)
    (line,) = listed(env, morning + timedelta(days=1))
    assert line.startswith("到点了还没说：") and "原因" not in line
    assert listed(env, morning - timedelta(hours=3))[0].startswith("还没到点：体检约了没有（定在 ")


def test_what_was_remembered_reads_as_it_did(lh, env):
    """那一轮记下的一条，后来改了、去掉了：过程里写当时的字，后面写后来怎么了。"""
    c = lh.client()
    conv, _ = say(lh, c, "记住，我对花生过敏", [fact("对花生过敏", "健康")])
    c.rewrite("f1", "对核桃过敏", "对花生过敏")
    lines = {s["title"]: s["lines"] for s in c.turn(conv, 1)["explain"]}["记住"]
    assert lines[1].startswith("记下了（关于你）：对花生过敏（") and lines[1].endswith("你改成了「对核桃过敏」）"), lines


# ───────────── 他问为什么 ─────────────

@pytest.mark.parametrize("text, asks, own", [
    ("为什么定在八点", True, True), ("怎么没提醒我取快递", True, True), ("刚才为什么没去问云端", True, True), ("昨天怎么没叫我", True, True), ("谁让你记这个的", True, True),
    ("why didn't you remind me about the parcel", True, True), ("为什么把青栎当成我的隐私", True, True),
    ("为什么跟我说这个", True, True), ("干嘛突然问我这个", True, True), ("他为什么跟我说这个", True, False), ("告诉我为什么天是蓝的", True, False),
    ("为什么银行要收这笔钱", True, False), ("你知道为什么天是蓝的吗", True, False), ("我为什么总忘记东西", True, False), ("记者为什么写这篇", True, False),
    ("交报告那条为什么是十点半", True, True), ("那条路为什么总堵车", True, False), ("为什么不定在晚上", True, True), ("什么情况下你会改到晚上", True, True), ("怎样你才会不提醒", True, True), ("怎么才能省钱", True, False),
    ("她说「你为什么不来」，怎么回她", False, False), ("明天提醒我交报告", False, True)])
def test_what_counts_as_asking_why(text, asks, own):
    assert (why.asks(text), why.own(text)) == (asks, own)


def ask(lh, c, text: str, conv: str | None = None) -> tuple[list[str], dict]:
    """问一句。返回（给本机模型看的「我当时的依据」那几行，那一轮的留底）；没在本机答的，那几行是空的。"""
    conv, n = conv or uid(), len(lh.local.asked(LOCAL_ANSWER))
    if lh.app.cloud:
        lh.cloud.answers.append(["云端答的。"])
    got = follow(c.send(conv, uid(), text))
    assert got["end"]["type"] == "done", got["end"]
    seen = lh.local.asked(LOCAL_ANSWER)[n:]
    rec = c.turn(conv, got["end"]["turn"]["turn"])["record"]
    if rec["answered_by"] == "local" and lh.app.cloud:
        lh.cloud.answers.pop()
    return [m[1] for m in re.finditer(r"(?m)^\[\d+\] 我当时的依据｜(.*)$", seen[-1])] if seen else [], rec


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
        (rule,) = rules.told(line)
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
    (line,) = [x for x in ask(lh, c, "开组会那条为什么定在九点")[0] if x.startswith("提醒「开组会」。")]
    assert says in line and decisions.EXAMPLE["morning"] not in line
    # 给人看的字换个写法：依据、怎样会变都不变
    now = datetime(2026, 12, 23, 10, 0).astimezone()
    p = next(p for p in reminders(env) if p["text"] == "开组会")
    for how in ({**p["how"], "rule": "上午按习惯提前的，截止只说了时段；约数"}, {**p["how"], "rule": ""}):
        r = decisions.of_reminder({**p, "how": how}, message_id="m", said_ms=ledger.ms(now))[1]["payload"]
        assert (r["basis"], r["why"], decisions.change(r)) == ("self", ds["开组会"]["why"], ds["开组会"]["change"])
    with env.pool.connection() as conn:
        old, real, named = why._turn(conn, conv, 1, now), decisions.explain, {}

        def renamed(*a, **k) -> list[dict]:
            out = real(*a, **k)
            named.update({f"第 {i} 节：": f"{x['title']}：" for i, x in enumerate(out)})
            return [{**x, "title": f"第 {i} 节"} for i, x in enumerate(out)]
        monkeypatch.setattr(decisions, "explain", renamed)
        new = why._turn(conn, conv, 1, now)
    assert "节：" in new.text and re.sub("第 \\d+ 节：", lambda m: named[m[0]], new.text) == old.text and new.refs == old.refs
    # 没记下补了什么：说没记下，不猜是哪一样
    d = {**ds["开组会"], "detail": {k: v for k, v in ds["开组会"]["detail"].items() if k != "filled"}, "by": decisions.CODE}
    assert decisions.change(d) == "告诉我哪天几点，就改这一条。那时补了哪一样没记下，往后怎样会变说不出"
    # 说的那条习惯真管用：下午 4 点的事，提前六小时是 10 点；照的是哪一条、定在几点也说得对
    e = {"id": "h1", "changed_ms": 1, "line": decisions.EXAMPLE["afternoon"], "rule": rules.read(decisions.EXAMPLE["afternoon"])}
    w = when.repeating("每周三", "下午", None, now, clocks=rules.clocks([e]))
    assert (w.due.hour, w.how["filled"]) == (16, [{"what": "part", "part": "afternoon", "hm": "16:00", "habit": "h1"}])


def test_a_habit_that_was_not_used_says_so(lh, env):
    """带着条件的一条，程序没读准，定几点的时候没照它：问起来，那条提醒说没有一样照得上，那条习惯说为什么没照。单独说清楚了，就照了。"""
    c, line = lh.client(), "周末没说几点的提醒都定在上午 10 点"
    raw = {"kind": "time", "at": "10:00", "part": None, "start": None, "end": None, "n": None}
    say(lh, c, f"以后{line}", [{**habit(line), "rule": raw}])
    lh.local.answers[REMEMBER] = {"items": []}
    with env.pool.connection() as conn:
        (h,) = memory.habits(conn)
    conv = uid()
    remind(lh, c, conv, "周六提醒我给自行车打气", "给自行车打气", "周六")
    for question, where in (("给自行车打气那条为什么定在九点", None), ("我说过周末的提醒定在十点，你怎么没照着定", conv)):
        (tire,) = [x for x in ask(lh, c, question, where)[0] if x.startswith("提醒「给自行车打气」。")]
        assert "没说几点，我定了上午 9:00" in tire and "定这条的时候这两样都没有用得上的，才由我自己定" in tire
    (kept,), _ = ask(lh, c, "周末没说几点的都定在十点，你为什么没照这条")
    assert h["line"].endswith(line) and kept.startswith(f"你的习惯：「{h['line']}」。") and "我没读准，定的时候没照它" in kept
    (d,) = [d for d in rows(env) if d["point"] == "remember"]
    assert d["detail"] == {"over": None, "unread": True} and d["why"].endswith("说的那句话里告诉我的")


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
    (line, made), rec = ask(lh, c, "为什么定在八点", conv)
    assert line.startswith(f"{decisions.day_time(datetime.now(), datetime.now())[:10]}") and "你说「明天提醒我交报告」，那一轮：提醒：看了有没有要建的提醒" in line
    assert made.startswith("提醒「交报告」。") and f"（当时的依据：{t['why']}）" in made and "没说几点的提醒都定在" in t["why"] and made.endswith("说错了说一声就改，不要了说一声就取消。这一条告诉我哪天几点就改；往后的，" + decisions.CHANGE[decisions.HABIT])
    assert rec["stay"] == "why" and lh.cloud.calls == calls and rec.get("outgoing") is None
    assert {x["kind"] for x in rec["found"] if x["n"] in rec["why"]} >= {"chat.decision", "chat.reminder", "gateway.turn"}
    (stayed,) = lh.wait(lambda: [d for d in c.decisions()["decisions"] if d["point"] == "cloud"])
    assert (stayed["why"], stayed["basis"], stayed["change"]) == ("问的是我自己怎么定的，依据里有你的原话，就在本机答", "self", "问的不是我自己怎么定的，才会发")
    # 他改了时间：当时的和后来的是两句
    talk(lh, c, conv, "交报告改成明天上午 10 点", [{"target": "r1", "action": "retime", "when": "明天上午 10 点"}])
    got, _ = ask(lh, c, "交报告那个你为什么定在八点")
    (made,) = [x for x in got if x.startswith("提醒「交报告」")]
    assert made.index("当时的依据：") < made.index("你改了：") < made.index("现在：还没到点（定在 ") and "你说的是「交报告改成明天上午 10 点」" in made
    # 只管那一轮：别的照常问云端
    calls = lh.cloud.calls
    lines, rec = ask(lh, c, "今天天气怎么样", conv)
    assert lines == [] and rec.get("stay") is None and lh.cloud.calls == calls + 1


def test_why_it_was_not_done(lh, env):
    """「怎么没提醒我取快递」：那一轮没查成的，说没查成；他取消了的，说哪天、照他哪一句取消的；什么都没留下的，只有「没有留下」那一行。"""
    c = lh.client()
    cloud, lh.app.cloud = lh.app.cloud, None
    lines, rec = ask(lh, c, "怎么没提醒我取快递")
    assert lines == ["关于「取快递」没有留下为什么的记录：提醒、记住的事、你跟我说过的话里都没找到它，所以说不出为什么"]
    assert [x["n"] for x in rec["found"] if x["n"] in rec["why"]] == []
    lh.app.cloud = cloud                                    # 配了云端的：总账里没有的，照常发，不因为这个留在本机
    lines, rec = ask(lh, c, "怎么没提醒我取快递")
    assert (lines, rec["why"], rec.get("stay"), rec["answered_by"]) == ([], [], None, "cloud")
    lh.local.remind, lh.local.answers[ASKED] = True, "写坏了"
    lh.cloud.answers.append(["好的。"])
    follow(c.send(uid(), uid(), "明天下午三点提醒我取快递"))
    lh.local.remind, lh.local.answers[ASKED] = False, {"reminders": []}
    (line,), _ = ask(lh, c, "怎么没提醒我取快递")
    assert "你说「明天下午三点提醒我取快递」，那一轮：" in line and "没能检查（出错了），没建提醒" in line
    conv = uid()
    remind(lh, c, conv, "后天下午三点提醒我取快递", "取快递", "后天下午三点")
    talk(lh, c, conv, "取快递不用提醒了", [{"target": "r1", "action": "cancel"}])
    (first, second), _ = ask(lh, c, "怎么没提醒我取快递")
    assert first.startswith("提醒「取快递」。") and "你改了：取消了" in first and "你说的是「取快递不用提醒了」" in first and "现在：取消了（" in first
    assert "没能检查" in second and "改掉" not in first and "说一声" not in first


def test_he_keeps_asking_about_the_same_one(lh, env):
    """接着问、没再说是哪一件的（为什么不是晚上、那怎么改）：还是上一轮问的那一件，隔几句都是；换了话头就不是了。"""
    c, conv = lh.client(), uid()
    remind(lh, c, uid(), "后天提醒我交报告", "交报告", "后天")
    remind(lh, c, uid(), "明天上午 9 点提醒我买菜", "买菜", "明天上午 9 点")
    for text in ("交报告为什么定在九点", "为什么不是晚上", "那怎么改", "什么情况下会改到晚上"):
        lines, rec = ask(lh, c, text, conv)
        assert [x.split("。")[0] for x in lines] == ["提醒「交报告」"] and rec["stay"] == "why", (text, lines)
        assert "没说几点，我定了上午 9:00" in lines[0] and lines[0].endswith("跟我说一句「没说几点的提醒都定在早上 8 点」这样的，我记着，往后就照它。定这条的时候这两样都没有用得上的，才由我自己定")
    assert ask(lh, c, "今天天气怎么样", conv)[0] == [] and ask(lh, c, "那怎么改", conv)[0] == []


def test_what_would_change_it_goes_on_about_the_same_one(lh, env):
    """「你怎么没早点提醒我交车险」以后问「那怎样你才会早点提醒」「怎样才会提前」：说的还是那一条，不是「没有留下」。说到了别的一件的，那一条只给他看，不算他在问的；
    问别的一件为什么没做的，照旧说没有留下。"""
    c, conv = lh.client(), uid()
    lh.app.cloud = None
    rid = remind(lh, c, conv, "后天提醒我交车险", "交车险", "后天")
    food = remind(lh, c, uid(), "明天上午 9 点提醒我买菜", "买菜", "明天上午 9 点")
    talk(lh, c, conv, "谢谢")
    for text, what, asked in (("那怎样你才会早点说", "交车险", [rid]), ("那要怎样才行", "交车险", [rid]), ("那我怎么说你才会提前", "交车险", []), ("什么情况下你会提醒我给金鱼换水", "交车险", []),
                              ("那怎样你才会早点提醒我买菜", "买菜", [food])):
        assert ask(lh, c, "交车险那条你怎么没早点说", conv)[1]["asked"] == [rid]
        lines, rec = ask(lh, c, text, conv)
        assert [x.split("。")[0] for x in lines] == [f"提醒「{what}」"] and rec["asked"] == asked, text
        assert lines[0].endswith("定这条的时候这两样都没有用得上的，才由我自己定") or what == "买菜"                        # 怎样才会改，写在那一行里
        talk(lh, c, conv, "今天天气不错")
        assert "提醒「交车险」" not in "".join(ask(lh, c, text, conv)[0]), text          # 换了话头：不是在问它
    ask(lh, c, "交车险那条你怎么没早点说", conv)
    lines, rec = ask(lh, c, "你怎么没提醒我给金鱼换水", conv)
    assert "没有留下为什么的记录" in lines[0] and len(lines) == 1 and rec["asked"] == []


def test_what_he_tells_after_asking_is_looked_at_again(lh, env):
    """问过为什么，接着说了一件事（「那天我十点才起」）：再看一次那一条，没叫改就不动、问他；他说了改到几点才改。再问，当时的、后来的各是各的。
    没问过为什么的，照原来的规矩，不多看。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "后天提醒我交报告", "交报告", "后天")
    was = head(env, rid)
    talk(lh, c, conv, "那天我十点才起", plan=False)
    assert lh.local.asked(CORRECT) == []
    ask(lh, c, "交报告为什么定在九点", conv)
    ask(lh, c, "为什么不是晚上", conv)                                   # 接着问的不是告诉它一件事：不看
    assert lh.local.asked(FIT) == []
    for how, words, asks in (("不合适了", "十点才起", True), ("说不准", "十点才起", True), ("不合适了", "九点在开会", False), ("不合适了", None, False), ("和它无关", "十点才起", False)):
        ask(lh, c, "交报告那条为什么定在九点", conv)
        lh.local.answers[FIT], n, long = {"is": how, "words": words}, len(lh.local.asked(FIT)), len(lh.local.asked(CORRECT))
        talk(lh, c, conv, "那天我十点才起", plan=False)
        r = last_fix(env)
        assert (len(lh.local.asked(FIT)), len(lh.local.asked(CORRECT)), head(env, rid)) == (n + 1, long, was)          # 只单问这一次；怎么答都不动：他没叫改
        assert "「交报告」" in (q := lh.local.asked(FIT)[-1]) and "没说几点，我定了上午 9:00" in q
        assert (r["asked_why"], r["fit"], r["prompt"], r["made"], r["because"]) == (True, how, correct.FIT_VERSION, [], "why")
        assert (r["reminder_ids"], r["about"], [u["reason"] for u in r["unclear"]]) == (([rid], [rid], [words]) if asks else ([], [], [])), (how, words)          # 说到的是它，没叫改
        if asks:
            assert r["local_note"].startswith("- 「交报告」没动：他说「十点才起」，它现在定在 ") and "09:00" in r["local_note"] and "要改到几点" in r["local_note"]
            first, then = explain(c, conv, r["turn"])["改"]
            assert first == "看了你是不是在改我之前定的：刚在说我为什么这样定" and then == "照你说的「十点才起」，它的时间像是不合适了，没动，先问你"
            talk(lh, c, conv, "我周末都起得晚", plan=False)          # 问过他一次了，不追着问
            assert len(lh.local.asked(FIT)) == n + 1 and last_fix(env)["unclear"] == []
            assert (last_fix(env)["local_note"] or "").startswith("- 上一句问了他「交报告」要不要改，他这句没叫改：没动，还定在 ") and last_fix(env)["reminder_ids"] == last_fix(env)["about"] == [rid]
            talk(lh, c, conv, "今天天气不错", plan=False)            # 只说这一次
            assert head(env, rid) == was
    ask(lh, c, "交报告那条为什么定在九点", conv)
    lh.local.answers[FIT], long = {"is": "不合适了", "words": "十点才起"}, len(lh.local.asked(CORRECT))
    talk(lh, c, conv, "交报告那天我十点才起")                        # 像在改的，先照平常认；没认出在改哪一条，也单问一次
    assert (len(lh.local.asked(CORRECT)), last_fix(env)["prompt"]) == (long + 1, f"{correct.PROMPT_VERSION}+{correct.FIT_VERSION}") and head(env, rid) == was
    talk(lh, c, conv, "改到十点半吧", [{"target": "r1", "action": "retime", "when": "十点半"}])
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).strftime("%H:%M") == "10:30"
    (made, *_), _ = ask(lh, c, "交报告那条为什么是十点半", conv)
    assert made.index("没说几点，我定了上午 9:00") < made.index("你改了：") < made.index("你说的是「改到十点半吧」") < made.index("现在：还没到点")


def test_what_he_says_of_himself_is_kept_whether_or_not_it_is_changed(lh, env):
    """问他要不要改，他说不用改、顺口说了他自己的一件事：提醒不动，那件事照记，留底里写着只是说到它（about）。他叫改的，改了，说的那件事也照记，不算只是说到。
    模型把「不用改」认成取消的，也不动，问他：那是在问他要不要改这一条，不算只是说到。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "后天提醒我交报告", "交报告", "后天")
    was, kept = head(env, rid), []
    for text, line, change, about, made, unclear in (
            ("不用改，我每天七点就起", "每天七点就起", [], [rid], 0, 0),
            ("不用改，我最近不上夜班了", "最近不上夜班了", [{"target": "r1", "action": "cancel"}], [], 0, 1),
            ("那改到十点半吧，我搬到利兹了", "搬到利兹了", [{"target": "r1", "action": "retime", "when": "十点半"}], [], 1, 0)):
        ask(lh, c, "交报告那条为什么定在九点", conv)
        lh.local.answers[FIT] = {"is": "不合适了", "words": "十点才起"}
        talk(lh, c, conv, "那天我十点才起", plan=False)
        assert last_fix(env)["about"] == [rid]
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [fact(line, "其他")]}
        talk(lh, c, conv, text, change)
        lh.local.remember = False
        r = last_fix(env)
        assert (r["about"], r["reminder_ids"], len(r["made"]), len(r["unclear"])) == (about, [rid], made, unclear), text
        assert (head(env, rid) == was) == (not made)
        with env.pool.connection() as conn:
            assert [e["line"] for e in memory.active(conn, (FACT,))] == (kept := [*kept, line])
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).strftime("%H:%M") == "10:30"


def test_an_order_right_after_the_reason_is_carried_out(lh, env):
    """问完为什么，接着叫改、没说是哪一条：模型也没写是哪一条的，就是他问的那一条，照着改；再问，原来的、后来的分开说。这样的一句照平常的提示词认。
    说的是别的事、说到别的一条、收回了的，不动。"""
    c, conv = lh.client(), uid()
    remind(lh, c, uid(), "大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    rid = remind(lh, c, conv, "后天提醒我交车险", "交车险", "后天")
    first = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000)
    null = {"target": None, "action": "retime", "after": "没有"}
    for text, when_said in (("我的课改到下午两点了", "下午两点"), ("看牙改到下午两点", "下午两点"), ("洗车改到下午两点", "下午两点"), ("改到下午两点，算了还是别改", "下午两点")):
        ask(lh, c, "交车险那条为什么是九点", conv)
        talk(lh, c, conv, text, [{**null, "when": when_said}])
        rec = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")
        assert not rec["made"] and rec["unclear"] and datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == first, text
    for text, when_said, to in (("不对，那天我上午要上课，改到下午两点", "下午两点", first.replace(hour=14)), ("不行，两点我有课，提前到十一点", "十一点", first.replace(hour=11)),
                                ("那天晚上有事，挪到前一天吧", "前一天", first.replace(hour=11) - timedelta(days=1))):
        ask(lh, c, "交车险那条为什么是这个时间", conv)
        talk(lh, c, conv, text, [{**null, "when": when_said, "reason": "有事"}])
        assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == to, text
        assert lh.local.asked(FIT) == []
    # 问完为什么，他说了一件事，问了他要不要改：他答的几点，说的还是那一条；没在问、没在答的，照旧不多看
    ask(lh, c, "交车险那条为什么是这个时间", conv)
    lh.local.answers[FIT] = {"is": "不合适了", "words": "一早就出门"}
    talk(lh, c, conv, "那天我一早就出门", plan=False)
    talk(lh, c, conv, "晚上八点吧", [{**null, "when": "晚上八点"}], plan=False)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == (last := first.replace(hour=20) - timedelta(days=1))
    n = len(lh.local.asked(CORRECT))
    talk(lh, c, conv, "晚上七点", [{**null, "when": "晚上七点"}], plan=False)
    assert len(lh.local.asked(CORRECT)) == n and datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000) == last
    (line,), _ = ask(lh, c, "交车险那条为什么改了，原来为什么是九点", conv)
    assert "没说几点，我定了上午 9:00" in line and line.count("你改了：") == 4 and "你说的是「不对，那天我上午要上课，改到下午两点」" in line


def last_fix(env) -> dict:
    return env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")


@pytest.mark.parametrize("target", [None, "r1"])
def test_never_mind_after_a_reason_cancels_nothing(lh, env, target):
    """问完为什么，光说「算了」「那不用了」：是不想问了，还是这一条不要了，分不出，不动、问他。答了不要的才取消；说清了是哪一条的，不问。"""
    c, conv = lh.client(), uid()
    drop = {"target": target, "action": "cancel"}

    def on() -> bool:
        return head(env, rid)["status"] == "active"
    for text, plan in (("算了", True), ("算了", False), ("那算了", False), ("不用管了", True), ("不管了", False), ("那不用了", True), ("嗯，不用了，谢谢", True), ("算了，不问了", True), ("好的算了", True)):
        rid = remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")
        ask(lh, c, "你为什么把买菜那条定在九点", conv)
        talk(lh, c, conv, text, [drop], plan=plan)                  # 整句就是「算了」的，像不像在改都问他，不问模型
        assert on() and [u["why"] for u in last_fix(env)["unclear"]] in ([str(plain.ASIDE)], ["「不问了」这几个字没弄明白"]), text
        assert last_fix(env)["local_note"].startswith("- 「买菜」没动：") and last_fix(env)["reminder_ids"] == [rid]
        c.reminder(rid, status="cancelled")
    rid = remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")
    ask(lh, c, "你为什么把买菜那条定在九点", conv)
    talk(lh, c, conv, "算了", [drop])
    talk(lh, c, conv, "算了", [drop])                           # 问了他，还是这两个字：还是不动
    assert on() and last_fix(env)["unclear"][0]["why"] == plain.ASIDE
    talk(lh, c, conv, "不要了", [drop])
    assert not on()
    other = remind(lh, c, conv, "大后天下午三点提醒我交报告", "交报告", "大后天下午三点")
    for text, said in (("买菜那条不用了", "r1"), ("算了，买菜那条取消吧", "r1"), ("算了，不用提醒了", target), ("别提醒我了", target), ("算了，把它取消吧", target), ("删了吧", target), ("不要这条提醒了，取消", target)):
        rid = remind(lh, c, conv, "后天提醒我买菜", "买菜", "后天")
        ask(lh, c, "你为什么把买菜那条定在九点", conv)
        talk(lh, c, conv, text, [{**drop, "target": said}])         # 说清了不要的是这条提醒：取消他问的那一条，别的不动
        assert not on() and last_fix(env)["unclear"] == [] and head(env, other)["status"] == "active", text


@pytest.mark.parametrize("target", [None, "r1"])
@pytest.mark.parametrize("text, change", [("那算了", {"action": "cancel"}), ("那不用了", {"action": "cancel"}), ("改到下午两点", {"action": "retime", "when": "下午两点"})])
def test_after_a_why_about_something_else_nothing_moves(lh, env, target, text, change):
    """问的是别的（刚才为什么推荐这家）：对话里早先定的提醒不算他问的，接着说的话动不到它们。"""
    c, conv = lh.client(), uid()
    mine = [remind(lh, c, conv, "明天上午十点提醒我交报告", "交报告", "明天上午十点"), remind(lh, c, conv, "后天下午三点提醒我买菜", "买菜", "后天下午三点")]
    was = [head(env, r) for r in mine]
    lh.app.cloud = None
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "可以去老灶火锅。"}
    ask(lh, c, "晚上想吃辣的，去哪家好", conv)
    lines, rec = ask(lh, c, "你刚才为什么推荐这家", conv)
    assert not any("买菜" in x or "交报告" in x for x in lines) and rec["asked"] == []
    talk(lh, c, conv, text, [{"target": target, **change}], plan=text == "改到下午两点")
    assert [head(env, r) for r in mine] == was


@pytest.mark.parametrize("target", [None, "r1"])
def test_a_reminder_like_the_one_he_names_is_not_the_one(lh, env, target):
    """他问的是给鹦鹉剪指甲、体检，有的是给猫剪的、把体检报告发给李医生；问的是世上的事（看牙为什么要空腹）：依据照给，那条提醒不算他问的。
    没说是哪一条的，动不到它；光说「算了」的，模型指了它、回答里说到了它，也不动。"""
    c, two = lh.client(), {"action": "retime", "when": "下午两点"}
    lh.app.cloud = None
    for made, what, question, answer in (("下周三上午九点提醒我给猫剪指甲", "给猫剪指甲", "你怎么没提醒我给鹦鹉剪指甲", "没有给鹦鹉的，另有一条「给猫剪指甲」。"),
                                         ("下周三上午九点提醒我把体检报告发给李医生", "把体检报告发给李医生", "你怎么没提醒我体检", "体检没有留下记录。"),
                                         ("下周三上午九点提醒我看牙", "看牙", "为什么看牙要空腹", "一般不用空腹。")):
        conv, rid = uid(), remind(lh, c, uid(), made, what, "下周三上午九点")
        was = head(env, rid)
        lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": answer}
        lines, rec = ask(lh, c, question, conv)
        assert [x.split("。")[0] for x in lines] == [f"提醒「{what}」"] and rec["asked"] == [], question
        talk(lh, c, conv, "那算了", [{"target": target, "action": "cancel"}])
        assert head(env, rid) == was and last_fix(env)["made"] == [], question
        ask(lh, c, question, conv)
        talk(lh, c, conv, "那改到下午两点", [{"target": None, **two}])
        assert head(env, rid) == was and last_fix(env)["made"] == [], question
        c.reminder(rid, status="cancelled")
    assert lh.local.asked(FIT) == []


def test_never_mind_after_a_shortened_name_asks_about_it_by_name(lh, env):
    """平常说的是「打气那条」，不是「给自行车打气那条」：光说「算了」，照样写明是哪一条、问他一句，不用模型认；不动它。答了「不要了」才取消。没说全的名字只够问，
    不够照着改。他说的几个字它没有的（鹦鹉）、问世上的事的，不问。"""
    c, rid = lh.client(), None
    lh.app.cloud = None
    for question, what, said in (("打气那条你为什么定在九点", "给自行车打气", "算了"), ("灯泡那条为啥是九点", "买灯泡", "那算了")):
        conv, rid = uid(), remind(lh, c, uid(), f"后天提醒我{what}", what, "后天")
        _, rec = ask(lh, c, question, conv)
        assert (rec["asked"], rec["like"]) == ([], [rid])
        n = len(lh.local.asked(CORRECT))
        talk(lh, c, conv, said, [], plan=False)
        fix = last_fix(env)
        assert head(env, rid)["status"] == "active" and len(lh.local.asked(CORRECT)) == n
        assert [u["why"] for u in fix["unclear"]] == [plain.ASIDE] and fix["reminder_ids"] == [rid] and fix["local_note"].startswith(f"- 「{what}」没动：")
        talk(lh, c, conv, "不要了", [{"target": None, "action": "cancel"}])
        assert head(env, rid)["status"] == "cancelled"
    rid = remind(lh, c, uid(), "后天提醒我给自行车打气", "给自行车打气", "后天")
    conv = uid()
    ask(lh, c, "打气那条你为什么定在九点", conv)
    talk(lh, c, conv, "改到下午两点", [{"target": None, "action": "retime", "when": "下午两点"}])
    assert last_fix(env)["made"] == [] and head(env, rid)["due_ms"] == [p for p in reminders(env) if p["reminder_id"] == rid][0]["due_ms"]
    c.reminder(rid, status="cancelled")
    for made, what, question in (("后天提醒我给猫剪指甲", "给猫剪指甲", "你怎么没提醒我给鹦鹉剪指甲"), ("后天提醒我看牙", "看牙", "为什么看牙要空腹")):
        conv, rid = uid(), remind(lh, c, uid(), made, what, "后天")
        _, rec = ask(lh, c, question, conv)
        talk(lh, c, conv, "算了", [], plan=False)
        fix = last_fix(env)
        assert (rec["asked"], rec["like"]) == ([], []) and head(env, rid)["status"] == "active"
        assert fix["conversation"] != conv or (fix["made"], fix["unclear"]) == ([], [])
        c.reminder(rid, status="cancelled")


def test_how_come_it_is_as_it_is_is_a_why(lh, env):
    """「灯泡那条怎么定在九点」「怎么是九点啊」说的就是总账里那条现在的样子：问的是它怎么来的，给依据。问怎么做的（怎么取消）、说的钟点不是它的、
    说的是别的事的，不算。"""
    c, conv = lh.client(), uid()
    lh.app.cloud = None
    rid = remind(lh, c, conv, "后天提醒我买灯泡", "买灯泡", "后天")
    for text in ("怎么是九点啊", "怎么是上午 9:00"):                       # 刚建好就问，没说是哪一条
        got = uid()
        rid2 = remind(lh, c, got, "后天提醒我交水费", "交水费", "后天")
        lines, rec = ask(lh, c, text, got)
        assert any(x.startswith("提醒「交水费」。") and "没说几点" in x for x in lines) and rec["asked"] == [rid2], text
        c.reminder(rid2, status="cancelled")
    for text in ("怎么是十点啊", "怎么是九点半", "怎么办"):
        got = uid()
        rid2 = remind(lh, c, got, "后天提醒我交水费", "交水费", "后天")
        assert ask(lh, c, text, got)[0] == [], text
        c.reminder(rid2, status="cancelled")
    for text in ("灯泡那条怎么定在九点？", "你怎么把灯泡定在九点的？", "灯泡那条怎么这么早"):
        lines, rec = ask(lh, c, text)
        assert [x.split("。")[0] for x in lines] == ["提醒「买灯泡」"] and rec["like"] == [rid], text
    for text in ("灯泡的提醒怎么取消？", "灯泡怎么换", "九点的会怎么去"):
        assert ask(lh, c, text)[0] == [], text


def test_two_with_the_same_word_are_both_said(lh, env):
    c = lh.client()
    remind(lh, c, uid(), "明天上午 9 点提醒我给房东打电话", "给房东打电话", "明天上午 9 点")
    remind(lh, c, uid(), "后天上午 9 点提醒我给房东转钱", "给房东转钱", "后天上午 9 点")
    lines, _ = ask(lh, c, "房东的事为什么提醒我两次")
    assert [x.split("。")[0] for x in lines] == ["提醒「给房东转钱」", "提醒「给房东打电话」"]
    conv = uid()
    assert len(ask(lh, c, "给房东转钱和给房东打电话为什么都定在九点", conv)[1]["asked"]) == 2
    talk(lh, c, conv, "九点我在开会", plan=False)                      # 问的是两条，不知道说的是哪一条的时间：不单问
    assert lh.local.asked(FIT) == []


def test_why_it_stayed_here(lh, env):
    """「刚才为什么没去问云端」：上一轮发不发云端那几句。"""
    c, conv = lh.client(), uid()
    lh.app.cloud = None
    ask(lh, c, "我这周有什么安排", conv)
    (line,), rec = ask(lh, c, "刚才为什么没去问云端", conv)
    assert "你说「我这周有什么安排」，那一轮：" in line and "发不发云端：没配云端的 key：这一轮只在本机答" in line and line.endswith("。配上云端的 key 以后才会发") and rec["no_cloud"]


def test_without_a_cloud(lh, env):
    """没配云端的：照样给当时的依据；问别的为什么，说到的那一件对得上才给那一件的，只对上两个字的不给，也不说没有留下。"""
    c = lh.client()
    remind(lh, c, uid(), "明天上午 9 点提醒我去银行问那笔钱", "去银行问那笔钱", "明天上午 9 点")
    lh.app.cloud = None
    (line,), rec = ask(lh, c, "你为什么提醒我去银行问那笔钱")
    assert line.startswith("提醒「去银行问那笔钱」。") and rec["local_materials"].startswith("[1] 我当时的依据｜")
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "各家不一样。"}
    lines, rec = ask(lh, c, "为什么银行要收年费")
    assert (lines, rec["why"]) == ([], [])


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
    (line,), _ = ask(lh, c, "交物业费你怎么没提醒我？")
    assert f"{d['chose']}（当时的依据：{d['why']}）" in line and line.endswith(d["change"])


def test_a_why_about_somebody_else_is_answered_from_what_was_found(lh, env):
    """问的是别人（「小王怎么没提醒我交表」）：秘书自己这边没有的那一行排在查到的后面，写明只说它自己；配了云端的照常发。"""
    c, cloud = lh.client(), lh.app.cloud
    env.w.upload([note("n1", "小王说他没提醒我交表，是因为以为我已经交了。", "2026-12-24T11:00:00")])
    env.project()
    lh.local.keywords, lh.app.cloud = ["小王", "交表"], None
    lines, rec = ask(lh, c, "小王怎么没提醒我交表")
    assert lines == ["关于「小王…交表」没有留下为什么的记录：提醒、记住的事、你跟我说过的话里都没找到它，所以说不出为什么。这只是说我自己定的、做的；他问的要是别人、别处的事，看上面的资料"]
    *_, found, last = rec["local_materials"].split("\n")
    assert "以为我已经交了" in rec["local_materials"] and "我当时的依据" not in found and last.startswith(f"[{rec['why'][0]}] 我当时的依据｜")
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
    (line,), rec = ask(lh, c, "快递到了没有，你今天怎么没告诉我")
    assert re.match(".*起看「快递到了没有」的 2 次出错了，没看成，所以没告诉你：不是看了没事。", line) and line.index("没看成") < line.index("没什么要说") and "BadAnswer" not in line
    lh.app.write([ledger.record(AUDIT_CHECK, "i1/4", ok, t)], since=None)
    (line,), _ = ask(lh, c, "快递到了没有，你今天怎么没告诉我")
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
    ask(lh, c, "买菜和交报告这两条为什么这么定", asked_in)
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
    ask(lh, c, "给早睡群发通知那条为什么定在十点", there)
    ask(lh, c, "你为什么记着早睡", there)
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
    (line,), _ = ask(lh, c, "体检约了没有那条，你为什么收起来了")
    assert line.endswith("还没办完的，跟我说哪天再提醒")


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
    got = follow(c.send(asked_in, uid(), "你为什么提醒我交报告"))
    assert erased and got["end"]["type"] == "error" and got["end"]["error"] != "internal", got["end"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND ext_id = %s AND payload->>'status' = 'done'", f"{asked_in}/1") == 0


def test_a_line_changed_later_is_quoted_as_it_was(lh, env):
    c = lh.client()
    say(lh, c, "记住，我对花生过敏", [fact("对花生过敏", "健康")])
    c.rewrite("f1", "对核桃过敏")
    lines, _ = ask(lh, c, "谁让你记我对花生过敏的")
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
    lines, _ = ask(lh, c, "你怎么没问我体检的事")
    assert "没再记跟进「体检约了没有」：你取消过同一件" in lines[0]


def test_each_kind_of_thing_says_its_own(lh, env):
    """清单上的一条、名字、办的事、压着没说的跟进、秘书自己说的一句：各从各的记录里说。没说是哪件的（「为什么跟我说这个」）：它最后说的那一句。"""
    c, t = lh.client(), ledger.now_ms()
    lh.app.write([ledger.record(AUDIT_CHECK, f"i1/{t}", {"item_id": "i1", "item": "快递到了没有", "tell": False, "found": [], "found_total": 0, "model": "m", "prompt": "check-1",
                                                         "error": None, "message_id": None}, t)], since=None)
    (line,), _ = ask(lh, c, "快递到了没有，你怎么没告诉我")
    assert "看了「快递到了没有」，没什么要说（" in line and line.endswith("没有你还不知道的新情况）")

    seen(env, "青栎", "青栎是我们自己的群")
    lh.local.answers[JUDGE] = answers({"青栎": {"what": "你们自己的群", "kind": "机构", "verdict": "隐私"}})
    lh.judge()
    (line,), _ = ask(lh, c, "你为什么把青栎当成我的隐私")
    assert "（当时的依据：你们自己的群。见过 " in line and line.endswith("不对的，在词典里改")

    eid = step(env, "帮我填签证表")
    cell = {"cell": "c1", "exact": False, "site": "forms.test", "title": "签证表", "asked": None, "agreed": None, "do": "fill", "kind": None}
    lh.app.write([decisions.record(decisions.FILL, "「停留多久」填了 14 天", decisions.SELF, "你没说几天，照机票算的", by=decisions.MODEL, conversation_id=None,
                                   errand={"id": eid, "step": f"{eid}/t1"}, refs=[{"kind": "errand.step", "id": f"{eid}/t1"}], detail=cell)], since=None)
    (line,), _ = ask(lh, c, "签证表那件事你凭什么填 14 天")
    assert line.startswith("你让我办的那件事。") and "「停留多久」填了 14 天（当时的依据：你没说几天，照机票算的）" in line

    rid = inferred(env, "体检约了没有", datetime.now().astimezone() - timedelta(hours=1))
    (p,) = [x for x in reminders(env) if x["reminder_id"] == rid]
    lh.app.write([decisions.held(p, "quota", datetime.now().astimezone(), 3)], since=None)
    (line,), _ = ask(lh, c, "体检约了没有，你怎么没问我")
    assert "今天已经说满 3 条，按“每天最多说 3 条”的默认规矩" in line and "现在：到点了还没说（该在 " in line and line.endswith("以后你跟我说一句「每天最多找我 5 次」这样的，我记着，往后就照那个数。那时没有，才照默认的 3 条。你说了几点的提醒，到点就说，不占这几条")

    lh.app.write([ledger.record(PROACTIVE, "p9", {"conversation_id": INBOX, "message_id": "p9", "text": "你的包裹到前台了。", "alert": "包裹", "reason": "check", "seen": []}, ledger.now_ms()),
                  decisions.told("i2", "包裹到了没有", [{"kind": "email", "seq": 1, "t": "2026-12-01T08:00:00+00:00"}], "i2/1", "p9", "m", "check-1", t)], since=None)
    (line,), rec = ask(lh, c, "为什么跟我说这个", INBOX)
    assert "我说的「你的包裹到前台了。」" in line and "从你的资料里找到的：邮件 1 条" in line and line.endswith("这样的不用告诉你，说一声") and rec["stay"] == "why"


def test_the_reason_shows_as_evidence(lh, env):
    """「答的过程」里用到的资料：写着是我当时的依据。"""
    c, conv = lh.client(), uid()
    remind(lh, c, conv, "明天上午 9 点提醒我交报告", "交报告", "明天上午 9 点")
    lh.local.answers[LOCAL_ANSWER] = lambda prompt: {"points": [{"ask": "为什么", "said": "建了提醒：交报告"}], "open": [], "answer": "你让我提醒的。"}
    _, rec = ask(lh, c, "你为什么提醒我交报告")
    lines = {s["title"]: s["lines"] for s in c.turn(rec["conversation"], rec["turn"])["explain"]}
    assert any(x.startswith("我当时的依据 ") for x in lines["查资料"]) and lines["发不发云端"][0] == "问的是我自己怎么定的，依据里有你的原话，就在本机答"
