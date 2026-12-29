"""彻底删一条记住的事：抄着它的都不留（erase.py 的 _quoting、_noted、_touched、_citing，docs/删除.md「秘书记住的事」）。
真的 uvicorn + 真的数据库 + 参考客户端，云端、本地模型是假的。数据全是编的：要删的字只在记下的那一句里，他说的话里没有
（他说的话不跟着这一条删，预演里说在哪），所以删完整个库、每个文件里一处都不许有。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from decision_fixture import apply as propose
from late import Job, everywhere
from test_errand_ledger import RUN, do_it, ledger, read_all  # noqa: F401 —— fixture（ledger：errand_lh 用它）
from test_errand_ledger import lh as errand_lh  # noqa: F401 —— fixture
from test_secretary import FILL, FOLLOWUP, INFERRED, LEARN, fill_none, uid
from test_secretary_erase import holding, turn
from test_secretary_learn import cancelled, corrs, fill_rules, head, learns, lh, read, sees  # noqa: F401 —— fixture
from test_secretary_memory import ask, explain, fact, found, habit, heads, say
from test_secretary_names import judged, seen
from test_secretary_proactive import inferred, proactive

from local_helper import erase
from local_helper.secretary import DECISION, FACT, HABIT, SERVER, authority, decisions, memory, rules
from local_helper.secretary import ledger as book
from local_helper.secretary.client import follow

WORD = "港口路"
LINE = f"住在{WORD}"


def undo_address(lh, c):                     # noqa: F811
    from test_stage4_retrieval import policy
    policy(lh, context_mode="full", auto_followup=False)
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处和联系方式")])
    e = heads(lh.env)["f1"]
    assert e["line"] == LINE and e["status"] == "active"
    return conv, dict(tool="forget", target="f1", version=e["seq"])


def legacy_undo(env, conv, n, note):
    """给真实已完成的一轮追加一版合成旧账，回放旧版备注及其外发副本，不触发模型或操作。"""
    from local_helper.gateway import NOTE
    with env.pool.connection() as conn:
        row = book.answered(conn, conv, n)
        p = row["payload"]
        p["local_note"] = note
        if out := p.get("outgoing"):
            msg, count = out["messages"][-1], out["note_lines"][-1]
            msg["content"] = (msg["content"].rsplit("\n", count)[0] + "\n" if count else msg["content"] + NOTE) + note
            out["note_lines"][-1] = 1
            p["answer"] = p["answer_raw"]
        for k in ("receipt_targets", "receipt_first", "itemized"):
            p.pop(k, None)
        old = book.record(row["kind"], row["ext_id"], p, book.ms(row["t_event"]), source=row["source_id"])
        book.append(conn, env.ctx.blobs, row["device_id"], [old], 1 << 20)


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
    from local_helper.gateway import NOTE, scrub

    c = lh.client()
    a, _ = say(lh, c, "记一下我现在的地址", [fact(LINE, "住处和联系方式")])
    start = len(lh.cloud.bodies)
    b, got = say(lh, c, "搬家了，现在住河边街", [fact("住在河边街", "住处和联系方式", replaces="f1")])
    ask(lh, c, "今天天气怎么样", b)
    first, second = lh.cloud.bodies[start:]
    ask(lh, c, "明天呢", a)
    was = f"记下了（关于你）：住在河边街，换掉了以前记的「{LINE}」"
    assert chose(c, memory_id="f2") == [was] and explain(c, b, 1)["记住"][1] == was
    assert {x["id"]: (x["line"], x["status"]) for x in c.memory()} == {
        "f1": (LINE, "replaced"), "f2": ("住在河边街", "active")}
    receipt = "已记下 f2，替换了 f1"
    assert turn(env, b, 1)["local_note"] == receipt and receipt in got["text"] and WORD not in got["text"]
    for n, body in enumerate((first, second), 1):
        sent_text = sent(env, b, n)
        assert sent_text == "\n".join(m["content"] for m in body["messages"])
        assert "本机备注(" in sent_text and "替换了原记录" in sent_text
        assert all(word not in sent_text for word in (WORD, "住在河边街", "f1", "f2"))
    rep = preview(lh, **({"memory": "f1"} if scopes[0] == "memory" else {"conversation": a}))
    assert {f"{b}/1", f"{b}/2"} <= set(rep["scrubbed"]) and f"{b}/1" in erase.text(rep)
    for s in scopes:
        wipe(lh, **({"memory": "f1"} if s == "memory" else {"conversation": a}))
    nowhere(lh, tmp_path)
    now = "记下了（关于你）：住在河边街，换掉了以前记的一条（已经彻底删了）"
    assert chose(c, memory_id="f2") == [now] and explain(c, b, 1)["记住"][1] == now
    assert [i for i, e in heads(env).items() if e["status"] == "active"] == ["f2"]
    assert [(x["id"], x["line"]) for x in c.memory()] == [("f2", "住在河边街")]
    assert turn(env, b, 1)["question"] == "搬家了，现在住河边街"
    assert all(WORD not in sent(env, b, n) for n in (1, 2))

    # 独立回放旧版合成记录。那时备注直接引用原文，次轮历史也有一份。
    old = {"content": "搬家了，现在住河边街" + NOTE + was}
    legacy = [
        {"turn": 1, "local_note": was, "outgoing": {"messages": [old], "note_lines": [1], "history": []}},
        {"turn": 2, "outgoing": {"messages": [old, {"content": "好的。"}, {"content": "今天天气怎么样"}],
                                 "note_lines": [1, 0, 0], "history": [1]}},
    ]
    clean = scrub(legacy, {1}, set(), {"f1": {LINE}})
    assert clean[0]["local_note"] is None
    for row in clean:
        assert row["outgoing"]["messages"][0]["content"] == "搬家了，现在住河边街"
        assert WORD not in json.dumps(row, ensure_ascii=False)


def test_the_turn_where_he_said_it_again_forgets_it_too(lh, env, tmp_path):      # noqa: F811
    """另一个对话提到同一条，另记了一件事。删前一条，保留后一条的原文和回执。"""
    from local_helper.gateway import scrub

    c = lh.client()
    say(lh, c, "记一下我现在的地址", [fact(LINE, "住处和联系方式")])
    b, got = say(lh, c, "地址还是老样子，另外我不吃辣", [fact(LINE, "住处和联系方式"), fact("不吃辣", "其他")])
    assert {x["id"]: x["line"] for x in c.memory()} == {"f1": LINE, "f2": "不吃辣"}
    assert f"以前就记着（关于你）：{LINE}" in explain(c, b, 1)["记住"]
    assert turn(env, b, 1)["local_note"] == "已有相同记忆 f1\n已记下 f2"
    assert "已有相同记忆 f1" in got["text"] and "已记下 f2" in got["text"]
    assert "已有相同记忆" in sent(env, b, 1) and WORD not in sent(env, b, 1)
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    assert [(x["id"], x["line"]) for x in c.memory()] == [("f2", "不吃辣")]
    assert turn(env, b, 1)["local_note"] == "已记下 f2"
    assert "已有相同记忆" not in sent(env, b, 1) and "已记下记忆" in sent(env, b, 1)
    details = explain(c, b, 1)
    assert "记下了（关于你）：不吃辣" in details["记住"] and "以前就记着一条（已经彻底删了）" in details["记住"]
    # 旧版合成备注没有编号，仍按原文只删对应的行。
    legacy = {"turn": 1, "local_note": f"以前就记着（关于你）：{LINE}\n记下了（关于你）：不吃辣"}
    clean, = scrub([legacy], {1}, set(), {"f1": {LINE}})
    assert clean["local_note"] == "记下了（关于你）：不吃辣"
    assert all("提醒" not in line for line in details["改"]), details["改"]


@pytest.mark.parametrize("older", [False, True])
def test_the_turn_where_he_undid_it_forgets_it_too(lh, env, tmp_path, monkeypatch, older):         # noqa: F811
    """撤销后擦除更正及后续历史。旧账回放只去掉目标元数据，必须能从实际更正追到这一轮。"""
    from test_stage4_sources import audit
    c = lh.client()
    conv, action = undo_address(lh, c)
    if older:
        append = book.append

        def historical(conn, blobs, device, recs, limit):
            for r in recs:
                if r["kind"] == "audit.correct" and r["ext_id"] == f"{conv}/2":
                    r["payload"].pop("memory_ids")
            return append(conn, blobs, device, recs, limit)

        monkeypatch.setattr(book, "append", historical)
    lh.local.plan = dict(actions=[action], question=None, supplement=True)
    ask(lh, c, "刚才那条记错了，撤掉", conv)
    was, before = turn(env, conv, 2), audit(lh, conv, 2)
    assert heads(env)["f1"]["status"] == "removed" and was["local_note"] == "已移除记忆 f1"
    assert before.get("memory_ids") == (None if older else ["f1"])
    assert LINE in before["made"][0]["line"] and holding(env, WORD)["audit.correct"] >= 2
    if older:
        legacy_undo(env, conv, 2, before["made"][0]["line"])
        was = turn(env, conv, 2)
        assert WORD in was["local_note"]
    lh.local.plan = dict(actions=[], question=None)
    ask(lh, c, "今天天气怎么样", conv)
    for n in (2, 3):
        assert (WORD in sent(env, conv, n)) == older
        assert ("已移除记忆" in sent(env, conv, n)) != older
    rep = preview(lh, memory="f1")
    assert rep["scrubbed"] == [f"{conv}/{n}" for n in (1, 2, 3)] and rep["records"]["chat.correction"] == 1
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    two = turn(env, conv, 2)
    if not older:
        assert was["answer"].endswith("> 好的。") and "f1" in was["answer"]
    answer = was["answer"] if older else "附加答复（仅供参考）\n\n> 好的。"
    assert (two["question"], two["answer"], two["status"], two["local_note"]) == (was["question"], answer, "done", None)
    assert follow(c.events(conv, 2))["text"] == two["answer"]
    assert all("已移除记忆" not in sent(env, conv, n) for n in (2, 3))
    kept = audit(lh, conv, 2)
    assert kept.get("memory_ids") == (None if older else ["f1"]) and [set(x) for x in kept["made"]] == [{"id"}] and kept["erased"]


def told(p: dict) -> str:
    """这一轮的备注，和程序在回答末尾自己跟他说的。"""
    return f"{p['local_note']}\n{(p.get('ask') or {}).get('said')}"


@pytest.mark.parametrize("text, replace", [("地址那条先别撤销，我想想", False), ("不对，是河边街", False), ("不对，是河边街", True)])
def test_the_turn_where_he_was_asked_about_it_forgets_it_too(lh, env, tmp_path, text, replace):   # noqa: F811
    """明确追问和替换分开回放。观察对象、真正写入的对象分开记录。"""
    from test_stage4_sources import audit
    c = lh.client()
    conv, old = undo_address(lh, c)
    if replace:
        say(lh, c, text, [fact("住在河边街", "住处和联系方式", replaces="f1")], conv)
        assert f"换掉了以前记的「{LINE}」" in explain(c, conv, 2)["记住"][1]
        assert heads(env)["f1"]["replaced_by"] == "f2" and heads(env)["f2"]["status"] == "active"
    else:
        lh.local.plan = dict(actions=[], question=f"「{LINE}」没动。你想怎样改？")
        ask(lh, c, text, conv)
        assert f"「{LINE}」没动" in told(turn(env, conv, 2)) and heads(env)["f1"]["seq"] == old["version"]
    before = audit(lh, conv, 2)
    assert "f1" in before["observed"] and before["memory_ids"] == (["f2"] if replace else [])
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    kept = audit(lh, conv, 2)
    assert kept["memory_ids"] == before["memory_ids"] and kept["unclear"] == [] and kept["found"] == []
    assert "outcome" not in kept and "result" not in kept and turn(env, conv, 2)["question"] == text
    if replace:
        assert in_use(env) == {"f2": "住在河边街"}
    else:
        assert kept["erased"] and turn(env, conv, 2).get("ask") is None


def test_the_undo_said_again_forgets_it_too(lh, env, tmp_path, monkeypatch):       # noqa: F811
    """撤销落账后丢回执，同一签名消息重放只能收到同一结果，彻底删除也擦掉已办通知。"""
    from test_stage4_interruption import shown
    from test_stage4_sources import audit
    c = lh.client()
    conv, action = undo_address(lh, c)
    text, mid = "刚才那条记错了，撤掉", uid()
    apply = lh.app.commit_actions

    def disconnect(*args, **kwargs):
        apply(*args, **kwargs)
        raise ConnectionError("synthetic lost reply")

    lh.local.plan = dict(actions=[action], question=None)
    with monkeypatch.context() as patch:
        patch.setattr(lh.app, "commit_actions", disconnect)
        first = follow(c.send(conv, mid, text))["end"]
    repeated = follow(c.send(conv, mid, text))["end"]
    assert first["type"] == repeated["type"] == "error"
    message, = shown(c, conv)
    for report in (first["detail"], repeated["detail"], message):
        assert "f1" in report and "移除" in report and "已执行" in report and WORD not in report
    assert heads(env)["f1"]["status"] == "removed" and len(corrs(env)) == 1
    assert env.scalar("SELECT count(*) FROM records WHERE kind='audit.correct' AND ext_id=%s", f"{conv}/2") == 1
    assert f"撤销了记下的「{LINE}」" in audit(lh, conv, 2)["made"][0]["line"]

    # 早期客户端按新的一轮重发，旧账把上一次的结果抄入这一轮的备注。
    lh.local.plan = dict(actions=[], question=None)
    ask(lh, c, text, conv)
    assert not audit(lh, conv, 3)["outcome"]["effects"] and len(corrs(env)) == 1
    old = f"刚才已经改了：撤销了记下的「{LINE}」"
    legacy_undo(env, conv, 3, old)
    with env.pool.connection() as conn:
        row = book.head(conn, "audit.correct", f"{conv}/3")
        data = dict(row["payload"], memory_ids=["f1"], again=[2], local_note=old)
        book.append(conn, env.ctx.blobs, SERVER, [book.record("audit.correct", f"{conv}/3", data, book.ms(row["t_event"]))], 1 << 20)
    assert old in turn(env, conv, 3)["local_note"] and old in audit(lh, conv, 3)["local_note"]
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)
    assert not shown(c, conv) and "f1" not in follow(c.events(conv, 2))["end"]["detail"]
    assert audit(lh, conv, 3)["erased"] and turn(env, conv, 3)["local_note"] is None


def signed_ban(lh, c):                   # noqa: F811
    """原文只在合成的记忆、模型决定和派生记录中，用户问题不含测试词。"""
    item = dict(habit(f"禁止创建任何提醒，包括{WORD}的事项"), kind="ban", deny=["remind"])
    conv, _ = say(lh, c, "记一下我的提醒禁令", [item])
    saved, = heads(lh.env).values()
    assert saved["line"] == item["line"] and authority.scope(saved) == {"remind"}
    return conv, saved


@pytest.mark.parametrize("how", ["别人说的", "没看准", "没另记"])
def test_the_turn_where_he_was_told_it_still_holds_forgets_it_too(lh, env, tmp_path, how):     # noqa: F811
    """转述、澄清及重申都不放开禁令。引用原文的追问、重复决定和后续历史都随禁令擦除。"""
    c = lh.client()
    conv, saved = signed_ban(lh, c)
    key, line = saved["id"], saved["line"]
    text = {"别人说的": "邻居说，现在可以提醒了", "没看准": "是不是可以提醒了", "没另记": "原来的规矩不变"}[how]
    prior = dict(tool="remember", kind="ban", line=line, deny=["remind"], values=[],
                 starts=None, ends=None, version=None, replaces=None)
    question = f"「{line}」仍然有效。需要查看规则吗？"
    lh.local.plan = dict(actions=[prior] if how == "没另记" else [], question=question)
    _, result = ask(lh, c, text, conv)
    assert question in result["end"]["message"]["text"] and WORD in told(turn(env, conv, 2))
    audit = env.scalar("SELECT payload FROM records WHERE kind='audit.correct' AND ext_id=%s", f"{conv}/2")
    assert key in audit["observed"] and audit["outcome"]["question"] == question
    assert [event["raw"] for event in audit["found"]] == ([propose(lh.local.plan)] if how == "没另记" else [])
    assert lh.local.moves[-1] == ({"action": "question", "text": question} if how == "没另记"
                                  else {"action": "answer", "clarification": question})
    assert audit["outcome"]["effects"] == ([dict(tool="remember", id=key, created=False, unchanged=True, enforcement="enforced")]
                                           if how == "没另记" else [])
    lh.local.plan = dict(actions=[], question=None)
    ask(lh, c, "今天天气怎么样", conv)
    assert list(heads(env)) == [key] and heads(env)[key]["status"] == "active"
    assert authority.blocked(heads(env).values()) == {"remind": key}
    assert holding(env, WORD)["audit.correct"] >= 2
    wipe(lh, memory=key)
    nowhere(lh, tmp_path)
    assert turn(env, conv, 2)["question"] == text and turn(env, conv, 2).get("ask") is None


def test_a_ban_freed_and_said_again_forgets_it_too(lh, env, tmp_path, monkeypatch):         # noqa: F811
    """中断后重发的“对”不能替用户解禁。签名 App 才可解除，彻底删除还须擦除原文及副本。"""
    c = lh.client()
    conv, saved = signed_ban(lh, c)
    key, line = saved["id"], saved["line"]
    lh.local.plan = dict(actions=[], question=f"是否要在 App 中管理「{line}」？")
    ask(lh, c, "规则在哪里改", conv)
    assert WORD in told(turn(env, conv, 2))
    proposed = dict(tool="forget", target=key, version=saved["seq"])
    # A refused action has no cloud call. Lose the local reply after the refusal commits instead.
    from local_helper.secretary import kernel
    apply = kernel.execute

    def disconnect(*args, **kwargs):
        result = apply(*args, **kwargs)
        assert result.code == "protected_memory"
        raise ConnectionError("lost local rejection")

    with monkeypatch.context() as patch:
        patch.setattr(kernel, "execute", disconnect)
        lh.local.plan = dict(actions=[proposed], question=None)
        sent = len(lh.cloud.bodies)
        interrupted = follow(c.send(conv, uid(), "对"))["end"]
        assert interrupted["type"] == "error" and "待授权" in interrupted["detail"]
        assert len(lh.cloud.bodies) == sent
    lh.local.plan = dict(actions=[proposed], question=None)
    mid = uid()
    lh.cloud.answers.append(["未解除。"])
    for _ in range(2):
        assert follow(c.send(conv, mid, "对"))["end"]["type"] == "done"
    for n in (3, 4):
        audit = env.scalar("SELECT payload FROM records WHERE kind='audit.correct' AND ext_id=%s", f"{conv}/{n}")
        assert audit["result"]["code"] == "protected_memory" and audit["outcome"]["effects"] == []
    assert env.scalar("SELECT count(*) FROM records WHERE kind='audit.correct'") == 4
    assert heads(env)[key]["seq"] == saved["seq"] and authority.blocked(heads(env).values()) == {"remind": key}
    assert c.rewrite(key, None, line)["status"] == "removed"
    assert not authority.blocked(heads(env).values()) and holding(env, WORD)["audit.correct"] >= 2
    wipe(lh, memory=key)
    nowhere(lh, tmp_path)
    assert not heads(env) and turn(env, conv, 4)["question"] == "对"


def test_a_turn_in_flight_that_undid_an_erased_line_stops_working(lh, env, tmp_path):     # noqa: F811
    """同一签名请求。第一批已撤销，第二批拟建提醒时彻底删除，不能重试或写入。"""
    from late import Gate
    from test_agent_kernel import create, plan
    from test_agent_replacement import Tape
    from test_stage4_workflow import names
    from local_helper import runtime
    c = lh.client()
    conv, action = undo_address(lh, c)
    gate = Gate()

    def decide(task):
        if not task.context["steps"]:
            return propose(plan(action).model_dump())
        assert task.context["steps"][-1]["data"]["effects"][0]["tool"] == "forget"
        gate()
        return propose(plan(create("交房租")).model_dump())

    agent = Tape(decide)
    lh.app._assistant = runtime.Assistant(agent, "fixture", runtime.Policy(context_mode="full", auto_followup=False), url=None)
    job = Job(lambda: follow(c.send(conv, uid(), "刚才那条记错了，撤掉。另外明天提醒我交房租")))
    try:
        gate.reached()
        assert heads(env)["f1"]["status"] == "removed" and len(corrs(env)) == 1
        wipe(lh, memory="f1")
    finally:
        gate.go.set()
    assert job.done()["end"]["error"] == "material_erased"
    assert names(agent) == ["changes.apply", "changes.apply"] and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    nowhere(lh, tmp_path)


# ───────────── 挪到另一个文件的一行，是同一条 ─────────────

def settle(lh, c) -> None:                           # noqa: F811
    """两个文件读回了，后台也把每一条里的名字看过了：不再有新的一版写进来（预演不拿锁，正数着的时候会多出一版）。"""
    c.memory()
    lh.wait(lambda: not any(memory.filling(e) for e in heads(lh.env).values()))


def in_file(lh, kind: str, change) -> None:          # noqa: F811
    """他改一个文件（change：旧的全文 → 新的全文）。拿着记忆的锁写，不和后台正好在重写这个文件的撞上。"""
    path = lh.app.memory_files().path(kind)
    with memory.locked(lh.env.pool):
        path.write_text(change(path.read_text() if path.exists() else ""))


def cut(lh, mid: str) -> None:                       # noqa: F811
    in_file(lh, memory.kind_of(mid), lambda t: "\n".join(x for x in t.split("\n") if not x.endswith(f" ^{mid}")))


def move(lh, mid: str, to: str | None = None, numbered: bool = True) -> None:        # noqa: F811
    """他把一行从它在的文件剪到另一个文件（to：路上改成了什么字）。还没读回。"""
    line = f"- {to or heads(lh.env)[mid]['line']}" + f" ^{mid}" * numbered
    cut(lh, mid)
    in_file(lh, HABIT if mid[0] == "f" else FACT, lambda t: t + line + "\n")


def noted(lh, c, kind: str = "fact", line: str = LINE) -> tuple[str, str]:           # noqa: F811
    """在一个对话里记下一条，写进了文件。返回（对话，编号）。"""
    conv, _ = say(lh, c, "记一下我现在的地址", [fact(line, "住处和联系方式") if kind == "fact" else habit(line)])
    settle(lh, c)
    [mid] = [i for i, e in heads(lh.env).items() if e["line"] == line]
    return conv, mid


def in_use(env) -> dict[str, str]:
    return {i: e["line"] for i, e in heads(env).items() if e["status"] == "active"}


def came(env, mid: str) -> list[str]:
    """这一条现在的那一句是从哪几条挪来的。"""
    return [x["id"] for x in heads(env)[mid]["moved_from"]]


@pytest.mark.parametrize("read_back", [True, False], ids=["读回过", "还没读回"])
@pytest.mark.parametrize("numbered", [True, False], ids=["带着编号", "去掉编号"])
@pytest.mark.parametrize("kind", ["fact", "habit"])
def test_a_line_he_moved_goes_with_the_conversation(lh, env, tmp_path, kind, numbered, read_back):       # noqa: F811
    """在对话里记下的一条，他剪到另一个文件去了：删说它的那个对话，挪过去的那一行也没了，文件里、总账里、检索里都没有。"""
    c = lh.client()
    conv, mid = noted(lh, c, kind)
    move(lh, mid, numbered=numbered)
    if read_back:
        settle(lh, c)
        [new] = in_use(env)
        assert new != mid and preview(lh, conversation=conv)["memory"] == {"gone": 2, "kept": 0}
    wipe(lh, conversation=conv)
    nowhere(lh, tmp_path)
    settle(lh, c)
    nowhere(lh, tmp_path)
    assert heads(env) == {}


def test_a_line_he_moved_says_where_it_was_said(lh, env):                        # noqa: F811
    """挪过去的新的一条：谁写的、在哪一轮说的，都接着旧的；App 里问它为什么，说得出是哪句话。以后他再改它，算改了记下的，挂在那条决定上。"""
    c = lh.client()
    conv, mid = noted(lh, c)
    move(lh, mid)
    settle(lh, c)
    [new] = [e for e in c.memory() if e["kind"] == "habit"]
    assert (new["id"], new["origin"], new["conversation_id"], new["turn"]) == ("h1", "said", conv, 1)
    old, e = heads(env)[mid], heads(env)["h1"]
    assert (e["origin"], e["said_in"], came(env, "h1")) == (old["origin"], old["said_in"], [mid]) and old["moved_from"] == []
    assert chose(c, memory_id="h1") == [f"记下了（关于你）：{LINE}"]
    c.rewrite("h1", "住在河边街", LINE)
    k = corrs(env)[-1]
    assert (k["memory_id"], k["before"], k["conversation_id"]) == ("h1", LINE, conv) and k["decision_id"] == c.decisions(memory_id=mid)["decisions"][0]["id"]
    assert heads(env)["h1"]["origin"] == {"by": "edited"} and came(env, "h1") == [mid]


def test_a_line_he_changed_on_the_way_stays_with_him(lh, env, tmp_path):         # noqa: F811
    """挪的时候改了字的（行尾带着编号，认得出）：是他亲手写的，删说它的那个对话，它留着；预演里写明是哪一条、怎么删。"""
    c = lh.client()
    conv, mid = noted(lh, c)
    move(lh, mid, "家在河边街附近")
    settle(lh, c)
    assert (heads(env)["h1"]["origin"], came(env, "h1")) == ({"by": "written"}, [mid])
    rep = preview(lh, conversation=conv)
    assert rep["reworded"] == ["h1"] and "你亲手改过字的 1 条（h1），不跟着删（它是你写的）；要删：local-helper erase memory 编号" in erase.text(rep)
    wipe(lh, conversation=conv)
    nowhere(lh, tmp_path)
    assert in_use(env) == {"h1": "家在河边街附近"}
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path, "河边街")


@pytest.mark.parametrize("to", [None, "家在港口路附近"], ids=["一字不差", "改了字"])
@pytest.mark.parametrize("end", ["f1", "h1"])
def test_either_number_erases_both(lh, env, tmp_path, end, to):                  # noqa: F811
    """按编号删，删哪一头，两头都没了，每一版都删；预演写明连带的是哪几个编号。"""
    c = lh.client()
    noted(lh, c)
    move(lh, "f1", to)
    settle(lh, c)
    rep = preview(lh, memory=end)
    other = "h1" if end == "f1" else "f1"
    assert rep["linked"] == [other] and f"和它是一条的（挪到另一个文件的）一起删：{other}" in erase.text(rep) and rep["memory"] == {"gone": 2, "kept": 0}
    wipe(lh, memory=end)
    nowhere(lh, tmp_path)
    settle(lh, c)
    assert heads(env) == {}


@pytest.mark.parametrize("numbered", [True, False], ids=["带着编号", "去掉编号"])
@pytest.mark.parametrize("scope", ["conversation", "f1", "h1", "f2"])
def test_moved_there_and_back(lh, env, tmp_path, scope, numbered):               # noqa: F811
    """挪过去又挪回来：从哪一头删、删对话，一路上的都没了。"""
    c = lh.client()
    conv, _ = noted(lh, c)
    for mid in ("f1", "h1"):
        move(lh, mid, numbered=numbered)
        settle(lh, c)
    assert in_use(env) == {"f2": LINE} and came(env, "f2") == ["f1", "h1"]
    wipe(lh, **({"conversation": conv} if scope == "conversation" else {"memory": scope}))
    nowhere(lh, tmp_path)
    settle(lh, c)
    assert heads(env) == {}


def moved_address(lh, env):                                                    # noqa: F811
    c = lh.client()
    a, _ = noted(lh, c, "habit")
    move(lh, "h1")
    settle(lh, c)
    moved = heads(env)["f1"]
    assert moved["section"] == "其他" and moved["origin"]["conversation_id"] == a
    return c, a, moved


@pytest.mark.parametrize("first", ["original", "repeat"])
def test_moved_and_then_said_again_somewhere_else(lh, env, tmp_path, first):      # noqa: F811
    """第二个对话独立说出整句。删任一个对话后只剩另一处说的版本，两个都删才彻底消失。"""
    c, a, moved = moved_address(lh, env)
    b, _ = say(lh, c, LINE, [fact(LINE, "其他", same="f1")])
    repeated = heads(env)["f1"]
    assert repeated["seq"] > moved["seq"] and repeated["said_in"]["conversation_id"] == b
    assert sorted(repeated["seen"]["turns"]) == sorted([[a, 1], [b, 1]])
    assert in_use(env) == {"f1": LINE}
    remove, keep = (a, b) if first == "original" else (b, a)
    wipe(lh, conversation=remove)
    settle(lh, c)
    assert in_use(env) == {"f1": LINE} and heads(env)["f1"]["origin"]["conversation_id"] == keep
    assert heads(env)["f1"]["seq"] == (repeated if keep == b else moved)["seq"]
    wipe(lh, conversation=keep)
    nowhere(lh, tmp_path)


@pytest.mark.parametrize("text,scope,code", [
    ("地址还是老样子", None, "ok"),
    ("不" + LINE, None, "ok"),
    ("> " + LINE, None, "no_instruction"),
    (LINE, {"tools": ["remember"], "targets": ["f1"], "spans": [{"kind": "document", "start": 0, "end": len(LINE)}]}, "no_instruction"),
    (LINE + "附件", {"tools": ["remember"], "targets": ["f1"], "spans": [{"kind": "web", "start": len(LINE), "end": len(LINE) + 2}]}, "ok"),
    (LINE, {"tools": ["remember"], "targets": []}, "scope_denied"),
], ids=["indirect", "negative", "quote", "document", "mixed", "no-target"])
def test_model_echo_does_not_own_the_moved_line(lh, env, tmp_path, text, scope, code):  # noqa: F811
    """模型复述、否定句中的片段、资料和超出授权的动作都不能变成独立来源。"""
    from test_authority import remember
    c, a, moved = moved_address(lh, env)
    b = uid()
    lh.local.plan = {"actions": [remember(LINE, section="其他")], "question": None}
    lh.cloud.answers.append(["收到。"])
    assert follow(c.send(b, uid(), text, scope=scope))["end"]["type"] == "done"
    assert env.scalar("SELECT payload->'result'->>'code' FROM records WHERE kind='audit.correct' AND ext_id=%s", f"{b}/1") == code
    latest = heads(env)["f1"]
    assert latest["origin"] == moved["origin"] and in_use(env) == {"f1": LINE}
    if code == "ok":
        assert latest["seq"] > moved["seq"] and latest["said_in"]["conversation_id"] == b
    else:
        assert latest["seq"] == moved["seq"]
    wipe(lh, conversation=a)
    settle(lh, c)
    assert heads(env) == {}
    if WORD not in text:
        nowhere(lh, tmp_path)
    wipe(lh, conversation=b)
    nowhere(lh, tmp_path)


@pytest.mark.parametrize("first", ["f1", "h1"])
def test_a_line_two_old_ones_match_follows_the_one_said_last(lh, env, tmp_path, first):      # noqa: F811
    """两个文件里都有过这一句，在两个对话里说的，都去掉了，他又写回一行：接后说的那一条（不管先去掉的是哪一条），两条都记着。"""
    c = lh.client()
    a, _ = noted(lh, c)
    b, _ = say(lh, c, "记住我的一个习惯", [habit(LINE)])
    settle(lh, c)
    for mid in (first, "h1" if first == "f1" else "f1"):
        cut(lh, mid)
        settle(lh, c)
    in_file(lh, HABIT, lambda t: t + f"- {LINE}\n")
    settle(lh, c)
    e = heads(env)["h2"]
    assert e["origin"]["conversation_id"] == e["said_in"]["conversation_id"] == b and came(env, "h2") == ["f1", "h1"]
    assert preview(lh, memory="f1")["linked"] == ["h1", "h2"]
    wipe(lh, conversation=a)
    assert in_use(env) == {"h2": LINE}
    wipe(lh, conversation=b)
    nowhere(lh, tmp_path)


@pytest.mark.parametrize("said", [False, True], ids=["他写的", "他说的"])
@pytest.mark.parametrize("scope", ["conversation", "f1", "h1"])
@pytest.mark.parametrize("how", ["App", "文件"])
def test_another_line_he_turned_into_it(lh, env, tmp_path, how, scope, said):    # noqa: F811
    """他把别的一条改成了这一句：从那一版起也是这一条的。删对话、按编号删这一句，它都回到改以前的样子（那几版说的是另一件事），预演写明；
    指着它自己的编号删，才整条没了，这一句也跟着没。"""
    c = lh.client()
    conv, _ = noted(lh, c)
    if said:
        noted(lh, c, "habit", "回答短一点")
    else:
        c.remember("habit", "回答短一点")
    if how == "App":
        c.rewrite("h1", LINE, "回答短一点")
    else:
        in_file(lh, HABIT, lambda t: t.replace("回答短一点", LINE))
    settle(lh, c)
    e = heads(env)["h1"]
    assert (e["origin"]["conversation_id"], e["said_in"]["turn"], came(env, "h1")) == (conv, 1, ["f1"])
    if scope != "conversation":
        rep = preview(lh, memory=scope)
        assert (rep["linked"], rep["turned"], rep["memory"]) == (([], ["h1"], {"gone": 1, "kept": 1}) if scope == "f1" else (["f1"], [], {"gone": 2, "kept": 0}))
        assert ("你把别的一条改成过这一句的：h1，只删改成它的那几版" in erase.text(rep)) == (scope == "f1")
    wipe(lh, **({"conversation": conv} if scope == "conversation" else {"memory": scope}))
    nowhere(lh, tmp_path)
    settle(lh, c)
    nowhere(lh, tmp_path)
    assert in_use(env) == ({} if scope == "h1" else {"h1": "回答短一点"})


def test_a_line_he_went_on_changing_after_it_became_this_one(lh, env, tmp_path):         # noqa: F811
    """改成了这一句以后又接着改字：接着改的那几版也算这一句的，一起删，回到改成它以前的样子。"""
    c = lh.client()
    noted(lh, c)
    c.remember("habit", "回答短一点")
    c.rewrite("h1", LINE, "回答短一点")
    c.rewrite("h1", "家在河边街附近", LINE)
    settle(lh, c)
    assert came(env, "h1") == ["f1"] and preview(lh, memory="f1")["turned"] == ["h1"]
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path, LINE, "河边街")
    assert in_use(env) == {"h1": "回答短一点"}


@pytest.mark.parametrize("scope", ["f1", "f2"])
def test_a_line_that_became_one_then_another(lh, env, tmp_path, scope):          # noqa: F811
    """一条先改成这一句，又改成另外记着的一句：两句不是一件事，按编号删哪一句，另一句一个字不少。"""
    c, other = lh.client(), "不吃辣"
    noted(lh, c)
    noted(lh, c, line=other)
    c.remember("habit", "回答短一点")
    c.rewrite("h1", LINE, "回答短一点")
    c.rewrite("h1", other, LINE)
    settle(lh, c)
    assert came(env, "h1") == ["f2"]
    rep = preview(lh, memory=scope)
    assert (rep["linked"], rep["turned"]) == ([], ["h1"])
    wipe(lh, memory=scope)
    nowhere(lh, tmp_path, LINE if scope == "f1" else other)
    assert in_use(env) == ({"f2": other, "h1": other} if scope == "f1" else {"f1": LINE, "h1": LINE})


def test_a_moved_line_he_turned_into_another_one(lh, env, tmp_path):             # noqa: F811
    """剪到另一个文件，行尾还带着旧编号，字却改成了另外记着的一句：它是那一句的。按编号删那一句，旧编号说的事不动。"""
    c, other = lh.client(), "不吃辣"
    noted(lh, c)
    noted(lh, c, line=other)
    move(lh, "f1", other)
    settle(lh, c)
    assert came(env, "h1") == ["f2"] and preview(lh, memory="f2")["linked"] == ["h1"]
    wipe(lh, memory="f2")
    nowhere(lh, tmp_path, other)
    assert {i: (e["line"], e["status"]) for i, e in heads(env).items()} == {"f1": (LINE, "removed")}


def test_a_line_only_replaced_there_is_not_called_erased(lh, env):               # noqa: F811
    """一条在别的对话里被换掉过，他挪走改了字：删换掉它的那个对话，那一句没删，预演不说它是「从删掉的那里挪来的」。"""
    c = lh.client()
    a, _ = noted(lh, c)
    b, _ = say(lh, c, "我搬到河边街了", [fact("住在河边街", "住处和联系方式", replaces="f1")])
    settle(lh, c)
    in_file(lh, HABIT, lambda t: t + "- 以前的家在港口路附近 ^f1\n")
    settle(lh, c)
    assert came(env, "h1") == ["f1"] and heads(env)["f1"]["status"] == "replaced"
    assert preview(lh, conversation=b)["reworded"] == [] and preview(lh, conversation=a)["reworded"] == ["h1"]


def test_a_line_he_had_edited_before_it_moved(lh, env, tmp_path):                # noqa: F811
    """说过一条，他在文件里改了字，再一字不差地挪过去：和没挪的时候一样，改过的那一句是他写的，删对话时留着。"""
    c = lh.client()
    conv, _ = noted(lh, c)
    c.rewrite("f1", "家在河边街附近", LINE)
    move(lh, "f1")
    settle(lh, c)
    assert heads(env)["h1"]["origin"] == {"by": "edited"}
    assert preview(lh, conversation=conv)["reworded"] == ["h1"]
    wipe(lh, conversation=conv)
    nowhere(lh, tmp_path)
    assert in_use(env) == {"h1": "家在河边街附近"}


def test_a_line_said_in_an_errand_and_moved(errand_lh, env, tmp_path):           # noqa: F811
    """办事时说的一件事，他挪到了另一个文件：删那件事，挪过去的也删。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    do_it(lh)
    read_all(lh)
    lh.wait(lambda: "f1" in heads(env))
    lh.local.answers[FILL] = fill_none
    settle(lh, c)
    move(lh, "f1")
    settle(lh, c)
    assert heads(env)["h1"]["origin"]["errand"]["id"] == RUN and heads(env)["h1"]["said_in"] is None
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "陈桂芳")
    assert "h1" not in heads(env)


def test_a_way_he_moved_among_the_habits_is_still_followed(lh, env):             # noqa: F811
    """记成了关于你的一句，说的其实是提醒定在几点：他挪进「我的习惯」，照样认出管着哪一样（他亲手放过去的，照这一句读）。"""
    c, line = lh.client(), next(iter(RULES))
    noted(lh, c, line=line)
    lh.local.answers[FILL] = fill_rules({line: {**rules.NONE, **RULES[line]}})
    move(lh, "f1")
    read(lh)
    assert heads(env)["h1"]["origin"]["by"] == "said" and heads(env)["h1"]["rule"] == RULES[line]


def test_a_learned_habit_he_moved_is_named_in_the_preview(lh, env):              # noqa: F811
    """答了“以后都这样吗”记下的习惯，他挪进「关于我」：删那个对话的预演里两个编号都写着，不跟着删。"""
    c = lh.client()
    conv = uid()
    cancelled(lh, c, conv, "面试怎么样了", "我自己有数")
    lh.local.answers[LEARN] = sees("面试")
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0) + timedelta(days=1))
    c.learn(learns(env)[0]["learn_id"], answer="yes")
    settle(lh, c)
    move(lh, "h1")
    settle(lh, c)
    assert heads(env)["f1"]["origin"]["by"] == "learned" and preview(lh, conversation=conv)["learned"] == ["f1", "h1"]


HOW = {"加句号": [f"{LINE}。"], "去空格": [LINE], "改走又改回": ["家在河边街附近", LINE]}


@pytest.mark.parametrize("scope", ["conversation", "memory"])
@pytest.mark.parametrize("by", ["文件", "App"])
@pytest.mark.parametrize("how", HOW)
def test_the_same_words_he_touched_are_still_the_ones_he_said(lh, env, tmp_path, how, by, scope):        # noqa: F811
    """在对话里记下的一条，他只添了个句号、去了个空格，或者改走又改回来：还是在那里说的那一句。删那个对话，它也没了。改走时他写的那一句是他自己的，留着。"""
    c = lh.client()
    said = "住在 港口路" if how == "去空格" else LINE
    conv, mid = noted(lh, c, line=said)
    was, now = heads(env)[mid], said
    for to in HOW[how]:
        if by == "App":
            c.rewrite(mid, to, now)
        else:
            in_file(lh, FACT, lambda t: t.replace(f"- {now} ^", f"- {to} ^"))
        settle(lh, c)
        now = to
    e = heads(env)[mid]
    assert (e["line"], e["origin"], e["said_in"], e["moved_from"]) == (HOW[how][-1], was["origin"], was["said_in"], [])
    left = {mid: "家在河边街附近"} if how == "改走又改回" and scope == "conversation" else {}
    rep = preview(lh, **({"conversation": conv} if scope == "conversation" else {"memory": mid}))
    assert (rep["memory"], rep["memory_kept"]) == ({"gone": 1 - len(left), "kept": len(left)}, [*left])
    assert (f"（{mid}）只删从这里来的版本" in erase.text(rep)) == bool(left)
    wipe(lh, **({"conversation": conv} if scope == "conversation" else {"memory": mid}))
    nowhere(lh, tmp_path, LINE, said)
    c.memory()
    nowhere(lh, tmp_path, LINE, said)
    assert in_use(env) == left


@pytest.mark.parametrize("by", ["文件", "App"])
def test_a_line_he_really_changed_stays_and_is_named(lh, env, tmp_path, by):     # noqa: F811
    """真改了字的（多了个「不」、换了门牌）：是他亲手写的，删对话时留着，预演写明是哪一条、怎么删。"""
    c = lh.client()
    conv, mid = noted(lh, c)
    to = "不住在港口路"
    if by == "App":
        c.rewrite(mid, to, LINE)
    else:
        in_file(lh, FACT, lambda t: t.replace(f"- {LINE} ^", f"- {to} ^"))
    settle(lh, c)
    assert heads(env)[mid]["origin"] == {"by": "edited"}
    rep = preview(lh, conversation=conv)
    assert rep["memory_kept"] == [mid] and f"记住的事 1 条（{mid}）只删从这里来的版本，别的版本（你亲手改过的、在别处说的）留着；要删：local-helper erase memory 编号" in erase.text(rep)
    wipe(lh, conversation=conv)
    assert in_use(env) == {mid: to}


@pytest.mark.parametrize("by", ["文件", "App"])
def test_a_rule_he_only_put_a_full_stop_to_is_followed(lh, env, by):             # noqa: F811
    """在对话里说过、模型没认出管着哪一样的一条规矩，他在文件里、App 里只添了个句号：是他亲手放在那儿的，照这一句认，管着程序。没碰过的不认。"""
    c, line = lh.client(), next(iter(RULES))
    noted(lh, c, "habit", line)
    lh.local.answers[FILL] = fill_rules({x: {**rules.NONE, **RULES[line]} for x in (line, f"{line}。")})
    read(lh)
    assert heads(env)["h1"]["rule"] is None
    if by == "App":
        c.rewrite("h1", f"{line}。", line)
    else:
        in_file(lh, HABIT, lambda t: t.replace(line, f"{line}。"))
    read(lh)
    assert heads(env)["h1"]["origin"]["by"] == "said" and heads(env)["h1"]["rule"] == RULES[line]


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
    from local_helper.secretary import CONVERSATION, MESSAGE, REMINDER, consent, when

    # 旧账本样本（7c4b6900^ 的 decisions._time）：how 只存编号，决定记录才引原文。
    # 现行模型不再让程序根据“明天”补时刻。下半段的时窗和配额仍由真实心跳判断。
    conv, now = uid(), book.now_ms()
    day = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=3)
    due = (day + timedelta(days=7)).astimezone(when.zone("Europe/London")).replace(minute=0)
    habits = heads(env)
    assert [habits[f"h{i}"]["line"] for i in range(1, 7)] == list(RULES)
    mine, links, unrelated = [], {}, set()
    messages = [book.record(CONVERSATION, conv, dict(conversation_id=conv, title="合成历史"), now)]
    archive = []
    for n, (said, text, at, used) in enumerate([
        ("提醒我交房租", "交房租", due.replace(hour=8), {"habit": "h1"}),
        ("下午五点前把发票交了", "交发票", due.replace(hour=15), {"lead_habit": "h2"}),
        ("面试", "面试怎么样了", due.replace(hour=21, minute=30), {"followup_habit": "h3", "part_habit": "h4"}),
    ], 1):
        rid, message = uid(), uid()
        mine.append(rid)
        origin = "inferred" if n == 3 else "asked"
        messages.append(book.record(MESSAGE, message, dict(conversation_id=conv, message_id=message,
                                    text=said, turn=n, tz="Europe/London"), now))
        item = dict(reminder_id=rid, conversation_id=conv, text=text, due_ms=book.ms(at), tz="Europe/London",
                    turn=n, created_ms=now, status="active", origin=origin, fired_ms=None, repeat=None,
                    how={k: {"id": mid} for k, mid in used.items()}, model="archive", prompt=origin,
                    seen=consent.pack({(conv, n)}))
        action, _ = decisions.of_reminder(item, message_id=message, said_ms=now)
        unrelated.add(action["ext_id"])
        refs = [{"kind": MESSAGE, "id": message}, *({"kind": HABIT, "id": mid} for mid in used.values())]
        why = "；".join(f"按你的习惯「{habits[mid]['line']}」" for mid in used.values())
        chosen = decisions.record(decisions.TIME, f"定在 {at:%H:%M}", decisions.HABIT, why, conversation_id=conv,
                                  by=decisions.MODEL if n == 3 else decisions.CODE, turn=n, reminder_id=rid, refs=refs,
                                  detail={"due_ms": book.ms(at), "rule": "", "repeat": None})
        archive += [book.record(REMINDER, rid, item, now), action, chosen]
        links[rid] = refs
    with env.pool.connection() as conn:
        book.append(conn, env.ctx.blobs, c.device_id, messages, 1 << 20)
        book.append(conn, env.ctx.blobs, SERVER, archive, 1 << 20)
    lh.app.catch_up()
    whys = set()
    for rid, refs in links.items():
        time, = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
        assert time["refs"] == refs and all(habits[r["id"]]["line"] in time["why"] for r in refs[1:])
        whys.add(time["why"])
    assert len(whys) == 3 and all(any(x in w for w in whys) for x in [*RULES][:4])
    for r in mine:                                # 提醒里没有那几句
        assert not any(x in json.dumps(head(env, r), ensure_ascii=False) for x in RULES)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "那件事怎么样了？", "alert": "那件事"}
    late, a, b = inferred(env, "体检怎么样了", day.replace(hour=22, minute=10)), inferred(env, "第一件", (day + timedelta(days=2)).replace(hour=9)), \
        inferred(env, "第二件", (day + timedelta(days=2)).replace(hour=9, minute=5))
    lh.beat((day + timedelta(days=1)).replace(hour=8))
    lh.beat((day + timedelta(days=2)).replace(hour=10))
    rows = env.scalar("SELECT json_agg(payload) FROM records WHERE kind='chat.decision'")
    held = {d["why"] for d in rows if d["point"] == "held"}
    assert {d["reminder_id"]: d["refs"] for d in rows if d["point"] == "held"} == {
        late: [{"kind": HABIT, "id": "h5"}], b: [{"kind": HABIT, "id": "h6"}]}
    assert any("只在 8 到 22 点找我" in w for w in held) and any("每天最多找我一次" in w for w in held), held
    related = {d["decision_id"]: {r["id"] for r in d["refs"] if r["kind"] == HABIT}
               for d in rows if d["point"] in ("time", "held")}
    assert set().union(*related.values()) == habits.keys()
    before = {rid: head(env, rid) for rid in [*mine, late, a, b]}
    sent_before = proactive(env, "followup")
    n = lh.scalar("SELECT count(*) FROM chat_reminders")
    for mid, e in heads(env).items():             # 预演数得到：认出它管着什么的那条，和照它定的
        rep = preview(lh, memory=mid)
        assert rep["records"]["chat.decision"] >= 2, (e["line"], rep["records"])
    removed = set()
    for mid, e in heads(env).items():
        wipe(lh, memory=mid)
        removed.add(mid)
        assert holding(env, e["line"]) == {}, e["line"]
        with env.pool.connection() as conn:
            assert all(book.head(conn, DECISION, did) for did in unrelated)
            for did, refs in related.items():
                assert bool(book.head(conn, DECISION, did)) == refs.isdisjoint(removed)
    nowhere(lh, tmp_path, *RULES)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == n == len(before) == 6
    assert {rid: head(env, rid) for rid in before} == before
    assert sent_before and proactive(env, "followup") == sent_before


def test_a_choice_the_model_made_by_a_habit_goes_with_it(lh, env, tmp_path):     # noqa: F811
    """模型说这一条跟进是照着哪条习惯记下的（decisions.follow）：两条决定都引着那一句。"""
    c = lh.client()
    line = "面试完都要问我一声结果"
    first, _ = say(lh, c, "记住我的一个习惯", [habit(line)])
    assert not lh.wait_inferred(first)["made"]
    at = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT10:00:00")
    lh.local.answers[INFERRED] = {"followups": [{"segment": 0, "what": "面试怎么样了", "when": at, "habit": "h1"}]}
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
    assert not lh.wait_inferred(conv)["made"]
    line = "面试完都要问我一声结果"
    c.rewrite("h1", line)
    at = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT10:00:00")
    lh.local.answers[INFERRED] = {"followups": [{"segment": 0, "what": "面试怎么样了", "when": at, "habit": "h1"}]}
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
    c, lines = lh.client(), [f"「第 {i} 次面试怎么样了」的事不用跟进" for i in (1, 2)]
    day = datetime.now().astimezone().replace(hour=10, minute=0)
    lh.local.answers[LEARN] = sees("面试")
    for i in (1, 2):
        cancelled(lh, c, uid(), f"第 {i} 次面试怎么样了", "我自己有数")
        lh.beat(day + timedelta(days=i))
        if i == 1:                                   # 答了是，又把记下的那一句改成了第 2 次的：第 2 次归纳出来的，已经记着
            c.learn(learns(env)[0]["learn_id"], answer="yes")
            c.rewrite("h1", lines[1], lines[0])
    wrote = [env.scalar("SELECT json_agg(payload->'skipped' ORDER BY seq) FROM records WHERE kind = 'audit.learn' AND payload->>'line' = %s", x) for x in lines]
    assert wrote == [[None], ["已经记着"]] and heads(env)["h1"]["line"] == lines[1]
    wipe(lh, memory="h1")
    nowhere(lh, tmp_path, *lines)
    assert len(corrs(env)) == 2


@pytest.mark.parametrize("answer", [None, "no"])
def test_a_question_with_the_same_words_goes_with_it(lh, env, tmp_path, answer):         # noqa: F811
    """问过「以后都这样吗」，没答、答了不是，他自己写下了一字不差的一句：彻底删它，问过的那一句也跟着删。问的是别的话：不动。"""
    c, other, line = lh.client(), *(f"「第 {i} 件怎么样了」的事不用跟进" for i in (1, 2))
    day = datetime.now().astimezone().replace(hour=10, minute=0)
    for i, x, said in ((1, other, "no"), (2, line, answer)):
        cancelled(lh, c, uid(), f"第 {i} 件怎么样了", "我自己有数")
        lh.local.answers[LEARN] = sees()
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
    say(lh, c, "记一下我现在的地址", [fact(LINE, "住处和联系方式")])
    assert heads(env)["f1"]["line"] == LINE
    with env.pool.connection() as conn:
        book.append(conn, env.ctx.blobs, SERVER, [decisions.record(
            decisions.REMEMBER, f"记下了（关于你）：住在河边街，换掉了以前记的「{LINE}」", decisions.SAID, "你说的", by="model",
            conversation_id=uid(), memory_id="f7", detail={"replaced": "f1"})], 1 << 20)
    wipe(lh, memory="f1")
    nowhere(lh, tmp_path)


@pytest.mark.parametrize("line", ['他说"住在港口路"最好', "路径是 C:\\港口路\\3 号"])
def test_a_line_with_quotes_or_backslashes(lh, env, tmp_path, line):             # noqa: F811
    c = lh.client()
    first, _ = say(lh, c, "记一下", [habit(line)])
    assert not lh.wait_inferred(first)["made"]
    at = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT10:00:00")
    lh.local.answers[INFERRED] = {"followups": [{"segment": 0, "what": "面试怎么样了", "when": at, "habit": "h1"}]}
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
    """办事时说的一件事，后来在对话里换掉了：删那件事，对话里的说明也不再显示原文。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    do_it(lh)
    read_all(lh)
    lh.wait(lambda: "f1" in heads(env))
    lh.local.answers[FILL] = {"lines": []}
    b, got = say(lh, c, "我妈改名了", [fact("妈妈改名叫林晚", "家人和朋友", replaces="f1")])
    assert {x["id"]: x["line"] for x in c.memory()} == {"f1": "妈妈叫陈桂芳", "f2": "妈妈改名叫林晚"}
    assert found(explain(c, b, 1)["记住"][1], "换掉了以前记的「妈妈叫陈桂芳」")
    assert turn(env, b, 1)["local_note"] == "已记下 f2，替换了 f1" and "替换了 f1" in got["text"]
    assert "替换了原记录" in sent(env, b, 1) and "陈桂芳" not in sent(env, b, 1)
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "陈桂芳")
    assert heads(env)["f2"]["status"] == "active"
    assert [(x["id"], x["line"]) for x in c.memory()] == [("f2", "妈妈改名叫林晚")]
    assert "换掉了以前记的一条（已经彻底删了）" in explain(c, b, 1)["记住"][1]


@pytest.mark.parametrize("before", [False, True])
def test_a_line_he_said_in_an_errand_and_rewrote_later(errand_lh, env, tmp_path, before):        # noqa: F811
    """办事时说的一件事，后来在 App 里改了一句：删那件事，写着原来那一句的更正也删；他改成的那一句是他自己写的，留着。
    before：以前在一个对话里说过，那个对话（连记下它的决定）先删了：更正没有挂的决定，只有这一条的编号，一样删。"""
    lh, c = errand_lh, errand_lh.client()                                        # noqa: F811
    if before:
        from local_helper.secretary import AUDIT_REMEMBER, consent
        from local_helper.secretary.client import ApiError

        mine = lh.local.plan
        conv, _ = say(lh, c, "我妈叫陈桂芳", [fact("妈妈叫陈桂芳", "家人和朋友")])
        lh.local.plan = mine
        first = heads(env)["f1"]["origin"]
        assert first["conversation_id"] == conv
    do_it(lh)
    read_all(lh)
    if before:
        # 现行流程中，办事模型重复同一句不能改写原来源。先核对重复动作确实发生。
        files = lh.app.memory_files()
        with memory.locked(env.pool) as conn, memory.writing(conn):
            said = conn.execute("SELECT ext_id, t_event FROM records WHERE kind='errand.said'"
                                " AND payload->>'said' LIKE %s", ("%陈桂芳%",)).fetchone()
            repeated = book.head(conn, AUDIT_REMEMBER, said["ext_id"])["payload"]
            assert repeated["observed"] == ["f1"] and not repeated["made"]
            old = memory.head(conn, FACT, "f1")
            assert old["origin"] == first and old["line"] == "妈妈叫陈桂芳"
            # 单独装入旧库可能遗留的重述版本（7c4b6900^ remember._again_said）。
            # 老版本换了 origin、保留旧出处，并未再建记忆决定。
            source = dict(by="said", conversation_id=None, turn=None, message_id=None, t_ms=book.ms(said["t_event"]),
                          tz=first["tz"], errand={"id": RUN, "step": said["ext_id"]})
            historical = memory.version(old, {"origin": source, "said_in": None}, source, book.now_ms())
            memory.append(files, conn, [historical])
        archived = heads(env)["f1"]
        assert {(conv, 1), consent.Errand(RUN)} <= consent.told_in(archived)
        assert archived["origin"] == source and not archived["said_in"]
        wipe(lh, conversation=conv)
        assert heads(env)["f1"]["origin"] == source and not chose(c, memory_id="f1")
        with pytest.raises(ApiError) as stale:
            c.rewrite("f1", "不应写入", seen="已经过期的旧版本")
        assert stale.value.status == 409 and heads(env)["f1"]["line"] == "妈妈叫陈桂芳"
    else:
        lh.wait(lambda: "f1" in heads(env) and heads(env)["f1"]["origin"].get("errand"))
    lh.local.answers[FILL] = {"lines": []}
    c.rewrite("f1", "妈妈改名叫林晚")
    assert holding(env, "陈桂芳")["chat.correction"] == 1 and [k["decision_id"] is None for k in corrs(env) if k["memory_id"] == "f1"] == [before]
    wipe(lh, errand=RUN)
    nowhere(lh, tmp_path, "陈桂芳")
    assert {i: (e["line"], e["status"]) for i, e in heads(env).items()} == {"f1": ("妈妈改名叫林晚", "active")}
