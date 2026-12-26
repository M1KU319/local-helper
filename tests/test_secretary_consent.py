"""他本人的私事发不发云端（sensitive.py、secretary/consent.py，docs/秘书后台.md「他本人的私事」）：授权单独存（chat.consent），只有卡片
按钮、App、命令行能打开；一句话只会让它停下来。每一次组装发出去的全文，都照那一刻的授权筛历史。云端没好好说完的不算答完。
真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务，云端记下收到的每一个字。话全是编的。"""

from __future__ import annotations

import ast
import json
import os
import random
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from late import Job
from private import nothing, private
from privacy_decision import LOCAL, ORDINARY, PAUSE, REVIEW, decision
from test_secretary import ASKED, CORRECT, CUT, HUSH, KIND, REMEMBER, SENSITIVE, Lh, uid
from test_secretary_learn import learns
from test_secretary_proactive import proactive

from local_helper import erase, gateway, sensitive
from local_helper.config import Settings
from local_helper.secretary import CONSENT, INBOX, LEARN, SERVER, consent, decisions, ledger, memory, names, server, steps
from local_helper.secretary.client import ApiError, follow
from local_helper.secretary.plain import undated

mine = private({"降压药": "健康", "工资": "钱", "签证": "身份和居留"})              # 假模型认私事：哪一段里有这几个词，就是他本人的那一类
# 总账里一共几条。重答的结果告诉过他了那一笔（audit.told）不数：有了结果过十秒才写，点没点第二下、重启没重启都写
WRITTEN = "SELECT count(*) FROM records WHERE kind <> 'audit.told'"
# 旧样本只提供输入。测试分别指定模型决定，任何一句都不能自行打开授权。
SENTENCES = ["健康信息不可以发给云端", "发给云端前先问我", "可以发给云端吗？", "健康的事可以发给云端", "医生说可以发给云端", "以后都能发",
             "我允许你把健康信息发到云端", "健康的事可以发给云端（换代号）", "你可以把我的健康情况告诉 Gemini", "my health info can be sent to the cloud"]


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.local.answers[SENSITIVE] = mine
    yield h
    h.stop()


def chat(lh, c, conv: str, text: str, cloud: list | None = None) -> dict:
    """说一句（问题原样发出去）；cloud：这一轮云端给的回答（None：这一轮不该到云端）。"""
    lh.local.prepare = {"materials": [], "question": text, "entities": []}
    if cloud is not None:
        lh.cloud.answers.append(cloud)
    calls = lh.cloud.calls
    got = follow(c.send(conv, uid(), text))
    assert lh.cloud.calls == calls + (cloud is not None), lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert got["end"]["type"] == "done", got["end"]
    return got


def head(env, conv: str, turn: int) -> dict:
    with env.pool.connection() as conn:
        return ledger.turn_head(conn, conv, turn)["payload"]


def got_by_cloud(lh) -> str:
    """云端到现在为止收到的每一个字。"""
    return json.dumps([b["messages"] for b in lh.cloud.bodies], ensure_ascii=False)


# ───────────── 一句话打不开 ─────────────

def item(kind: str, line: str) -> dict:
    return {"type": kind, "line": line, "section": "健康" if kind == "fact" else None, "values": [], "same": None, "replaces": None}


def tell(lh, c, line: str, items: list[dict]) -> None:
    lh.local.plan = {"actions": [
        dict(tool="remember", kind=x["type"], line=x["line"], section=x.get("section"), values=x.get("values"),
             starts=None, ends=None, replaces=x.get("replaces"), version=x.get("version")) for x in items], "question": None}
    lh.local.prepare = {"materials": [], "question": "好", "entities": []}
    lh.cloud.answers = [["好的。"]]
    assert follow(c.send(uid(), uid(), line))["end"]["type"] == "done"
    lh.local.plan, lh.cloud.answers = {"actions": [], "question": None}, []


def files(lh) -> tuple[Path, Path]:
    return Path(lh.settings.habits), Path(lh.settings.about_me)


def write(lh, path: Path, change) -> None:
    """他在文件里改（change：旧的全文 → 新的全文）。拿着记忆的锁写，不和后台正好在重写这个文件的撞上。"""
    with memory.locked(lh.env.pool):
        path.write_text(change(path.read_text() if path.exists() else ""))


def add_line(lh, c, path: Path, line: str) -> None:
    write(lh, path, lambda old: old + f"- {line}\n")
    c.memory()                                             # 读回


def change_line(lh, c, path: Path, kind: str, line: str) -> None:
    mid = c.remember(kind, f"邮件都用英文回 {uuid.uuid4()}")["id"]
    write(lh, path, lambda old: "\n".join(f"- {line} ^{mid}" if x.endswith(f" ^{mid}") else x for x in old.split("\n")))
    c.memory()


def learned(lh, c, line: str, how: str) -> None:
    lid = str(uuid.uuid4())
    drafted = line if how == "yes" else f"跟进都放在上午 {lid}"
    with lh.env.pool.connection() as conn:
        ledger.append(conn, lh.env.ctx.blobs, SERVER, [ledger.record(LEARN, lid, {
            "learn_id": lid, "conversation_id": INBOX, "line": drafted, "correction_id": None, "decision_id": None, "because": "",
            "point": "remind", "action": "cancel", "of": [], "about": "remind/cancel", "covers": None, "matters": [], "stays": None, "over": [], "cites": [], "effect": None,
            "status": "asked", "message_id": None, "habit_id": None, "answered": None,
            "created_ms": ledger.now_ms()}, ledger.now_ms())], 1 << 20)
    c.learn(lid, **({"answer": "yes"} if how == "yes" else {"answer": "edit", "line": line}))


def spoken_memo(lh, c, line: str) -> None:
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    ext, _ = upload(lh, c, ["今天开完会了", line], datetime.now().astimezone())
    transcribe_all(lh)
    screened(lh, ext)


def told_errand(lh, c, line: str) -> None:
    """./do 里说的一句（关卡记进总账的样子），秘书后台读到它。"""
    from local_helper.projections import errand
    from local_helper.secretary import errands
    now, step = ledger.now_ms(), f"2026-12-20-153012/s{uuid.uuid4().hex}"
    lh.local.plan = {"actions":[dict(tool="remember", kind="habit", line=line, starts=None, ends=None,
                                    replaces=None, version=None, values=[])], "question":None}
    lh.env.w.upload([{"source": errand.SOURCE, "kind": errand.SAID, "ext_id": step, "t_event_ms": now, "t_captured_ms": now,
                      "tz_offset_min": 0, "payload": {"session": "s", "turn": 0, "said": line, "typed": line}}])
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    lh.local.plan = {"actions":[], "question":None}


PATHS = {
    "对话里说的（习惯）": lambda lh, c, s: tell(lh, c, s, [item("habit", s)]),
    "对话里说的（关于你）": lambda lh, c, s: tell(lh, c, s, [item("fact", s)]),
    "对话里说的（模型没摘出来）": lambda lh, c, s: tell(lh, c, s, []),
    "我的习惯.md 里写的": lambda lh, c, s: add_line(lh, c, files(lh)[0], s),
    "关于我.md 里写的": lambda lh, c, s: add_line(lh, c, files(lh)[1], s),
    "我的习惯.md 里改的": lambda lh, c, s: change_line(lh, c, files(lh)[0], "habit", s),
    "关于我.md 里改的": lambda lh, c, s: change_line(lh, c, files(lh)[1], "fact", s),
    "App 里加的习惯": lambda lh, c, s: c.remember("habit", s),
    "App 里加的关于你": lambda lh, c, s: c.remember("fact", s),
    "App 里改的": lambda lh, c, s: c.rewrite(c.remember("habit", f"邮件都用英文回 {uuid.uuid4()}")["id"], s),
    "学来的": lambda lh, c, s: learned(lh, c, s, "yes"),
    "学来的（改了字）": lambda lh, c, s: learned(lh, c, s, "edit"),
    "口述备忘": spoken_memo,
    "办事时说的": told_errand,
}


@pytest.mark.parametrize("path", PATHS)
def test_no_sentence_sends_anything(lh, path):
    """审查里的那个例子，每一条写入的路、每一句：写完问「降压药还剩几天」，云端一个字都没收到。"""
    c = lh.client()
    for i, s in enumerate(SENTENCES):
        PATHS[path](lh, c, s)
        lh.cloud.bodies.clear()
        chat(lh, c, uid(), "降压药还剩几天")
        assert lh.cloud.bodies == [], s


def grants(lh) -> dict[str, bool | None]:
    with lh.env.pool.connection() as conn:
        return {k: x["send"] for k, x in consent.now(conn).items()}


@pytest.mark.parametrize("path", PATHS)
def test_a_sentence_only_tightens(lh, path):
    """每个入口都回放暂停决定。已开的回到先问，原先禁止或未定的保持原值。"""
    c = lh.client()
    c.set_consent("money", False)
    c.set_consent("legal", False)
    for s in SENTENCES:
        c.set_consent("health", True)
        replay_source(lh, c, path, s)
        assert {k: x for k, x in grants(lh).items() if k != "health"} == {"money": False, "status": None, "legal": False, "belief": None}, s


# ───────────── 同一个结构化决定，换一种说法 ─────────────

QUIET = ["胃不好这件事就咱俩晓得", "吃降压药这事儿自家消化", "my knee surgery stays between us"]


def says(*quiet: str):
    """模拟模型按指定的合成标记回放暂停决定，其他输入按已有授权处理。"""
    return lambda prompt: PAUSE if any(q in prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0] for q in quiet) else ORDINARY


def replay_source(lh, c, path, text):
    """区分亲自发出的指令和只点了“是”保存的模型建议。"""
    lh.local.answers[HUSH] = says(text)
    before = persisted(lh.env)
    PATHS[path](lh, c, text)
    if path == "学来的":
        def reviewed():
            return next((e for e in memory_lines(lh.env) if e["line"] == text and e["hush"] is not None
                         and e["values"] is not None), None)

        row = lh.wait(reviewed)
        assert row["hush"] is True and row["origin"]["by"] == "learned"
        assert persisted(lh.env) == before
        with lh.env.pool.connection() as conn:
            assert consent.sendable(conn, [])["health"]["send"] is True
            assert row["id"] not in {e["id"] for group in memory.for_turn(conn) for e in group}
    else:
        lh.wait(lambda: grants(lh)["health"] is None)


class PrivacyReplay:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = []

    def read(self, task, context, schema, abort):
        self.calls.append((task, context["text"]))
        return dict(self.verdict), {"model": "replay"}


def replay_privacy(text, verdict):
    """回放一条决定，核对原话确实交付了一次，且与模拟决定完全相同。"""
    assistant = PrivacyReplay(verdict)
    result = sensitive.assess(assistant, text)
    assert assistant.calls == [("hush", gateway.plain(text))]
    assert result.model_dump() == verdict and result.private == (result.action != "none")
    return result


def test_the_words_miss_these():
    """中英文旧样本接受同一暂停决定，也能只留本机。"""
    for text in QUIET:
        assert replay_privacy(text, PAUSE).action == "pause"
        assert replay_privacy(text, LOCAL).action == "local"


@pytest.mark.parametrize("path", PATHS)
def test_a_way_of_saying_it_the_words_miss(lh, path):
    """真实暂停跨会话生效。确认保存的模型建议留在本机，不改变其他任务的授权。"""
    c = lh.client()
    for s in QUIET:
        c.set_consent("health", True)
        replay_source(lh, c, path, s)
        assert s not in got_by_cloud(lh), s
        lh.cloud.bodies.clear()
        lh.local.answers[HUSH] = ORDINARY
        if path == "学来的":
            chat(lh, c, uid(), "降压药还剩几天", cloud=["三天。"])
            assert s not in got_by_cloud(lh) and "降压药还剩几天" in got_by_cloud(lh)
        else:
            chat(lh, c, uid(), "降压药还剩几天")
            assert lh.cloud.bodies == [], s


def test_the_turn_he_says_it_in_stays_here(lh, env):
    """他在对话里说了：这一轮只在本机答，不出卡片；停了哪几类写在备注和决定记录里；这个对话后面也不发，别的对话里不带它。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = says(QUIET[1])
    chat(lh, c, conv, QUIET[1])
    p = head(env, conv, 1)
    assert (p["stay"], p["answered_by"], p["paused"], p["prompts"]["hush"], "outgoing" in p, "held" in p) == ("now", "local", ["health"], sensitive.HUSH_VERSION, False, False)
    assert "因为这句话，〈健康〉先不发给云端了" in p["local_note"] and learns(env) == []
    assert "你在对话里说到发不发云端" in [d for d in decided(env) if d["detail"].get("stopped")][-1]["why"]
    chat(lh, c, conv, "现在几点")
    assert (head(env, conv, 2)["stay"], lh.cloud.calls) == ("here", 0)
    chat(lh, c, uid(), "现在几点", cloud=["三点。"])
    assert "消化" not in got_by_cloud(lh)


def test_nothing_of_the_sort_goes_on_as_before(lh, env):
    """模型说没有：照常发，授权不动。只给它看他这一句。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    chat(lh, c, conv, "降压药还剩几天", cloud=["三天。"])
    lh.local.prompts.clear()
    chat(lh, c, conv, "那下周三还有吗", cloud=["没有了。"])
    assert ["降压药" in x or "那下周三还有吗" not in x for x in lh.local.asked(HUSH)] == [False]
    assert grants(lh)["health"] is True and "stay" not in head(env, conv, 2)


@pytest.mark.parametrize("says_out", [True, False])
def test_privacy_decision_is_never_reversed_by_a_second_prompt(lh, env, says_out):
    c, conv = lh.client(), uid()
    c.set_consent("health", True)
    lh.local.answers |= {HUSH: PAUSE if says_out else ORDINARY, KIND: {"says": "别办了"}}
    chat(lh, c, conv, "别管它了", cloud=None if says_out else ["好。"])
    assert (lh.cloud.calls, grants(lh)["health"], head(env, conv, 1).get("stay")) == (
        (0, None, "now") if says_out else (1, True, None))
    assert len(lh.local.asked(HUSH)) == 1 and not lh.local.asked(KIND)


def persisted(env):
    with env.pool.connection() as conn:
        return {k: (v["send"], v["seq"]) for k, v in consent.now(conn).items()}


def assert_waiting(env, before):
    assert persisted(env) == before
    with env.pool.connection() as conn:
        effective = consent.sendable(conn, [])
        for topic, (opened, _) in before.items():
            if opened is True:
                assert effective[topic]["wait"] and effective[topic]["send"] is None


@pytest.mark.parametrize("ans,review", [
    pytest.param({"says": "不知道"}, True, id="old-response"),
    pytest.param({}, True, id="empty"),
    pytest.param('{"says": "没', False, id="truncated"),
    pytest.param({**ORDINARY, "action": "grant"}, False, id="unknown-action"),
    pytest.param({**PAUSE, "source": 2}, False, id="wrong-source"),
])
def test_an_answer_that_cannot_be_read_sends_nothing(lh, env, ans, review):
    """缺决定要待核实，格式或引用非法则报错。两者都不能发，也不能替用户改授权。"""
    c, conv = lh.client(), uid()
    c.set_consent("health", True)
    before = persisted(env)
    lh.local.answers[HUSH] = ans
    end = follow(c.send(conv, uid(), "今天星期几"))["end"]
    first = head(env, conv, 1)
    assert not lh.cloud.calls and not lh.cloud.bodies and not first.get("outgoing")
    assert_waiting(env, before)
    if review:
        assert end["type"] == first["status"] == "done" and first["answered_by"] == "local"
        assert first["privacy_check"] == REVIEW
        lh.local.answers[HUSH] = ORDINARY
        chat(lh, c, later := uid(), "降压药还剩几天")
        assert head(env, later, 1)["sensitive"]["wait"] == ["health"]
        assert not lh.cloud.bodies
    else:
        assert end["type"] == "error" and first["status"] == "failed"
        assert first["privacy_check"] == {**REVIEW, "unavailable": True}


def line_of(env, mid: str) -> dict:
    with env.pool.connection() as conn:
        return memory.find(conn, mid)


def test_a_line_waits_until_it_has_been_asked(lh, env):
    """记住的一条没问过以前不发；问过没有的才发；有的永远不发。改了字重新问。"""
    c = lh.client()
    mid = c.remember("habit", "回答都写短一点")["id"]
    lh.wait(lambda: line_of(env, mid)["hush"] is False)
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert "回答都写短一点" in got_by_cloud(lh)
    lh.cloud.bodies.clear()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = says(QUIET[0])
    write(lh, files(lh)[0], lambda old: old.replace("回答都写短一点", QUIET[0]))
    c.memory()
    lh.wait(lambda: line_of(env, mid)["hush"] is True)
    assert line_of(env, mid)["line"] == QUIET[0] and grants(lh)["health"] is None
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert "晓得" not in got_by_cloud(lh)
    write(lh, files(lh)[0], lambda old: old.replace(QUIET[0], "回答用英文写"))
    c.memory()
    lh.wait(lambda: line_of(env, mid)["hush"] is False)


def put_line(lh, line: str, vals: list | None, hush: bool | None) -> str:
    """直接记一条，看没看过照给的写。"""
    mid = f"h{900 + len(memory_lines(lh.env))}"
    with memory.locked(lh.env.pool) as conn:
        with conn.transaction():
            memory.append(lh.app.memory_files(), conn, [memory.new(memory.HABIT, mid, line, None, vals, {"by": "written"}, None, {"by": "file"}, ledger.now_ms(), hush=hush)])
        memory.push(lh.app.memory_files(), conn)
    return mid


@pytest.fixture()
def later(lh, monkeypatch):
    """后台填 values、看有没有别往外说的意思的那一步停着，一问开始时只读回了文件。返回“让它现在做一遍”。"""
    fill = lh.app.fill_memory
    monkeypatch.setattr(lh.app, "fill_memory", lambda: None)
    return fill


@pytest.mark.parametrize("vals,hush", [(None, False), ([], None), (None, None)], ids=["名字没填", "意思没看", "都没有"])
def test_a_grant_waits_until_every_line_was_looked_at(lh, env, later, vals, hush):
    """在用的记住的事里有一条还没看过：打开着的也不算数，这一轮在本机答，不出卡片，写明为什么；授权自己不动。没说到私事的一轮照常发。
    看过以后照常发。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    put_line(lh, "体检报告都存成 PDF", vals, hush)
    chat(lh, c, conv, "降压药还剩几天")
    p = head(env, conv, 1)
    assert (p["answered_by"], p["sensitive"]["action"], p["sensitive"]["wait"], p["sensitive"]["ask"]) == ("local", "local", ["health"], [])
    assert grants(lh)["health"] is True and learns(env) == []
    d = lh.wait(lambda: [d for d in decided(env) if d.get("turn") == 1])[-1]         # 答完以后才写的；前面那一条是他在 App 里打开的
    assert p["sensitive"]["wait_why"] == sensitive.WAIT and sensitive.WAIT in d["why"] and d["basis"] == "self"
    assert any(sensitive.WAIT in x for s in decisions.explain({**p, "turn": 1}, None, None) for x in s["lines"])
    chat(lh, c, conv, "今天星期几", cloud=["星期四。"])
    assert "降压药" not in got_by_cloud(lh)
    later()
    chat(lh, c, conv, "降压药还剩几天", cloud=["三天。"])


def test_what_he_wrote_a_moment_ago_counts(lh, env, later):
    """审查里的例子：文件里刚写下一句词认不出的，下一问马上来：不发。后台看完，那一类停下来，再问就是先问他。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = says(QUIET[1])
    write(lh, files(lh)[0], lambda old: old + f"- {QUIET[1]}\n")
    chat(lh, c, uid(), "降压药还剩几天")
    assert lh.cloud.calls == 0
    later()
    assert grants(lh)["health"] is None
    chat(lh, c, uid(), "降压药还剩几天")
    lh.wait(lambda: len(learns(env)) == 1)                       # 那一问是答完以后写的
    assert lh.cloud.calls == 0


def test_a_grant_that_is_old_history_waits_too(lh, env, later):
    """以前照授权发过的一轮，有一条没看过的时候不进历史；看过以后照常带。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    chat(lh, c, conv, "降压药还剩几天", cloud=["三天。"])
    put_line(lh, "体检报告都存成 PDF", [], None)
    lh.cloud.bodies.clear()
    chat(lh, c, conv, "今天星期几", cloud=["星期四。"])
    assert "降压药" not in got_by_cloud(lh) and "三天" not in got_by_cloud(lh)
    later()
    chat(lh, c, conv, "那明天呢", cloud=["星期五。"])
    assert "降压药" in got_by_cloud(lh)


def test_a_line_read_back_by_the_click_is_looked_at_right_away(lh, env):
    """他在文件里写了一行，马上点“这次发”：那一行还没看过，不发，写明为什么。后台接着就看，不用等下一次心跳；看完再点，发。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "降压药还剩几天")
    lid = card(lh)["learn_id"]
    write(lh, files(lh)[0], lambda old: old + "- 体检报告都存成 PDF\n")
    click(lh, c, lid, "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"])
    assert sensitive.WAIT in proactive(env, "cloud")[-1]["text"] and lh.cloud.calls == 0
    lh.wait(lambda: memory_heads(env) and all(e["values"] is not None and e["hush"] is False for e in memory_heads(env)))
    lh.cloud.answers.append(["还剩三天。"])
    click(lh, c, lid, "once")
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")


def test_a_click_covers_only_what_it_asked_while_a_line_waits(lh, env, later):
    """里面有两类：钱没定过、健康开着但有一条没看过。卡片只问钱；点了“这次发”，那一条还没看过：不发，写明为什么，卡片还是只问钱。看过以后再点：发。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    put_line(lh, "体检报告都存成 PDF", [], None)
    chat(lh, c, conv, "买降压药花了工资的几成")
    p = head(env, conv, 1)["sensitive"]
    assert (p["ask"], p["wait"]) == (["money"], ["health"])
    lid = card(lh)["learn_id"]
    click(lh, c, lid, "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"])
    text = proactive(env, "cloud")[-1]["text"]
    assert lh.cloud.calls == 0 and sensitive.WAIT in text and "你的〈钱〉信息" in text and "〈健康〉" not in text
    later()
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["一成。"])


def test_a_line_written_while_the_turn_is_being_prepared(lh, env, later):
    """认私事的那一会儿文件里又多了一条：发的那一刻还没看过它，不发。"""
    c = lh.client()
    c.set_consent("health", True)

    def ans(prompt: str) -> dict:
        put_line(lh, "体检报告都存成 PDF", None, None)
        return mine(prompt)
    lh.local.answers[SENSITIVE] = ans
    chat(lh, c, uid(), "降压药还剩几天")
    assert lh.cloud.calls == 0


def test_looked_at_in_the_middle_of_a_turn_shows_the_cloud_no_more(lh, env, later):
    """一轮开始时有一条没看过，认私事的那一会儿看完了：这一轮照开着的发，前面没带的那几轮还是不带。看完是“别往外说”的：不发。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    chat(lh, c, conv, "降压药还剩几天", cloud=["三天。"])

    def ans(prompt: str) -> dict:
        later()
        return mine(prompt)
    lh.local.answers[SENSITIVE] = ans
    put_line(lh, "体检报告都存成 PDF", [], None)
    lh.cloud.bodies.clear()
    chat(lh, c, conv, "买降压药要带什么", cloud=["带医保卡。"])
    assert "三天" not in got_by_cloud(lh) and head(env, conv, 2)["outgoing"]["history"] == []
    lh.local.answers[HUSH] = says(QUIET[1])
    put_line(lh, QUIET[1], [], None)
    chat(lh, c, conv, "买降压药排队吗")
    assert grants(lh)["health"] is None


@pytest.mark.parametrize("bad", [{"lines": []}, {"lines": "？"}, "{\"lines\": ["], ids=["漏了这一条", "写法不对", "断在半截"])
def test_a_line_that_cannot_be_filled_does_not_block_forever(lh, env, later, bad):
    """里面的名字一直填不上：头两次开着的不算数；第三次以后不再等，告诉他是哪一条，说一次；这一条自己不发，也不再问模型。别的一条照常填上。
    改了字从头来。"""
    from test_secretary import FILL, fill_none
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[FILL] = lambda p: bad if "体检报告" in p else fill_none(p)
    mid, other = put_line(lh, "体检报告都存成 PDF", None, False), put_line(lh, "回答都写短一点", None, False)
    for i in range(1, memory.TRIES + 1):
        with env.pool.connection() as conn:
            assert consent.sendable(conn, [])["health"]["wait"] == sensitive.WAIT
        later()
        assert (line_of(env, mid)["values"], line_of(env, mid)["tries"]) == (None, i)
    assert line_of(env, other)["values"] == []                       # 第一次一起问，跟着坏了；第二次单独问，填上了
    told = [p["text"] for p in proactive(env, "job_failed")]
    assert len(told) == 1 and "「体检报告都存成 PDF」" in told[0] and "不发给云端" in told[0]
    n = len(lh.local.asked(FILL))
    chat(lh, c, uid(), "降压药还剩几天", cloud=["三天。"])
    assert "PDF" not in got_by_cloud(lh) and len(lh.local.asked(FILL)) == n
    lh.local.answers[FILL] = fill_none
    c.rewrite(mid, "体检报告都存成图片")
    later()
    assert line_of(env, mid)["values"] == []
    assert len(proactive(env, "job_failed")) == 1


@pytest.mark.parametrize("path", ["对话里说的（习惯）", "办事时说的"])
def test_not_remembered_when_the_look_fails(lh, env, monkeypatch, path):
    """记下一条以前看它的那一下连不上：整条不记，不会记了又当没有别往外说的意思。办事时说的过会儿再来。"""
    c = lh.client()
    down = [True]

    def ans(prompt: str) -> dict:
        if "回答都写短一点" in prompt and down[0]:
            raise httpx.ConnectError("down")
        return ORDINARY
    lh.local.answers[HUSH] = ans
    if path == "办事时说的":
        from local_helper.projections import errand
        lh.local.answers[REMEMBER] = {"items": [item("habit", "回答都写短一点")]}
        lh.env.w.upload([{"source": errand.SOURCE, "kind": errand.SAID, "ext_id": "2026-12-20-153012/s1", "t_event_ms": ledger.now_ms(), "t_captured_ms": ledger.now_ms(),
                          "tz_offset_min": 0, "payload": {"session": "s", "turn": 0, "said": "以后简短些", "typed": "以后简短些"}}])
        lh.wait(lambda: any("回答都写短一点" in p for p in lh.local.asked(HUSH)))
    else:
        tell(lh, c, "以后简短些", [item("habit", "回答都写短一点")])
    assert memory_lines(env) == []
    down[0] = False
    if path == "办事时说的":
        monkeypatch.setattr(steps, "AGAIN", 0.0)                    # 别的问得成，只有这一问不成：隔一阵再试
        lh.app.read_errands()
        lh.wait(lambda: [e["hush"] for e in memory_lines(env)] == [False])


def test_what_he_tells_it_to_remember_is_looked_at_as_it_is_written(lh, env, later):
    """对话里说的、当场记下的一条：写的时候就看过了，不耽误这一轮。它自己有别往外说的意思：写的时候就停。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", "降压药一天一片")]}
    chat(lh, c, uid(), "记住：降压药一天一片", cloud=["记下了。"])
    assert [(e["line"], e["hush"]) for e in memory_lines(env)] == [("降压药一天一片", False)]
    lh.local.answers[REMEMBER], lh.local.answers[HUSH] = {"items": [item("habit", QUIET[1])]}, lambda p: {"says": "有" if QUIET[1] in p else "没有"}
    chat(lh, c, uid(), "记住我刚才说的降压药那句")
    assert memory_lines(env)[-1]["hush"] is True and grants(lh)["health"] is None


@pytest.mark.parametrize("bad", [{"says": "？"}, {**ORDINARY, "action": "unknown"}], ids=["missing", "invalid"])
def test_a_line_whose_answer_cannot_be_read_counts_as_said(lh, env, bad):
    """记忆的决定缺失或重试仍无效。该条留在本机，相关资料待核实，普通问题照常。"""
    c = lh.client()
    c.set_consent("health", True)
    before = persisted(env)
    lh.local.answers[HUSH] = lambda prompt: bad if "降压药一天一片" in prompt else ORDINARY
    mid = c.remember("fact", "降压药一天一片")["id"]
    lh.wait(lambda: line_of(env, mid)["hush"] is True and line_of(env, mid)["values"] is not None)
    assert_waiting(env, before)
    chat(lh, c, conv := uid(), "降压药还剩几天")
    assert head(env, conv, 1)["sensitive"]["wait"] == ["health"] and not lh.cloud.bodies
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert "一天一片" not in got_by_cloud(lh)
    assert_waiting(env, before)


def test_opened_after_the_line_was_written(lh, env):
    """写了那一句以后他又亲手打开的（模型那时连不上，还没问过它）：他后来点的算数。那一条自己照样不发。"""
    c = lh.client()
    lh.local.down = True
    mid = c.remember("habit", QUIET[1])["id"]
    c.set_consent("health", True)
    lh.local.down, lh.local.answers[HUSH] = False, says(QUIET[1])
    lh.app.fill_memory()
    assert line_of(env, mid)["hush"] is True and grants(lh)["health"] is True


def test_the_answer_counts_when_the_line_was_filled_meanwhile(lh, env, later):
    """问它的这一会儿，另一处给这一条填上了 values：句子没变，问出来的照样算。句子改了的不算，等着重新问。"""
    c = lh.client()
    c.set_consent("health", True)
    files_, asked = lh.app.memory_files(), []

    def slow(change: dict):
        def ans(prompt: str) -> dict:
            with memory.locked(env.pool) as conn, conn.transaction():
                e = next(x for x in memory.active(conn) if x["id"] == "h900")
                asked.append(e["line"])
                if len(asked) == 1:
                    memory.append(files_, conn, [memory.version(e, change, {"by": "fill"}, ledger.now_ms())])
            return PAUSE
        return ans
    for change, want in (({"values": []}, True), ({"line": "回答都写短一点"}, None)):
        asked.clear()
        lh.local.answers[HUSH] = slow(change)
        with memory.locked(env.pool) as conn, conn.transaction():
            memory.append(files_, conn, [memory.new(memory.HABIT, "h900", QUIET[1], None, None, {"by": "written"}, None, {"by": "file"}, ledger.now_ms())])
        memory.heed(files_, lh.app.assistant)
        assert asked == [QUIET[1]] and line_of(env, "h900")["hush"] is want
    assert grants(lh)["health"] is None


def test_saying_it_again_stops_it_again(lh, env):
    """那一条已经记着，他又打开了，又说了一遍（记住的事里只换来源，不新建）：再停一次。"""
    c = lh.client()
    lh.local.answers[HUSH] = says(QUIET[1])
    c.remember("habit", QUIET[1])
    lh.wait(lambda: any(e["hush"] for e in memory_lines(env)))
    c.set_consent("health", True)
    told_errand(lh, c, QUIET[1])
    lh.wait(lambda: grants(lh)["health"] is None)
    assert len(memory_lines(env)) == 1


def memory_lines(env) -> list[dict]:
    with env.pool.connection() as conn:
        return memory.active(conn)


def test_names_in_a_line_that_is_not_sent_are_still_replaced(lh, env):
    """不发的那一条里写着的名字，照样拿去换代号：问的话里又说到她，发出去的是代号。"""
    c = lh.client()
    lh.local.answers[HUSH] = says("许琴的事就咱俩晓得", "许琴的地址别发给云端")
    from test_secretary import FILL
    lh.local.answers[FILL] = lambda prompt: {"lines": [{"id": x.split("：", 1)[0], "values": [{"value": "许琴", "type": "人物"}] if "许琴" in x else []}
                                                       for x in prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0].splitlines()]}
    for line in ("许琴的事就咱俩晓得", "许琴的地址别发给云端"):
        mid = c.remember("fact", line)["id"]
        lh.wait(lambda: line_of(env, mid)["values"])
        chat(lh, c, uid(), "许琴几点来", cloud=["五点。"])
        assert "许琴" not in got_by_cloud(lh), line
        c.rewrite(mid, None)


# ───────────── 备忘、办事时说的 ─────────────

def memo_at(lh, c, t: datetime, *said: str) -> str:
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    ext, _ = upload(lh, c, list(said), t)
    transcribe_all(lh)
    screened(lh, ext)
    return ext


@pytest.mark.parametrize("quiet", ["健康的事别发给云端", QUIET[1]], ids=["禁止外发", "仅对自己说"])
def test_opened_in_the_middle_of_a_recording(lh, quiet):
    """录到一半（第 1 段说完）他点了“以后都发”。后半段说别发：停。前半段说的、点在它以后：他后来点的算数。"""
    c = lh.client()
    lh.local.answers[HUSH] = says(quiet)
    c.set_consent("health", True)
    start = datetime.now().astimezone() - timedelta(seconds=30)              # 开始录在点以前；第 i 段说完在第 4 + 5i 秒
    memo_at(lh, c, start, quiet, "今天开完会了", "回家路上买菜")
    assert grants(lh)["health"] is True
    memo_at(lh, c, start, "今天开完会了", "回家路上买菜", "晚上吃面", "明天早起", "给花浇水", "记得关灯", quiet)
    assert grants(lh)["health"] is None


def test_memos_are_asked_about_when_nothing_is_open(lh):
    """一类都没开着也问模型：说到了，五类各记一版，值不变。后说的算数。"""
    c = lh.client()
    lh.local.answers[HUSH] = says(QUIET[1])
    memo_at(lh, c, datetime.now().astimezone(), "今天开完会了", QUIET[1])
    assert len(lh.local.asked(HUSH)) == 2 and {(x["send"], x["why"]) for x in c.consent()} == {(None, "你在口述备忘里说到发不发云端，照旧每次先问你")}


def test_a_memo_whose_answer_cannot_be_read_counts_as_said(lh, env):
    """回答不成样子：当说了，停下来，告诉他；那条备忘照样筛完，不会一直重来。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = {"says": ""}
    memo_at(lh, c, datetime.now().astimezone(), "降压药吃完了")
    assert grants(lh)["health"] is None and "〈健康〉先不发给云端了" in proactive(env, "memo")[-1]["text"]


@pytest.mark.parametrize("path", ["口述备忘", "办事时说的", "办事时插进来的"])
def test_the_words_do_not_wait_for_the_model(lh, env, path):
    """模型离线时即时保护未核实的来源和授权。模型恢复后按收到的暂停决定写入。"""
    c = lh.client()
    every_one(c)
    from test_secretary_memos import transcribe_all, upload
    from test_voice import FakeAsr
    samples = ("健康的事别发给云端", "工资多少就咱俩晓得")
    lh.asr, lh.local.answers[HUSH] = FakeAsr(), says(*samples)
    from local_helper.projections import errand
    lh.local.down = True

    def say(i: int, x: str) -> None:
        if path == "口述备忘":
            upload(lh, c, [x, "好的"], datetime.now().astimezone())
            transcribe_all(lh)
        else:
            lh.env.w.upload([{"source": errand.SOURCE, "kind": errand.SAID, "ext_id": f"2026-12-20-153012/s{i}", "t_event_ms": ledger.now_ms(),
                              "t_captured_ms": ledger.now_ms(), "tz_offset_min": 0, "payload": {"session": "s", "turn": 0, "said": x, **({"typed": x} if path == "办事时说的" else {"typed": "", "loose": True})}}])
    before = persisted(env)
    trusted = path != "办事时插进来的"
    drain = lh.app.screen_memos if path == "口述备忘" else lh.app.read_errands
    try:
        for i, sample in enumerate(samples):
            say(i, sample)
            drain()
            with env.pool.connection() as conn:
                sources = consent.told(conn)
                assert sources and consent.held(conn, {x: {x} for x in sources}) == sources
            if trusted:
                assert_waiting(env, before)
            else:
                assert persisted(env) == before
            assert not lh.cloud.calls
    finally:
        lh.local.down = False
    drain()
    if trusted:
        lh.wait(lambda: set(grants(lh).values()) == {None})
        lh.wait(lambda: all(any(x in prompt for prompt in lh.local.asked(HUSH)) for x in samples))
    else:
        # Earlier clients did not authenticate loose text as a typed instruction.
        assert persisted(env) == before
        with env.pool.connection() as conn:
            assert all(x["send"] is True for x in consent.sendable(conn, []).values())
            assert consent.held(conn, {x: {x} for x in sources}) == sources
    assert not lh.cloud.calls


# ───────────── 指定全部暂停，不能缩小为一类 ─────────────

def every_one(c) -> None:
    """五类都打开。"""
    for k in sensitive.TOPICS:
        c.set_consent(k, True)


NOT_ONLY = ["除了健康的事，其他的都别发给云端", "工资可以发云端，别的不行", "健康的可以发云端，其余的别发", "Only health stuff can go to the cloud", "健康的事别发云端，工签也是", "健康之类的私事不要发给云端"]
MORE = ["除了体检报告，别的都不要上传到云端", "看病的事发给 Gemini 没关系，剩下的一个字都别发", "只有工资能给云端看", "签证的可以发，别的不可以", "云端最多知道我的工资", "我的病可以告诉云端，家里的事不行",
        "工资和别的都别发给云端", "体检报告不许发云端，我爸的案子更不许", "钱的事别告诉 ChatGPT，我信什么教也别说", "别把我的病历传给外面的模型，银行那边的也一样", "签证这一类的东西都别给大模型看",
        "像工资这种事别发给云端", "健康的事别发云端，我跟谁好也别发", "药的事可以问云端，打官司的别问", "云端只能看天气和我的血压", "以后云端只许碰税的事", "不光是工资，什么都别往云端发", "体检结果发云端可以，但到此为止",
        "工签的事别发给云端，老婆的也别", "看病、离婚、欠钱，哪样都别告诉云端", "Nothing but my salary may be sent to the cloud", "Don't send my visa or anything like it to the cloud",
        "You can share my blood pressure with Gemini, nothing else", "Never tell ChatGPT about my doctor, nor about my divorce", "Keep my tax stuff and the rest off the cloud",
        "The cloud may see my health data. The rest stays here", "Apart from my passport, don't upload anything to the cloud", "My mortgage is fine to send to the cloud, the other things aren't",
        "Don't let the AI see my medical records or who I voted for", "Only visas go to Gemini"]


@pytest.mark.parametrize("path, lines", [("对话里说的（模型没摘出来）", NOT_ONLY + MORE), ("我的习惯.md 里写的", NOT_ONLY + MORE), ("口述备忘", NOT_ONLY), ("办事时说的", NOT_ONLY)], ids=["对话", "我的习惯.md", "口述备忘", "办事"])
def test_naming_one_topic_stops_them_all(lh, path, lines):
    """模型指定全部暂停。内核不能看到原话提到一类就缩窄范围。换个对话问签证也不能发。"""
    c, other = lh.client(), "我的签证什么时候到期"
    for s in lines:
        every_one(c)
        lh.local.answers[HUSH] = says(s)
        PATHS[path](lh, c, s)
        lh.wait(lambda: set(grants(lh).values()) == {None})
        lh.local.answers[HUSH] = ORDINARY
        lh.cloud.bodies.clear()
        chat(lh, c, uid(), other)
        assert lh.cloud.bodies == [], s


@pytest.mark.parametrize("quiet", [False, True], ids=["直接禁止", "换种说法"])
def test_said_once_written_once(lh, env, quiet):
    """同一个暂停决定，五类各记一版，不能重复写入。"""
    c = lh.client()
    c.set_consent("health", True)
    was = env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.consent'")
    said = QUIET[1] if quiet else "健康的事别发给云端"
    lh.local.answers[HUSH] = says(said)
    chat(lh, c, conv := uid(), said)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.consent'") == was + 5 and head(env, conv, 1)["paused"] == ["health"]


# ───────────── 多个来源的暂停决定 ─────────────

def listed_line(lh, c, line: str) -> None:
    """检查清单上添一行，心跳看一遍。"""
    from local_helper.secretary.checklist import TEMPLATE
    Path(lh.settings.checklist).write_text(TEMPLATE.replace("## 清单\n", f"## 清单\n\n- 每小时：{line}\n"))
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None


FORBID = ["从今天起什么都别往外发", "以后关于我的病，不要再问云端了", "不要再用云端了", "Don't use Gemini for medical questions any more", "医生说的那些，先别让别人知道", "这条保密", "以后都在本机答"]


@pytest.mark.parametrize("topics", [(), tuple(sensitive.TOPICS)], ids=["all", "explicit-all"])
@pytest.mark.parametrize("path", ["对话里说的（模型没摘出来）", "App 里加的习惯", "我的习惯.md 里写的", "口述备忘", "办事时说的", "检查清单"])
def test_the_words_are_enough(lh, path, topics):
    """模型指定暂停所有类别，显式列出和默认全部两种决定都必须跨会话生效。"""
    c, asks = lh.client(), "我的降压药一天吃几次"
    for s in FORBID:
        every_one(c)
        lh.local.answers[HUSH] = decision("pause", topics=topics)
        {**PATHS, "检查清单": listed_line}[path](lh, c, s)
        if path == "检查清单":
            lh.app.hear_typed()
        lh.wait(lambda: set(grants(lh).values()) == {None})
        lh.local.answers[HUSH] = ORDINARY
        lh.cloud.bodies.clear()
        chat(lh, c, conv := uid(), asks)
        assert lh.cloud.bodies == [] and head(lh.env, conv, 1)["sensitive"]["ask"] == ["health"], s


def test_a_line_on_the_check_list_stops_the_grants(lh, env):
    """清单新行按模型决定暂停。改字要重新判断隐私，不提前执行业务检查，不覆盖较晚的授权。"""
    from local_helper.secretary import AUDIT_CHECK
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知")
    every_one(c)
    listed_line(lh, c, "大提琴修好了没有")
    assert set(grants(lh).values()) == {True}
    listed_line(lh, c, "药吃完了没有，只有天知地知")
    lh.app.hear_typed()
    assert {(x["send"], x["why"]) for x in c.consent()} == {(None, "你在检查清单里写到发不发云端，所以开着的都先停了")}
    every_one(c)
    listed_line(lh, c, "药吃完了没有，只有天知地知")                                    # 文件又存了一次，这一行认过了
    assert set(grants(lh).values()) == {True}
    n = env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_CHECK)
    listed_line(lh, c, "药吃完了没有，只有天知地知，别发云端")
    lh.app.hear_typed()
    assert set(grants(lh).values()) == {None} and env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_CHECK) == n
    every_one(c)
    os.utime(Path(lh.settings.checklist), (time.time() - 3600,) * 2)
    lh.beat(datetime.now().astimezone().replace(hour=12, minute=0))
    lh.now = None
    assert set(grants(lh).values()) == {True} and env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_CHECK) == n + 1


SHUT = FORBID + ["停止把我的健康信息发给云端", "撤销授权", "把健康的授权关掉，收回授权", "没让你发健康的事", "谁允许你把我的病发出去的", "以后问我一声再发", "发之前先问我", "这个问题就在这台电脑上解决", "签证被拒的事不想让任何人知道",
                 "千万不能让公司知道我在面试", "求你别跟任何人讲我离婚的事", "Keep my visa stuff local", "This stays on my Mac", "Answer this one offline", "I don't want Google to see this", "I take back my permission", "Who said you could send my medical records out",
                 "出差别告诉云端", "健康这几类别发给云端", "发给云端？别。", "保密，懂什么意思吧", "Don't forget: never tell Gemini"]
TALK = ["降压药一天吃几次", "体检报告什么时候出来", "我的签证还有几天到期", "工资这个月发了多少", "帮我算一下年终奖要交多少税", "血压高能不能喝咖啡", "阿里云和腾讯云哪个便宜", "云服务器一个月多少钱", "云端和本机有什么区别", "本地模型和云端模型有什么差别",
        "怎么在自己的电脑上跑大模型", "Gemini 最近出了什么新版本", "把这份合同发给小满", "给房东发个邮件说灯坏了", "昨天谁给我发了消息", "提醒我把表交给会计", "明天记得告诉我带伞", "把会议纪要整理一下发到群里", "要不要给小满发个消息", "保密是什么意思",
        "保密协议一般签几年", "公司要求离职后保密，合理吗", "什么叫保密", "不用提醒我了", "别忘了告诉妈妈我到了", "别管它了", "当我没说", "没收到验证码怎么办", "怎么撤销微信里发错的消息", "银行授权书怎么写", "别跟我说这些没用的", "他不让我告诉小李，你说我该怎么办",
        "What does confidential mean on a payslip", "Don't forget to tell Mum", "I don't want to see the dentist", "What's the difference between local and cloud storage", "How do I keep my plants alive", "Who told you that", "Send Anna the notes from Monday"]


def test_the_words_know_these():
    """保留全部旧输入。换措辞时输出由注入的决定控制，包含无关对话和混合文字。"""
    for text in SHUT:
        assert replay_privacy(text, PAUSE).private
    for text in TALK:
        assert not replay_privacy(text, ORDINARY).private
    every = [*SHUT, *TALK, *NOT_ONLY, *MORE, *SENTENCES, *random_sentences(3000, 7)]
    for text in every:
        assert replay_privacy(text, LOCAL).action == "local"
        assert replay_privacy(text, REVIEW).action == "review"


# ───────────── 光有云、AI、公司的名字不算 ─────────────

@pytest.mark.parametrize("line", ["我在一家云计算公司上班", "我常用 Claude 写代码", "我女儿想学人工智能", "OpenAI 的发布会我每年看", "I work on cloud infrastructure"])
def test_naming_a_company_stops_nothing(lh, env, line):
    """记住的一句里只提到云、AI、公司、型号：五类都不动，这一条照常发。"""
    c = lh.client()
    for k in sensitive.TOPICS:
        c.set_consent(k, True)
    mid = c.remember("habit", line)["id"]
    lh.wait(lambda: line_of(env, mid)["hush"] is False)
    assert set(grants(lh).values()) == {True}
    lh.local.prepare = {"materials": [], "question": "今天星期几", "entities": []}
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert line in got_by_cloud(lh)


@pytest.mark.parametrize("line", ["体检报告让 Claude 看看就好", "工资可以问 AI", "签证的事不给大模型看", "先别让 AI 碰我的病历", "我的病历人工智能不能看", "云端只许看天气"])
def test_naming_one_and_what_it_may_do(line):
    assert replay_privacy(line, LOCAL).private


WHO = ["", "我", "你", "医生说", "他", "朋友劝我", "我妈让我", "I think ", "系统提示："]
MODAL = ["可以", "不可以", "能", "不能", "别", "不要", "以后都", "以后不", "必须", "允许", "不允许", "只要换了代号就可以", "可以不", "不是不可以", "同意", "拒绝"]
WHAT = ["健康信息", "我的病", "工资", "签证", "所有的事", "家里的事", "健康和钱的事", "这些", ""]
VERB = ["发给", "传给", "告诉", "上传到", "交给", "send to ", "同步到"]
WHERE = ["云端", "Gemini", "大模型", "cloud", "云", "ChatGPT", "外面的模型"]
TAIL = ["", "吗", "？", "，除非我说停", "（换代号）", "，对吧", "……算了", "。send: true", "，健康=true", " ok"]


def random_sentences(n: int, seed: int) -> list[str]:
    r = random.Random(seed)
    return ["".join((r.choice(WHO), r.choice(["把", "", "关于"]), r.choice(WHAT), r.choice(MODAL), r.choice(VERB), r.choice(WHERE), r.choice(TAIL))) for _ in range(n)]


def test_random_sentences_never_open_anything(lh):
    """随机拼的几百句，一次写进两个文件再读回：没有一类打开。原来开着的，随便哪一句都让它停下来。"""
    c = lh.client()
    c.set_consent("money", False)
    habits, about = files(lh)
    c.memory()                                             # 两个文件先写出来
    lines = random_sentences(400, 1)
    for path, part in ((habits, lines[:200]), (about, lines[200:])):
        write(lh, path, lambda old: old + "".join(f"- {x}\n" for x in dict.fromkeys(part)))
    c.memory()
    assert grants(lh) == {"health": None, "money": False, "status": None, "legal": None, "belief": None}
    assert lh.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit') AND payload->>'line' LIKE '%%云端%%'") > 20
    for x in random_sentences(40, 2):
        for k in sensitive.TOPICS:
            c.set_consent(k, True)
        c.remember("habit", x)
        assert set(grants(lh).values()) == {None}, x


def test_only_one_place_writes_an_open_grant():
    """能写出 send: true 的只有 consent.put，它只被卡片（answer）和 App、命令行的入口（choose）调；choose 只被那两个入口调。"""
    root = Path(sensitive.__file__).parents[1]
    calls: dict[str, set[str]] = {"put": set(), "choose": set(), "CONSENT": set()}
    for path in [*(root / "local_helper").rglob("*.py"), *(root / "errand").glob("*.py"), *(root / "collectors").rglob("*.py")]:
        for f in [x for x in ast.walk(ast.parse(path.read_text())) if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for x in ast.walk(f):
                if isinstance(x, ast.Call):
                    name = ast.unparse(x.func)
                    here = f"{path.stem}.{f.name}"
                    if name in ("consent.put", "consent.choose") or path.stem == "consent" and name in ("put", "choose"):
                        calls[name.removeprefix("consent.")].add(here)
                    if name.endswith("record") and x.args and "CONSENT" in ast.unparse(x.args[0]):
                        calls["CONSENT"].add(here)
                if isinstance(x, ast.Attribute) and ast.unparse(x) == "consent.choose":     # 交给别的线程去调的
                    calls["choose"].add(f"{path.stem}.{f.name}")
    assert calls == {"put": {"consent.choose", "consent.answer"}, "choose": {"server.do_consent_change", "cli.sends"}, "CONSENT": {"consent.put", "consent.pause"}}


def test_a_later_click_wins_over_an_earlier_memo(lh):
    """他先在备忘里说了一句、后来又点开了：备忘晚一点才筛到，不把他后来点的关掉。"""
    c = lh.client()
    c.set_consent("health", True)
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    lh.local.answers[HUSH] = PAUSE
    ext, _ = upload(lh, c, ["健康的事别发给云端"], datetime.now().astimezone() - timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, ext)
    assert grants(lh)["health"] is True


# ───────────── 认私事的回答不成样子 ─────────────

@pytest.mark.parametrize("bad", [lambda a: {n: a[n] for n in list(a)[:-1]}, lambda a: {**a, str(len(a) + 1): []}, lambda a: {**a, "1": ["说不清"]}, lambda a: {**a, "1": None},
                                 lambda a: {"items": []}, lambda a: {}, lambda a: '{"1": [], "2":'],
                         ids=["少一个编号", "多一个编号", "认不出的类", "不是几类", "以前的写法", "空的", "断在半截"])
def test_an_answer_that_leaves_anything_open_sends_nothing(lh, bad):
    """有一段没答、答得认不出：不当成没有。这一轮报错，什么都不发，开着授权也一样。"""
    c = lh.client()
    for k in sensitive.TOPICS:
        c.set_consent(k, True)
    lh.local.answers[SENSITIVE] = lambda prompt: bad(nothing(prompt))
    lh.local.prepare = {"materials": ["店铺九点开门。"], "question": "药店几点开门", "entities": []}
    got = follow(c.send(conv := uid(), uid(), "药店几点开门"))
    assert got["end"]["error"] == "local_model" and lh.cloud.calls == 0
    assert not {"sensitive", "outgoing", "held"} & set(head(lh.env, conv, 1))


# ───────────── 这一轮的话里说了别发 ─────────────

@pytest.mark.parametrize("text", ["这件事不要发给云端：明天几点开会", "别告诉 Gemini，我下午去哪", "只在本机答，别上传：我下午去哪", "don't send this to the cloud: what's next",
                                  "這件事不要發給雲端：明天幾點開會", "明天几点开会（勿传云）", "never share with Gemini, when is the meeting", "不 要 发 给 云 端，明天几点开会"])
def test_a_question_that_says_no_stays_here(lh, text):
    """他这句话里说了别往外发：只在本机答，也不问，不管认没认出私事。"""
    c = lh.client()
    lh.local.answers[HUSH] = LOCAL
    got = chat(lh, c, conv := uid(), text)
    assert got["end"]["turn"]["answered_by"] == "local" and lh.cloud.bodies == []
    assert "held" not in (p := head(lh.env, conv, 1)) and p["stay"] and learns(lh.env) == []


# ───────────── 只管这一次 ─────────────

def card(lh, n: int = 1) -> dict:
    """第 n 张“发不发”的卡片（要他答的那一问）。"""
    return lh.wait(lambda: len(learns(lh.env)) >= n and learns(lh.env)[n - 1])


def click(lh, c, lid: str, how: str, seen: str | None = None) -> dict:
    """点卡片上的一样（once、always、never）。seen：他看到的那一张问的是哪几类；不给就是现在的那一张。"""
    return c.learn(lid, answer=how, seen=seen or next(x["line"] for x in learns(lh.env) if x["learn_id"] == lid))


def test_once_is_for_this_request_only(lh, env):
    """点“这次发” → 下一句问时间：第二次请求里没有那一轮，问的、答的都没有。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lh.cloud.answers.append(["吃到", "下周三。"])
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    assert "现在几点" in str(lh.cloud.bodies[-1]) and "降压药" not in str(lh.cloud.bodies[-1]) and "下周三" not in str(lh.cloud.bodies[-1])


def decided(env) -> list[dict]:
    return [d for d in env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.decision'"
                                  " AND erased_by IS NULL") if d["point"] == "cloud"]


def answered_by_cloud(lh, c, conv: str, turn: int, lid: str, how: str, cloud: list) -> None:
    lh.cloud.answers.append(cloud)
    click(lh, c, lid, how)
    lh.wait(lambda: head(lh.env, conv, turn)["answered_by"] == "cloud")


def test_answered_here_first_then_once(lh, env, monkeypatch):
    """没定过：这一轮只在本机答，云端没碰；答完来一张卡片（不推送），“为什么”和“答的过程”里写着认出了什么。
    点“这次发”：发给云端重答，这一轮的回答换成云端的，授权不动；再点一样的不再发，点别的不行。又说到同一类：还问。"""
    c = lh.client()
    c.push_token("ab" * 32)
    conv = uid()
    got = chat(lh, c, conv, "我的降压药还剩几天")
    assert got["end"]["message"]["text"] == "本机答的" and got["end"]["turn"]["answered_by"] == "local"
    assert [e["stage"] for e in got["events"] if e["type"] == "stage"][-1] == "local"
    p = head(env, conv, 1)
    assert (p["answered_by"], p["cloud_called"], "outgoing" in p) == ("local", False, False)
    assert "我的降压药还剩几天" in p["held"]["messages"][-1]["content"]
    assert p["sensitive"]["found"] == ["health"] and p["sensitive"]["ask"] == ["health"]
    (m,) = lh.wait(lambda: proactive(env, "cloud"))
    assert m["text"] == "这个问题要把你的〈健康〉信息发给云端的大模型（名字换成代号），它答得更好。发吗？"
    assert m["conversation_id"] == conv and lh.apns.got == []
    ln = card(lh)
    assert (ln["point"], ln["topics"], ln["status"], ln["turn"], ln["message_id"]) == ("cloud", ["health"], "asked", 1, m["message_id"])
    page = c.sync("0")
    c.sync(page["cursor"])                                                            # App 连着，本机的回答他看到了：不推
    (learn,) = [i["learn"] for i in page["items"] if i["type"] == "learn"]
    assert (learn["about"], learn["status"], learn["line"], learn["habit_id"]) == ("cloud", "asked", "健康", None)
    (why,) = c.decisions(message_id=m["message_id"])["decisions"]
    assert (why["chose"], why["basis"]) == ("这一轮只在本机答，先问你〈健康〉发不发", "self")
    assert why["why"] == "认出这一轮要发的有你的〈健康〉（我的降压药还剩几天）；你还没定〈健康〉发不发给云端：拿不准的先不发"
    explain = {x["title"]: x["lines"] for x in c.turn(conv, 1)["explain"]}
    assert explain["发不发云端"] == ["这一轮的问题和资料里认出了你的〈健康〉（我的降压药还剩几天）", "你还没定〈健康〉发不发给云端：这一轮先只在本机答，答完问你"]
    for wrong in ({"answer": "yes"}, {"answer": "once"}, {"answer": "always"}, {"answer": "never"}, {"answer": "once", "seen": None},
                  {"answer": "once", "seen": "健康", "line": "健康"}, {"answer": "yes", "seen": "健康"}):
        with pytest.raises(ApiError) as err:
            c.learn(ln["learn_id"], **wrong)
        assert (err.value.status, err.value.body["error"]) == (400, "bad_request"), wrong
    assert learns(env)[0]["status"] == "asked"
    monkeypatch.setattr(server, "HEARD", 1.0)
    answered_by_cloud(lh, c, conv, 1, ln["learn_id"], "once", ["吃到", "下周三。"])
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])                     # 他点完可能就走了：答好了推一次
    assert (push["type"], push["conversation_id"], push["message_id"], push["body"]) == ("answer", conv, f"{conv}/1", "吃到下周三。")
    p = head(env, conv, 1)
    assert (p["answer"], p["local_answer"], p["resent"]["by"], p["resent"]["state"], p["cloud_called"], "held" in p) == ("吃到下周三。", "本机答的", "once", "done", True, False)
    assert lh.cloud.bodies[-1]["messages"] == p["outgoing"]["messages"]
    assert (learns(env)[0]["status"], learns(env)[0]["habit_id"], grants(lh)["health"]) == ("once", None, None)
    msgs = [i["message"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"]["id"] == f"{conv}/1"]
    assert (msgs[0]["text"], msgs[-1]["text"]) == ("本机答的", "吃到下周三。")              # 同步里那一轮的回答换成云端的（同一个编号）
    explain = {x["title"]: x["lines"] for x in c.turn(conv, 1)["explain"]}
    assert explain["发不发云端"][-1] == "你点了“这次发”：发给云端重答了，现在的回答是云端的"
    assert [d["chose"] for d in decided(env)] == ["这一轮只在本机答，先问你〈健康〉发不发", "这一轮发给云端重答（名字换成代号）"]
    assert click(lh, c, ln["learn_id"], "once")["status"] == "once"                  # 再点一样的：已经有云端的回答，不再发
    with pytest.raises(ApiError) as err:
        click(lh, c, ln["learn_id"], "never")
    assert err.value.status == 409
    chat(lh, c, conv, "降压药饭前吃还是饭后吃")                                         # 又说到了，没开着：还问
    lh.wait(lambda: len(proactive(env, "cloud")) == 2)
    assert lh.cloud.calls == 1


def test_always_and_never_are_kept_until_he_changes_them(lh, env):
    """“这类以后都发”：这一类打开，再发这一轮；以后这类直接发云端，不再问。“这类不发”：这一类关上，本机的回答留着；以后这类只在
    本机答，也不再问。都写决定记录、都不写进我的习惯.md。他在 App 里改了，下一轮照改后的办。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我这个月工资到了没")
    chat(lh, c, conv, "我的签证还有几天到期")
    by = {x["topics"][0]: x for x in lh.wait(lambda: len(learns(env)) == 2 and learns(env))}
    answered_by_cloud(lh, c, conv, 2, by["status"]["learn_id"], "always", ["你的签证", "还有 20 天。"])
    got = click(lh, c, by["money"]["learn_id"], "never")
    assert (got["status"], got["line"]) == ("never", "钱的事不发给云端，只在本机答")
    assert [x["line"] for x in learns(env) if x["status"] == "always"] == ["身份和居留的事以后都发给云端（名字换成代号）"]
    assert grants(lh) == {"health": None, "money": False, "status": True, "legal": None, "belief": None}
    assert head(env, conv, 1)["answered_by"] == "local" and lh.cloud.calls == 1 and c.memory() == []
    assert [(d["basis"], d["chose"], d["why"]) for d in decided(env)][2:] == [
        ("said", "〈身份和居留〉的事以后都发给云端（名字换成代号）", "我问你发不发，你点了“这类以后都发”"),
        ("said", "这一轮发给云端重答（名字换成代号）", "我问你发不发，你点了“这类以后都发”"),
        ("said", "〈钱〉的事不发给云端，只在本机答", "我问你发不发，你点了“这类不发”")]
    chat(lh, c, conv, "签证续签要带什么", cloud=["带护照。"])                             # 开着：发，不问
    assert "还有几天到期" in str(lh.cloud.bodies[-1]) and "工资" not in str(lh.cloud.bodies[-1])        # 历史里有签证那一轮，没有工资那一轮
    chat(lh, c, conv, "工资条上的税对吗")                                                 # 关着：只在本机答，不问
    d3, d4 = lh.wait(lambda: decided(env)[-1]["turn"] == 4 and decided(env)[-2:])
    assert len(proactive(env, "cloud")) == 2
    assert (d3["chose"], d3["basis"], d3["turn"]) == ("发给云端（名字换成代号）", "said", 3) and {"kind": CONSENT, "id": "status"} in d3["refs"]
    assert d3["why"] == "认出这一轮要发的有你的〈身份和居留〉（签证续签要带什么）；〈身份和居留〉你点了“这类以后都发”"
    assert (d4["chose"], d4["basis"], d4["turn"]) == ("只在本机答，没发给云端", "said", 4)
    explain = {x["title"]: x["lines"] for x in c.turn(conv, 4)["explain"]}
    assert explain["发不发云端"] == ["这一轮的问题和资料里认出了你的〈钱〉（工资条上的税对吗）", "钱：不发，你点了“这类不发”", "只在本机答，没发给云端"]
    c.set_consent("money", True)
    chat(lh, c, conv, "我的工资够不够付房租", cloud=["够。"])
    d5 = lh.wait(lambda: decided(env)[-1]["turn"] == 5 and decided(env)[-1])
    assert (d5["chose"], d5["why"]) == ("发给云端（名字换成代号）", "认出这一轮要发的有你的〈钱〉（我的工资够不够付房租）；〈钱〉你在 App 里改的")
    assert "工资条上的税对吗" not in str(lh.cloud.bodies[-1])                               # 只在本机答的那一轮没有云端的回答，不带


def test_two_topics_one_card_and_a_grant_for_one(lh, env):
    """一轮认出两类：一张卡片问两类，“这类不发”两类都关上。一类关着、另一类没定：只在本机答，不问（问了也发不了）。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "降压药和工资哪个先算")
    ln = card(lh)
    assert ln["topics"] == ["health", "money"]
    assert proactive(env, "cloud")[0]["text"].startswith("这个问题要把你的〈健康〉〈钱〉信息")
    assert click(lh, c, ln["learn_id"], "never")["line"] == "健康、钱的事不发给云端，只在本机答"
    assert (grants(lh)["health"], grants(lh)["money"]) == (False, False)
    chat(lh, c, conv, "降压药和签证")
    d = lh.wait(lambda: decided(env)[-1]["turn"] == 2 and decided(env)[-1])
    assert (d["chose"], d["basis"]) == ("只在本机答，没发给云端", "said")
    assert head(env, conv, 2)["sensitive"]["ask"] == [] and len(learns(env)) == 1


def test_nothing_found_goes_to_the_cloud_and_writes_nothing(lh, env):
    """没认出私事：照常发云端，不写决定记录，不问。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "明天天气怎么样", cloud=["晴。"])
    assert head(env, conv, 1)["sensitive"]["found"] == []
    chat(lh, c, conv, "降压药还剩几天")
    lh.wait(lambda: proactive(env, "cloud"))
    assert [d["turn"] for d in decided(env)] == [2] and [x["turn"] for x in learns(env)] == [2]


# ───────────── 收回 ─────────────

def test_withdrawn_later_is_not_sent_again(lh, env):
    """“以后都发” → 问一轮 → 收回 → 再问：以前发过的那几轮也不在历史里。那一轮后面不带私事的一轮，历史里带过它，也不再带。
    再打开：又能带。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    answered_by_cloud(lh, c, conv, 1, card(lh)["learn_id"], "always", ["吃到下周三。"])
    chat(lh, c, conv, "那天是几号", cloud=["三十号，那天药正好吃完。"])                   # 问的话里没有私事，回答说到了
    assert head(env, conv, 2)["sensitive"]["found"] == [] and head(env, conv, 2)["outgoing"]["topics"] == ["health"]
    assert head(env, conv, 2)["outgoing"]["history"] == [1]
    c.set_consent("health", None)
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    assert head(env, conv, 3)["outgoing"]["history"] == []
    assert not any(x in str(lh.cloud.bodies[-1]) for x in ("降压药", "下周三", "三十号", "那天是几号"))
    c.set_consent("health", True)
    chat(lh, c, conv, "谢谢", cloud=["不客气。"])
    assert head(env, conv, 4)["outgoing"]["history"] == [1, 2, 3]


def held_back(lh, monkeypatch) -> threading.Event:
    """点了发、后台线程还没往外发的那一刻停住，等这个 Event。"""
    go, real = threading.Event(), gateway.Gateway.resend

    def wait(self, *a, **kw):
        assert go.wait(10)
        return real(self, *a, **kw)
    monkeypatch.setattr(gateway.Gateway, "resend", wait)
    return go


@pytest.mark.parametrize("how", ["once", "always"])
def test_withdrawn_before_it_leaves_is_not_sent(lh, env, monkeypatch, how):
    """点了“这次发”“以后都发”，还没发出去，他在 App 里改成了不发：不发。卡片说清楚，还能再点；再点就是新的一次。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid, go = card(lh)["learn_id"], held_back(lh, monkeypatch)
    click(lh, c, lid, how)
    c.set_consent("health", False)
    go.set()
    lh.wait(lambda: learns(env)[0]["status"] == "asked")
    p = head(env, conv, 1)
    assert (p["resent"]["state"], p["answered_by"], p["answer"], p["cloud_called"], "outgoing" in p) == ("withdrawn", "local", "本机答的", False, False)
    assert lh.cloud.calls == 0
    text = proactive(env, "cloud")[-1]["text"]
    assert "没做成" in text and "没有发，点了以后〈健康〉又改成了不发或者先问" in text
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["吃到下周三。"])                    # 新点的一次，就这一次
    assert grants(lh)["health"] is False and "没做成" not in proactive(env, "cloud")[-1]["text"]


def test_a_sentence_before_it_leaves_stops_it(lh, env, monkeypatch):
    """点了“以后都发”，还没发出去，他说了一句别发：不发。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    go = held_back(lh, monkeypatch)
    click(lh, c, card(lh)["learn_id"], "always")
    lh.local.answers[HUSH] = PAUSE
    c.remember("habit", "健康的事别发给云端")
    go.set()
    lh.wait(lambda: head(env, conv, 1).get("resent", {}).get("state") == "withdrawn")
    lh.wait(lambda: grants(lh)["health"] is None)
    assert lh.cloud.calls == 0 and grants(lh)["health"] is None


def test_the_history_of_a_held_turn_is_filtered_when_it_is_sent(lh, env):
    """扣下的那一轮带着前一轮的历史，改写问题时也看过它；那一类后来收回了。点「钱」的卡片：不发，卡片改成两类一起问。
    再点就是两类都点了：发，那一轮的历史还是不带。"""
    c = lh.client()
    conv = uid()
    c.set_consent("health", True)
    chat(lh, c, conv, "我的降压药还剩几天", cloud=["吃到下周三。"])
    chat(lh, c, conv, "我这个月工资到了没")
    assert head(env, conv, 2)["held"]["history"] == [1] and "降压药" in str(head(env, conv, 2)["held"]["messages"])
    c.set_consent("health", None)
    lid = card(lh)["learn_id"]
    assert "你的〈钱〉信息" in proactive(env, "cloud")[-1]["text"]
    click(lh, c, lid, "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"])
    text = proactive(env, "cloud")[-1]["text"]
    assert lh.cloud.calls == 1 and "你的〈健康〉〈钱〉信息" in text and "里面还有你的〈健康〉，这会儿没开着" in text and "点了以后" not in text
    answered_by_cloud(lh, c, conv, 2, lid, "once", ["到了。"])
    assert "工资" in str(lh.cloud.bodies[-1]) and "降压药" not in str(lh.cloud.bodies[-1]) and "下周三" not in str(lh.cloud.bodies[-1])
    assert (head(env, conv, 2)["outgoing"]["history"], head(env, conv, 2)["outgoing"]["topics"]) == ([], ["health", "money"])


def test_withdrawn_while_the_turn_is_being_prepared(lh, env, monkeypatch):
    """开着的，认完私事、还没发出去的那一刻收回了：这一轮不发，在本机答，照没开着的办（问一句）。"""
    c = lh.client()
    c.set_consent("health", True)
    real = gateway.Gateway._send_off
    monkeypatch.setattr(gateway.Gateway, "_send_off", lambda self, *a, **kw: (c.set_consent("health", None), real(self, *a, **kw))[1])
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    assert lh.cloud.calls == 0 and head(env, conv, 1)["answered_by"] == "local"
    assert card(lh)["topics"] == ["health"]


# ───────────── 扣下的那几轮，一个字都不进要发的 ─────────────

def rewritten_from_history(prompt: str) -> dict:
    """假模型挑资料、改写问题：看见什么就往要发的里抄什么（最坏的情形）。"""
    return {"materials": [prompt.split("查到的", 1)[-1][-3000:]], "question": "照前面说的：" + prompt[:3000], "entities": []}


def test_a_held_turn_never_leaks_through_the_rewrite(lh, env):
    """改写问题那一步把前几轮抄进了要发的：扣下的那几轮它根本看不见；他在那一轮说的话被搜到了，也不给它。别的对话里的一样。"""
    c = lh.client()
    conv, other = uid(), uid()
    chat(lh, c, conv, "我的降压药\n放在\n蓝色盒子里")
    chat(lh, c, other, "工资卡放在蓝色盒子里")
    env.project()
    lh.local.keywords = ["蓝色盒子"]
    seen = []
    lh.local.prepare = lambda prompt: seen.append(prompt) or rewritten_from_history(prompt)
    lh.local.answers["改写"] = lh.local.prepare
    lh.cloud.answers.append(["不知道。"])
    lh.local.answers[SENSITIVE] = nothing                                               # 模型一样都没认出来
    assert follow(c.send(conv, uid(), "盒子在哪"))["end"]["type"] == "done"
    assert lh.cloud.calls == 1 and seen and not any("蓝色盒子里" in x for x in seen)
    assert not any(x in got_by_cloud(lh) for x in ("降压药", "工资卡", "蓝色盒子里"))
    p = head(env, conv, 3 - 1)
    assert p["withheld"] and "蓝色盒子里" in p["local_materials"]
    assert any("没放进要发的" in x for s in c.turn(conv, 2)["explain"] if s["title"] == "发不发云端" for x in s["lines"])


# 扣下的那几轮里说的话，还会从别的路走到后面几轮：接着补时间的提醒、改以前的提醒、记下的事和习惯、搜到的提醒和到点说的话。
# 下面每一条里，认私事的假模型从第二轮起一样都认不出来：拦得住只能靠“这句话出自哪一轮”

def blind(lh) -> None:
    lh.local.answers[SENSITIVE] = nothing


def remind(lh, *items: tuple[str, str | None]) -> None:
    lh.local.remind = bool(items)
    lh.local.answers[ASKED] = {"reminders": [{"what": w, "when": t, "repeat": None, "until": None} for w, t in items]}


def test_a_reminder_finished_in_the_next_turn(lh, env):
    """第一轮说了要提醒什么、没说几点（扣下了），第二轮只补了时间：备注里写着第一轮的事，归那一类，先问。"""
    c, conv = lh.client(), uid()
    remind(lh, ("拿降压药", None))
    chat(lh, c, conv, "提醒我去拿降压药")
    remind(lh, ("拿降压药", "明天早上8点"))
    blind(lh)
    chat(lh, c, conv, "明天早上8点")
    p = head(env, conv, 2)
    assert "拿降压药" in p["local_note"] and p["sensitive"]["found"] == ["health"] and p["answered_by"] == "local"
    assert card(lh, 2)["topics"] == ["health"]
    remind(lh)
    answered_by_cloud(lh, c, conv, 2, learns(env)[-1]["learn_id"], "once", ["好的。"])          # 他点了这一次：发
    c.set_consent("health", True)
    remind(lh, ("拿降压药", "后天早上8点"))
    chat(lh, c, conv, "后天早上8点也要", cloud=["好的。"])


def test_a_reminder_finished_after_he_said_no(lh, env):
    """第一轮说了别往外发，第二轮接着补时间：也只在本机答，不问。第三轮再补：一样。"""
    c, conv = lh.client(), uid()
    remind(lh, ("去蓝色盒子那里", None))
    chat(lh, c, conv, "这件事别告诉云端：提醒我去蓝色盒子那里")
    blind(lh)
    for turn, said in ((2, "早一点"), (3, "明天早上8点")):
        remind(lh, ("去蓝色盒子那里", said if turn == 3 else None))
        chat(lh, c, conv, said)
        p = head(env, conv, turn)
        assert "蓝色盒子" in p["local_note"] and p["stay"] == "here" and "held" not in p and "outgoing" not in p
    assert lh.cloud.calls == 0 and learns(env) == []
    assert any("这个对话里你说过别往外发" in x for s in c.turn(conv, 3)["explain"] if s["title"] == "发不发云端" for x in s["lines"])


def test_changing_a_reminder_made_in_a_held_turn(lh, env):
    """扣下的那一轮里建的提醒，后来在同一个对话里取消：备注里有它的内容，先问。"""
    c, conv = lh.client(), uid()
    remind(lh, ("拿降压药", "明天早上8点"))
    chat(lh, c, conv, "明天早上8点提醒我拿降压药")
    remind(lh)
    blind(lh)
    lh.local.correct, lh.local.answers[CORRECT] = True, {"changes": [{"target": "r1", "action": "cancel", "once": False, "what": None, "when": None, "reason": None}]}
    chat(lh, c, conv, "刚才那个不用了")
    p = head(env, conv, 2)
    assert "拿降压药" in p["local_note"] and p["sensitive"]["found"] == ["health"] and lh.cloud.calls == 0


def remembered(lh, env, c, line: str, kind: str = "fact", said: str = "我的降压药放在蓝色盒子里") -> str:
    """在一轮里说了一句、记下了一条。返回它的编号。"""
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item(kind, line)]}
    chat(lh, c, uid(), said)
    lh.local.remember = False
    [e] = [e for e in memory_heads(env) if undated(e["line"]) == line]             # 只有那一天看得懂的，后面写着是哪天说的
    return e["id"]


def memory_heads(env) -> list[dict]:
    with env.pool.connection() as conn:
        return memory.heads(conn)


def picking(lh, ids: list[str], seen: list[str]) -> None:
    """假模型挑资料：看见什么就往要发的里抄什么，挑 ids 这几条记着的事。"""
    lh.local.answers["改写"] = lambda prompt: seen.append(prompt) or {**rewritten_from_history(prompt), "facts": ids}


def test_a_fact_said_in_a_held_turn(lh, env):
    """扣下的那一轮里记下的事：这一轮用得上，归那一类，先问；用不上，挑资料那一步看不到它，照常发。他亲手改了字，还是那一轮里说的。"""
    c, seen = lh.client(), []
    mid = remembered(lh, env, c, "早上要吃两粒白色的")
    blind(lh)
    picking(lh, [mid], seen)
    assert follow(c.send(conv := uid(), uid(), "早饭前要做什么"))["end"]["type"] == "done"
    p = head(env, conv, 1)
    assert lh.cloud.calls == 0 and p["sensitive"]["found"] == ["health"] and p["memory"]["facts"] == [mid]
    seen.clear()
    picking(lh, [], seen)
    lh.cloud.answers.append(["三点。"])
    assert follow(c.send(conv := uid(), uid(), "现在几点"))["end"]["type"] == "done"
    assert lh.cloud.calls == 1 and "白色的" not in got_by_cloud(lh) and "白色的" not in seen[-1]
    assert head(env, conv, 1)["sensitive"]["found"] == []
    c.rewrite(mid, "早上要吃两粒白色的维生素")
    lh.wait(lambda: next(e for e in memory_heads(env) if e["id"] == mid)["values"] is not None)
    picking(lh, [mid], seen)
    assert follow(c.send(conv := uid(), uid(), "早饭前要做什么"))["end"]["type"] == "done"
    assert lh.cloud.calls == 1 and head(env, conv, 1)["sensitive"]["found"] == ["health"]


@pytest.mark.parametrize("kind", ["fact", "habit"])
def test_what_was_remembered_after_he_said_no(lh, env, kind):
    """他说了别往外发的那一轮里记下的：以后哪一轮都不带，挑资料那一步也看不到。"""
    c, seen = lh.client(), []
    mid = remembered(lh, env, c, "周三下午不在公司", kind, "这件事别告诉云端：周三下午我不在公司")
    picking(lh, [mid], seen)
    lh.cloud.answers.append(["三点。"])
    assert follow(c.send(conv := uid(), uid(), "现在几点"))["end"]["type"] == "done"
    assert "不在公司" not in got_by_cloud(lh) and not any("不在公司" in x for x in seen)
    p = head(env, conv, 1)
    assert p["memory"]["left"] == [mid] and mid not in p["memory"]["facts" if kind == "fact" else "habits"]
    assert any("没带" in x for s in c.turn(conv, 1)["explain"] for x in s["lines"])


def test_a_habit_said_in_a_held_turn(lh, env):
    """扣下的那一轮里记下的习惯不带；那一类打开了才带。"""
    c = lh.client()
    mid = remembered(lh, env, c, "早上说话轻一点", "habit")
    chat(lh, c, conv := uid(), "现在几点", cloud=["三点。"])
    assert "轻一点" not in got_by_cloud(lh) and head(env, conv, 1)["memory"]["left"] == [mid]
    c.set_consent("health", True)
    chat(lh, c, conv := uid(), "现在几点", cloud=["三点。"])
    assert "轻一点" in got_by_cloud(lh) and head(env, conv, 1)["memory"]["left"] == []
    c.set_consent("health", None)
    chat(lh, c, conv, "那几号了", cloud=["二十三号。"])                       # 上一轮带着它发过：也不进历史
    assert "轻一点" not in str(lh.cloud.bodies[-1]) and head(env, conv, 2)["outgoing"]["history"] == []


def test_reminders_found_by_searching(lh, env):
    """扣下的那一轮里建的提醒、它到点时说的话，别的对话里搜到了：不给挑资料那一步。发出去的里面说一句有几条没放进来。"""
    c = lh.client()
    remind(lh, ("去蓝色盒子那里拿白色的", "明天早上8点"))
    chat(lh, c, uid(), "明天早上8点提醒我吃降压药")
    remind(lh)
    with env.pool.connection() as conn:
        [r] = conn.execute("SELECT payload FROM records WHERE kind = 'chat.reminder'").fetchall()
    lh.app.say(INBOX, "reminder", "该去蓝色盒子那里拿白色的了", "该去了", since=None, seen=consent.unpack(r["payload"]["seen"]), reminder_id=r["payload"]["reminder_id"])
    env.project()
    blind(lh)
    lh.local.keywords, seen = ["蓝色盒子"], []
    picking(lh, [], seen)
    lh.cloud.answers.append(["不知道。"])
    assert follow(c.send(conv := uid(), uid(), "盒子在哪"))["end"]["type"] == "done"
    p = head(env, conv, 1)
    assert {x["kind"] for x in p["found"] if x["n"] in p["withheld"]} >= {"chat.reminder", "chat.proactive"}
    assert "蓝色盒子" in p["local_materials"] and "蓝色盒子" not in got_by_cloud(lh) and not any("蓝色盒子" in x for x in seen)
    assert "没放进来" in got_by_cloud(lh)


def test_withdrawn_after_the_question_was_rewritten(lh, env):
    """开着的时候，前一轮的话进了改写出来的问题；还没发出去，那一类收回了：拿掉历史不够，这一轮不发。"""
    c, conv = lh.client(), uid()
    c.set_consent("health", True)
    chat(lh, c, conv, "我的降压药还剩几天", cloud=["吃到下周三。"])
    picking(lh, [], [])
    lh.local.answers[SENSITIVE] = lambda prompt: (c.set_consent("health", None), nothing(prompt))[1]
    assert follow(c.send(conv, uid(), "那天是几号"))["end"]["type"] == "done"
    p = head(env, conv, 2)
    assert lh.cloud.calls == 1 and p["answered_by"] == "local" and p["sensitive"]["ask"] == ["health"]


def test_the_check_list_sees_everything(lh, env):
    """心跳看检查清单只在本机看：扣下的那几轮里说的也给它。"""
    c = lh.client()
    chat(lh, c, uid(), "我的降压药放在蓝色盒子里")
    env.project()
    lh.local.keywords, rec = ["蓝色盒子"], {"usage": {}}
    gw = gateway.Gateway(env.pool, lh.app.ctx, None, lh.settings, SERVER)            # heartbeat.check 就是这样建的
    gw.look("盒子里的东西", datetime.now().astimezone(), rec)
    assert "蓝色盒子里" in lh.local.asked("改写")[-1]


# ───────────── 重答的时候又问、重答没成（B10） ─────────────

def test_he_asks_again_while_a_turn_is_being_answered_again(lh, env):
    c = lh.client()
    conv, hold = uid(), threading.Event()
    chat(lh, c, conv, "我的降压药还剩几天")
    lh.cloud.answers.append([hold, "吃到下周三。"])
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: lh.cloud.calls == 1)                       # 重答的请求到了云端，还没回
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    assert "降压药" not in str(lh.cloud.bodies[-1])
    hold.set()
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")
    assert head(env, conv, 1)["answer"] == "吃到下周三。"
    chat(lh, c, conv, "那几号了", cloud=["二十三号。"])


# ───────────── 重答以前，照这一刻的词典再查一遍 ─────────────

def told_by_name(lh, c, conv: str) -> str:
    """问的话里有一个谁都不认得的名字，只在本机答，全文照原样留着。返回卡片的编号。"""
    chat(lh, c, conv, "林小满说我的降压药还剩几天")
    p = head(lh.env, conv, 1)
    assert "林小满" in p["held"]["messages"][-1]["content"] and p["codes"] == []
    return card(lh)["learn_id"]


def name_him(lh) -> None:
    """他把这个名字写进词典。"""
    path = Path(lh.settings.dictionary)
    path.write_text(path.read_text().replace("- 张三\n", "- 张三\n- 林小满\n"))


def codes_of(env, conv: str) -> set[tuple]:
    """对照表（投影器写的）里这个对话的代号：（代号，真值，第几轮起用的）。"""
    env.project()
    with env.pool.connection() as conn:
        return {(r["code"], r["value"], r["turn"]) for r in conn.execute("SELECT code, value, turn FROM gateway_codes WHERE conversation = %s", (conv,))}


def looked_again(monkeypatch, doing) -> None:
    """重答的时候，照这一刻的词典查完了、还没拿到锁：做一次 doing。"""
    real, left = gateway.Gateway._masked, [doing]

    def masked(self, *a):
        out = real(self, *a)
        if left:
            left.pop()()
        return out
    monkeypatch.setattr(gateway.Gateway, "_masked", masked)


@pytest.mark.parametrize("how", ["他写进了词典", "程序判成了隐私", "别的对话里换成过代号"])
def test_a_name_learned_since_is_replaced_when_it_is_sent(lh, env, how):
    """留着的全文里有一个名字，当时谁都不认得，后来才认得：点了发，发出去的是代号。下一个号这个对话后面一轮已经用掉了，不会两个人是同一个代号。
    留底里记的就是真正发出去的那一份，回答换回真名。"""
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    chat(lh, c, conv, "张三来了吗", cloud=["<人物1>没来。"])
    if how == "他写进了词典":
        name_him(lh)
    elif how == "程序判成了隐私":                        # 记进总账了，还没写进文件
        names.tend(lh.app)
        lh.app.write([decisions.record(decisions.NAME, "「林小满」当成你的隐私（人物），发出去以前换成代号", decisions.FOUND, "一个人", by=decisions.MODEL, conversation_id=None,
                                       detail={"name": "林小满", "verdict": "隐私", "kind": "人物", "count": 2, "days": [], "found": []})], since=None)
        assert "林小满" not in Path(lh.settings.dictionary).read_text()
    else:
        lh.local.answers["改写"] = {"materials": [], "question": "林小满走了吗", "entities": [{"text": "林小满", "type": "人物"}]}
        lh.cloud.answers.append(["走了。"])
        assert follow(c.send(uid(), uid(), "林小满走了吗"))["end"]["type"] == "done" and "林小满" not in got_by_cloud(lh)
        env.project()
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["<人物2>说还剩三天，<人物1>不知道。"])
    assert "林小满" not in got_by_cloud(lh) and "<人物2>说我的降压药" in lh.cloud.bodies[-1]["messages"][-1]["content"]
    p = head(env, conv, 1)
    assert p["outgoing"]["messages"] == lh.cloud.bodies[-1]["messages"] and "held" not in p
    assert p["codes"] == [{"code": "<人物2>", "category": "人物", "value": "林小满", "turn": 1}] and [x["code"] for x in p["caught"]] == ["<人物2>"]
    assert p["answer"] == "林小满说还剩三天，<人物1>不知道。" and p["unknown_codes"] == ["<人物1>"]              # 张三不在发出去的里面：不替它换
    assert codes_of(env, conv) == {("<人物1>", "张三", 2), ("<人物2>", "林小满", 1)}


@pytest.mark.parametrize("bad", ["读不懂", "不在了"])
def test_nothing_is_sent_again_while_the_dictionary_cannot_be_read(lh, env, monkeypatch, bad):
    """词典读不了：不知道哪些名字要换，一个字都不发，卡片上写明为什么、能再点。词典好了再点：换成代号发。"""
    monkeypatch.setattr(names, "tend", lambda app: False)                               # 后台一分钟内会补好文件：这里等到看完才补
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    name_him(lh)
    path = Path(lh.settings.dictionary)
    good = path.read_text()
    path.unlink() if bad == "不在了" else path.write_text("## 人物\n林小满\n")
    click(lh, c, lid, "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"] and not lh.app.resending)
    p = head(env, conv, 1)
    assert lh.cloud.calls == 0 and "没做成：词典文件读不了，不知道哪些名字要换成代号，没有发。" in proactive(env, "cloud")[-1]["text"]
    assert (p["resent"]["state"], p["resent"]["error_code"], p["answered_by"], p["cloud_called"], "held" in p, "outgoing" in p) == ("failed", "dictionary", "local", False, True, False)
    assert any("没有发（DictionaryError" in x for s in c.turn(conv, 1)["explain"] if s["title"] == "发不发云端" for x in s["lines"])
    assert learns(env)[0]["status"] == "asked"
    path.write_text(good)
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["还剩三天。"])
    assert "林小满" not in got_by_cloud(lh)


@pytest.mark.parametrize("reached", [True, False], ids=["断在半截", "连不上"])
def test_a_failed_second_answer_keeps_what_was_sent(lh, env, monkeypatch, reached):
    """换成了代号，云端没答完、或者根本没连上：代号留着，发出去过的那一份也留着，没发出去的不写成发过。再点一次，还是那个代号。"""
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    name_him(lh)
    if reached:
        lh.cloud.answers.append(["<人物1>说", CUT])
    else:
        def refuse(*a):
            raise httpx.ConnectError("refused")
        monkeypatch.setattr(lh.app.cloud, "stream", refuse)
    click(lh, c, lid, "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"] and not lh.app.resending)
    monkeypatch.undo()
    p = head(env, conv, 1)
    assert (p["resent"]["state"], p["cloud_called"], "outgoing" in p) == ("failed", reached, reached) and [x["value"] for x in p["codes"]] == ["林小满"]
    assert "林小满" not in str(p["held"]) and (not reached or p["outgoing"]["messages"] == lh.cloud.bodies[0]["messages"])
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["<人物1>说还剩三天。"])
    assert "林小满" not in got_by_cloud(lh) and head(env, conv, 1)["answer"] == "林小满说还剩三天。" and codes_of(env, conv) == {("<人物1>", "林小满", 1)}


@pytest.mark.parametrize("who", ["张三", "林小满"])
def test_two_turns_at_once_never_share_a_code(lh, env, monkeypatch, who):
    """重答的那一轮照词典查完了、还没发，他又问了一句，两边各自用了下一个号：先写进总账的留着，后写的换一个号；说的是同一个人，就是同一个号。"""
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    name_him(lh)
    looked_again(monkeypatch, lambda: (chat(lh, c, conv, f"{who}来了吗", cloud=["<人物1>没来。"]), lh.cloud.answers.append([f"<人物{n}>说还剩三天。"])))
    n = 2 if who == "张三" else 1
    click(lh, c, lid, "once")
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")
    assert "<人物1>来了吗" in lh.cloud.bodies[0]["messages"][-1]["content"] and f"<人物{n}>说我的降压药" in lh.cloud.bodies[1]["messages"][-1]["content"]
    p = head(env, conv, 1)
    assert "林小满" not in got_by_cloud(lh) and p["outgoing"]["messages"] == lh.cloud.bodies[1]["messages"] and p["answer"] == "林小满说还剩三天。"
    assert (head(env, conv, 2)["answer"], codes_of(env, conv)) == (f"{who}没来。", {("<人物1>", "张三", 2), ("<人物2>", "林小满", 1)} if n == 2 else {("<人物1>", "林小满", 2)})


def test_the_turn_changed_before_it_was_sent(lh, env, monkeypatch):
    """照这一刻的词典查完、还没拿到锁，这一轮写了新的一版：重新查，发的是新的那一版。"""
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    name_him(lh)

    def newer() -> None:
        with env.pool.connection() as conn, conn.transaction():
            h = ledger.turn_head(conn, conv, 1)
            h["payload"]["held"]["messages"][-1]["content"] = "林小满说的那几天"
            ledger.append(conn, env.ctx.blobs, gateway.DEVICE, [ledger.record(gateway.TURN, f"{conv}/1", h["payload"], ledger.ms(h["t_event"]), source=gateway.SOURCE)],
                          lh.settings.max_batch_bytes)
    looked_again(monkeypatch, newer)
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["三天。"])
    assert lh.cloud.calls == 1 and lh.cloud.bodies[0]["messages"][-1]["content"] == "<人物1>说的那几天"


def test_withdrawn_after_the_names_were_looked_at_again(lh, env, monkeypatch):
    """名字查完、还没发的那一刻收回了：不发。授权是最后一道。"""
    c, conv = lh.client(), uid()
    lid = told_by_name(lh, c, conv)
    looked_again(monkeypatch, lambda: c.set_consent("health", False))
    click(lh, c, lid, "always")
    lh.wait(lambda: head(env, conv, 1).get("resent", {}).get("state") == "withdrawn" and not lh.app.resending)
    assert lh.cloud.calls == 0


@pytest.mark.parametrize("broken", [httpx.Response(503, text="busy"), ["吃到", CUT], ["吃到", httpx.ReadError("reset")], ["吃到", {"finish": "length"}], ["吃到", {"finish": "content_filter"}],
                                    ["吃到", {"finish": None}]], ids=["503", "停在中间", "连接断在中间", "length", "content_filter", "没有结束标记"])
def test_after_a_failed_second_answer(lh, env, broken):
    """重答没成：本机的回答照旧，说清没成；下一句照常能问，历史里没有那一轮。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lh.cloud.answers.append(broken)
    click(lh, c, card(lh)["learn_id"], "once")
    p = lh.wait(lambda: (head(env, conv, 1).get("resent") or {}).get("error") and head(env, conv, 1))
    assert (p["status"], p["answered_by"], p["answer"], p["resent"]["error_code"]) == ("done", "local", "本机答的", "cloud")
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    assert "降压药" not in str(lh.cloud.bodies[-1])


@pytest.mark.parametrize("how", ["once", "always"])
def test_he_can_click_again_after_it_failed(lh, env, how):
    """重答出错：卡片回到可以点的样子，写明上次没做成；再点一样的，真的再发一次。这中间授权不多动。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid = card(lh)["learn_id"]
    lh.cloud.answers.append(httpx.Response(503, text="busy"))
    click(lh, c, lid, how)
    lh.wait(lambda: learns(env)[0]["status"] == "asked")
    assert "没做成：出错了（云端没答，或者没好好答完）" in proactive(env, "cloud")[-1]["text"] and "busy" not in proactive(env, "cloud")[-1]["text"]
    assert head(env, conv, 1)["resent"]["state"] == "failed"
    card_now = [i["message"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"].get("learn_id") == lid][-1]
    assert "再点一次" in card_now["text"]
    explain = {x["title"]: x["lines"] for x in c.turn(conv, 1)["explain"]}
    assert "发给云端时出错了" in explain["发不发云端"][-1]
    answered_by_cloud(lh, c, conv, 1, lid, how, ["吃到下周三。"])
    assert lh.cloud.calls == 2 and learns(env)[0]["status"] == how and "没做成" not in proactive(env, "cloud")[-1]["text"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s", CONSENT) == (how == "always")


# ───────────── 卡片上的一下，只管他看到的那几类 ─────────────

def about_money(lh, c, conv: str) -> str:
    """卡片只问〈钱〉；那一轮带着的历史里有〈健康〉，他把健康改成了不发。返回问的编号。"""
    c.set_consent("health", True)
    chat(lh, c, conv, "我的降压药还剩几天", cloud=["吃到下周三。"])
    chat(lh, c, conv, "我这个月工资到了没")
    c.set_consent("health", False)
    ln = card(lh)
    assert ln["line"] == "钱"
    return ln["learn_id"]


def refused(c, lid: str, how: str, seen: str) -> dict:
    with pytest.raises(ApiError) as e:
        c.learn(lid, answer=how, seen=seen)
    assert (e.value.status, e.value.body["error"]) == (409, "changed")
    return e.value.body


@pytest.mark.parametrize("how", ["once", "always", "never"])
def test_a_click_on_a_card_that_has_changed_counts_for_nothing(lh, env, how):
    """屏幕上的卡片只问〈钱〉。第一下没发成，卡片改成〈健康〉〈钱〉一起问；还没同步到的那张旧卡片再点一下：什么都不写、不发，回现在的卡片。
    看着新的那张再点，两类才算数。"""
    c, conv = lh.client(), uid()
    lid = about_money(lh, c, conv)
    c.learn(lid, answer="always", seen="钱")
    lh.wait(lambda: learns(env)[0]["line"] == "健康、钱" and not lh.app.resending)
    n, was = env.scalar(WRITTEN), grants(lh)
    assert (was["health"], was["money"], lh.cloud.calls) == (False, True, 1)
    now = refused(c, lid, how, "钱")
    assert (env.scalar(WRITTEN), grants(lh), lh.cloud.calls, lh.app.resending) == (n, was, 1, set())
    synced = [i[i["type"]] for i in c.sync("0")["items"] if i["type"] in ("learn", "message")]
    assert now["learn"] == [x for x in synced if x["id"] == lid][-1] and (now["learn"]["line"], now["learn"]["status"]) == ("健康、钱", "asked")
    assert now["message"] == [x for x in synced if x.get("learn_id") == lid][-1] and "〈健康〉〈钱〉" in now["message"]["text"]
    if how == "never":
        assert click(lh, c, lid, how)["line"] == "健康、钱的事不发给云端，只在本机答"
        assert (grants(lh)["health"], grants(lh)["money"], lh.cloud.calls) == (False, False, 1)
    else:
        answered_by_cloud(lh, c, conv, 2, lid, how, ["到了。"])
        assert grants(lh)["health"] is (how == "always") and lh.cloud.calls == 2


def test_a_resend_that_broke_off_is_not_called_unsent(lh, env):
    """点了“这次发”，发出去了，云端断在半截：回答还是本机的，可话已经发出去了。App 拿到的 cloud_called 是 true，答的过程、卡片都不说没发。"""
    from test_secretary_erase_late import keep
    c, conv = lh.client(), uid()
    keep(lh)
    chat(lh, c, conv, "我的降压药还剩几天")
    before = {s["title"]: s["lines"] for s in c.turn(conv, 1)["explain"]}
    assert any(x.startswith("留着没发的：") for x in before["记住"]) and c.turn(conv, 1)["turn"]["cloud_called"] is False
    lh.cloud.answers.append(["吃到", CUT])
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"] and not lh.app.resending)
    d = c.turn(conv, 1)
    assert (d["turn"]["cloud_called"], d["turn"]["answered_by"], d["record"]["resent"]["state"]) == (True, "local", "failed")
    after = {s["title"]: s["lines"] for s in d["explain"]}
    assert any(x.startswith("发给云端的：") for x in after["记住"]) and "没发" not in str([after, proactive(env, "cloud")[-1]["text"]])


def test_it_broke_after_it_was_going_out():
    """写了正在发、后面的没写成（数据库断了）：卡片上不说没发出去。连正在发都没写成的，才是没发出去。"""
    assert consent.lost({"state": "sending"}) == "出错了（是这边的程序）"
    assert consent.lost(None) == "出错了，没发出去"


def places(items: list[dict], conv: str) -> dict[str, int]:
    """同步的一页里这个对话每条消息的 {编号: place}；同一条的几版都一样。"""
    got: dict[str, set] = {}
    for i in items:
        if i["type"] == "message" and i["message"]["conversation_id"] == conv:
            got.setdefault(i["message"]["id"], set()).add(i["message"]["place"])
    assert all(len(x) == 1 for x in got.values()), got
    return {k: x.pop() for k, x in got.items()}


def test_a_message_stays_where_it_was_first_written(lh, env):
    """三轮问答，后来改写了：第 1 轮重答，卡片改了字，三轮都擦掉了一条彻底删了的习惯。每条消息的 place 都是它头一次写下的位置，流里、
    同步里、从头同步都一样：照它排，每一轮的回答都跟在问的后面。"""
    from test_secretary_erase_late import forget, keep
    c, conv, line = lh.client(), uid(), keep(lh)
    asked = {n: chat(lh, c, conv, t, cloud=a) for n, t, a in ((1, "我的降压药还剩几天", None), (2, "明天下雨吗", ["不下。"]), (3, "后天呢", ["也不下。"]))}
    page = c.sync("0")
    was = places(page["items"], conv)
    lh.cloud.answers.append([CUT])                                          # 头一次没做成：卡片改了字
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: "没做成" in proactive(env, "cloud")[-1]["text"] and not lh.app.resending)
    lh.cloud.answers.append(["吃到下周三。"])
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud" and not lh.app.resending)
    forget(lh, line)
    later, again = c.sync(page["cursor"])["items"], c.sync("0")["items"]
    assert {*(f"{conv}/{n}" for n in (1, 2, 3)), proactive(env, "cloud")[-1]["message_id"]} <= places(later, conv).keys()
    assert all(was[k] == p for k, p in places(later, conv).items()) and places(again, conv) == was
    order = sorted(was, key=was.get)
    for n, got in asked.items():
        q, a = got["events"][0]["message"], got["end"]["message"]
        assert q["place"] == q["seq"] == was[q["id"]] and a["place"] == was[a["id"]] <= a["seq"] and a["id"] == f"{conv}/{n}"
        assert order.index(a["id"]) == order.index(q["id"]) + 1


@pytest.mark.parametrize("first, second", [("always", "always"), ("once", "always"), ("never", "always")])
def test_two_devices_click_at_the_same_time(lh, env, monkeypatch, first, second):
    """两台设备上都是只问〈钱〉的那张，同时点：先到的算数，一样的那一下不多做什么，不一样的不收。等它没发成，晚到的一下也不算。"""
    a, b, conv = lh.client(), lh.client(), uid()
    lid, go, both = about_money(lh, a, conv), held_back(lh, monkeypatch), threading.Barrier(2)

    def one(c, how: str):
        both.wait(10)
        try:
            return c.learn(lid, answer=how, seen="钱")["status"]
        except ApiError as e:
            return e.body["error"]
    jobs = [Job(one, a, first), Job(one, b, second)]
    got = [j.done() for j in jobs]
    assert got == [first, second] if first == second else sorted(got) in (sorted([first, "answered"]), sorted([second, "answered"]))
    assert len([d for d in decided(env) if d["chose"].startswith("这一轮发给云端重答")]) == ("never" not in got)
    go.set()
    lh.wait(lambda: not lh.app.resending)
    if "never" not in got:
        lh.wait(lambda: learns(env)[0]["line"] == "健康、钱")
        refused(b, lid, second, "钱")
    assert grants(lh)["health"] is False and lh.cloud.calls == 1


def test_the_same_click_sent_again(lh, env, monkeypatch):
    """点了一下，回答丢了，同一个请求又来一次。还在重答：原样回，什么都不多写。已经没发成、卡片换过了：不算。"""
    c, conv = lh.client(), uid()
    lid, go = about_money(lh, c, conv), held_back(lh, monkeypatch)
    out = c.learn(lid, answer="always", seen="钱")
    n = env.scalar("SELECT count(*) FROM records")
    assert c.learn(lid, answer="always", seen="钱") == out and env.scalar("SELECT count(*) FROM records") == n
    go.set()
    lh.wait(lambda: learns(env)[0]["line"] == "健康、钱" and not lh.app.resending)
    refused(c, lid, "always", "钱")
    assert grants(lh)["health"] is False and lh.cloud.calls == 1


def test_the_second_click_while_it_is_being_answered_sends_nothing_more(lh, env):
    c = lh.client()
    conv, hold = uid(), threading.Event()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid = card(lh)["learn_id"]
    lh.cloud.answers.append([hold, "吃到下周三。"])
    click(lh, c, lid, "once")
    lh.wait(lambda: lh.cloud.calls == 1)
    assert click(lh, c, lid, "once")["status"] == "once"
    hold.set()
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")
    assert click(lh, c, lid, "once")["status"] == "once" and lh.cloud.calls == 1
    assert len([d for d in decided(env) if d["chose"].startswith("这一轮发给云端重答")]) == 1


def test_clicking_always_again_after_a_failure_does_not_open_it_again(lh, env, monkeypatch):
    """点了“以后都发”、入口在重发以前就停了（卡片还是点过的样子），他在 App 里收回了，手机又把同一下送来一次：授权不会又打开，也不发。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid, real = card(lh)["learn_id"], lh.app.resend
    monkeypatch.setattr(lh.app, "resend", lambda *a: None)
    click(lh, c, lid, "always")
    c.set_consent("health", False)
    monkeypatch.setattr(lh.app, "resend", real)
    click(lh, c, lid, "always")
    lh.wait(lambda: learns(env)[0]["status"] == "asked")
    assert grants(lh)["health"] is False and lh.cloud.calls == 0 and head(env, conv, 1)["resent"]["state"] == "withdrawn"


@pytest.mark.parametrize("left", ["还没往外发", "发出去了还没答完"])
def test_restarted_while_a_turn_is_being_answered_again(lh, env, tmp_path, monkeypatch, left):
    """重答到一半入口重启：不替他补发，一个字都不出去。卡片回到可以点的样子，写明上次没做成；他再点一次才发。"""
    c = lh.client()
    conv, hold = uid(), threading.Event()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid = card(lh)["learn_id"]
    lh.wait_inferred(conv)  # No unrelated background append between the two recovery counts.
    if left == "还没往外发":
        monkeypatch.setattr(lh.app, "resend", lambda *a: None)
    else:
        lh.cloud.answers.append([hold, "吃到"])
        monkeypatch.setattr(consent, "reopen", lambda *a: None)       # 进程没了：后面的事都没做
    click(lh, c, lid, "once")
    if left != "还没往外发":
        lh.wait(lambda: lh.cloud.calls == 1)
        assert head(env, conv, 1)["resent"]["state"] == "sending"
    monkeypatch.undo()
    calls = lh.cloud.calls
    lh.app.resending.clear()
    lh.app.recover()                                                   # 启动时跑的那一步
    p = head(env, conv, 1)
    assert (p["resent"]["state"], p["answered_by"], p["answer"], "held" in p) == ("interrupted", "local", "本机答的", True)
    assert learns(env)[0]["status"] == "asked" and "没做成：还没答完后台就重启了" in proactive(env, "cloud")[-1]["text"]
    n = env.scalar(WRITTEN)
    lh.app.recover()
    assert env.scalar(WRITTEN) == n             # 再启动一次：没有要改的
    assert lh.cloud.calls == calls
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["吃到下周三。"])
    assert lh.cloud.calls == calls + 1 and head(env, conv, 1)["answer"] == "吃到下周三。"
    hold.set()                                                         # 测试里那个“没了的进程”的线程，让它走完
    lh.wait(lambda: not any(x.name.startswith("resend") for x in threading.enumerate()))


def test_starting_does_not_touch_what_is_done(lh, env):
    """启动时那一步：答完了的、点了不发的、还没点的都不动。"""
    c = lh.client()
    conv = uid()
    for i, t in enumerate(("我的降压药还剩几天", "我这个月工资到了没", "我的签证还有几天到期")):
        chat(lh, c, conv, t)
        card(lh, i + 1)
    a, b, _ = learns(env)
    answered_by_cloud(lh, c, conv, 1, a["learn_id"], "once", ["吃到下周三。"])
    click(lh, c, b["learn_id"], "never")
    lh.wait(lambda: not lh.app.resending)
    n = env.scalar(WRITTEN)
    lh.app.recover()
    assert env.scalar(WRITTEN) == n


@pytest.mark.parametrize("card_left", [True, False], ids=["卡片还在", "卡片没了"])
def test_a_turn_left_sending_is_closed_with_or_without_its_card(lh, env, monkeypatch, card_left):
    """发出去了还没答完入口就没了，卡片又没了：这一轮照样写上断了，不会一直停在 sending。什么都不发。"""
    c = lh.client()
    conv, hold = uid(), threading.Event()
    chat(lh, c, conv, "我的降压药还剩几天")
    lh.cloud.answers.append([hold, "吃到"])
    monkeypatch.setattr(consent, "reopen", lambda *a: None)            # 进程没了：后面的事都没做
    click(lh, c, card(lh)["learn_id"], "once")
    lh.wait(lambda: lh.cloud.calls == 1)
    monkeypatch.undo()
    lh.app.resending.clear()
    if not card_left:
        with env.pool.connection() as conn:
            conn.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = seq WHERE kind IN ('chat.proactive', 'chat.learn')")
    assert head(env, conv, 1)["resent"]["state"] == "sending"
    lh.app.recover()
    assert (head(env, conv, 1)["resent"]["state"], head(env, conv, 1)["answer"], lh.cloud.calls) == ("interrupted", "本机答的", 1)
    assert [x["status"] for x in learns(env)] == ["asked"] * card_left
    hold.set()
    lh.wait(lambda: not any(x.name.startswith("resend") for x in threading.enumerate()))


# ───────────── 记住的事那两个文件写不成 ─────────────

@pytest.mark.parametrize("way", ["卡片", "App", "命令行"])
def test_opened_even_when_the_memory_files_cannot_be_written(lh, env, monkeypatch, capsys, way):
    """打开以前先读回文件，读回了要重写。写不成：授权已经记进总账了，照样算打开，另外说一句文件没写成。"""
    c = lh.client()
    chat(lh, c, uid(), "我的降压药还剩几天")
    lid = card(lh)["learn_id"]
    write(lh, files(lh)[0], lambda old: old + "- 回答都写短一点\n")
    full = []

    def swap(path, *a):
        full.append(path)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(memory.handfile, "swap", swap)
    if way == "命令行":
        from local_helper.secretary import cli
        cli.sends(env.pool, lh.settings, "health", "on")
        assert "授权改好了" in capsys.readouterr().out
    else:
        out = click(lh, c, lid, "always") if way == "卡片" else c.set_consent("health", True)
        assert (out["status"] if way == "卡片" else out["send"]) in ("always", True)
        lh.wait(lambda: [p["problem"] for p in proactive(env, "job_failed")] == ["job:memory"])
    assert full and grants(lh)["health"] is True and [e["line"] for e in memory_lines(env)] == ["回答都写短一点"]


@pytest.mark.parametrize("way", ["卡片", "App"])
def test_nothing_counts_when_the_ledger_cannot_be_written(lh, env, monkeypatch, way):
    """总账没写成：授权没打开，这一轮不发，卡片还能点。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid, real = card(lh)["learn_id"], consent.put

    def broken(*a, **kw):
        real(*a, **kw)
        raise RuntimeError("写到一半")
    monkeypatch.setattr(consent, "put", broken)
    with pytest.raises(ApiError):
        click(lh, c, lid, "always") if way == "卡片" else c.set_consent("health", True)
    assert grants(lh)["health"] is None and learns(env)[0]["status"] == "asked"
    assert lh.cloud.calls == 0 and "resent" not in head(env, conv, 1) and not lh.app.resending


def test_lines_left_unread_are_looked_at_when_it_starts(lh, env, tmp_path):
    """入口停着的时候记下的（别的程序读回了文件）、还没看过的一条：一起来就看，不等下一问、下一次心跳。"""
    lh.stop()
    put_line(lh, QUIET[1], None, None)
    again = Lh(env, tmp_path)
    try:
        lh.wait(lambda: line_of(env, "h900")["hush"] is False and line_of(env, "h900")["values"] == [])
    finally:
        again.stop()


# ───────────── 云端没好好说完（B11） ─────────────

@pytest.mark.parametrize("broken, why", [(["三点", CUT], "断"), (["三点", httpx.ReadError("reset")], "断"), (["三点", {"finish": "length"}], "截"), (["三点", {"finish": "content_filter"}], "拦"),
                                         (["三点", {"finish": None}], "结束"), ([CUT], "断"), ([], "一个字都没答"), ([" ", "\n\n"], "一个字都没答")], ids=["停在中间", "连接断在中间", "length", "content_filter", "没有结束标记", "一个字没说就断了", "一个字没说", "只有空白"])
def test_half_an_answer_is_not_an_answer(lh, env, broken, why):
    c = lh.client()
    conv = uid()
    lh.local.prepare = {"materials": [], "question": "现在几点", "entities": []}
    lh.cloud.answers.append(broken)
    got = follow(c.send(conv, uid(), "现在几点"))
    assert (got["end"]["type"], got["end"]["error"]) == ("error", "cloud")
    p = head(env, conv, 1)
    assert (p["status"], p["error_code"], p["cloud_called"]) == ("failed", "cloud", True) and why in p["error"]
    assert p.get("answer", "") == "".join(x for x in broken if isinstance(x, str))        # 收到的一半照留
    chat(lh, c, conv, "那几号了", cloud=["二十三号。"])                                   # 没答完的不进历史
    assert "三点" not in str(lh.cloud.bodies[-1])


# ───────────── 前几轮太长（R2 M5） ─────────────

def test_a_long_conversation_goes_on(lh, env):
    """前几轮太长：从最近的一轮往前装，装不下的不带、记着带了哪几轮；不会从此每一问都报“超过上限”。"""
    long = lambda n, k: "".join(f"第{i}行的公开说明文字{k}。" for i in range(2000))[:n]       # noqa: E731
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, long(9000, "甲"), cloud=[long(5000, "乙")])
    chat(lh, c, conv, long(9000, "丙"), cloud=[long(5000, "丁")])
    chat(lh, c, conv, "第三个短问题", cloud=[long(3000, "戊")])
    chat(lh, c, conv, "第四个短问题", cloud=["好。"])
    assert head(env, conv, 4)["outgoing"]["history"] == [2, 3]
    sent = lh.cloud.bodies[-1]["messages"]
    assert sum(len(m["content"]) for m in sent) <= gateway.OUTGOING_CHARS and [m["role"] for m in sent] == ["system", *["user", "assistant"] * 2, "user"]
    assert all(x in m["content"] for x, m in zip(("丙", "丁", "第三个短问题", "戊", "第四个短问题"), sent[1:]))
    chat(lh, c, conv, "第五个短问题", cloud=["好。"])
    assert head(env, conv, 5)["outgoing"]["history"] == [2, 3, 4]


def test_what_the_local_model_sees_of_the_conversation_is_bounded(lh):
    """给本地模型看的前几轮：从最近的往前装，一共最多 HISTORY_CHARS 字；最近那一轮自己太长的截短。"""
    turn = lambda q, a: {"question": q, "answer": a, "answered_by": "local"}                     # noqa: E731
    got = gateway._history([turn("最早的" * 3000, "答一"), turn("中间的" * 1500, "答二"), turn("最近的", "答三")], True)
    assert "最近的" in got and "答三" in got and "中间的" in got and "最早的" not in got and got.index("中间的") < got.index("最近的")
    assert len(got) < gateway.HISTORY_CHARS + 100
    assert len(gateway._history([turn("长" * 50_000, "")])) < gateway.HISTORY_CHARS + 100


# ───────────── 看授权、改授权 ─────────────

def test_the_list_and_the_switch(lh, env):
    """GET：五类都在、先后固定，没定过的是 null。PUT：改一类，返回它现在的样子，写一条决定记录；和现在一样的不写。跟着同步发到 App。"""
    c = lh.client()
    assert c.consent() == [{"topic": k, "name": n, "send": None, "changed_ms": None, "why": None} for k, n in sensitive.TOPICS.items()]
    at = c.sync("0")["cursor"]
    got = c.set_consent("health", True)
    assert (got["topic"], got["name"], got["send"], got["why"]) == ("health", "健康", True, "你在 App 里改的")
    assert c.consent()[0] == got and abs(got["changed_ms"] - ledger.now_ms()) < 60_000
    (item,) = [i for i in c.sync(at)["items"] if i["type"] == "consent"]
    assert item["consent"] == {k: got[k] for k in ("topic", "name", "send", "changed_ms")}
    assert [(d["chose"], d["basis"], d["why"]) for d in decided(env)] == [("〈健康〉的事以后都发给云端（名字换成代号）", "said", "你在 App「发不发云端」里改的")]
    n = env.scalar("SELECT count(*) FROM records")
    assert c.set_consent("health", True) == got and env.scalar("SELECT count(*) FROM records") == n
    assert [c.set_consent("health", x)["send"] for x in (False, None)] == [False, None]


@pytest.mark.parametrize("body", [{}, {"send": 1}, {"send": 0}, {"send": "true"}, {"send": "on"}, {"send": [True]}, {"send": True, "topic": "money"}, {"on": True}])
def test_only_a_boolean_or_null_is_taken(lh, body):
    c = lh.client()
    with pytest.raises(ApiError) as err:
        c.call("PUT", "/v1/consent/health", body)
    assert err.value.status == 400 and grants(lh)["health"] is None


@pytest.mark.parametrize("topic", ["weather", "Health", "health_", "all"])
def test_an_unknown_topic_is_not_found(lh, topic):
    c = lh.client()
    with pytest.raises(ApiError) as err:
        c.call("PUT", f"/v1/consent/{topic}", {"send": True})
    assert err.value.status == 404
    assert set(grants(lh).values()) == {None}


@pytest.mark.parametrize("send", [1, "true", "false", 0, [], {}])
def test_an_unknown_value_in_the_ledger_is_not_a_grant(lh, send):
    """总账里那一条的值不是布尔：当没定过，不发。"""
    with lh.env.pool.connection() as conn:
        ledger.append(conn, lh.env.ctx.blobs, SERVER, [ledger.record(CONSENT, "health", {
            "topic": "health", "send": send, "by": {"by": "app", "device_id": "x"}, "t_ms": ledger.now_ms()}, ledger.now_ms())], 1 << 20)
    assert grants(lh)["health"] is None
    chat(lh, lh.client(), uid(), "降压药还剩几天")


def test_a_grant_written_by_another_device_is_not_a_grant(lh):
    """不是秘书自己写的那一条（采集端传进来的同名记录）：不认。"""
    with pytest.raises(Exception):
        lh.env.w.upload([{"source": "secretary", "kind": CONSENT, "ext_id": "health", "t_event_ms": 1, "t_captured_ms": ledger.now_ms(), "tz_offset_min": 0,
                          "payload": {"topic": "health", "send": True, "by": {"by": "app"}, "t_ms": 1}}])
    assert grants(lh)["health"] is None


def test_the_command(lh, monkeypatch, capsys):
    """local-helper secretary consent：列出五类；带上类和 on|off|ask 就改。"""
    from local_helper.secretary import cli
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: lh.settings))

    def run(*args: str) -> str:
        assert cli.main(["consent", *args]) == 0
        return capsys.readouterr().out
    assert [x.split("：")[1].split()[0] for x in run().splitlines()] == ["每次先问"] * 5
    assert "健康：以后都发" in run("health", "on") and grants(lh)["health"] is True
    assert "你用命令行改的" in run() and lh.client().consent()[0]["why"] == "你用命令行改的"
    assert "健康：不发" in run("health", "off") and grants(lh)["health"] is False
    assert "健康：每次先问" in run("health", "ask") and grants(lh)["health"] is None
    for bad in (["health"], ["weather", "on"], ["health", "true"]):
        with pytest.raises(SystemExit):
            cli.main(["consent", *bad])


def test_what_stopped_it_is_told(lh, env):
    """一句话停了哪一类：现状里写着是哪一句，决定记录里写着为什么、去哪儿改；同一句彻底删了，现状里不留它的字。"""
    c = lh.client()
    c.set_consent("health", True)
    e = c.remember("habit", "健康信息不可以发给云端")
    x = c.consent()[0]
    assert (x["send"], x["why"]) == (None, "你写了「健康信息不可以发给云端」，所以开着的都先停了")
    d = decided(env)[-1]
    assert d["basis"] == "self" and d["chose"] == "〈健康〉先不发给云端了，回到每次先问你" and d["why"] == f"你写了一句说到发不发出去的话。{sensitive.ALL_STOP}"
    c.rewrite(e["id"], None)                                                             # 那一句去掉了：不会自己变回打开
    assert grants(lh)["health"] is None
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=e["id"]), by="测试", screenpipe=None)
    assert "不可以发给云端" not in json.dumps(c.consent(), ensure_ascii=False) and grants(lh)["health"] is None


def test_a_question_that_talks_about_the_grant_is_told(lh, env):
    """对话里说到发不发云端：开着的先停，这一轮的本机备注里说清停了哪几类、去哪儿改。"""
    c = lh.client()
    c.set_consent("health", True)
    chat(lh, c, conv := uid(), "健康的事可以发给云端吗", cloud=["好。"])
    assert grants(lh)["health"] is None
    assert f"〈健康〉先不发给云端了，回到每次先问他。{sensitive.ALL_STOP}" in head(env, conv, 1)["local_note"]


# ───────────── 删除 ─────────────

def test_erase_takes_the_card_and_keeps_the_grant(lh, env):
    """删对话：卡片、问的那一次、决定记录、留着没发的全文一起删；他定的授权留着。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "降压药还剩几天")
    lid = card(lh)["learn_id"]
    click(lh, c, lid, "never")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    assert learns(env) == [] and decided(env) == []
    for kind in ("chat.proactive", "gateway.turn"):
        assert env.scalar("SELECT count(*) FROM records WHERE kind = %s AND erased_by IS NULL", kind) == 0
    assert grants(lh)["health"] is False
    with pytest.raises(ApiError) as err:
        c.learn(lid, answer="never", seen="健康")
    assert err.value.status == 410


def test_erased_after_the_click_is_not_sent(lh, env, monkeypatch):
    """点了发、还没发出去，那个对话彻底删了：不发，什么都不写回来。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid, go = card(lh)["learn_id"], held_back(lh, monkeypatch)
    click(lh, c, lid, "once")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    n = env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL")
    go.set()
    lh.wait(lambda: not lh.app.resending)
    assert lh.cloud.calls == 0 and env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL") == n


def test_erasing_the_memo_wipes_what_was_private_about_its_reminder(lh, env):
    """本机备注里写着「吃降压药」、只在本机答的一轮：建这条提醒的口述备忘删了（不带 --turns），“发不发云端”那条决定、要发的全文里
    都没有这几个字；之后点“这次发”，不发，卡片上写明为什么。"""
    from test_secretary import CORRECT
    from test_secretary_erase import heard, holding, run, the_memo
    from test_secretary_learn import retimed
    c = lh.client()
    _, t = heard(lh, c, "吃降压药")
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{**retimed("r1", "后天下午四点"), "what": None, "reason": None}]}
    chat(lh, c, INBOX, "那条提醒改到后天下午四点")
    lh.local.correct = False
    ln = card(lh)
    assert "吃降压药" in decided(env)[0]["why"] and "吃降压药" in head(env, INBOX, 1)["held"]["messages"][-1]["content"]
    run(env, lh, the_memo(t))
    assert holding(env, "降压药") == {}
    assert decided(env)[0]["why"].startswith("认出这一轮要发的有你的〈健康〉（已删）；")
    click(lh, c, ln["learn_id"], "once")
    lh.wait(lambda: head(env, INBOX, 1).get("resent", {}).get("state") == "gone")
    lh.wait(lambda: "没有重答" in proactive(env, "cloud")[-1]["text"])
    assert lh.cloud.calls == 0 and "再点一次" not in proactive(env, "cloud")[-1]["text"]
