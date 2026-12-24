"""彻底删一条记住的事：抄着它的都不留（erase.py 的 _quoting、_noted、_touched、_citing，docs/删除.md「秘书记住的事」）。
真的 uvicorn + 真的数据库 + 参考客户端，云端、本地模型是假的。数据全是编的：要删的字只在记下的那一句里，他说的话里没有
（他说的话不跟着这一条删，预演里说在哪），所以删完整个库、每个文件里一处都不许有。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from late import Job, everywhere
from test_errand_ledger import RUN, do_it, ledger, read_all  # noqa: F401 —— fixture（ledger：errand_lh 用它）
from test_errand_ledger import lh as errand_lh  # noqa: F401 —— fixture
from test_secretary import ASKED, CORRECT, FILL, FOLLOWUP, INFERRED, LEARN, REMEMBER, uid
from test_secretary_erase import holding, turn, unanswered
from test_secretary_learn import cancelled, corrs, fill_rules, head, learns, lh, read, remind, talk  # noqa: F401 —— fixture
from test_secretary_memory import ask, explain, fact, found, habit, heads, say
from test_secretary_names import judged, seen
from test_secretary_proactive import inferred, proactive

from local_helper import erase
from local_helper.secretary import DECISION, SERVER, decisions, rules
from local_helper.secretary import ledger as book
from local_helper.secretary.client import follow

WORD = "港口路"
LINE = f"住在{WORD}"
UNDO = [{"target": "f1", "action": "undo", "when": None}]


def wipe(lh, **scope) -> dict:               # noqa: F811
    rep = erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(**scope), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    lh.app.catch_up()
    return rep


def preview(lh, **scope) -> dict:            # noqa: F811
    with lh.env.pool.connection() as conn:
        return erase.report(erase.plan(conn, erase.Scope(**scope), lh.env.ctx.blobs))


def nowhere(lh, tmp_path, *words: str) -> None:      # noqa: F811
    lh.env.project()
    assert everywhere(lh.env, words or [WORD], tmp_path) == {}


def sent(env, conv: str, n: int) -> str:
    """第 n 轮发给云端的全文。"""
    return "\n".join(m["content"] for m in turn(env, conv, n)["outgoing"]["messages"])


def chose(c, **by) -> list[str]:
    return [d["chose"] for d in c.decisions(**by)["decisions"]]


# ───────────── 对话里记下、换掉、又说一遍、撤销 ─────────────

@pytest.mark.parametrize("scopes", [["memory", "conversation"], ["conversation"], ["memory"]])
def test_the_line_that_was_replaced_is_nowhere(lh, env, tmp_path, scopes):       # noqa: F811
    """在对话 A 里记下，在对话 B 里换成了新的。App 里看得到换掉了什么；删了旧的那一条（或者说它的那个对话）以后哪儿都没有它：
    B 的决定、备注、发出去的全文、后面几轮抄着的历史。新的那一条照旧在用。"""
    c = lh.client()
    a, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    b, _ = say(lh, c, "搬家了，现在住河边街", [fact("住在河边街", "住处", replaces="f1")])
    ask(lh, c, "今天天气怎么样", b)
    ask(lh, c, "明天呢", a)
    was = f"记下了（关于你）：住在河边街，换掉了以前记的「{LINE}」"
    assert chose(c, memory_id="f2") == [was] and explain(c, b, 1)["记住"][1] == was
    assert WORD in turn(env, b, 1)["local_note"] and all("本机备注(" in sent(env, b, n) for n in (1, 2))
    rep = preview(lh, **({"memory": "f1"} if scopes[0] == "memory" else {"conversation": a}))
    assert {f"{b}/1", f"{b}/2"} <= set(rep["scrubbed"]) and f"{b}/1" in erase.text(rep)
    for s in scopes:
        wipe(lh, **({"memory": "f1"} if s == "memory" else {"conversation": a}))
    nowhere(lh, tmp_path)
    assert chose(c, memory_id="f2") == ["记下了（关于你）：住在河边街，换掉了以前记的一条（已经彻底删了）"]
    assert [i for i, e in heads(env).items() if e["status"] == "active"] == ["f2"]
    assert turn(env, b, 1)["local_note"] is None and turn(env, b, 1)["question"] == "搬家了，现在住河边街"
    assert all("本机备注(" not in sent(env, b, n) for n in (1, 2))


def test_the_turn_where_he_said_it_again_forgets_it_too(lh, env, tmp_path):      # noqa: F811
    """在另一个对话里又说了一遍（没有再记一条）：那一轮的备注里也有它。同一轮里记下的别的事，备注照旧写着。"""
    c = lh.client()
    say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    b, _ = say(lh, c, "地址还是老样子，另外我不吃辣", [fact(LINE, "住处", same="f1"), fact("不吃辣", "饮食")])
    assert WORD in turn(env, b, 1)["local_note"] and "不吃辣" in turn(env, b, 1)["local_note"]
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    assert "不吃辣" in turn(env, b, 1)["local_note"] and "以前就记着" not in turn(env, b, 1)["local_note"]


@pytest.mark.parametrize("older", [False, True])
def test_the_turn_where_he_undid_it_forgets_it_too(lh, env, tmp_path, monkeypatch, older):         # noqa: F811
    """在对话里撤销过，再彻底删：认改动的留底、备注、发出去的全文、后面一轮抄着的历史里都没有它；那一轮他说的话、回答不动。
    older：总账里有的留底没写撤销的是哪几条，照更正记录找到那一轮。"""
    c, write = lh.client(), lh.app.write
    if older:
        monkeypatch.setattr(lh.app, "write", lambda recs, **kw: write(
            [{**r, "payload": {k: v for k, v in r["payload"].items() if k != "memory_ids"}} for r in recs], **kw))
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    talk(lh, c, conv, "刚才那条记错了，撤掉", UNDO)
    ask(lh, c, "今天天气怎么样", conv)
    assert WORD in turn(env, conv, 2)["local_note"] and holding(env, WORD)["audit.correct"] == 1
    rep = preview(lh, memory="f1")
    assert rep["scrubbed"] == [f"{conv}/{n}" for n in (1, 2, 3)] and rep["records"]["chat.correction"] == 1
    was = turn(env, conv, 2)
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    two = turn(env, conv, 2)
    assert (two["question"], two["answer"], two["status"], two["local_note"]) == (was["question"], was["answer"], "done", None)
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' AND erased_by IS NULL ORDER BY seq DESC LIMIT 1")
    assert kept.get("memory_ids") == (None if older else ["f1"]) and [set(x) for x in kept["made"]] == [{"id"}] and kept["erased"]


@pytest.mark.parametrize("text, heard", [("地址那条先别撤销，我想想", []), ("不对，是河边街", []), ("不对，是河边街", [fact("住在河边街", "住处", replaces="f1")])])
def test_the_turn_where_he_was_asked_about_it_forgets_it_too(lh, env, tmp_path, text, heard):   # noqa: F811
    """他像是要撤销它、又说得不干脆，或者说它不对：没动、备注里写着它请他说清楚，或者换掉了。再彻底删它，留底、备注、发出去的全文里都没有。"""
    c = lh.client()
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    lh.local.answers[REMEMBER] = {"items": heard}
    talk(lh, c, conv, text, UNDO)
    assert (f"换掉了以前记的「{LINE}」" if heard else f"「{LINE}」没动") in turn(env, conv, 2)["local_note"] and "f1" in heads(env)
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' AND erased_by IS NULL ORDER BY seq DESC LIMIT 1")
    assert (kept["memory_ids"], kept["unclear"], kept["erased"]) == (["f1"], [], True)


def test_the_undo_said_again_forgets_it_too(lh, env, tmp_path):                  # noqa: F811
    """撤销的那一轮没答完，他把原话又发了一遍：那一轮的备注抄着「刚才已经改了：撤销了记下的……」，也擦掉。"""
    c = lh.client()
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    text = "刚才那条记错了，撤掉"
    unanswered(lh, c, conv, text, [{"once": False, **UNDO[0]}])
    talk(lh, c, conv, text, [])
    assert f"刚才已经改了：撤销了记下的「{LINE}」" in turn(env, conv, 3)["local_note"]
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)


def test_a_turn_in_flight_that_undid_an_erased_line_stops_working(lh, env, tmp_path):     # noqa: F811
    """这一轮撤销了它、正在摘提醒的时候它被彻底删了：和改过的提醒被删一样，这一轮停下，不再问模型，只记没答完。"""
    c = lh.client()
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    lh.local.correct, lh.local.answers[CORRECT] = True, {"changes": [{"what": None, "once": False, "reason": None, **UNDO[0]}]}
    lh.local.remind, lh.local.answers[ASKED] = True, {"reminders": [{"what": "交房租", "when": "明天", "deadline": False, "repeat": None, "until": None}]}
    go = threading.Event()
    lh.local.hold = (ASKED, go)
    lh.cloud.answers.append(["好的。"])
    job = Job(lambda: follow(c.send(conv, uid(), "刚才那条记错了，撤掉。另外明天提醒我交房租")))
    lh.wait(lambda: lh.local.asked(ASKED))
    wipe(lh, memory="f1")
    go.set()
    assert job.done()["end"]["error"] == "material_erased"
    assert len(lh.local.asked(ASKED)) == 1 and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    nowhere(lh, tmp_path)


# ───────────── 照它定的 ─────────────

RULES = {"没说几点的提醒都定在早上 8 点": {"kind": "time", "at": "08:00"}, "截止的事提前两小时提醒我": {"kind": "lead", "n": 2},
         "跟进的事都放在晚上问": {"kind": "followup", "part": "晚上"}, "只说晚上的提醒定在九点半": {"kind": "evening", "at": "21:30"},
         "只在 8 到 22 点找我": {"kind": "hours", "start": 8, "end": 22}, "每天最多找我一次": {"kind": "daily", "n": 1}}


def test_what_was_set_by_a_habit_does_not_keep_its_words(lh, env, tmp_path):     # noqa: F811
    """照习惯定的钟点、截止、跟进、压住的消息：提醒里只记编号，依据里引着那一句的决定跟着习惯删。提醒、消息照旧在。"""
    c = lh.client()
    Path(lh.settings.habits).write_text("".join(f"- {x}\n" for x in RULES))
    lh.local.answers[FILL] = fill_rules({x: {**rules.NONE, **r} for x, r in RULES.items()})
    read(lh)
    assert [e["rule"] is not None for e in heads(env).values()] == [True] * 6
    conv = uid()
    mine = [remind(lh, c, conv, "明天提醒我交房租", "交房租", "明天"), remind(lh, c, conv, "明天下午五点前把发票交了", "交发票", "明天下午五点前")]
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    ask(lh, c, "明天面试", conv)
    mine.append(lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'")))
    lh.local.answers[INFERRED] = {"followups": []}
    whys = {d["why"] for r in mine for d in c.decisions(reminder_id=r)["decisions"] if d["point"] == "time"}
    assert len(whys) == 3 and all(any(x in w for w in whys) for x in [*RULES][:4])
    for r in mine:                                # 提醒里没有那几句
        assert not any(x in json.dumps(head(env, r), ensure_ascii=False) for x in RULES)
    day = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=3)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "那件事怎么样了？", "alert": "那件事"}
    late, a, b = inferred(env, "体检怎么样了", day.replace(hour=22, minute=10)), inferred(env, "第一件", (day + timedelta(days=2)).replace(hour=9)), \
        inferred(env, "第二件", (day + timedelta(days=2)).replace(hour=9, minute=5))
    lh.beat((day + timedelta(days=1)).replace(hour=8))
    lh.beat((day + timedelta(days=2)).replace(hour=10))
    held = {d["why"] for d in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.decision'") if d["point"] == "held"}
    assert any("只在 8 到 22 点找我" in w for w in held) and any("每天最多找我一次" in w for w in held), held
    n = lh.scalar("SELECT count(*) FROM chat_reminders")
    for mid, e in heads(env).items():             # 预演数得到：认出它管着什么的那条，和照它定的
        rep = preview(lh, memory=mid)
        assert rep["records"]["chat.decision"] >= 2, (e["line"], rep["records"])
    for mid, e in heads(env).items():
        wipe(lh, memory=mid)
        assert holding(env, e["line"]) == {}, e["line"]
    nowhere(lh, tmp_path, *RULES)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == n and {late, a, b} and proactive(env, "followup")


def test_a_choice_the_model_made_by_a_habit_goes_with_it(lh, env, tmp_path):     # noqa: F811
    """模型说这一条跟进是照着哪条习惯记下的（decisions.follow）：两条决定都引着那一句。"""
    c = lh.client()
    line = "面试完都要问我一声结果"
    say(lh, c, "记住我的一个习惯", [habit(line)])
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午", "habit": "h1"}]}
    ask(lh, c, "明天面试")
    rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    assert sum(line in d["why"] for d in c.decisions(reminder_id=rid)["decisions"]) == 2
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path, line)
    assert head(env, rid)["status"] == "active"


def test_a_choice_made_by_the_line_he_rewrote_stays(lh, env, tmp_path):          # noqa: F811
    """说过一条习惯，后来他在 App 里改了一句，照改后的定过一处：删说它的那个对话，只有原来那一句没了；引着改后那一句的决定不动。"""
    c = lh.client()
    conv, _ = say(lh, c, "记住我的一个习惯", [habit(f"去{WORD}以前问我一声")])
    line = "面试完都要问我一声结果"
    c.rewrite("h1", line)
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午", "habit": "h1"}]}
    ask(lh, c, "明天面试")
    rid = lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    wipe(lh, conversation=conv)
    nowhere(lh, tmp_path)
    assert heads(env)["h1"]["line"] == line and sum(line in d["why"] for d in c.decisions(reminder_id=rid)["decisions"]) == 2


@pytest.mark.parametrize("scope", ["memory", "conversation"])
def test_a_name_judged_by_it_goes_with_it(lh, env, tmp_path, scope):             # noqa: F811
    """看着「关于我」里那一句认定是隐私的名字：那条决定引着那一句，删这一条、删说它的那个对话都跟着删。"""
    c = lh.client()
    conv, _ = say(lh, c, "记一下我的医生", [fact(f"医生在{WORD}，叫岑晚舟", "健康", ("岑晚舟", "人物"))])
    seen(env, "岑晚舟", "岑晚舟说晚点到")
    lh.judge()
    assert WORD in judged(env, "岑晚舟")[-1]["why"]
    wipe(lh, **({"memory": "f1"} if scope == "memory" else {"conversation": conv}))
    nowhere(lh, tmp_path)


def test_the_question_it_was_learned_from_goes_with_it(lh, env, tmp_path):       # noqa: F811
    """「以后都这样吗」答了是记下的习惯：问的那条消息、归纳那一句的留底也跟着删。归纳出来、因为已经记着没问的，也没有那一句。"""
    c, line = lh.client(), "面试的事不用跟进"
    day = datetime.now().astimezone().replace(hour=10, minute=0)
    lh.local.answers[LEARN] = {"habit": line}
    for i in (1, 2):
        lh.local.answers[INFERRED] = {"followups": [{"what": f"第 {i} 次面试怎么样了", "when": "明天上午"}]}
        conv, _ = ask(lh, c, f"明天第 {i} 次面试")
        lh.wait(lambda: lh.scalar("SELECT count(*) FROM chat_reminders WHERE origin = 'inferred'") == i)
        lh.local.answers[INFERRED] = {"followups": []}
        talk(lh, c, conv, "这个别跟进了，我自己有数", [{"target": "r1", "action": "cancel", "when": None, "reason": "我自己有数"}])
        lh.beat(day + timedelta(days=i))
        if i == 1:
            c.learn(learns(env)[0]["learn_id"], answer="yes")
    drafted = env.scalar("SELECT json_agg(payload->'skipped' ORDER BY seq) FROM records WHERE kind = 'audit.learn' AND payload->>'drafted' = %s", line)
    assert drafted == [None, "一样的问过了或者已经记着"] and heads(env)["h1"]["line"] == line
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path, line)
    assert len(corrs(env)) == 2


@pytest.mark.parametrize("answer", [None, "no"])
def test_a_question_with_the_same_words_goes_with_it(lh, env, tmp_path, answer):         # noqa: F811
    """问过「以后都这样吗」，没答、答了不是，他自己写下了一字不差的一句：彻底删它，问过的那一句也跟着删。问的是别的话：不动。"""
    c, line, other = lh.client(), "面试的事不用跟进", "合同的事不用跟进"
    day = datetime.now().astimezone().replace(hour=10, minute=0)
    for i, x, said in ((1, other, "no"), (2, line, answer)):
        cancelled(lh, c, uid(), f"第 {i} 件怎么样了", "我自己有数")
        lh.local.answers[LEARN] = {"habit": x}
        lh.beat(day + timedelta(days=i))
        if said:
            c.learn(next(q["learn_id"] for q in learns(env) if q["line"] == x), answer=said)
    c.remember("habit", line)
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path, line)
    assert [q["line"] for q in learns(env)] == [other] and len(corrs(env)) == 2


def test_an_older_decision_that_quotes_it_goes_with_it(lh, env, tmp_path):       # noqa: F811
    """总账里有的决定把换掉的那一句也抄了进去（detail.replaced 是它的编号）：照样跟着删。"""
    c = lh.client()
    say(lh, c, "记一下我现在的地址", [fact(LINE, "住处")])
    with env.pool.connection() as conn:
        book.append(conn, env.ctx.blobs, SERVER, [decisions.record(
            decisions.REMEMBER, f"记下了（关于你）：住在河边街，换掉了以前记的「{LINE}」", decisions.SAID, "你说的", by="model",
            conversation_id=uid(), memory_id="f7", detail={"replaced": "f1"})], 1 << 20)
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)


@pytest.mark.parametrize("line", ['他说"住在港口路"最好', "路径是 C:\\港口路\\3 号"])
def test_a_line_with_quotes_or_backslashes(lh, env, tmp_path, line):             # noqa: F811
    c = lh.client()
    say(lh, c, "记一下", [habit(line)])
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午", "habit": "h1"}]}
    ask(lh, c, "明天面试")
    lh.wait(lambda: holding(env, WORD).get(DECISION) == 3)
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path)


# ───────────── 办的事：不跟着删，逐件报出来 ─────────────

def test_an_errand_that_cites_it_stays_and_is_named(errand_lh, env, tmp_path):   # noqa: F811
    """填表时引着它的那件事整件才删得干净：不跟着删，预演和删完的报告里写明是哪一件、哪几处、怎么连它一起删；
    删除记录里只有编号和几处。没带编号、原文一样的（他当时自己说的）也报。照着做了以后哪儿都没有。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    for line in ("护照上的名字：ZHANG MINGYUAN", "2027-03-01 出发", "不吃辣"):
        c.call("POST", "/v1/memory", {"kind": "fact", "line": line})
    do_it(lh)
    read_all(lh)
    for mid, word, at in (("f1", "MINGYUAN", ["填「姓」"]), ("f2", "2027-03-01 出发", ["你说的话", "填「入境日期」"])):
        rep = preview(lh, memory=mid)
        (x,) = rep["cited"]
        assert x["errand"] == RUN and set(at) <= set(x["at"]) and "填「职业」" not in x["at"], x
        said = f"办的那件事 {RUN} 里引着这一条（不跟着删）：{'、'.join(x['at'])}；要连那件事一起删：local-helper erase errand {RUN}"
        assert said in erase.text(rep) and "chat.decision" not in rep["records"]
        done = wipe(lh, memory=mid)
        assert said in erase.text(done)
        assert env.scalar("SELECT payload->'cited' FROM records WHERE kind = 'ledger.erase' ORDER BY seq DESC LIMIT 1") == [{"errand": RUN, "at": len(x["at"])}]
        assert holding(env, word)["errand.step"] and holding(env, word)[DECISION]
    assert preview(lh, memory="f3")["cited"] == [] and "引着" not in erase.text(preview(lh, memory="f3")).replace("引着它那一句", "")
    step = env.scalar("SELECT payload FROM records WHERE kind = 'errand.step' AND payload->>'do' = 'fill' ORDER BY seq LIMIT 1")
    env.w.upload([{"source": "mac:errand", "kind": "errand.step", "ext_id": f"{RUN}/x", "t_event_ms": book.now_ms(),
                   "payload": {**step, "cites": [{"id": "f3", "line": "口味清淡"}]}}])         # 只有编号对得上（那一句写得不一样）：也报
    assert [x["errand"] for x in preview(lh, memory="f3")["cited"]] == [RUN]
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "MINGYUAN", "2027-03-01 出发")


def test_a_line_he_said_in_an_errand_and_replaced_later(errand_lh, env, tmp_path):       # noqa: F811
    """办事时说的一件事，后来在对话里换掉了：删那件事，对话里写着它的备注也擦掉。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    do_it(lh)
    read_all(lh)
    lh.wait(lambda: "f1" in heads(env))
    lh.local.answers[FILL] = {"lines": []}
    b, _ = say(lh, c, "我妈改名了", [fact("妈妈改名叫林晚", "家人和朋友", replaces="f1")])
    assert found(turn(env, b, 1)["local_note"], "换掉了以前记的「妈妈叫陈桂芳」")
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "陈桂芳")
    assert heads(env)["f2"]["status"] == "active"


@pytest.mark.parametrize("before", [False, True])
def test_a_line_he_said_in_an_errand_and_rewrote_later(errand_lh, env, tmp_path, before):        # noqa: F811
    """办事时说的一件事，后来在 App 里改了一句：删那件事，写着原来那一句的更正也删；他改成的那一句是他自己写的，留着。
    before：以前在一个对话里说过，那个对话（连记下它的决定）先删了：更正没有挂的决定，只有这一条的编号，一样删。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    if before:
        mine = lh.local.answers[REMEMBER]
        conv, _ = say(lh, c, "我妈叫陈桂芳", [fact("妈妈叫陈桂芳", "家人和朋友")])
        lh.local.answers[REMEMBER] = mine
    do_it(lh)
    read_all(lh)
    lh.wait(lambda: "f1" in heads(env) and heads(env)["f1"]["origin"].get("errand"))
    if before:
        wipe(lh, conversation=conv)
    lh.local.answers[FILL] = {"lines": []}
    c.rewrite("f1", "妈妈改名叫林晚")
    assert holding(env, "陈桂芳")["chat.correction"] == 1 and [k["decision_id"] is None for k in corrs(env) if k["memory_id"] == "f1"] == [before]
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "陈桂芳")
    assert {i: (e["line"], e["status"]) for i, e in heads(env).items()} == {"f1": ("妈妈改名叫林晚", "active")}
