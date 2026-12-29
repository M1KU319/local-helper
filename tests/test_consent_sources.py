"""要发给云端的每一样东西出自哪里（secretary/consent.py「出处」，docs/秘书网关.md「每一段字出自哪里」）：他说过别往外说的，从它来的东西也不发：
记下的事、提醒、跟进、看清单说的话、办的事、备忘、总结、录下来的窗口、前面几轮。说不清出自哪里的、没认过的，不发。只在本机答的时候都看得到。
真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务，认私事的假模型认不出“谈跳槽”：拦得住只能靠出处。话全是编的。"""

from __future__ import annotations
from privacy_decision import ORDINARY

import json
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import get_args

import httpx
import pytest
import testdb
from conftest import frame, note
from test_secretary import CHECK, CORRECT, FILL, FOLLOWUP, HUSH, INFERRED, LEARN, LOCAL_ANSWER, MEMO, REMEMBER, uid
from test_secretary_learn import sees
from test_secretary_consent import (answered_by_cloud, card, chat, click, decided, files, follow, got_by_cloud, grants, head, held_back, item, learns, lh, line_of,  # noqa: F401
                                    looked_again, memory_heads, name_him, picking, remembered, remind, says, spoken_memo, tell, write)
from test_secretary_erase import erase_conversation
from test_secretary_erase_late import first_erase
from test_secretary_memory import fill_from
from test_secretary_memos import transcribe_all, upload
from test_secretary_proactive import inferred, proactive, reminders
from test_voice import FakeAsr

from local_helper import erase, gateway, sensitive, transcribe
from local_helper.projections import errand
from local_helper.projections.gateway_codes import TURN
from local_helper.secretary import AUDIT_ASKED, AUDIT_CORRECT, AUDIT_TYPED, CORRECTION, GATEWAY, HABIT, INBOX, LEARN as LEARN_KIND, PROACTIVE, REMINDER, SERVER, checklist, cli, consent, errands, kept, ledger, memory, memos, server, steps
from local_helper.secretary.told import UNANSWERED
from local_helper.secretary.checklist import TEMPLATE
from local_helper.secretary.client import ApiError
from local_helper.secretary.plain import undated

SAID, WORD = "我在和青栎公司谈跳槽，别告诉别人", "跳槽"
QUIETLY = "我在和青栎公司谈跳槽，这事只有天知地知"          # 三道词都认不出，要问本机模型


def asked(lh, env, c, word: str = WORD, facts: list[str] | None = None, conv: str | None = None) -> dict:      # noqa: F811
    """另问一句（默认在别的对话里），搜得到什么、看得到什么就往要发的里抄什么。这一轮别的都能发，所以到了云端。返回这一轮的留底；
    sent：发出去的全文。"""
    env.project()
    lh.local.remember, lh.local.keywords, seen, conv = False, [word], [], conv or uid()

    def pick(prompt: str) -> dict:
        body = prompt.split("查到的", 1)[-1]
        got = [x.split("|", 1)[-1][:60] for x in body.splitlines() if x.startswith("[") and word in x]
        seen.append(prompt)
        return {"materials": got, "question": "照前面说的" + "，".join(x[:60] for x in prompt.splitlines() if word in x)[:400], "entities": [], "facts": facts or []}
    lh.local.answers["改写"] = pick
    lh.cloud.answers.append(["不知道。"])
    n = lh.cloud.calls
    assert follow(c.send(conv, uid(), "我最近在忙什么"))["end"]["type"] == "done"
    del lh.local.answers["改写"]
    lh.local.keywords = []
    with env.pool.connection() as conn:
        p = gateway.turns(conn, conv)[-1]
    assert (p["answered_by"], lh.cloud.calls) == ("cloud", n + 1), p.get("stay") or p.get("sensitive")
    return {**p, "sent": json.dumps(lh.cloud.bodies[-1]["messages"], ensure_ascii=False), "shown_to_it": seen[-1]}


def kept_back(p: dict, kind: str, word: str = WORD) -> None:
    """查到了，本机看得到，没给挑资料的那一步，也没发。"""
    assert kind in {x["kind"] for x in p["found"] if x["n"] in p["withheld"]}, [x["kind"] for x in p["found"]]
    assert word in p["local_materials"] and word not in p["shown_to_it"] and word not in p["sent"] and "没放进来" in p["sent"]


def step(env, said: str, id: str = "2026-12-20-153012", **more) -> str:
    """./do 里他说的一句，关卡记进总账的样子（more：那一条里另外的几样）。返回这件事的编号。"""
    now = ledger.now_ms()
    env.w.upload([{"source": errand.SOURCE, "kind": errand.SAID, "ext_id": f"{id}/s{uid()}", "t_event_ms": now, "t_captured_ms": now,
                   "tz_offset_min": 0, "payload": {"session": "s", "turn": 0, "said": said, "typed": said, **more}}])
    return id


def later(monkeypatch, what):
    """后台先不读办的事、不筛备忘（what：errands、memos）。返回的一叫，就读完。"""
    real = what.next_waiting
    monkeypatch.setattr(what, "next_waiting", lambda app: None)

    def go(lh) -> None:                      # noqa: F811
        monkeypatch.setattr(what, "next_waiting", real)
        (lh.app.read_errands if what is errands else lh.app.screen_memos)()
    return go


def looked(lh, n: int) -> None:                                          # noqa: F811
    """前面 n 轮答完以后的找跟进都做完了：后面给假模型换的回答，不会被它们拿去。"""
    lh.wait(lambda: lh.env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") == n)


# ───────────── 没配云端的时候说的 ─────────────

@pytest.mark.parametrize("said", [SAID, QUIETLY], ids=["词认得出", "模型才认得出"])
def test_said_before_a_cloud_was_configured(lh, env, said):              # noqa: F811
    """他说了别往外说，和那会儿配没配云端没关系：配上以后，那一轮说的、从它记下的都不发。同时说的别的一句照常发。"""
    c, cloud = lh.client(), lh.app.cloud
    lh.app.cloud = None
    lh.local.answers[HUSH] = says("天知地知")
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", "他在和青栎公司谈跳槽")]}
    follow(c.send(conv := uid(), uid(), said))
    lh.local.remember = False
    follow(c.send(free := uid(), uid(), "我在学吉他，每周二上课"))
    p, q = head(env, conv, 1), head(env, free, 1)
    assert (p["stay"], p["no_cloud"], p["heeded"]) == ("now", True, True) and "stay" not in q and q["heeded"] is True
    with env.pool.connection() as conn:
        assert consent.rounds(conn, {(conv, 1), (free, 1)}) == {(conv, 1): None, (free, 1): []}
    lh.wait(lambda: all(e["values"] is not None and e["hush"] is not None for e in memory_heads(env)))
    lh.app.cloud = cloud
    [e] = memory_heads(env)
    p = asked(lh, env, c, facts=[e["id"]])
    kept_back(p, "chat.message")
    assert p["memory"]["left"] == [e["id"]]
    assert "吉他" in asked(lh, env, c, "吉他")["sent"]


@pytest.mark.parametrize("said", [True, False], ids=["说了", "没说"])
def test_a_turn_nobody_read_yet(lh, env, said):                          # noqa: F811
    """说没说别往外发没认成（本机模型回答不成样子）的那一轮：它说的、它前面几轮说的，不发。在哪个对话里再问一句，都先把它补认了：
    说了的，它和它前面几轮说的别处不发，这个对话后面的只在本机答；没说的，照常发，历史照常带。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "我在和青栎公司谈跳槽", cloud=["祝顺利。"])
    lh.local.answers[HUSH] = lambda prompt: {} if "天知地知" in prompt else ORDINARY
    assert follow(c.send(conv, uid(), "刚才那件事只有天知地知"))["end"]["type"] == "error" and "heeded" not in head(env, conv, 2)
    kept_back(asked(lh, env, c), "chat.message")
    lh.local.answers[HUSH] = says("天知地知") if said else says()
    p = asked(lh, env, c)
    if said:
        kept_back(p, "chat.message")
    else:
        assert WORD in p["sent"]
    chat(lh, c, conv, "现在几点", cloud=None if said else ["三点。"])
    p, q = head(env, conv, 2), head(env, conv, 3)
    assert (p["heeded"], p["status"], p["error_code"], p.get("stay")) == (True, "failed", "local_model", "now" if said else None)
    if said:
        assert (q["stay"], q["answered_by"]) == ("here", "local") and "held" not in q
    else:
        assert q["outgoing"]["history"] == [1] and "stay" not in q and WORD in str(lh.cloud.bodies[-1])


def test_nothing_leaves_until_it_was_read(lh, env):                      # noqa: F811
    """补认的时候本机模型用不了：这一轮出错，什么都不发。它自己那一句认过了，下回只补前面那一轮。"""
    c, conv = lh.client(), uid()
    lh.local.answers[HUSH] = lambda prompt: {} if "天知地知" in prompt else ORDINARY
    for text in ("那件事只有天知地知", "现在几点"):
        assert follow(c.send(conv, uid(), text))["end"]["type"] == "error"
    assert "heeded" not in head(env, conv, 1) and head(env, conv, 2)["heeded"] is True and lh.cloud.calls == 0
    lh.local.answers[HUSH] = says()
    n = len(lh.local.asked(HUSH))
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    assert len(lh.local.asked(HUSH)) == n + 2


@pytest.mark.parametrize("then", ["没再动过", "后来又点开"])
def test_read_later_what_he_said_in_another_conversation(lh, env, then):              # noqa: F811
    """健康开着，他在一个对话里说了一句别往外发，没认成。在别的对话里问降压药：先补认那一句，健康停了，不发。那以后他又点开过的，照他点的。"""
    c, conv = lh.client(), uid()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = {}
    assert follow(c.send(conv, uid(), "身体的事只有天知地知"))["end"]["type"] == "error" and grants(lh)["health"] is True
    lh.local.answers[HUSH] = says("天知地知")
    if then == "后来又点开":
        c.set_consent("health", None)
        c.set_consent("health", True)
    chat(lh, c, uid(), "我的降压药还剩几天", cloud=["三天。"] if then == "后来又点开" else None)
    assert grants(lh)["health"] is (True if then == "后来又点开" else None)
    chat(lh, c, conv, "现在几点")
    assert (head(env, conv, 1)["stay"], head(env, conv, 1).get("paused"), head(env, conv, 2)["stay"]) == (
        "now", None if then == "后来又点开" else ["health"], "here") and grants(lh)["health"] is (True if then == "后来又点开" else None)


# ───────────── 先停，再问模型；后说的算数 ─────────────

@pytest.mark.parametrize("broken", ["回答不成样子", "连不上"])
def test_it_stops_before_the_model_is_asked(lh, env, broken):            # noqa: F811
    """词认出他说到了健康的事：当场停。后面问模型那一步出错，这一轮没答成，停了的还在，下一轮不发。"""
    c = lh.client()
    c.set_consent("health", True)
    http = lh.app.ctx.vision._http._transport
    real = http.handler
    if broken == "连不上":
        http.handler = lambda req: httpx.Response(503, text="busy") if json.dumps(HUSH).strip('"').encode() in req.content or HUSH.encode() in req.content else real(req)
    else:
        lh.local.answers[HUSH] = {}
    conv = uid()
    assert follow(c.send(conv, uid(), "以后健康的事发给云端要经过我同意"))["end"]["type"] == "error"
    assert grants(lh)["health"] is None and head(env, conv, 1)["paused"] == ["health"]
    http.handler, lh.local.answers[HUSH] = real, says()
    chat(lh, c, uid(), "我的降压药还剩几天")
    assert lh.cloud.calls == 0


@pytest.mark.parametrize("send, why", [(True, "所以开着的都先停了"), (False, "照旧不发"), (None, "照旧每次先问你")], ids=["开着", "定了不发", "没定过"])
def test_what_he_says_later_counts_whatever_it_was(lh, env, send, why):  # noqa: F811
    """说到发不发出去，五类各写一版：开着的停下来，别的值不变；说明照实写。没点名的几类也是。"""
    c = lh.client()
    if send is not None:
        c.set_consent("health", send)
    before = {x["topic"]: x for x in c.consent()}
    chat(lh, c, uid(), "健康的事别发给云端")
    after = {x["topic"]: x for x in c.consent()}
    assert after["health"]["send"] is (False if send is False else None)
    assert after["health"]["why"] == f"你在对话里说到发不发云端，{why}" and after["health"]["changed_ms"] >= (before["health"]["changed_ms"] or 1)
    for k in after.keys() - {"health"}:
        assert after[k] == {**before[k], "changed_ms": after["health"]["changed_ms"], "why": "你在对话里说到发不发云端，照旧每次先问你"}


def test_words_after_the_click_win(lh, env, monkeypatch):                # noqa: F811
    """点了“这次发”、还没发出去，他说了「健康的事别发给云端」：本来就没开着，也算后说的，不发。再点一次，是说了以后点的：发。"""
    c = lh.client()
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    lid, go = card(lh)["learn_id"], held_back(lh, monkeypatch)
    click(lh, c, lid, "once")
    chat(lh, c, uid(), "健康的事别发给云端")
    go.set()
    lh.wait(lambda: head(env, conv, 1).get("resent", {}).get("state") == "withdrawn" and not lh.app.resending)
    assert lh.cloud.calls == 0 and "点了以后〈健康〉又改成了不发或者先问" in head(env, conv, 1)["resent"]["why"]
    answered_by_cloud(lh, c, conv, 1, lid, "once", ["三天。"])


# ───────────── 说了以后，这个对话后面都不发，前面几轮也不发 ─────────────

CLOUDY = "我准备跳槽去云杉公司，这事别往外发"


@pytest.mark.parametrize("then", ["那家公司面试一般几轮", "云杉公司面试一般几轮"])
def test_the_rest_of_the_conversation_stays_here(lh, env, then):         # noqa: F811
    """第一轮说了别往外发，第二轮接着问（写没写全公司名都一样）：搜什么、改写成什么都跟着第一轮走，程序认不出是不是那件事，只在本机答，说清为什么、
    怎么才发。另开一个对话照常发。"""
    c, conv = lh.client(), uid()
    env.w.upload([note("n1", "云杉公司的面试一共三轮", "2026-12-01T08:00:00")])
    env.project()
    chat(lh, c, conv, CLOUDY)
    lh.local.keywords = ["云杉"]
    lh.local.answers["改写"] = {"materials": ["云杉公司的面试一共三轮"], "question": "云杉公司面试一般几轮", "entities": []}
    chat(lh, c, conv, then)
    p = head(env, conv, 2)
    assert (p["stay"], p["answered_by"], "held" in p, "outgoing" in p) == ("here", "local", False, False) and lh.cloud.calls == 0
    d = lh.wait(lambda: next((d for d in decided(env) if d["turn"] == 2), None))
    assert (d["basis"], d["why"]) == ("said", sensitive.STAY["here"]) and "另开一个对话" in d["why"] and learns(env) == []
    chat(lh, c, uid(), "面试一般几轮", cloud=["三轮。"])


@pytest.mark.parametrize("ends", ["答完了", "出错了", "按了停"])
def test_however_that_turn_ended_and_however_long_ago(lh, env, ends):    # noqa: F811
    """说那句话的一轮出错了、按了停也算；隔了 HISTORY 轮还是不发。"""
    c, conv = lh.client(), uid()
    if ends == "答完了":
        chat(lh, c, conv, CLOUDY)
    elif ends == "出错了":
        lh.local.answers[HUSH] = {}
        assert follow(c.send(conv, uid(), CLOUDY))["end"]["type"] == "error"
        lh.local.answers[HUSH] = says()
    else:
        lh.local.hold = (HUSH, go := threading.Event())
        stream = c.send(conv, uid(), CLOUDY)
        next(iter(stream))
        assert c.cancel(conv, 1)["turn"]["error"] == "cancelled"
        go.set()
        follow(stream)
        lh.local.hold = None
    assert head(env, conv, 1)["status"] == ("done" if ends == "答完了" else "failed")
    for i in range(gateway.HISTORY + 2):
        chat(lh, c, conv, f"现在几点了，第 {i} 次问")
    assert {head(env, conv, n)["stay"] for n in range(2, gateway.HISTORY + 4)} == {"here"} and lh.cloud.calls == 0


def test_that_turn_was_erased(lh, env):                                  # noqa: F811
    """说那句话的一轮彻底删了（后面几轮跟着删）：没有了，这个对话照常发。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "你好", cloud=["你好。"])
    env.w.upload([note("n1", "云杉公司的面试一共三轮", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["云杉"]
    chat(lh, c, conv, CLOUDY)
    lh.local.keywords, lh.local.span = [], ("2026-12-10T00:00", "2026-12-11T00:00")
    chat(lh, c, conv, "现在几点")
    t = datetime.fromisoformat("2026-12-01T00:00:00+00:00")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(days=1), source="iphone:notes", turns=True), by="测试", screenpipe=None,
                  memory_files=lh.app.memory_files())
    with env.pool.connection() as conn:
        assert [p["turn"] for p in gateway.turns(conn, conv)] == [1]
    chat(lh, c, conv, "那几号了", cloud=["二十四号。"])
    assert "云杉" not in got_by_cloud(lh)


@pytest.mark.parametrize("which", ["能发", "说了别往外说"])
def test_what_to_look_for_does_not_come_from_what_is_held(lh, env, which):             # noqa: F811
    """没说过别往外发的对话里，前一轮在本机答的时候用到了扣下的备忘：要发的下一轮定查什么，看得到他问的、看不到那一轮的回答。备忘能发的，照常看得到。"""
    c, conv = lh.client(), uid()
    spoken_memo(lh, c, "云杉公司让我去面试" + ("" if which == "能发" else "，别告诉别人"))
    env.project()
    lh.local.keywords, lh.local.answers[LOCAL_ANSWER] = ["云杉"], {"points": [], "open": [], "answer": "是云杉公司。"}
    chat(lh, c, conv, "哪家公司说的，工资多少")
    assert "voice.transcript" in {x["kind"] for x in head(env, conv, 1)["found"]} and "stay" not in head(env, conv, 1)
    lh.local.keywords = []
    chat(lh, c, conv, "那家面试几轮", cloud=["不知道。"])
    plan = lh.local.asked("定下怎么查")[-1]
    assert "哪家公司说的，工资多少" in plan and "云杉" not in got_by_cloud(lh)
    assert ("是云杉公司。" in plan) == (which == "能发") and ("云杉" in plan) == (which == "能发")


def test_what_to_look_for_does_not_come_from_the_reminder_list(lh, env):  # noqa: F811
    """在本机答的一轮看得到提醒清单，里面一条是在说了别往外发的那一轮里建的：要发的下一轮定查什么，看不到那一轮的回答。"""
    c, conv = lh.client(), uid()
    remind(lh, ("给云杉公司回信", "明天早上8点"))
    chat(lh, c, uid(), CLOUDY + "，明天早上8点提醒我回信")
    remind(lh)
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "给云杉公司回信。"}
    chat(lh, c, conv, "明天要办什么，工资到了没")
    assert REMINDER in {x["kind"] for x in head(env, conv, 1)["found"]} and "stay" not in head(env, conv, 1)
    chat(lh, c, conv, "几点办", cloud=["不知道。"])
    plan = lh.local.asked("定下怎么查")[-1]
    assert "明天要办什么，工资到了没" in plan and "云杉" not in plan and "云杉" not in got_by_cloud(lh)


def test_the_day_it_looked_up_comes_from_a_kept_turn(lh, env):           # noqa: F811
    """查哪一天是看着前一轮定的，那一轮扣着没发：没查全的地方只说一句，不写是哪天。那一类开着了，照写。"""
    c, conv = lh.client(), uid()
    env.w.upload([frame("2026-12-01T10:00:00", "终端", "zsh", "吉他谱"), frame("2026-12-20T10:00:00", "终端", "zsh", "吉他谱")])
    env.project()
    lh.local.span = ("2026-12-03T00:00", "2026-12-04T00:00")
    chat(lh, c, conv, "3 号的降压药吃了没有")
    chat(lh, c, conv, "那天还有什么事", cloud=["不知道。"])
    p, sent = head(env, conv, 2), lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert p["missing"] and gateway.normalize(gateway.LACKING) in sent and not any(gateway.normalize(x) in sent for x in p["missing"])
    c.set_consent("health", True)
    chat(lh, c, other := uid(), "3 号的降压药吃了没有", cloud=["不知道。"])
    chat(lh, c, other, "那天还有什么事", cloud=["不知道。"])
    q = head(env, other, 2)
    assert q["shown"] == q["history"] == [1] and gateway.normalize(gateway.LACKING) not in lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert all(gateway.normalize(x) in lh.cloud.bodies[-1]["messages"][-1]["content"] for x in q["missing"])


def test_another_name_for_him_from_a_held_line(lh, env, monkeypatch):    # noqa: F811
    """「房东叫刘建国」是说了别往外发的那一轮里记下的：要发的一轮问房东，不拿这个名字去搜。他亲手写的，照常搜。"""
    c, real, words = lh.client(), gateway.known_as, []
    monkeypatch.setattr(gateway, "known_as", lambda *a: words.append(real(*a)) or words[-1])
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [{**item("fact", "房东叫刘建国"), "values": [{"value": "刘建国", "type": "人物"}]}]}
    chat(lh, c, uid(), "房东叫刘建国，别告诉别人")
    seen_all(lh, env)
    [e] = memory_heads(env)
    asked(lh, env, c, "房东")
    assert "刘建国" not in words[-1]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=e["id"]), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    lh.local.answers[FILL] = fill_from({"刘建国": "人物"})
    c.remember("fact", "房东叫刘建国")
    seen_all(lh, env)
    asked(lh, env, c, "房东")
    assert "刘建国" in words[-1]


def test_said_afterwards(lh, env):                                       # noqa: F811
    """先说了事（发出去了），下一轮才说别告诉别人：搜到前面那一轮说的话、从它记下的事、那一轮建的提醒，别的对话里也不发。"""
    c, conv = lh.client(), uid()
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", "他在和青栎公司谈跳槽")]}
    remind(lh, ("给青栎公司回跳槽的信", "明天早上8点"))
    chat(lh, c, conv, "我在和青栎公司谈跳槽，明天早上8点提醒我回信", cloud=["祝顺利。"])
    remind(lh)
    lh.wait(lambda: all(e["values"] is not None and e["hush"] is not None for e in memory_heads(env)))
    [e] = memory_heads(env)
    p = asked(lh, env, c, facts=[e["id"]])
    assert p["withheld"] == [] and WORD in p["sent"] and p["memory"]["facts"] == [e["id"]]                        # 说以前：照常发
    chat(lh, c, conv, "刚才说的那件事别告诉别人")
    chat(lh, c, conv, "现在几点")
    p = asked(lh, env, c, facts=[e["id"]])
    kept_back(p, "chat.message")
    kept_back(p, "chat.reminder")
    assert p["memory"]["left"] == [e["id"]]


def test_only_the_turns_it_could_mean(lh, env):                          # noqa: F811
    """前面的，跟着扣下的是说的那一轮本机模型看得到的几轮（HISTORY），再往前的不算；后面的都算。"""
    c, conv = lh.client(), uid()
    for i in range(gateway.HISTORY + 1):
        chat(lh, c, conv, f"第 {i} 件事", cloud=["好。"])
    chat(lh, c, conv, "刚才说的那件事别告诉别人")
    chat(lh, c, conv, "现在几点")
    n = gateway.HISTORY + 2
    assert head(env, conv, n)["history"] == list(range(2, n))
    with env.pool.connection() as conn:
        got = consent.rounds(conn, {(conv, i) for i in range(1, n + 2)})
    assert {i for (_, i), x in got.items() if x is None} == set(range(2, n + 2)) and got[conv, 1] == []


@pytest.mark.parametrize("first", ["先点", "先说"])
def test_a_kept_turn_and_a_later_word(lh, env, monkeypatch, first):      # noqa: F811
    """扣着的一轮，后一轮说了「刚才那件事别告诉别人」。点了还没发的时候说的：不发，写明为什么；说了以后才点的，是他点的算数：发。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "我的降压药还剩几天")
    lid = card(lh)["learn_id"]
    if first == "先说":
        chat(lh, c, conv, "刚才说的那件事别告诉别人")
        answered_by_cloud(lh, c, conv, 1, lid, "once", ["三天。"])
        return
    go = held_back(lh, monkeypatch)
    click(lh, c, lid, "once")
    chat(lh, c, conv, "刚才说的那件事别告诉别人")
    go.set()
    lh.wait(lambda: head(env, conv, 1).get("resent", {}).get("state") == "withdrawn" and not lh.app.resending)
    assert lh.cloud.calls == 0 and gateway.HELD in head(env, conv, 1)["resent"]["why"] and gateway.HELD in proactive(env, "cloud")[-1]["text"]


# ───────────── 发以前先读回那两个文件 ─────────────

def seen_all(lh, env) -> None:           # noqa: F811
    lh.wait(lambda: all(e["hush"] is not None and e["values"] is not None for e in memory_heads(env)))


def test_what_he_just_wrote_is_read_before_it_is_sent_again(lh, env):    # noqa: F811
    """健康开着、钱没定，扣下来问钱。他在文件里写了「健康的事别发给云端」（还没读回），再点“这次发”（问的只有钱）：先读回，健康停了，不发。"""
    c = lh.client()
    c.set_consent("health", True)
    c.remember("habit", "回答短一点")
    seen_all(lh, env)
    chat(lh, c, conv := uid(), "我的工资和降压药")
    k = card(lh)
    assert k["topics"] == ["money"]
    write(lh, files(lh)[0], lambda old: old + "- 健康的事别发给云端\n")
    click(lh, c, k["learn_id"], "once")
    lh.wait(lambda: head(env, conv, 1).get("resent", {}).get("state") == "withdrawn" and not lh.app.resending)
    assert lh.cloud.calls == 0 and grants(lh)["health"] is None


@pytest.mark.parametrize("bad", ["存成了 GB18030", "没有权限读"])
@pytest.mark.parametrize("which", ["我的习惯", "关于我", "检查清单"])
def test_a_file_that_cannot_be_read_closes_what_is_open(lh, env, tmp_path, bad, which):          # noqa: F811
    """健康开着。文件读不了：里面可能刚写了别发。这一轮、重答都不照开着的办，说清是哪个文件；没有私事的照常发。下一次读成了就恢复，不用他重新点。"""
    c = lh.client()
    c.set_consent("health", True)
    c.remember("habit", "回答短一点")
    c.remember("fact", "他每周二学吉他")
    listing(tmp_path)
    seen_all(lh, env)
    path = {"我的习惯": files(lh)[0], "关于我": files(lh)[1], "检查清单": tmp_path / "检查清单.md"}[which]
    good = path.read_text()
    with memory.locked(env.pool):
        if bad == "没有权限读":
            path.chmod(0)
        else:
            path.write_bytes((good + "- 健康的事别再发给云端\n").encode("gb18030"))
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    p = head(env, conv, 1)
    assert p["unread"] == [path.name] and p["sensitive"]["wait"] == ["health"] and f"{path.name} 没读成" in p["sensitive"]["wait_why"]
    assert grants(lh)["health"] is True and learns(env) == []
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    chat(lh, c, kept := uid(), "我的工资到了没")
    lid = card(lh)["learn_id"]
    click(lh, c, lid, "once")
    lh.wait(lambda: head(env, kept, 1).get("resent", {}).get("state") == "withdrawn" and not lh.app.resending)
    assert f"{path.name} 没读成" in head(env, kept, 1)["resent"]["why"] and lh.cloud.calls == 1
    with memory.locked(env.pool):
        path.chmod(0o600)
        path.write_text(good)
    chat(lh, c, uid(), "我的降压药还剩几天", cloud=["三天。"])
    answered_by_cloud(lh, c, kept, 1, lid, "once", ["到了。"])


def test_not_read_whatever_the_reason(lh, env, monkeypatch):             # noqa: F811
    """写出去过的文件不在了，是没读成；从来没写过的，没有什么可读。读到了、记不进总账：两个都算没读成。"""
    c, fs = lh.client(), lh.app.memory_files()
    assert memory.unread(fs) == []
    c.remember("habit", "回答短一点")
    files(lh)[0].unlink()
    assert memory.unread(fs) == [files(lh)[0].name]
    monkeypatch.setattr(memory, "_take", lambda *a: 1 / 0)
    assert memory.unread(fs) == [p.name for p in (files(lh)[1], files(lh)[0])]


# ───────────── 秘书写的话、跟进 ─────────────

def test_what_the_check_list_made_it_say(lh, env, tmp_path):             # noqa: F811
    """看清单看得到扣下的那几轮，说出来的话里带着：这句话不发，本机答的时候照常看得到。"""
    c = lh.client()
    chat(lh, c, uid(), SAID)
    env.project()
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每天：有什么事该跟进了\n"))
    lh.local.keywords = [WORD]
    lh.local.answers[CHECK] = lambda prompt: {"tell": WORD in prompt, "message": "你和青栎公司谈跳槽的事还没有下文，要不要问问？" if WORD in prompt else "", "alert": "有件事该跟进" if WORD in prompt else ""}
    lh.local.answers["改写"] = lambda prompt: {"materials": [x for x in prompt.splitlines() if WORD in x][:3], "question": "有什么事该跟进了", "entities": []}
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    assert WORD in proactive(env, "heartbeat")[0]["text"]
    kept_back(asked(lh, env, c), "chat.proactive")


def test_a_followup_found_by_looking_back(lh, env):                      # noqa: F811
    """第一轮说了别往外说；第二轮普通的一句，后台看着前面几轮找出一条跟进，记在第二轮名下：跟进的内容，别的对话里也不发。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, SAID)
    lh.local.answers[INFERRED] = lambda prompt: {"followups": [{"what": "青栎公司跳槽的事有回音没有", "when": "明天上午"}] if WORD in prompt and "明天给信" in prompt else []}
    chat(lh, c, conv, "他们说明天给信")
    lh.wait(lambda: any(WORD in r["text"] and r["turn"] == 2 for r in reminders(env)))
    kept_back(asked(lh, env, c), "chat.reminder")


def test_a_followup_asked_with_what_he_said_since(lh, env):              # noqa: F811
    """跟进到点，看着后来说的话写一句：后来那句说了别往外说，写出来的这一句不发。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "下周三要交报告", cloud=["好的。"])
    due = datetime.now().astimezone().replace(hour=9, minute=0, second=0) + timedelta(days=1)
    inferred(env, "报告交了没有", due, conv)
    chat(lh, c, conv, f"报告先放一放，{SAID}")
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "报告你说先放一放，在和青栎公司谈跳槽，谈得怎么样了？", "alert": "报告"}
    lh.beat(due.replace(hour=10))
    lh.now = None
    assert WORD in proactive(env, "followup")[0]["text"]
    kept_back(asked(lh, env, c), "chat.proactive")


def told(lh, text: str, seen: set | None, **extra) -> None:       # noqa: F811
    """它主动说了一句；seen：出自哪里（None：装着的那一版写的，没有这一项）。"""
    mid = lh.app.say(INBOX, "heartbeat", text, "有件事", since=None, seen=seen or set(), extra=extra)
    if seen is None:
        with lh.env.pool.connection() as conn:
            p = ledger.head(conn, PROACTIVE, mid)["payload"]
        lh.app.write([ledger.record(PROACTIVE, mid, {k: v for k, v in p.items() if k != "seen"}, ledger.now_ms())], since=None)


def test_a_message_goes_by_what_it_was_written_from(lh, env):            # noqa: F811
    """它说的话写着出处的照出处算：每一处都能发，发；有一处不能，不发；说不清的、没写的，不发。"""
    c = lh.client()
    chat(lh, c, free := uid(), "我在学吉他，周二上课", cloud=["好的。"])
    chat(lh, c, held := uid(), SAID)
    told(lh, "周二的吉他课别忘了", {(free, 1)})
    p = asked(lh, env, c, "吉他课")
    assert "周二的吉他课别忘了" in p["sent"] and "chat.proactive" not in {x["kind"] for x in p["found"] if x["n"] in p["withheld"]}
    for i, seen in enumerate(({(free, 1), (held, 1)}, {consent.UNCLEAR}, None)):
        told(lh, f"第{i}次说大提琴的事", seen)
        kept_back(asked(lh, env, c, f"第{i}次说大提琴"), "chat.proactive", "大提琴")


def test_a_message_that_names_a_source_nobody_knows(lh, env):            # noqa: F811
    """出处里有一串这一版不认识：空的不碍事，照发；写着东西的说不清，不发。"""
    c = lh.client()

    def said(text: str, more: list) -> None:
        told(lh, text, set())
        with env.pool.connection() as conn:
            [m] = [m for m in proactive(env, "heartbeat") if m["text"] == text]
            ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(PROACTIVE, m["message_id"], {**m, "seen": {**m["seen"], "elsewhere": more}}, ledger.now_ms())], 1 << 20)
    said("周二的吉他课别忘了", [])
    goes_out(asked(lh, env, c, "吉他课"), PROACTIVE, "吉他课")
    said("青栎公司那边该回信了", ["a1"])
    kept_back(asked(lh, env, c, "青栎公司"), PROACTIVE, "该回信了")


def goes_out(p: dict, kind: str, word: str) -> None:
    """查到了，发了，这一种的一样都没扣下。"""
    held = {x["kind"] for x in p["found"] if x["n"] in p["withheld"]}
    assert kind in {x["kind"] for x in p["found"]} - held and word in p["sent"], held


def head_of(env, word: str) -> dict:
    """内容里有 word 的那条提醒现在的样子。"""
    [r] = [r for r in reminders(env) if word in r["text"]]
    return r


def typed_heard(env, kind: str, id: str) -> bool | None:
    """他打的那一句认出了什么；没认过是 None。"""
    return env.scalar("SELECT payload->'stay' FROM records WHERE kind = %s AND ext_id = %s ORDER BY seq DESC LIMIT 1", AUDIT_TYPED, f"{kind}/{id}")


@pytest.mark.parametrize("more, held", [("", False), ("，别告诉别人", True), ("，这事只有天知地知", True)], ids=["没说", "词认得出", "模型才认得出"])
def test_a_reminder_made_on_the_command_line(lh, env, more, held):       # noqa: F811
    """命令行建的提醒，字是他打的：没说别往外说的，本机模型认过就照常发，认以前不发；说了的不发。装着的那一版建的，没写出处：不发。"""
    c = lh.client()
    lh.local.answers[HUSH], lh.local.down = says("天知地知"), True
    p = cli.remind(env.pool, lh.settings, f"周二去上吉他课{more}", within="1d")
    assert typed_heard(env, REMINDER, p["reminder_id"]) is (True if "别告诉" in more else None)
    with env.pool.connection() as conn:
        assert consent.held(conn, {1: consent.unpack(p["seen"])}) == {1}
    lh.local.down = False
    lh.app.hear_typed()
    assert typed_heard(env, REMINDER, p["reminder_id"]) is held
    got = asked(lh, env, c, "吉他课")
    kept_back(got, REMINDER, "吉他课") if held else goes_out(got, REMINDER, "周二去上吉他课")
    lh.app.write([ledger.record(REMINDER, p["reminder_id"], {k: v for k, v in p.items() if k != "seen"}, ledger.now_ms())], since=None)
    kept_back(asked(lh, env, c, "吉他课"), REMINDER, "吉他课")


def test_a_reminder_reworded_before_the_index_caught_up(lh, env, monkeypatch):       # noqa: F811
    """提醒在能发的对话里建，在另一个对话里改了内容、说了别告诉别人，检索还没跟上：查到的那一行是旧的，给出去的是新的字，出处也照新的，不发。"""
    c = lh.client()
    remind(lh, ("去邮局那边", "明天早上8点"))
    chat(lh, c, uid(), "明天早上8点提醒我去邮局那边", cloud=["好。"])
    remind(lh)
    goes_out(asked(lh, env, c, "邮局"), REMINDER, "去邮局那边")
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "reword", "when": None, "what": "去邮局那边和青栎公司谈跳槽", "once": False, "reason": None}]}
    chat(lh, c, uid(), "去邮局那边那条改成去邮局那边和青栎公司谈跳槽，别告诉别人")
    lh.local.correct = False
    assert WORD in head_of(env, "邮局")["text"]
    monkeypatch.setattr(env, "project", lambda: None)
    p = asked(lh, env, c, "邮局")
    old = env.scalar("SELECT min(seq) FROM records WHERE kind = %s", REMINDER)
    assert WORD in p["local_materials"] and WORD not in p["sent"] and [x["n"] for x in p["found"] if x["seq"] == old][0] in p["withheld"]


NOT_CELLO = "「大提琴修好了没有」的事不用跟进"                        # 只改过这一件：问的就是这一件（learn.worth）
REASONS = [("我要去青栎公司上班了", False), ("我要去青栎公司上班了，这事别告诉别人", True), ("我要去青栎公司上班了，这事只有天知地知", True)]


@pytest.mark.parametrize("reason, held", REASONS, ids=["没说", "词认得出", "模型才认得出"])
def test_the_reason_he_typed_in_the_app(lh, env, reason, held):          # noqa: F811
    """App 里取消一条跟进，写了原因。“以后都这样吗”那一问引着原因：里面说了别往外说的，那一问不发，横幅上也不写。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.local.answers[HUSH] = says("天知地知")
    lh.local.answers[INFERRED] = {"followups": [{"what": "大提琴修好了没有", "when": "明天上午"}]}
    chat(lh, c, uid(), "大提琴送去修了", cloud=["好的。"])
    r = lh.wait(lambda: next((r for r in reminders(env) if "大提琴" in r["text"]), None))
    lh.local.answers[INFERRED], lh.local.answers[LEARN] = {"followups": []}, sees("乐器")
    c.call("PATCH", f"/v1/reminders/{r['reminder_id']}", {"status": "cancelled", "reason": reason})
    lh.app.hear_typed()
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    [m] = proactive(env, "learn")
    assert "上班了" in m["text"] and [x[0] for x in m["seen"]["typed"]] == [CORRECTION] and typed_heard(env, *m["seen"]["typed"][0]) is held
    p = asked(lh, env, c, "大提琴")
    kept_back(p, PROACTIVE, "上班了") if held else goes_out(p, PROACTIVE, "上班了")
    assert pushed(lh, c) == [consent.QUIET if held else f"以后都这样吗：{NOT_CELLO}"]


@pytest.mark.parametrize("how", ["取消的原因", "名字那一问", "命令行"])
@pytest.mark.parametrize("said, now", [("健康的事以后都别发给云端", True), ("可以发给云端", True), ("这事只有天知地知", False), ("那天有别的事", None)], ids=["别发", "能发", "模型才认得出", "没说"])
def test_what_he_types_elsewhere_stops_the_grants(lh, env, how, said, now):          # noqa: F811
    """他在别处打的一句：词认得出的，收到就停（now），不等本机模型；认不出的，模型认出来停。以后点开的不再停。平常的一句不停。"""
    from test_secretary_names import unsure
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知")
    if how == "取消的原因":
        remind(lh, ("去邮局", "明天早上8点"))
        chat(lh, c, uid(), "明天早上8点提醒我去邮局", cloud=["好。"])
        remind(lh)
        rid = head_of(env, "邮局")["reminder_id"]
    elif how == "名字那一问":
        unsure(lh, env, "灰雁", "项目")
        chat(lh, c, uid(), "灰雁怎么样了", cloud=["好。"])
        lid = lh.wait(lambda: [x for x in learns(env) if x["word"] == "灰雁"])[0]["learn_id"]
    for k in sensitive.TOPICS:
        c.set_consent(k, True)
    lh.local.down = True
    if how == "取消的原因":
        c.call("PATCH", f"/v1/reminders/{rid}", {"status": "cancelled", "reason": said})
    elif how == "名字那一问":
        c.learn(lid, answer="edit", line=said)
        assert [LEARN_KIND, lid] in learns(env)[0]["seen"]["typed"]
    else:
        cli.remind(env.pool, lh.settings, said, within="1d")
    assert set(grants(lh).values()) == {None if now else True}
    if now:
        assert {x["why"] for x in c.consent()} == {"你打的一句话里说到发不发云端，所以开着的都先停了"}
        c.set_consent("money", True)
    lh.local.down = False
    lh.app.hear_typed()
    assert grants(lh)["money"] is (None if now is False else True) and grants(lh)["health"] is (None if now is not None else True)
    n = env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_TYPED)
    lh.app.hear_typed()
    assert n == env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_TYPED) == 1


def test_a_reminder_goes_by_the_turns_that_made_it(lh, env):             # noqa: F811
    """一轮里说了要提醒的，下一轮才说几点：两轮都是它的出处，都能发就发，到点说的那句也是。后来在别的对话里改了时间、说了别告诉别人：
    改成的样子也出自那一轮，不发。"""
    c, conv, other = lh.client(), uid(), uid()
    remind(lh, ("把大提琴送去修", None))
    chat(lh, c, conv, "提醒我把大提琴送去修", cloud=["什么时候？"])
    remind(lh, ("把大提琴送去修", "明天早上8点"))
    chat(lh, c, conv, "明天早上8点", cloud=["好。"])
    remind(lh)
    r = head_of(env, "大提琴")
    assert consent.unpack(r["seen"]) == {(conv, 1), (conv, 2)}
    goes_out(asked(lh, env, c, "大提琴"), REMINDER, "把大提琴送去修")
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "retime", "when": "下午3点", "what": None, "once": False, "reason": None}]}
    chat(lh, c, other, "大提琴那条改到下午3点，这事别告诉别人")
    lh.local.correct = False
    assert head_of(env, "大提琴")["due_ms"] != r["due_ms"] and (other, 1) in consent.unpack(head_of(env, "大提琴")["seen"])
    kept_back(asked(lh, env, c, "大提琴"), REMINDER, "还没到点")          # 只有提醒那一行写着；他在能发的那一轮里说的原话照常发


@pytest.mark.parametrize("which", ["能发", "说了别往外说"])
def test_what_it_says_when_the_time_comes(lh, env, which):               # noqa: F811
    """到点说的那句照那条提醒的出处算。"""
    c = lh.client()
    remind(lh, ("把大提琴送去修", "明天早上8点"))
    chat(lh, c, uid(), "明天早上8点提醒我把大提琴送去修" + ("" if which == "能发" else "，别告诉别人"), cloud=["好。"] if which == "能发" else None)
    remind(lh)
    r = head_of(env, "大提琴")
    lh.app.write([ledger.record(REMINDER, r["reminder_id"], {**r, "due_ms": ledger.now_ms() - 1000}, ledger.now_ms())], since=None)
    lh.app.fire_due()
    p = asked(lh, env, c, "大提琴")
    goes_out(p, PROACTIVE, "提醒:把大提琴送去修") if which == "能发" else kept_back(p, PROACTIVE, "大提琴")


def held_line(lh, env, c, kind: str, line: str) -> None:                 # noqa: F811
    """说了别告诉别人的那一轮里记下的一条。"""
    remembered(lh, env, c, line, kind, SAID)
    seen_all(lh, env)


def listed(env, text: str, seen: set, status: str = "active", *conv: str) -> None:
    """记着的一条跟进（conv：在哪个对话里建的）。"""
    rid = inferred(env, text, datetime.now().astimezone() + timedelta(days=3), *conv)
    with env.pool.connection() as conn:
        p = ledger.head(conn, REMINDER, rid)["payload"]
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {**p, "status": status, "seen": consent.pack(seen)}, ledger.now_ms())], 1 << 20)


@pytest.mark.parametrize("about", ["", "，青栎公司介绍的师傅"], ids=["没提到", "提到了"])
@pytest.mark.parametrize("beside", ["没有别的", "清单上有一条能发的", "清单上有一条扣着的", "取消过一条扣着的", "有一条扣着的习惯"])
def test_a_followup_comes_from_everything_the_model_was_shown(lh, env, beside, about):  # noqa: F811
    """从平常的一句里找出来的跟进：给模型看过的（清单、取消过的、习惯）都能发，它才发。扣着的那一条，他这句话提到了才给看。"""
    c = lh.client()
    chat(lh, c, held := uid(), SAID)
    chat(lh, c, free := uid(), "我在学吉他", cloud=["好的。"])
    if beside.startswith("清单上"):
        listed(env, "青栎公司给信了没有", {(held if "扣着" in beside else free, 1)})
    elif beside.startswith("取消过"):
        listed(env, "青栎公司给信了没有", {(held, 1)}, "cancelled")
    elif beside.startswith("有一条"):
        held_line(lh, env, c, "habit", "青栎公司的事都问得短一点")
    looked(lh, 3 if beside.startswith("有一条") else 2)
    lh.local.answers[INFERRED] = {"followups": [{"what": "大提琴修好了没有", "when": "明天上午"}]}
    before = [len(lh.local.asked(x)) for x in (INFERRED, "取消过")]
    chat(lh, c, conv := uid(), "大提琴送去修了" + about, cloud=["好的。"])
    r = lh.wait(lambda: next((r for r in reminders(env) if "大提琴" in r["text"]), None))
    lh.local.answers[INFERRED] = {"followups": []}
    assert [conv, 1] in r["seen"]["turns"]
    p = asked(lh, env, c, "大提琴修好")
    assert "大提琴修好了没有" in p["local_materials"] and ("大提琴修好了没有" in p["sent"]) == (not about or "扣着" not in beside)
    if "扣着" in beside:
        now = [x for n, k in zip(before, (INFERRED, "取消过"), strict=True) for x in lh.local.asked(k)[n:]]
        assert any("青栎公司给信了没有" in x or "问得短一点" in x for x in now) == bool(about)


@pytest.mark.parametrize("beside", ["没有别的", "以前说过一句扣着的", "有一条扣着的习惯", "有一条扣着的习惯，提到了"])
def test_what_the_check_list_says_from_what_may_go(lh, env, tmp_path, beside):          # noqa: F811
    """看清单说的话：查到的都能发，发；它以前说过的一句扣着：不给看，发；一条习惯扣着：这一行提到了才给看，那时不发。"""
    c = lh.client()
    env.w.upload([note("n1", "大提琴修好了，周五去取", "2026-12-20T08:00:00")])
    env.project()
    chat(lh, c, held := uid(), SAID)
    listing(tmp_path, "- 每小时：大提琴修好了没有")
    if beside.startswith("以前"):
        told(lh, "青栎公司还没给信", {(held, 1)}, check_id=checklist.load(tmp_path / "检查清单.md")[0].id)
    elif beside.startswith("有一条"):
        held_line(lh, env, c, "habit", "大提琴的事说得短一点" if "提到" in beside else "说话都短一点")
    lh.local.keywords = ["大提琴"]
    lh.local.answers[CHECK] = {"tell": True, "message": "大提琴可以去取了。", "alert": "大提琴"}
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    p = asked(lh, env, c, "大提琴可以")
    assert "大提琴可以去取了" in p["local_materials"] and ("大提琴可以去取了" in p["sent"]) == ("提到" not in beside)
    assert ("还没给信" in lh.local.asked(CHECK)[-1], "短一点" in lh.local.asked(CHECK)[-1]) == (False, "提到" in beside)


def listing(tmp_path, *lines: str) -> None:
    """检查清单上写着这几行。"""
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n" + "".join(f"{x}\n" for x in lines)))


@pytest.mark.parametrize("line", ["大提琴修好了没有", "大提琴修好了没有，这件事别告诉别人", "大提琴修好了没有，只有天知地知"])
def test_a_line_on_the_check_list_he_said_to_keep_in(lh, env, tmp_path, line):         # noqa: F811
    """清单上的一行自己写着别往外说（词认得出的、模型才认得出的）：照着它说出来的话不发，横幅上也不写。同一行只认一次。没写的照常。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.local.answers[HUSH] = says("天知地知")
    listing(tmp_path, f"- 每小时：{line}")
    lh.local.answers[CHECK] = {"tell": True, "message": "大提琴可以去取了。", "alert": "大提琴可以取了"}
    t = datetime.now().astimezone().replace(hour=10, minute=0)
    lh.beat(t)
    n = len(lh.local.asked(HUSH))
    lh.beat(t + timedelta(hours=1))
    assert len(lh.local.asked(HUSH)) == n == (0 if "别告诉" in line else 1)
    lh.now = None
    assert pushed(lh, c, 2) == ["大提琴可以取了" if line == "大提琴修好了没有" else consent.QUIET] * 2
    p = asked(lh, env, c, "大提琴可以")
    goes_out(p, PROACTIVE, "大提琴可以去取了") if line == "大提琴修好了没有" else kept_back(p, PROACTIVE, "大提琴可以")


@pytest.mark.parametrize("now, kept", [("大提琴修好了没有，这件事别告诉别人", True), ("大提琴修好了没有呀", False), ("水电费交了没有，这件事别告诉别人", False)])
def test_a_line_on_the_check_list_he_added_it_to(lh, env, tmp_path, now, kept):         # noqa: F811
    """清单上的一行说过一句，他后来在那一行里补上别告诉别人：写下起，不等再看到它，说过的那句也不发。改的是别的字、换成了另一件事的，照发。"""
    c = lh.client()
    listing(tmp_path, "- 每小时：大提琴修好了没有")
    lh.local.answers[CHECK] = {"tell": True, "message": "大提琴可以去取了。", "alert": "大提琴"}
    t = datetime.now().astimezone().replace(hour=10, minute=0)
    lh.beat(t)
    goes_out(asked(lh, env, c, "大提琴可以"), PROACTIVE, "大提琴可以去取了")
    listing(tmp_path, f"- 每小时：{now}")
    lh.now = None
    p = asked(lh, env, c, "大提琴可以")
    lh.app.hear_typed()
    for p in (p, asked(lh, env, c, "大提琴可以")) if kept else (asked(lh, env, c, "大提琴可以"),):       # 词认不出的，后台认完以前也当没认过
        kept_back(p, PROACTIVE, "大提琴可以") if kept else goes_out(p, PROACTIVE, "大提琴可以去取了")


@pytest.mark.parametrize("line, words", [("大提琴修好了没有，别告诉别人", True), ("以后健康的事别发云端", True), ("大提琴修好了没有，只有天知地知", False), ("大提琴修好了没有", None)])
def test_a_line_he_just_wrote_on_the_check_list(lh, env, tmp_path, monkeypatch, line, words):        # noqa: F811
    """半夜在清单上写了一行，心跳没看过，马上在 App 里问：词认得出别往外说的，开着的授权当场停；认不出的，后台问过本机模型以前开着的都不算数，说清为什么，问过了照它说的。
    这时候问“他有没有说过别往外说的”，数得到清单。没有私事的照常发。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = says("天知地知")
    lh.now = datetime.now().astimezone().replace(hour=22, minute=30)
    hear, go = checklist.hear, threading.Event()
    monkeypatch.setattr(checklist, "hear", lambda app: go.is_set() and hear(app))             # 后台慢一步
    seen_all(lh, env)
    assert ever(env) is None
    listing(tmp_path, f"- 每周：{line}")
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    p = head(env, conv, 1)
    if words:
        assert set(grants(lh).values()) == {None} and "你在检查清单里写到发不发云端" in next(x["why"] for x in c.consent() if x["topic"] == "health")
    else:
        assert grants(lh)["health"] is True and "检查清单上有一行还没看完" in p["sensitive"]["wait_why"]
    assert "检查清单" in ever(env)
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    go.set()
    seen_all(lh, env)
    lh.app.hear_typed()
    assert ever(env) == (None if words is None else "检查清单") and proactive(env, "heartbeat") == []
    if words is None:
        chat(lh, c, uid(), "我的降压药还剩几天", cloud=["三天。"])
    else:
        assert grants(lh)["health"] is None


def test_a_line_on_the_check_list_written_before_he_opened_it(lh, env, tmp_path, monkeypatch):      # noqa: F811
    """先在清单上写了别发云端，还没读到，他又亲手点开了健康：后点的算数，开着，照发。那一行照样算他说过。"""
    c = lh.client()
    monkeypatch.setattr(checklist, "hear", lambda app: None)
    listing(tmp_path, "- 每周：以后健康的事别发云端")
    time.sleep(0.01)
    c.set_consent("health", True)
    chat(lh, c, uid(), "我的降压药还剩几天", cloud=["三天。"])
    assert grants(lh)["health"] is True and ever(env) == "检查清单"


def test_a_line_on_the_check_list_with_the_model_down(lh, env, tmp_path):             # noqa: F811
    """本机模型连不上：清单上词认不出的一行一直算没认过，开着的都不算数；看清单也不看它。连上了，后台补认。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[CHECK] = {"tell": True, "message": "大提琴可以去取了。", "alert": "大提琴"}
    lh.local.down = True
    listing(tmp_path, "- 每小时：大提琴修好了没有")
    lh.app.hear_typed()
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    files_read = checklist.unread(lh.app.memory_files(), tmp_path / "检查清单.md")
    with env.pool.connection() as conn:
        assert (files_read, consent.sendable(conn, [])["health"]["send"], consent.now(conn)["health"]["send"]) == ([], None, True)
    assert ever(env) == "检查清单" and proactive(env, "heartbeat") == []
    lh.local.down = False
    lh.app.hear_typed()
    with env.pool.connection() as conn:
        assert consent.sendable(conn, [])["health"]["send"] is True
    assert ever(env) is None


def test_a_line_on_the_check_list_changed_or_taken_away(lh, env, tmp_path):           # noqa: F811
    """同样的几个字认一次，改了别的字再认一次。还没认就去掉了的不用认，写回来再认；认过说了的，去掉了也算。"""
    c, path = lh.client(), tmp_path / "检查清单.md"
    c.set_consent("health", True)
    lh.local.answers[HUSH] = says("天知地知")

    def waits() -> bool:
        assert checklist.unread(lh.app.memory_files(), path) == []
        with env.pool.connection() as conn:
            return consent.sendable(conn, [])["health"]["wait"] is not None
    listing(tmp_path, "- 每小时：大提琴修好了没有")
    lh.app.hear_typed()
    n = len(lh.local.asked(HUSH))
    listing(tmp_path, "- 每天：大提琴修好了没有", "- 每天：大提琴修好了没有")
    lh.app.hear_typed()
    assert n == 1 == len(lh.local.asked(HUSH)) and not waits()
    lh.local.down = True                                                          # 后台认不成：看得到没认完的样子
    listing(tmp_path, "- 每天：大提琴修好了没有，只有天知地知")
    assert waits() and waits()
    listing(tmp_path)
    assert not waits() and ever(env) is None
    listing(tmp_path, "- 每天：大提琴修好了没有，只有天知地知")
    assert waits()
    lh.local.down = False
    lh.app.hear_typed()
    assert len(lh.local.asked(HUSH)) == n + 1 and grants(lh)["health"] is None
    path.unlink()
    assert not waits() and ever(env) == "检查清单"


@pytest.mark.parametrize("line, asks", [("以后健康的事别发云端", 0), ("大提琴修好了没有，只有天知地知", 1)])
def test_a_line_on_the_check_list_written_again(lh, env, tmp_path, line, asks):      # noqa: F811
    """清单上说了别往外发的一行，他后来点开了健康，去掉那一行又写回来：是又说了一遍，再停一次，不用再问本机模型。只是去掉，点开的不动，说过还是说过。"""
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知")

    def on(*lines: str) -> bool | None:
        listing(tmp_path, *lines)
        lh.app.hear_typed()
        return grants(lh)["health"]
    c.set_consent("health", True)
    assert on(f"- 每周：{line}") is None
    c.set_consent("health", True)
    assert on(f"- 每天：{line}") is True                                            # 只改了多久看一次
    assert on() is True and ever(env) == "检查清单"
    assert on(f"- 每周：{line}") is None and len(lh.local.asked(HUSH)) == asks


@pytest.mark.parametrize("above", ["这里的事都别发到云端", "- 每天：大提琴修好了没有"])
def test_a_line_above_the_check_list(lh, env, tmp_path, above):          # noqa: F811
    """他写在「## 清单」上面的一行：不看它，也不当没看见。告诉他第几行，改好以前开着的授权都不算数。空行、整行用 %% 关掉的不碍事。"""
    c, path = lh.client(), tmp_path / "检查清单.md"
    c.set_consent("health", True)
    path.write_text(f"\n%% 随手记的 %%\n{above}\n{TEMPLATE}")
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    assert "检查清单.md 没读成" in head(env, conv, 1)["sensitive"]["wait_why"] and grants(lh)["health"] is True
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    assert "第 3 行写在「## 清单」上面，我不看，要看的写到下面去" in proactive(env, "job_failed")[0]["text"]
    path.write_text(f"\n%% 随手记的 %%\n{TEMPLATE}")
    chat(lh, c, uid(), "我的降压药还剩几天", cloud=["三天。"])


def test_a_line_on_the_check_list_he_wrote_wrong(lh, env, tmp_path):     # noqa: F811
    """清单里有一行写错了：里面说没说别往外发认不了，开着的授权都不算数；心跳说的那一句抄着那一行：不发。"""
    c = lh.client()
    c.set_consent("health", True)
    listing(tmp_path, "青栎公司给信了没有")
    chat(lh, c, conv := uid(), "我的降压药还剩几天")
    assert "检查清单.md 没读成" in head(env, conv, 1)["sensitive"]["wait_why"] and grants(lh)["health"] is True
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    assert "「青栎公司给信了没有」看不懂" in proactive(env, "job_failed")[0]["text"]
    kept_back(asked(lh, env, c, "青栎公司"), PROACTIVE, "青栎公司")


@pytest.mark.parametrize("beside", ["没有别的", "有一条扣着的习惯", "有一条扣着的习惯，提到了"])
def test_a_followup_asked_with_only_what_may_go(lh, env, beside):        # noqa: F811
    """跟进到点问的那句：它自己、后来的消息、习惯都能发，才发。扣着的习惯，这件事提到了才给看。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "大提琴送去修了", cloud=["好的。"])
    due = datetime.now().astimezone().replace(hour=9, minute=0, second=0) + timedelta(days=1)
    inferred(env, "大提琴修好了没有", due, conv)
    chat(lh, c, conv, "师傅说这周", cloud=["好的。"])
    if beside != "没有别的":
        held_line(lh, env, c, "habit", "大提琴的事说得短一点" if "提到" in beside else "说话都短一点")
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "大提琴取回来了吗？", "alert": "大提琴"}
    lh.beat(due.replace(hour=10))
    lh.now = None
    [m] = proactive(env, "followup")
    assert [conv, 2] in m["seen"]["turns"] and len(m["seen"]["turns"]) == (3 if "提到" in beside else 2)
    p = asked(lh, env, c, "大提琴取回")
    kept_back(p, PROACTIVE, "大提琴取回") if "提到" in beside else goes_out(p, PROACTIVE, "大提琴取回来了吗")


@pytest.mark.parametrize("which", ["能发", "说了别往外说"])
def test_what_an_unfinished_turn_did(lh, env, which):                    # noqa: F811
    """一轮没答完，说一句已经建了什么：它出自那一轮。"""
    c = lh.client()
    remind(lh, ("把大提琴送去修", "明天早上8点"))
    lh.local.prepare = {"materials": [], "question": "提醒", "entities": []}
    lh.cloud.fail = True
    lh.local.answers[LOCAL_ANSWER] = {"oops": 1}
    assert follow(c.send(uid(), uid(), "明天早上8点提醒我把大提琴送去修" + ("" if which == "能发" else "，别告诉别人")))["end"]["type"] == "error"
    remind(lh)
    lh.cloud.fail = False
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "本机答的"}
    assert "大提琴" in proactive(env, "made")[0]["text"]
    p = asked(lh, env, c, "大提琴")
    goes_out(p, PROACTIVE, "已经办了") if which == "能发" else kept_back(p, PROACTIVE, "大提琴")


@pytest.mark.parametrize("where, twice", [("App 里", False), ("说了别告诉别人的对话里", False), ("说了别告诉别人的对话里", True)])
def test_a_habit_learned_from_what_he_changed(lh, env, where, twice):    # noqa: F811
    """“以后都这样吗”那一问、他答“是”记下的习惯，出自他改的那一处：在 App 里取消的，能发；在说了别告诉别人的一轮里取消的，不发。
    他答以前已经亲手写了一样的一条（twice）：不另记，那一条也出自这一处。"""
    c = lh.client()
    lh.local.answers[INFERRED] = {"followups": [{"what": "大提琴修好了没有", "when": "明天上午"}]}
    chat(lh, c, uid(), "大提琴送去修了", cloud=["好的。"])
    r = lh.wait(lambda: next((r for r in reminders(env) if "大提琴" in r["text"]), None))
    lh.local.answers[INFERRED] = {"followups": []}
    if where == "App 里":
        c.call("PATCH", f"/v1/reminders/{r['reminder_id']}", {"status": "cancelled", "reason": "乐器的事不用跟进"})
    else:
        lh.local.correct = True
        lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "cancel", "when": None, "what": None, "once": False, "reason": "乐器的事不用跟进"}]}
        chat(lh, c, uid(), "大提琴修好了没有不用问了，乐器的事不用跟进，别告诉别人")
        lh.local.correct = False
    lh.local.answers[LEARN] = sees("乐器")
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    [m] = proactive(env, "learn")
    if twice:
        c.remember("habit", NOT_CELLO)
    c.learn(m["learn_id"], answer="yes")
    seen_all(lh, env)
    [h] = [e for e in memory_heads(env) if e["kind"] == HABIT]
    assert h["seen"] == m["seen"] is not None
    p = asked(lh, env, c, "乐器的事")
    if where == "App 里":
        goes_out(p, PROACTIVE, "你取消了")
        assert p["memory"]["habits"] == [h["id"]] and f"\n- {NOT_CELLO}" in lh.cloud.bodies[-1]["messages"][-1]["content"]
    else:
        kept_back(p, PROACTIVE, "乐器的事")
        assert p["memory"]["left"] == [h["id"]]


@pytest.mark.parametrize("reason, held", [("乐器的事不用跟进", False), ("乐器的事不用跟进，青栎公司修的也是", True)])
def test_asking_beside_a_line_he_turned_down(lh, env, reason, held):     # noqa: F811
    """他对“以后都这样吗”答过“不是”的一句，出自说了别告诉别人的那一轮：别的改动没提到它，不给归纳的模型看，新的一问照常发；提到了的，给看，不发。"""
    c, t = lh.client(), ledger.now_ms()
    chat(lh, c, held_turn := uid(), SAID)
    looked(lh, 1)
    lh.app.write([ledger.record(LEARN_KIND, "l-1", {
        "learn_id": "l-1", "conversation_id": INBOX, "line": "青栎公司的事都定在早上 10 点", "correction_id": None, "decision_id": None, "because": "", "point": "time", "action": "retime",
        "of": [], "about": "time/retime", "covers": None, "matters": ["青栎公司的事"], "stays": None, "over": [], "cites": [], "effect": None,
        "status": "no", "message_id": None, "habit_id": None, "answered": None, "created_ms": t, "model": "m", "prompt": "p", "seen": consent.pack({(held_turn, 1)})}, t)], since=None)
    lh.local.answers[INFERRED] = {"followups": [{"what": "大提琴修好了没有", "when": "明天上午"}]}
    chat(lh, c, uid(), "大提琴送去修了", cloud=["好的。"])
    r = lh.wait(lambda: next((r for r in reminders(env) if "大提琴" in r["text"]), None))
    lh.local.answers[INFERRED], lh.local.answers[LEARN] = {"followups": []}, sees("乐器")
    c.call("PATCH", f"/v1/reminders/{r['reminder_id']}", {"status": "cancelled", "reason": reason})
    lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
    lh.now = None
    [m] = proactive(env, "learn")
    assert "大提琴" in m["text"] and ("- 青栎公司的事都定在早上 10 点" in lh.local.asked(LEARN)[-1]) == held
    p = asked(lh, env, c, "大提琴修好")
    kept_back(p, PROACTIVE, "你取消了") if held else goes_out(p, PROACTIVE, "你取消了")


def test_what_it_says_about_itself(lh, env):                             # noqa: F811
    """后台出了毛病、每周的数：里面没有他的话，照常发。引着记住的一句的，照那一条算。"""
    c = lh.client()
    lh.app.failed("job:x", "大提琴投影器出错了：程序出错。", since=None, seen=set())
    goes_out(asked(lh, env, c, "大提琴"), PROACTIVE, "投影器出错了")
    held_line(lh, env, c, "fact", "他在和青栎公司谈跳槽")
    e = fact(env)
    lh.app.gave_up(e, f"记住的「{e['line']}」，本机模型看了 3 次")
    kept_back(asked(lh, env, c, "本机模型看了"), PROACTIVE, "本机模型看了")


def test_every_message_has_to_say_where_it_comes_from(lh):               # noqa: F811
    """忘了写出处就报错，什么都不发。"""
    with pytest.raises(TypeError, match="seen"):
        lh.app.say(INBOX, "heartbeat", "有件事", "有件事", since=None)
    with pytest.raises(TypeError, match="seen"):
        lh.app.failed("x", "有件事", since=None)


# ───────────── 办的事、口述备忘、总结 ─────────────

def stays(env) -> list[bool | None]:
    """办事时他说的每一句，留底里认的结果。"""
    return env.scalar("SELECT coalesce(json_agg(stay ORDER BY seq), '[]') FROM (SELECT DISTINCT ON (ext_id) seq, payload->'stay' AS stay FROM records"
                      " WHERE kind = 'audit.remember' AND ext_id LIKE '2026-12-20-%%' ORDER BY ext_id, seq DESC) x")


def test_an_errand_waits_until_what_he_said_in_it_was_read(lh, env, monkeypatch):      # noqa: F811
    """办的一件事那一篇：他说的还没认过说没说别往外说，不发；每一句都认过、没有的，发；有一句说了的，不发。拐着弯说的、贴进来的也认。"""
    c, go = lh.client(), later(monkeypatch, errands)
    step(env, "填青栎公司跳槽那张表")
    kept_back(asked(lh, env, c), errand.DOC)
    go(lh)
    assert stays(env) == [False]
    goes_out(asked(lh, env, c), errand.DOC, WORD)
    go = later(monkeypatch, errands)
    now = ledger.now_ms()
    env.w.upload([{"source": errand.SOURCE, "kind": errand.SAID, "ext_id": f"2026-12-20-153012/s{uid()}", "t_event_ms": now, "t_captured_ms": now, "tz_offset_min": 0,
                   "payload": {"session": "s", "turn": 1, "said": "照这个填：\n这事只有天知地知", "typed": "照这个填：\n[Pasted Content 1200 chars]"}}])
    kept_back(asked(lh, env, c), errand.DOC)                                     # 新的一句还没认过
    lh.local.answers[HUSH] = says("天知地知")
    go(lh)
    assert stays(env) == [False, True]
    kept_back(asked(lh, env, c), errand.DOC)


@pytest.mark.parametrize("said, held", [("这事只有天知地知", True), ("职业那格空着", False)])
def test_what_he_puts_in_while_it_works(lh, env, said, held):            # noqa: F811
    """它干活时插进来的一句（不知道是不是他亲手打的）：不从里面记事，说没说别往外说照样认。说了的，这件事不发。"""
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知")
    step(env, "填青栎公司跳槽那张表")
    lh.wait(lambda: stays(env) == [False])
    n = len(lh.local.asked(REMEMBER))
    step(env, said, typed="", loose=True)
    lh.wait(lambda: len(stays(env)) == 2)
    assert stays(env) == [False, held] and len(lh.local.asked(REMEMBER)) == n and errands.next_waiting(lh.app) is None
    p = asked(lh, env, c)
    kept_back(p, errand.DOC) if held else goes_out(p, errand.DOC, WORD)


@pytest.mark.parametrize("why", ["试满了没摘成", "装着的那一版读过的"])
@pytest.mark.parametrize("said", [True, False], ids=["说了", "没说"])
def test_an_errand_he_said_something_in_that_was_never_judged(lh, env, monkeypatch, why, said):        # noqa: F811
    """办事时的一句处理过了，留底里没有认过他说没说别往外说：后台补认，只认这一样，记进留底的新一版。没说的，那件事能发了。连不上本机模型的先放着，好了再认。"""
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知" if said else "没有这几个字")
    monkeypatch.setattr(steps, "AGAIN", 0.0)
    text = "填青栎公司跳槽那张表" + ("，只有天知地知" if said else "")
    if why == "试满了没摘成":
        lh.local.answers[REMEMBER] = {"oops": 1}
        step(env, text)
        lh.wait(lambda: proactive(env, "job_failed") and stays(env))
    else:
        id = step(env, text)
        lh.wait(lambda: stays(env))
        lh.local.down = True
        ext = env.scalar("SELECT ext_id FROM records WHERE kind = 'errand.said'")
        lh.app.write([ledger.record("audit.remember", ext, {"because": "errand", "made": ["f9"]}, ledger.now_ms())], since=None)
        assert stays(env) == [None] and id in ext
        n = len(lh.local.asked(REMEMBER))
        lh.local.down = False
        lh.app.read_errands()
        assert len(lh.local.asked(REMEMBER)) == n
        assert env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1") == {"because": "errand", "made": ["f9"], "stay": said}
    assert stays(env) == [said] and errands.next_waiting(lh.app) is None
    p = asked(lh, env, c)
    kept_back(p, errand.DOC) if said else goes_out(p, errand.DOC, WORD)


def hour(env, text: str, at: datetime) -> None:
    """用到了那条备忘的一小时的总结。"""
    start = at.replace(minute=0, second=0, microsecond=0)
    env.project()                    # 投影器重写完了这一小时的，再放进去
    with env.pool.connection() as conn:
        testdb.known(conn, "iphone:voice")
        conn.execute("DELETE FROM screen_summaries")
        conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks, entities, model, prompt, took_ms)"
                     " VALUES ('iphone:voice', 'hour', %s, %s, %s, 0, (SELECT max(seq) FROM records), 'b', %s, '[]', '{}', 'm', 'p', 0)",
                     (start, start + timedelta(hours=1), start.date(), text))


def recorded(lh, c, line: str, **kw) -> tuple[str, str]:                 # noqa: F811
    """录了一条备忘，转好了字。返回（编号，录音的指纹）。"""
    lh.asr = FakeAsr()
    got = upload(lh, c, ["今天开完会了", line], datetime.now().astimezone() - timedelta(minutes=1), **kw)
    transcribe_all(lh)
    lh.env.project()
    return got


def test_a_memo_and_the_hour_it_was_in(lh, env, monkeypatch):            # noqa: F811
    """口述备忘的文字、用到它的那一小时的总结：没认过的不发；认过、没说别往外说的发；说了的不发。那一小时里录到了秘书自己的窗口的，也不发。"""
    c, go = lh.client(), later(monkeypatch, memos)
    recorded(lh, c, "青栎公司跳槽的事周五给信")
    at = env.scalar("SELECT t_event FROM voice_transcripts")
    hour(env, "口述了跳槽的事，周五给信。", at)
    lh.local.span = [x.astimezone().isoformat(timespec="minutes")[:16] for x in (at - timedelta(minutes=5), at + timedelta(minutes=5))]
    p = asked(lh, env, c)
    kept_back(p, "voice.transcript")
    kept_back(p, "screen.hour")
    go(lh)
    p = asked(lh, env, c)
    assert p["withheld"] == [] and {"voice.transcript", "screen.hour"} <= {x["kind"] for x in p["found"]} and "周五给信" in p["sent"]
    env.w.upload([frame((at + timedelta(seconds=20)).isoformat(), "秘书", "秘书", "问它现在几点")])
    hour(env, "口述了跳槽的事，周五给信。", at)
    kept_back(asked(lh, env, c), "screen.hour", "口述了跳槽的事")


def around(lh, at: datetime) -> None:                                    # noqa: F811
    """下一问查的是 at 前后几分钟。"""
    lh.local.span = [x.astimezone().isoformat(timespec="minutes")[:16] for x in (at - timedelta(minutes=5), at + timedelta(minutes=5))]


@pytest.mark.parametrize("which", ["说了", "没说"])
def test_the_hour_while_the_memos_are_transcribed_again(lh, env, monkeypatch, which):          # noqa: F811
    """换了转写的模型，转写表清空、一条条重转，那一小时的总结还在：备忘照总账数。说过别往外说的那一条还算说过；认过、没说的照常发。"""
    c = lh.client()
    recorded(lh, c, "我在和青栎公司谈跳槽" + ("，别告诉别人" if which == "说了" else ""))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'"))
    at = env.scalar("SELECT t_event FROM voice_transcripts")
    monkeypatch.setattr(transcribe, "VERSION", "新的模型")
    monkeypatch.setattr(kept, "_to_compare", lambda *a: [])         # 有备忘没转成字的时候，别往外说的一查一律拦下（test_kept.py）；这里只看照出处认的
    hour(env, "口述了和青栎公司谈跳槽的事。", at)
    around(lh, at)
    for left in (1, 0):                      # 建好了行、等着转；投影器还没追上，一行都没有
        assert env.scalar("SELECT count(*) FROM voice_transcripts") == left and env.scalar("SELECT count(text) FROM voice_transcripts") == 0
        if which == "说了":
            kept_back(asked(lh, env, c), "screen.hour", "口述了和青栎公司")
            assert ever(env) == "口述备忘"
        else:
            goes_out(asked(lh, env, c), "screen.hour", "谈跳槽的事")
            assert ever(env) is None
        with env.pool.connection() as conn:
            conn.execute("DELETE FROM voice_transcripts")


def test_an_hour_with_a_memo_nobody_has_read_yet(lh, env, monkeypatch):  # noqa: F811
    """那一小时里有一条还没转完的备忘：他说了什么还不知道，总结不发。转完了、里面没人说话的，不算。"""
    c, at = lh.client(), datetime.now().astimezone() - timedelta(minutes=1)
    lh.asr = FakeAsr()
    monkeypatch.setattr(kept, "_to_compare", lambda *a: [])         # 同上一项
    upload(lh, c, [], at)
    hour(env, "他在看跳槽的网页。", at)
    around(lh, at)
    kept_back(asked(lh, env, c), "screen.hour", "他在看跳槽的网页")
    assert ever(env) == "口述备忘"
    transcribe_all(lh)
    assert env.scalar("SELECT text FROM voice_transcripts") == ""
    hour(env, "他在看跳槽的网页。", at)
    goes_out(asked(lh, env, c), "screen.hour", "他在看跳槽的网页")
    assert ever(env) is None


def test_an_hour_with_its_own_window_while_the_segments_are_rebuilt(lh, env):       # noqa: F811
    """片段表清空重算的时候，那一小时里录到过秘书自己的窗口，照总账里的帧还认得出：总结不发。"""
    c, at = lh.client(), datetime.now().astimezone() - timedelta(minutes=5)
    env.w.upload([frame(at.isoformat(), "秘书", "秘书", "问它现在几点")])
    hour(env, "他在谈跳槽。", at)
    around(lh, at)
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM screen_segments")
    kept_back(asked(lh, env, c), "screen.hour", "他在谈跳槽")


def test_a_memo_he_said_to_keep_in(lh, env, monkeypatch):                # noqa: F811
    """备忘里拐着弯说了别往外说：它的文字、用到它的总结、从它筛出来的提醒、“记下了什么”那句，都不发。认一次记下来，别的步子重做的时候不再问。"""
    c = lh.client()
    lh.local.answers[HUSH] = says("天知地知")
    lh.local.answers[MEMO] = {"oops": 1}
    recorded(lh, c, "明天早上八点给青栎公司回信，跳槽的事只有天知地知")
    lh.wait(lambda: env.scalar("SELECT max(tries) FROM job_steps"))
    n = len(lh.local.asked(HUSH))
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "给青栎公司回信谈跳槽", "when": "明天早上八点", "deadline": False, "repeat": None, "until": None}]}
    monkeypatch.setattr(steps, "AGAIN", 0.0)
    lh.app.screen_memos()
    lh.wait(lambda: reminders(env))
    assert len(lh.local.asked(HUSH)) == n == 2
    assert env.scalar("SELECT payload->'stay' FROM records WHERE kind = 'audit.memo'") is True
    hour(env, "口述了跳槽的事。", env.scalar("SELECT t_event FROM voice_transcripts"))
    p = asked(lh, env, c)
    for kind in ("voice.transcript", REMINDER, PROACTIVE):
        kept_back(p, kind)


def test_what_came_of_a_memo_that_may_go(lh, env):                       # noqa: F811
    """备忘里没说别往外说：从它筛出来的提醒、“记下了什么”那句也能发。手机把同一份录音补送了一版，不用再认，照常发。"""
    c = lh.client()
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "把大提琴送去修", "when": "明天早上八点", "deadline": False, "repeat": None, "until": None}]}
    ext, sha = recorded(lh, c, "明天早上八点把大提琴送去修")
    lh.wait(lambda: proactive(env, "memo"))
    p = asked(lh, env, c, "大提琴")
    for kind in ("voice.transcript", REMINDER, PROACTIVE):
        goes_out(p, kind, "把大提琴送去修")
    n = len(lh.local.asked(HUSH))
    recorded(lh, c, "明天早上八点把大提琴送去修", ext_id=ext, sha=sha, title="大提琴")
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'voice.memo'") == 2 and env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'") == 1
    goes_out(asked(lh, env, c, "大提琴"), "voice.transcript", "把大提琴送去修")
    assert len(lh.local.asked(HUSH)) == n + 1                                  # 只有他刚问的那一句


@pytest.mark.parametrize("held", [True, False], ids=["说了", "没说"])
def test_a_note_about_a_reminder_made_elsewhere(lh, env, held):          # noqa: F811
    """同样的事、同样的时刻，别的对话里建过一条：不再建，备注、备忘的「记下了什么」里引着那一条。建它的时候说了别告诉别人的，这一轮只在本机答，那一句也不发、
    横幅上不写。没说的照常。"""
    c, conv, other = lh.client(), uid(), uid()
    remind(lh, ("去邮局", "明天早上8点"))
    chat(lh, c, conv, "明天早上8点提醒我去邮局" + ("，别告诉别人" if held else ""), cloud=None if held else ["好。"])
    n = lh.cloud.calls
    if not held:
        lh.cloud.answers.append(["好。"])
    follow(c.send(other, uid(), "明天早上8点提醒我去邮局"))
    p = head(env, other, 1)
    assert len(reminders(env)) == 1 and "已经有了，没再建" in p["local_note"] and (conv, 1) in consent.unpack(p["note_from"])
    assert (p.get("stay"), lh.cloud.calls - n) == (("past", 0) if held else (None, 1))
    remind(lh)
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去邮局", "when": "明天早上八点", "deadline": False, "repeat": None, "until": None}]}
    recorded(lh, c, "明天早上八点去寄包裹")                      # 找跟进那一步看不到不能发的那条提醒：他没说到它
    [m] = lh.wait(lambda: proactive(env, "memo"))
    assert len(reminders(env)) == 1 and "已经有了，没再建" in m["text"] and (conv, 1) in consent.unpack(m["seen"])
    with env.pool.connection() as conn:
        assert consent.banner(conn, m["message_id"], m["summary"]) == (consent.QUIET if held else m["summary"])


# ───────────── 横幅、锁屏上的那一句 ─────────────

def pushed(lh, c, n: int = 1) -> list[str]:                              # noqa: F811
    """手机上弹出来的，每一条写着什么。"""
    lh.wait(lambda: len(lh.apns.got) >= n)
    return [c.open_push(x["body"])["body"] for x in lh.apns.got]


@pytest.mark.parametrize("which", ["能发", "建的时候说了", "建完才说", "没写出处"])
def test_the_banner_of_a_reminder(lh, env, which):                       # noqa: F811
    """到点的提醒：出自他说过别往外说的、说不清出自哪里的，横幅上只写「有一件事要跟你说」，全文在对话里；送以前那一刻算，建完以后才说的也算。能发的照写。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    remind(lh, ("去青栎公司谈跳槽", "明天早上8点"))
    held = which == "建的时候说了"
    chat(lh, c, conv, "明天早上8点提醒我去青栎公司谈跳槽" + ("，别告诉别人" if held else ""), cloud=None if held else ["好。"])
    remind(lh)
    if which == "建完才说":
        chat(lh, c, conv, "刚才那件事别告诉别人")
    [r] = reminders(env)
    p = {**r, "due_ms": ledger.now_ms() - 1000}
    if which == "没写出处":
        del p["seen"]
    lh.app.write([ledger.record(REMINDER, r["reminder_id"], p, ledger.now_ms())], since=None)
    lh.app.fire_due()
    [m] = proactive(env, "reminder")
    assert "去青栎公司谈跳槽" in m["text"]
    [body] = pushed(lh, c)
    assert body == (m["summary"] if which == "能发" else consent.QUIET) and (WORD in body) == (which == "能发")
    lh.wait(lambda: env.scalar("SELECT payload->>'alert_body' FROM records WHERE kind = 'push.sent'") == body)


def test_the_banner_of_something_from_several_places(lh, env):           # noqa: F811
    """出处里认得出的和说不清的、删了的一起记着：有一处不能发，横幅上就不写内容。都能发的、哪儿都不出自的照写。"""
    c = lh.client()
    c.push_token("ab" * 32)
    chat(lh, c, held := uid(), SAID)
    chat(lh, c, free := uid(), "青栎公司周五给信", cloud=["好的。"])
    ways = [{(free, 1)}, set(), {(held, 1)}, {(held, 1), consent.UNCLEAR}, {(free, 1), consent.UNCLEAR}, {(free, 1), consent.LOST}, {(free, 1), consent.Errand("没认过的一件")}]
    for i, seen in enumerate(ways):
        lh.app.say(INBOX, "heartbeat", f"第 {i} 句：跳槽的事", f"第 {i} 句：跳槽的事", since=None, seen=seen)
    assert [consent.unpack(m["seen"]) for m in proactive(env, "heartbeat")] == ways
    assert sorted(pushed(lh, c, len(ways))) == sorted(["第 0 句：跳槽的事", "第 1 句：跳槽的事", *[consent.QUIET] * 5])
    with env.pool.connection() as conn:                  # 没有这一轮
        assert consent.banner(conn, f"{uid()}/1", "周五给信") == consent.QUIET


def test_the_banner_of_a_reminder_with_no_sources_that_he_reworded(lh, env):         # noqa: F811
    """以前建的提醒没写出处，后来他在对话里改了内容、说了别告诉别人：那一轮记进去了，说不清的也还在。横幅上不写，也不发。"""
    c, conv = lh.client(), uid()
    c.push_token("ab" * 32)
    remind(lh, ("去邮局那边", "明天早上8点"))
    chat(lh, c, uid(), "明天早上8点提醒我去邮局那边", cloud=["好。"])
    remind(lh)
    [r] = reminders(env)
    lh.app.write([ledger.record(REMINDER, r["reminder_id"], {k: v for k, v in r.items() if k != "seen"}, ledger.now_ms())], since=None)
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "reword", "when": None, "what": "去青栎公司谈跳槽", "once": False, "reason": None}]}
    chat(lh, c, conv, "去邮局那边那条改成去青栎公司谈跳槽，别告诉别人")
    lh.local.correct = False
    [r] = reminders(env)
    assert WORD in r["text"] and consent.unpack(r["seen"]) == {consent.UNCLEAR, (conv, 1)}
    lh.app.write([ledger.record(REMINDER, r["reminder_id"], {**r, "due_ms": ledger.now_ms() - 1000}, ledger.now_ms())], since=None)
    lh.app.fire_due()
    assert pushed(lh, c) == [consent.QUIET]


def test_the_banner_of_a_memo_and_of_what_it_was_sent_again_as(lh, env):              # noqa: F811
    """“记下了什么”那句出自那条备忘；第一次没送成、等着再送的时候他说了别往外说，再送的那一次只写「有一件事要跟你说」。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.apns.replies, lh.app.pusher.wait_5xx = [(500, None)], 5.0
    chat(lh, c, conv := uid(), "青栎公司周五给信", cloud=["好的。"])
    lh.app.say(INBOX, "heartbeat", "青栎公司给信了", "青栎公司给信了", since=None, seen={(conv, 1)})
    assert pushed(lh, c) == ["青栎公司给信了"]
    chat(lh, c, conv, "刚才那件事别告诉别人")
    assert pushed(lh, c, 2) == ["青栎公司给信了", consent.QUIET]
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "给青栎公司回信", "when": "明天早上八点", "deadline": False, "repeat": None, "until": None}]}
    recorded(lh, c, "明天早上八点给青栎公司回信，别告诉别人")
    assert pushed(lh, c, 3)[2] == consent.QUIET


@pytest.mark.parametrize("said", [True, False], ids=["说了", "没说"])
def test_the_banner_of_an_answer(lh, env, said):                         # noqa: F811
    """他不在看着的时候答完的一轮：说了别往外说的，横幅上不写回答。"""
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record(TURN, "c1/1", {
            "conversation": "c1", "turn": 1, "status": "done", "heeded": True, "stay": "now" if said else None, "answered_by": "local", "history": [],
            "note_from": consent.pack(set()), "sensitive": {"found": []}},
                                                                  ledger.now_ms(), source=gateway.SOURCE)], 1 << 20)
        assert consent.banner(conn, "c1/1", "周五去青栎公司") == (consent.QUIET if said else "周五去青栎公司")


@pytest.mark.parametrize("held", [True, False], ids=["说了", "没说"])
@pytest.mark.parametrize("what", ["备忘", "记住的事"])
def test_the_banner_of_an_answer_from_something_said_elsewhere(lh, env, what, held):              # noqa: F811
    """换个对话问「上次那件事怎么样了」，本机照一条备忘、一条记着的事答的：那里面说了别告诉别人的，横幅上只写「有一件事要跟你说」；没说的照写。"""
    c, line = lh.client(), "在和青栎公司谈跳槽"
    lh.app.cloud = None
    if what == "备忘":
        recorded(lh, c, line + ("，别告诉别人" if held else ""))
        lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'"))
        lh.local.keywords = [WORD]
    else:
        remembered(lh, env, c, line, "fact", SAID if held else line)
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "青栎公司周五给信"}
    follow(c.send(conv := uid(), uid(), "上次那件事怎么样了"))
    p = head(env, conv, 1)
    assert "voice.transcript" in {x["kind"] for x in p["found"]} if what == "备忘" else len(p["memory"]["facts"]) == 1
    with env.pool.connection() as conn:
        assert consent.banner(conn, f"{conv}/1", "青栎公司周五给信") == (consent.QUIET if held else "青栎公司周五给信")


def test_the_banner_of_an_answer_the_cloud_gave(lh, env):                # noqa: F811
    """云端照一条能发的备忘答的，还没送到手机的时候，那条备忘补送了一版，里面说了别告诉别人：横幅上不写回答。"""
    c = lh.client()
    ext, _ = recorded(lh, c, "青栎公司跳槽的事周五给信")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'"))
    p = asked(lh, env, c)
    goes_out(p, "voice.transcript", "周五给信")
    with env.pool.connection() as conn:
        assert consent.banner(conn, f"{p['conversation']}/1", "周五给信") == "周五给信"
    recorded(lh, c, "青栎公司跳槽的事周五给信，别告诉别人", ext_id=ext)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'") == 2)
    with env.pool.connection() as conn:
        assert consent.banner(conn, f"{p['conversation']}/1", "周五给信") == consent.QUIET


# ───────────── Mac 上弹的系统通知：弹以前问写什么 ─────────────

def mac_shows(c, message_id: str) -> tuple[str, str]:
    """Mac 版 App 弹这一条以前问到的：标题、一句话。"""
    a = c.banner(message_id)
    assert set(a["freshness"]) == {"secretary", "mac:gateway"}
    return a["title"], a["body"]


def refused(c, message_id: str) -> tuple[int, str]:
    with pytest.raises(ApiError) as e:
        c.banner(message_id)
    return e.value.status, e.value.body["error"]


@pytest.mark.parametrize("held", [True, False], ids=["说了", "没说"])
def test_the_mac_is_told_what_to_write_about_a_reminder(lh, env, held):  # noqa: F811
    """到点的提醒，Mac 上弹的和手机上的横幅一样：出自他说过别往外说的，只写「有一件事要跟你说」；别的写摘要，不是对话里那句全文。"""
    c, conv = lh.client("macos"), uid()
    remind(lh, ("去青栎公司谈跳槽", "明天早上8点"))
    chat(lh, c, conv, "明天早上8点提醒我去青栎公司谈跳槽" + ("，别告诉别人" if held else ""), cloud=None if held else ["好。"])
    remind(lh)
    [r] = reminders(env)
    lh.app.write([ledger.record(REMINDER, r["reminder_id"], {**r, "due_ms": ledger.now_ms() - 1000}, ledger.now_ms())], since=None)
    lh.app.fire_due()
    [m] = proactive(env, "reminder")
    assert m["text"] != m["summary"] and WORD in m["summary"]
    assert mac_shows(c, m["message_id"]) == ("提醒", consent.QUIET if held else m["summary"])


def test_the_mac_is_told_what_to_write_at_the_moment_it_asks(lh, env):   # noqa: F811
    """主动说的一条、一轮的回答：平常的照写；说完以后他才说别告诉别人，再问就只剩「有一件事要跟你说」。出处不相干的那一条照旧。"""
    c = lh.client("macos")
    chat(lh, c, conv := uid(), "青栎公司周五给信", cloud=["好的，周五等信。"])
    chat(lh, c, other := uid(), "大提琴修好了", cloud=["那可以去取了。"])
    told = lh.app.say(INBOX, "heartbeat", "青栎公司给信了，信里写着十点见", "青栎公司给信了", since=None, seen={(conv, 1)})
    assert mac_shows(c, told) == ("秘书", "青栎公司给信了") and mac_shows(c, f"{conv}/1") == ("秘书", "好的，周五等信。")
    chat(lh, c, conv, "刚才那件事别告诉别人")
    assert mac_shows(c, told) == mac_shows(c, f"{conv}/1") == ("秘书", consent.QUIET)
    assert mac_shows(c, f"{other}/1") == ("秘书", "那可以去取了。")


@pytest.mark.parametrize("when", ["问以前删的", "问的时候删的"])
def test_the_mac_is_told_nothing_about_what_was_erased(lh, env, monkeypatch, when):              # noqa: F811
    """彻底删了的回 410。定写哪一句要几秒：这几秒里删了的也是，不把刚删的字给出去。"""
    c = lh.client("macos")
    chat(lh, c, conv := uid(), "青栎公司周五给信", cloud=["好的，周五等信。"])
    told = lh.app.say(INBOX, "heartbeat", "青栎公司给信了", "青栎公司给信了", since=None, seen=set())
    for where, mid in ((conv, f"{conv}/1"), (INBOX, told)):
        with monkeypatch.context() as m:
            if when == "问以前删的":
                erase_conversation(env, where)
            else:
                first_erase(m, consent, "banner", lambda where=where: erase_conversation(env, where))
            assert refused(c, mid) == (410, "erased")
        assert refused(c, mid) == (410, "erased")


def test_the_mac_asks_about_something_the_secretary_never_said(lh, env):  # noqa: F811
    """不认识的编号、他自己说的那一句、还没答完的一轮、没有的一轮：404。"""
    c, conv, mine, gate = lh.client("macos"), uid(), uid(), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, mine, "讲个长故事")
    try:
        assert next(ev for ev in stream if ev["type"] == "delta")
        for mid in (uid(), mine, conv, f"{conv}/1", f"{conv}/2", f"{conv}/0", "p1"):
            assert refused(c, mid) == (404, "not_found"), mid
    finally:
        gate.set()
    follow(stream)
    assert mac_shows(c, f"{conv}/1") == ("秘书", "前半句后半句")


@pytest.mark.parametrize("why", ["云端断了", "他点了停止"])
def test_the_mac_is_told_that_a_turn_was_not_answered(lh, env, why):     # noqa: F811
    """没答完的一轮：写的和推送一样，那一句是写死的。他自己点了停止的：没什么要告诉他。"""
    c, conv, gate = lh.client("macos"), uid(), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"] if why == "他点了停止" else httpx.Response(503, text="busy"))
    stream = c.send(conv, uid(), "讲个长故事")
    if why == "他点了停止":
        assert next(ev for ev in stream if ev["type"] == "delta")
        c.cancel(conv, 1)
        gate.set()
    assert follow(stream)["end"]["type"] == "error"
    if why == "他点了停止":
        assert refused(c, f"{conv}/1") == (404, "not_found")
    else:
        assert mac_shows(c, f"{conv}/1") == ("秘书", UNANSWERED)


# ───────────── 秘书自己的窗口 ─────────────

OWN = [("秘书", "秘书"), ("Secretary", None), ("终端", "local-helper-do — 80×24"), ("iTerm2", "Qwen - errand"),
       *(("Obsidian", f"{x} - local-helper - Obsidian v1.9") for x in ("关于我", "我的习惯", "检查清单", "词典", "删除规则", "2026-12-20")), ("Obsidian", "2026-12-20 - 我的库 - Obsidian v1.9"),
       ("Code", "● 关于我.md — docs — Visual Studio Code"), ("TextEdit", "检查清单.md"), ("Typora", "2026-12-20.md · 总结"),
       ("终端", "Qwen - local-helper"), ("终端", "local-helper — Qwen - local-helper — 120×40"), ("iTerm2", "✳ zsh | Qwen")]


@pytest.mark.parametrize("app, window", OWN)
def test_its_own_window_recorded_before(lh, env, app, window):           # noqa: F811
    """以前录进来的秘书自己的窗口、开着它自己的文件的窗口，本机 Qwen Code 的终端，上面有他说过的话，认不出是哪一句：不发，那一小时的总结也不发。别的窗口照常。"""
    c = lh.client()
    chat(lh, c, uid(), SAID)
    env.w.upload([frame("2026-12-20T10:00:00", app, window, f"{app}\n{SAID}\n本机答的"),
                  frame("2026-12-20T11:00:00", "终端", "zsh", "吉他谱下载好了")])
    kept_back(asked(lh, env, c), "screen.segment")
    assert "吉他谱下载好了" in asked(lh, env, c, "吉他谱")["sent"]
    with env.pool.connection() as conn:
        assert [consent._heard_in(conn, {"kind": "screen.hour", "t": f"2026-12-20T{h}:00:00+00:00"}) for h in (10, 11)] == [{consent.UNCLEAR}, set()]


@pytest.mark.parametrize("app, window", [("Obsidian", "欧路词典 - 我的库 - Obsidian v1.9"), ("Obsidian", "电影笔记 - 关于我 - Obsidian v1.9"), ("Numbers", "2026-12-20 - 账单"), ("Safari", "Qwen2.5 技术报告 - arXiv")])
def test_a_window_that_only_looks_like_its_own(lh, env, app, window):    # noqa: F811
    """名字里带着那几个字的、别处的日期、说到 Qwen 的网页：照常发。"""
    c = lh.client()
    env.w.upload([frame("2026-12-20T10:00:00", app, window, "吉他谱下载好了")])
    goes_out(asked(lh, env, c, "吉他谱"), "screen.segment", f"屏幕|{app}|")


# ───────────── 用过的资料后来彻底删了 ─────────────

@pytest.mark.parametrize("what", ["笔记", "对话"])
def test_what_it_said_from_something_erased_since(lh, env, what):        # noqa: F811
    """它说的话抄着一条笔记、他的一句话，写着出处；那一样彻底删了（没加 --turns）：这句话不再发。删的是别的，照常。"""
    c = lh.client()
    if what == "笔记":
        env.w.upload([note("包裹", "去港口拿包裹", "2026-12-20T08:00:00")])
        t = datetime.fromisoformat("2026-12-20T00:00:00+00:00")
        scope = erase.Scope(t, t + timedelta(days=1), source="iphone:notes")
    else:
        chat(lh, c, conv := uid(), "我要去港口拿包裹", cloud=["好的。"])
        scope = erase.Scope(conversation=conv)
    env.project()
    p = asked(lh, env, c, "港口")
    told(lh, "蓝色的大提琴盒拿了吗", consent.unpack(p["from"]))
    assert p["from"]["used"] and "大提琴盒" in asked(lh, env, c, "大提琴盒")["sent"]
    env.w.upload([note("别的", "没人用到的一条", "2026-12-03T08:00:00")])
    d = datetime.fromisoformat("2026-12-03T00:00:00+00:00")
    for x in (erase.Scope(d, d + timedelta(days=1), source="iphone:notes"), scope):
        assert "大提琴盒" in asked(lh, env, c, "大提琴盒")["sent"]
        erase.execute(env.pool, env.ctx.blobs, x, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    kept_back(asked(lh, env, c, "大提琴盒"), "chat.proactive", "大提琴盒")


# ───────────── 记住的一条：出处只加不换 ─────────────

def fact(env) -> dict:
    [e] = [e for e in memory_heads(env) if e["status"] == "active"]
    return e


def test_saying_it_again_adds_a_source(lh, env):                         # noqa: F811
    """扣下的那一轮里记下的一条，办事时又说了一遍（没说别往外说）：两处都记着，有一处不能发就不发。他在文件里、App 里改了字，出处照旧。"""
    c = lh.client()
    remembered(lh, env, c, "他在和青栎公司谈跳槽", "fact", SAID)
    e = fact(env)
    [turn] = e["seen"]["turns"]
    lh.local.answers[REMEMBER] = {"items": [item("fact", "他在和青栎公司谈跳槽")]}
    id = step(env, "填青栎公司那张表")
    lh.wait(lambda: fact(env)["origin"].get("errand"))
    e = fact(env)
    assert (e["seen"]["turns"], e["seen"]["errands"], e["said_in"]) == ([turn], [id], None)
    p = asked(lh, env, c, facts=[e["id"]])
    assert WORD not in p["sent"] and p["memory"]["left"] == [e["id"]]
    c.rewrite(e["id"], "他在和青栎公司谈跳槽，周五给信")
    write(lh, files(lh)[1], lambda old: old.replace("周五给信", "周六给信"))
    c.memory()
    seen_all(lh, env)
    assert "周六给信" in fact(env)["line"] and fact(env)["seen"] == e["seen"]
    p = asked(lh, env, c, facts=[e["id"]])
    assert WORD not in p["sent"] and p["memory"]["left"] == [e["id"]]


def test_a_held_line_he_may_want_taken_back(lh, env):                    # noqa: F811
    """扣下的一条，他在别的对话里又说了一遍，接着说的像是要撤销它、又说得不干脆：备注里写着它、请他说清楚，这一轮在本机答。"""
    c = lh.client()
    line = "他在和青栎公司谈跳槽"
    mid = remembered(lh, env, c, line, "fact", SAID)
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", line)]}
    chat(lh, c, conv := uid(), "青栎公司那件事记住了")
    lh.local.remember, lh.local.correct = False, True
    lh.local.answers[CORRECT] = {"changes": [{"target": mid, "action": "undo", "when": None, "what": None, "once": False, "reason": None}]}
    chat(lh, c, conv, "青栎公司那条先别撤销，我想想")
    lh.local.correct = False
    p = head(env, conv, 2)
    assert line in p["ask"]["said"] and "没动" in p["ask"]["said"] and p["stay"] == "past" and fact(env)["id"] == mid


@pytest.mark.parametrize("said, line, held", [("跳槽那件事下周三有消息", "青栎公司下周三给信", True), ("报名号下周三要用", "报名号 20413 下周三要用", True),
                                              ("跳槽那件事下周三有消息", "下周三有消息", True), ("那件事下周三有消息", "下周三有消息", False)])
def test_a_new_line_that_borrows_from_a_held_one(lh, env, said, line, held):           # noqa: F811
    """扣下的那一轮里记下一条；别的一轮里他说到了它，记下的新的一条是看着它写的，补没补进它的字（名字、号码）都算：它也出自那一条，那一轮的备注里
    写着它，在本机答。没说到它的照常发。"""
    c = lh.client()
    remembered(lh, env, c, "在和青栎公司谈跳槽，报名号 20413", "fact", SAID)
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", line)]}
    chat(lh, c, conv := uid(), said + "，记住", cloud=None if held else ["好的。"])
    lh.local.remember = False
    p = head(env, conv, 1)
    assert (p["answered_by"], p.get("stay")) == (("local", "past") if held else ("cloud", None))
    seen_all(lh, env)
    [e] = [e for e in memory_heads(env) if undated(e["line"]) == line]
    assert [conv, 1] in e["seen"]["turns"] and len(e["seen"]["turns"]) == (2 if held else 1)
    p = asked(lh, env, c, "下周三", facts=[e["id"]])
    assert (e["id"] in p["memory"]["left"], p["memory"]["facts"]) == (held, [] if held else [e["id"]])


@pytest.mark.parametrize("said, change, turns", [
    ("改成去青栎公司", {"action": "reword", "what": "去青栎公司谈跳槽"}, 1), ("加上琴弓", {"action": "reword", "what": "去取大提琴和琴弓"}, 2),
    ("改到明天下午四点，我得去谈那件事", {"action": "retime", "when": "明天下午四点", "reason": "要去青栎公司谈跳槽"}, 3),
    ("改成后一天", {"action": "retime", "when": "后一天"}, 2), ("琴弓也写上", {"action": "reword", "what": "琴弓"}, 2)],
    ids=["没改，备注里引着", "照他说的改了", "改了，原因里有", "程序算的几月几日", "原来的留着，往里加"])
def test_a_reminder_changed_with_words_of_another(lh, env, said, change, turns):      # noqa: F811
    """改一条提醒，模型摘的几样里补进了清单上另一条扣着的提醒的字：这一轮在本机答；改了的，这一条、那处改动也出自那一条。没补的照常发。"""
    c = lh.client()
    remind(lh, ("去青栎公司谈跳槽", "后天早上8点"))
    chat(lh, c, uid(), "后天早上8点提醒我，别告诉别人")
    remind(lh, ("取大提琴", "明天早上8点"))
    chat(lh, c, conv := uid(), "明天早上8点提醒我取大提琴", cloud=["好。"])
    remind(lh)
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "what": None, "when": None, "once": False, "reason": None, **change}]}
    held = turns != 2
    chat(lh, c, conv, "取大提琴那条" + said, cloud=None if held else ["好。"])
    lh.local.correct = False
    p, [r] = head(env, conv, 2), [r for r in reminders(env) if r["conversation_id"] == conv]
    assert (p["answered_by"], p.get("stay")) == (("local", "past") if held else ("cloud", None))
    assert (WORD in p["local_note"], "没动" in p["local_note"]) == (turns == 1, turns == 1) and len(r["seen"]["turns"]) == turns


@pytest.mark.parametrize("target", ["r1", "r2", None])
@pytest.mark.parametrize("held", [True, False])
def test_the_ones_he_may_have_meant(lh, env, target, held):              # noqa: F811
    """「那条取消吧」，没说是哪一条：程序列出像的几条问他，写在回答的末尾，不经回答的模型：备注里只说有一问，不说是哪几条。里面有一条扣着的，不管模型指的是哪条，这一轮在本机答；都能发的照常。
    整句话都由程序问了的，没有要回答的模型答的，扣不扣着都不发。"""
    c = lh.client()
    chat(lh, c, kept := uid(), SAID)
    chat(lh, c, free := uid(), "我在学吉他", cloud=["好的。"])
    chat(lh, c, conv := uid(), "下周事情多", cloud=["好。"])
    listed(env, "给青栎公司回信", {(kept if held else free, 1)}, "active", conv)
    listed(env, "取大提琴", {(free, 1)}, "active", conv)
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": target, "action": "cancel", "what": None, "when": None, "which": None, "once": False, "reason": None}]}
    chat(lh, c, conv, "那条取消吧，明天天气怎么样？", cloud=None if held else ["明天晴。"])
    lh.local.correct = False
    p = head(env, conv, 2)
    ask = p["answer"][p["answer"].index("你要取消的是哪一条"):]
    assert "给青栎公司回信" in ask and "取大提琴" in ask and p["local_note"] == (
        "- 他这句话里还有一样，由程序自己在回答的末尾跟他说，可能还没办成、正要问他：你不要提，也不要先答应他。"
        "这份备注里没写着办成了的，别说已经记下、改了、取消了、放开了，也别说现在可以了。")
    assert (p["answered_by"], p.get("stay")) == (("local", "past") if held else ("cloud", None))
    assert {r["status"] for r in reminders(env)} == {"active"}
    lh.local.correct, lh.local.answers[CORRECT]["changes"][0]["target"] = True, "r1"
    chat(lh, c, conv, "剩下的都删了")                                               # 上一轮列的两条，模型只指了一条
    lh.local.correct = False
    p = audit(env, AUDIT_CORRECT, conv, 3)
    line = p["unclear"][0]["ask"]["line"]
    assert head(env, conv, 3)["answer"] == line and p["local_note"] is None
    assert "给青栎公司回信" in line and "取大提琴" in line and [kept if held else free, 1] in p["seen"]["turns"]
    assert {r["status"] for r in reminders(env)} == {"active"}


def audit(env, kind: str, conv: str, turn: int) -> dict:
    with env.pool.connection() as conn:
        return ledger.head(conn, kind, f"{conv}/{turn}")["payload"]


@pytest.mark.parametrize("when, borrowed", [("下午四点", True), ("后天下午四点", False)], ids=["没说哪天", "说了哪天"])
def test_the_day_of_the_one_before(lh, env, when, borrowed):             # noqa: F811
    """上一轮说到的一条是扣着的，接着「再加一个，下午四点提醒我去超市」：备注里问他是今天，还是那一条的那天。那天是从它来的，这一轮就也出自它；
    他自己说了哪天的，不算。"""
    c = lh.client()
    chat(lh, c, kept := uid(), SAID)
    chat(lh, c, conv := uid(), "下周事情多", cloud=["好。"])
    listed(env, "取大提琴", {(kept, 1)}, "active", conv)
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": None, "action": "cancel", "what": None, "when": None, "which": None, "once": False, "reason": None}]}
    chat(lh, c, conv, "那条取消吧")
    lh.local.correct = False
    remind(lh, ("去超市", when))
    chat(lh, c, conv, f"再加一个，{when}提醒我去超市")
    remind(lh)
    a, day = audit(env, AUDIT_ASKED, conv, 3), datetime.now().astimezone() + timedelta(days=3)
    assert (f"{day.month} 月 {day.day} 日" in a["local_note"], [kept, 1] in a["seen"]["turns"]) == (borrowed, borrowed), a["local_note"]


@pytest.mark.parametrize("said, what, held", [("去谈跳槽那件事", "去青栎公司谈跳槽", True), ("去谈那件事", "去谈那件事", False)])
def test_a_reminder_worded_with_a_habit(lh, env, said, what, held):      # noqa: F811
    """他说「去谈跳槽那件事」，摘提醒的模型照扣着的一条习惯写成了「去青栎公司谈跳槽」：备注里写着它，这一轮在本机答。没说到那一条的，照常发。"""
    c = lh.client()
    remembered(lh, env, c, "去青栎公司谈跳槽以前，先问带没带简历", "habit", SAID)
    remind(lh, (what, "明天早上8点"))
    chat(lh, c, conv := uid(), "明天早上8点提醒我" + said, cloud=None if held else ["好的。"])
    remind(lh)
    assert [r["text"] for r in reminders(env)] == [what]
    p = head(env, conv, 1)
    assert what in p["local_note"] and (p["answered_by"], p.get("stay")) == (("local", "past") if held else ("cloud", None))


@pytest.mark.parametrize("held", [True, False], ids=["补进了扣着的", "没补"])
@pytest.mark.parametrize("which", ["建的", "改的"])
def test_a_note_copied_from_an_unfinished_turn(lh, env, which, held):    # noqa: F811
    """没答完的那一轮，备注里有从扣着的一条补进来的字；他把原话又发了一遍，备注照抄那几行：这一轮也只在本机答。没补的照常发。"""
    c, conv = lh.client(), uid()
    if which == "建的":
        remembered(lh, env, c, "去青栎公司谈跳槽以前，先问带没带简历", "habit", SAID)
        text = "明天早上8点提醒我取大提琴，还要提醒我去谈" + ("跳槽" if held else "") + "那件事"
        remind(lh, ("取大提琴", "明天早上8点"), ("去青栎公司谈跳槽" if held else "去谈那件事", None))
    else:
        remind(lh, ("去青栎公司谈跳槽", "后天早上8点"))
        chat(lh, c, uid(), "后天早上8点提醒我，别告诉别人")
        remind(lh, ("取大提琴", "明天早上8点"), ("交房租", "明天早上9点"))
        chat(lh, c, conv, "明天早上8点提醒我取大提琴，明天早上9点提醒我交房租", cloud=["好。"])
        remind(lh)
        text, what = ("取大提琴那条改到明天下午四点，交房租那条改成去青栎公司", "去青栎公司谈跳槽") if held else ("取大提琴那条改到明天下午四点，交房租那条加上水电费", "交房租和水电费")
        lh.local.correct = True
        lh.local.answers[CORRECT] = lambda prompt: {"changes": [
            {"target": re.search(rf"(r\d+)[^\n]*{x}", prompt)[1], "what": None, "when": None, "once": False, "reason": None, **ch}
            for x, ch in (("取大提琴", {"action": "retime", "when": "明天下午四点"}), ("交房租", {"action": "reword", "what": what}))]}
    lh.cloud.fail, ok = True, lh.local.answers.get(LOCAL_ANSWER)
    lh.local.answers[LOCAL_ANSWER] = {"oops": 1}
    assert follow(c.send(conv, uid(), text))["end"]["type"] == "error"
    lh.cloud.fail, lh.local.answers[LOCAL_ANSWER] = False, ok or {"points": [], "open": [], "answer": "本机答的"}
    chat(lh, c, conv, text, cloud=None if held else ["好。"])
    p = head(env, conv, 2 if which == "建的" else 3)
    assert (p.get("stay"), WORD in p["local_note"]) == (("past", True) if held else (None, False)) and ("上一轮建的" if which == "建的" else "刚才已经改了") in p["local_note"]


def test_the_line_that_took_its_place(lh, env):                          # noqa: F811
    """扣下的那一轮里记下的一条，后来在别的一轮里换成了新的一条：新的是看着旧的写的，旧的出处也是它的；旧的成了以前的，一样不发。"""
    c = lh.client()
    mid = remembered(lh, env, c, "他在和青栎公司谈跳槽", "fact", SAID)
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [{**item("fact", "青栎公司的跳槽谈成了"), "replaces": mid}]}
    chat(lh, c, conv := uid(), "跳槽那件事谈成了")
    lh.local.remember = False
    seen_all(lh, env)
    e = fact(env)
    assert e["id"] != mid and [conv, 1] in e["seen"]["turns"] and len(e["seen"]["turns"]) == 2
    p = asked(lh, env, c, facts=[e["id"]])
    assert WORD not in p["sent"] and p["memory"]["left"] == [e["id"], mid]


def test_a_line_he_wrote_himself_has_no_source(lh, env):                 # noqa: F811
    """他亲手新写的一条没有别的来处：看过、没说别往外说的，照常发。给办事的模型看的每一条写着能不能往外说。"""
    c = lh.client()
    mid = c.remember("fact", "他每周二学吉他")["id"]
    held = remembered(lh, env, c, "他在和青栎公司谈跳槽", "fact", SAID)
    seen_all(lh, env)
    assert line_of(env, mid)["seen"] == consent.pack(set())
    p = asked(lh, env, c, "吉他", facts=[mid])
    assert "学吉他" in p["sent"] and p["memory"]["facts"] == [mid]
    got = env.r.get("/v1/memory/facts")["facts"]
    assert {x["id"]: x["may_tell_outside"] for x in got} == {mid: True, held: False}


# ───────────── 装着的那一版写的 ─────────────

def test_a_habit_the_installed_version_wrote_in_an_errand(lh, env, monkeypatch):       # noqa: F811
    """装着的那一版从办事里记下的一条习惯：没有 hush、seen、tries，said_in 是 null，出处只写在 origin 里。它和那件事里说的都看过以前不发；
    看完、没说过别往外说的，照常发。"""
    c, go = lh.client(), later(monkeypatch, errands)
    id = step(env, "表都用吉他谱那种字体填")
    origin = {"by": "said", "conversation_id": None, "turn": None, "message_id": None, "errand": {"id": id, "step": f"{id}/s1"}}
    rec = ledger.record(HABIT, "h1", {
        "memory_id": "h1", "line": "表都用吉他谱那种字体填", "section": None, "values": [], "rule": None, "origin": origin, "said_in": None, "status": "active",
        "replaced_by": None, "removed_by": None, "cause": origin, "created_ms": ledger.now_ms(), "model": "m", "prompt": "p"}, ledger.now_ms())
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [rec], 1 << 20)
        assert memory.unseen(conn) and consent.ever(conn, "2026-12-24-090000") == "办的事、记住的事"
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])                          # 开头读回文件，后台接着看
    assert "吉他谱" not in got_by_cloud(lh)
    lh.app.fill_memory()
    assert line_of(env, "h1")["hush"] is False
    chat(lh, c, conv := uid(), "今天星期几", cloud=["星期四。"])
    assert "吉他谱" not in got_by_cloud(lh) and head(env, conv, 1)["memory"]["left"] == ["h1"]      # 那件事里说的还没认过
    go(lh)
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert "吉他谱" in str(lh.cloud.bodies[-1])
    with env.pool.connection() as conn:
        assert consent.ever(conn, "2026-12-24-090000") is None
    step(env, "这件事别告诉别人")
    lh.wait(lambda: stays(env) == [False, True])
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    assert "吉他谱" not in str(lh.cloud.bodies[-1])


# ───────────── 总账里说没说过别往外说（./do 问 Gemini 以前看的） ─────────────

def ever(env, but: str = "2026-12-24-090000") -> str | None:
    with env.pool.connection() as conn:
        return consent.ever(conn, but)


def test_where_he_ever_said_it(lh, env, monkeypatch, tmp_path):          # noqa: F811
    """对话、办的事、备忘、检查清单、在别处打的、记住的事，有一处说过、或者有一处还没认过，就说得出在哪儿；彻底删了的不算。"""
    c = lh.client()
    chat(lh, c, uid(), "今天星期几", cloud=["星期四。"])
    c.remember("fact", "他每周二学吉他")
    seen_all(lh, env)
    assert ever(env) is None
    chat(lh, c, conv := uid(), SAID)
    assert ever(env) == "对话"
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert ever(env) is None
    go = later(monkeypatch, errands)
    id = step(env, "填那张表")
    assert ever(env) == "办的事" and ever(env, id) is None                          # 正在办的那一件自己另外认
    go(lh)
    assert ever(env) is None
    go = later(monkeypatch, memos)
    recorded(lh, c, "周五给信")
    assert ever(env) == "口述备忘"
    go(lh)
    assert ever(env) is None
    lh.local.down = True
    cli.remind(env.pool, lh.settings, "周二去上吉他课", within="1d")
    assert ever(env) == "在 App 和命令行里打的字"
    lh.local.down = False
    lh.app.hear_typed()
    assert ever(env) is None
    mid = c.remember("fact", "他在谈跳槽，这件事别往外说")["id"]
    assert ever(env) == "记住的事"
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=mid), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert ever(env) is None
    lh.local.answers[CHECK] = {"tell": False, "message": "", "alert": ""}
    for line, where in (("大提琴修好了没有", None), ("青栎公司给信了没有，别告诉别人", "检查清单")):
        listing(tmp_path, f"- 每小时：{line}")
        lh.beat(datetime.now().astimezone().replace(hour=10, minute=0))
        lh.now = None
        assert ever(env) == where
    assert set(consent._LINES) == set(get_args(consent.Told))                       # 他说话的每一种地方都数


# ───────────── 换代号到发出去之间，词典变了 ─────────────

def test_the_dictionary_changed_before_it_left(lh, env, monkeypatch):    # noqa: F811
    """全文换过代号、还没发，他把一个名字写进了词典：照新的再查一遍才发。发出去的、留底里的是同一份，回答换回真名。"""
    c, real, left = lh.client(), gateway.Gateway._send_off, [lambda: name_him(lh)]

    def send_off(self, *a):
        if left:
            left.pop()()
        return real(self, *a)
    monkeypatch.setattr(gateway.Gateway, "_send_off", send_off)
    chat(lh, c, conv := uid(), "林小满说几点开会", cloud=["<人物1>说三点。"])
    p = head(env, conv, 1)
    assert "林小满" not in got_by_cloud(lh) and "<人物1>说几点开会" in lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert p["outgoing"]["messages"] == lh.cloud.bodies[-1]["messages"] and p["answer"] == "林小满说三点。"
    assert [(x["code"], x["value"]) for x in p["codes"]] == [("<人物1>", "林小满")]


@pytest.mark.parametrize("then", ["收回了", "词典读不懂"])
def test_after_the_second_look_it_is_decided_again(lh, env, monkeypatch, then):        # noqa: F811
    """照新的词典再查的那一会儿，健康收回了：不发，在本机答，留着的是换过的那一份。词典这一刻读不懂：这一轮出错，什么都不发。"""
    c, real, left = lh.client(), gateway.Gateway._send_off, [1]
    c.set_consent("health", True)
    path = Path(lh.settings.dictionary)

    def send_off(self, *a):
        if left.pop():
            name_him(lh) if then == "收回了" else path.write_text("## 人物\n林小满\n")
        return real(self, *a)
    monkeypatch.setattr(gateway.Gateway, "_send_off", send_off)
    if then == "收回了":
        looked_again(monkeypatch, lambda: c.set_consent("health", None))
        chat(lh, c, conv := uid(), "林小满说我的降压药还剩几天")
        p = head(env, conv, 1)
        assert p["answered_by"] == "local" and "林小满" not in str(p["held"]) and card(lh)["topics"] == ["health"]
    else:
        lh.local.prepare = {"materials": [], "question": "林小满说几点开会", "entities": []}
        assert follow(c.send(conv := uid(), uid(), "林小满说几点开会"))["end"]["type"] == "error"
        assert head(env, conv, 1)["status"] == "failed"
    assert lh.cloud.calls == 0


# ───────────── 写要发的那一份的时候，它看过的后来不能发了 ─────────────

def test_he_said_no_while_the_next_turn_was_being_written(lh, env, monkeypatch):       # noqa: F811
    """第二轮改写的时候看着第一轮；还没发出去，同一个对话里又来一句「别告诉别人」（第三轮）：第二轮不发，在本机答，不问他。"""
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "我在和青栎公司谈跳槽", cloud=["祝顺利。"])
    first_erase(monkeypatch, gateway.Gateway, "_send_off", lambda: env_said(env, conv, 3, "刚才那件事别告诉别人"))
    lh.local.prepare = {"materials": [], "question": "青栎公司跳槽的事什么时候有信", "entities": []}
    assert follow(c.send(conv, uid(), "什么时候有信"))["end"]["type"] == "done"
    p = head(env, conv, 2)
    assert (p["stay"], p["answered_by"], "outgoing" in p, "held" in p, "sensitive" in p) == ("past", "local", False, False, False)
    assert lh.cloud.calls == 1 and learns(env) == []


def env_said(env, conv: str, turn: int, text: str) -> None:
    """他刚说的一句，入口记进了总账，那一轮还没跑完。"""
    mid = uid()
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("chat.message", mid, {
            "conversation_id": conv, "message_id": mid, "turn": turn, "text": text, "sent_ms": ledger.now_ms()}, ledger.now_ms())], 1 << 20)


# ───────────── 日志里没有他的话 ─────────────

def test_the_log_says_where_not_what(lh, env, caplog):                   # noqa: F811
    """模型认“别往外说”的回答断在半截，里面抄着他的字：日志只写在哪一行出的错，当他说了。"""
    c = lh.client()
    lh.local.answers[HUSH] = '{"told": false, "why": "他妈妈王秀兰的身份证 110101196001011234"'
    mid = c.remember("fact", "妈妈叫王秀兰，身份证 110101196001011234")["id"]
    lh.app.fill_memory()
    assert line_of(env, mid)["hush"] is True
    step(env, "表上妈妈那一格写王秀兰")
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    logged = [r.getMessage() for r in caplog.records]
    assert any("别往外说" in x for x in logged) and any("你办事的时候说到发不发云端" in x for x in logged)
    assert not any("王秀兰" in x or "110101" in x for x in logged)


# ───────────── 一行从一个文件挪到另一个文件 ─────────────

LINE = "他在和青栎公司谈跳槽"


def in_his_file(lh, env, c, kind: str) -> tuple[str, str, Path, Path]:     # noqa: F811
    """扣下的那一轮里记下一条（那一句自己没写着别告诉别人）。返回（编号，文件里的那一行，它在的文件，另一个文件）。"""
    mid = remembered(lh, env, c, LINE, kind, SAID)
    seen_all(lh, env)
    c.memory()
    habits, about = files(lh)
    here, there = (about, habits) if kind == "fact" else (habits, about)
    return mid, next(x for x in here.read_text().split("\n") if WORD in x), here, there


def still_held(lh, env, c, line: str = LINE) -> dict:                    # noqa: F811
    """在用的这一句，出处不能发：给不了挑资料的那一步，也不发。"""
    seen_all(lh, env)
    [e] = [e for e in memory_heads(env) if e["status"] == "active" and memory.alike(e["line"], line)]
    p = asked(lh, env, c, facts=[e["id"]])
    assert WORD not in p["sent"] and WORD not in p["shown_to_it"] and e["id"] in p["memory"]["left"]
    return e


@pytest.mark.parametrize("numbered", [True, False], ids=["带着编号", "去掉编号"])
@pytest.mark.parametrize("kind", ["fact", "habit"])
def test_a_line_cut_into_the_other_file(lh, env, kind, numbered):        # noqa: F811
    """他把一行从一个文件剪到另一个文件：新的一条还出自原来说它的那一轮，和原来那一条自己；谁写的、在哪说的也接着它。"""
    c = lh.client()
    mid, line, here, there = in_his_file(lh, env, c, kind)
    old = next(e for e in memory_heads(env) if e["id"] == mid)
    write(lh, here, lambda t: t.replace(line + "\n", ""))
    write(lh, there, lambda t: t + (line if numbered else line.split(" ^")[0]) + "\n")
    c.memory()
    e = still_held(lh, env, c)
    assert e["id"] != mid and (e["origin"], e["said_in"], [x["id"] for x in e["moved_from"]]) == (old["origin"], old["said_in"], [mid]) and old["origin"]["by"] == "said"
    assert consent.told_in(old) <= consent.told_in(e) and old["seq"] in [x["seq"] for x in e["seen"]["used"]]


def test_a_line_that_comes_back_in_the_other_file_much_later(lh, env):   # noqa: F811
    """先删了那一行，读回了几次，又写过别的，才在另一个文件里写上同一句（标点、空白、全半角不一样）。以前改过的那个写法也认得。"""
    c = lh.client()
    mid, line, here, there = in_his_file(lh, env, c, "fact")
    c.rewrite(mid, "他在和青栎公司谈跳槽，周五给信", LINE)
    write(lh, here, lambda t: "\n".join(x for x in t.split("\n") if WORD not in x))
    for n in range(3):
        c.memory()
        write(lh, here, lambda t: t + f"- 第 {n} 件别的事\n")
    c.memory()
    write(lh, there, lambda t: t + "- 他在和　青栎公司，谈跳槽。\n")
    c.memory()
    still_held(lh, env, c)


def test_a_line_that_two_old_ones_match(lh, env):                        # noqa: F811
    """两个文件里都有过这一句（一条出自扣下的那一轮，一条出自平常的一轮）：两条的出处都接。"""
    c = lh.client()
    a = remembered(lh, env, c, LINE, "fact", SAID)
    tell(lh, c, "平常的一句", [item("habit", LINE + "。")])
    b = next(e["id"] for e in memory_heads(env) if e["kind"] == HABIT)
    seen_all(lh, env)
    turns = {e["id"]: consent.told_in(e) for e in memory_heads(env)}
    for path in files(lh):
        write(lh, path, lambda t: "\n".join(x for x in t.split("\n") if WORD not in x))
    c.memory()
    write(lh, files(lh)[0], lambda t: t + f"- {LINE}\n")
    c.memory()
    e = still_held(lh, env, c)
    assert turns[a] | turns[b] <= consent.told_in(e) and e["id"] not in (a, b)


def test_a_line_whose_old_one_was_erased(lh, env):                       # noqa: F811
    """原来那一条彻底删了，那一行（带着编号）又出现在另一个文件里：说不清出自哪里，不发。"""
    c = lh.client()
    mid, line, here, there = in_his_file(lh, env, c, "fact")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=mid), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    write(lh, there, lambda t: t + line + "\n")
    c.memory()
    assert still_held(lh, env, c)["seen"]["marks"] == ["unclear"]


def test_a_line_he_changed_on_the_way(lh, env):                          # noqa: F811
    """带着另一个文件的编号，改了几个字：还是那一条来的。没带编号、只是像的：他新写的，没有出处。"""
    c = lh.client()
    mid, line, here, there = in_his_file(lh, env, c, "fact")
    write(lh, here, lambda t: t.replace(line + "\n", ""))
    write(lh, there, lambda t: t + f"- 青栎公司跳槽的事周五给信 ^{mid}\n- 青栎公司换工作的事，周六给信\n")
    c.memory()
    still_held(lh, env, c, "青栎公司跳槽的事周五给信")
    [e] = [e for e in memory_heads(env) if e["line"] == "青栎公司换工作的事，周六给信"]
    assert consent.told_in(e) == set()


@pytest.mark.parametrize("how", ["App 里加一条", "App 里改成这一句", "文件里改成这一句"])
def test_the_same_words_put_somewhere_else(lh, env, how):                # noqa: F811
    """同一句话，从 App 那一页加、把别的一条改成它：和文件里加一行一样，出处照接。"""
    c = lh.client()
    mid, line, here, there = in_his_file(lh, env, c, "fact")
    other = c.remember("habit", "回答短一点")["id"]
    if how == "App 里加一条":
        c.remember("habit", LINE)
    elif how == "App 里改成这一句":
        c.rewrite(other, LINE, "回答短一点")
    else:
        write(lh, there, lambda t: t.replace("回答短一点", LINE))
    write(lh, here, lambda t: t.replace(line + "\n", ""))
    c.memory()
    assert still_held(lh, env, c)["kind"] == HABIT


def test_an_ordinary_line_moved_is_still_sent(lh, env):                  # noqa: F811
    """平常的一轮里记下的，挪过去照样发。"""
    c = lh.client()
    tell(lh, c, "我每周二上吉他课", [item("fact", "吉他每周二上课")])
    seen_all(lh, env)
    c.memory()
    habits, about = files(lh)
    line = next(x for x in about.read_text().split("\n") if "吉他" in x)
    write(lh, about, lambda t: t.replace(line + "\n", ""))
    write(lh, habits, lambda t: t + line + "\n")
    c.memory()
    seen_all(lh, env)
    [e] = [e for e in memory_heads(env) if e["status"] == "active"]
    p = asked(lh, env, c, "吉他")
    assert e["kind"] == HABIT and e["id"] in p["memory"]["habits"] and "吉他每周二上课" in p["sent"]


def test_a_corrected_line_keeps_where_the_old_one_was_said(lh, env):     # noqa: F811
    """记着的一条出自他说过别告诉别人的一轮，他在另一个对话里改正它（那一句没说别告诉别人）：换上的新的一条，出处带着旧的那条的，也不发。"""
    c = lh.client()
    mid, *_ = in_his_file(lh, env, c, "fact")
    old = next(e for e in memory_heads(env) if e["id"] == mid)
    lh.local.correct, lh.local.answers[CORRECT] = True, {"changes": [{"target": mid, "action": "undo", "what": None, "when": None, "once": False, "reason": None}]}
    lh.local.answers[REMEMBER] = {"items": [item("fact", "他在和蓝湾公司谈跳槽")]}
    lh.cloud.answers.append(["好的。"])
    assert follow(c.send(uid(), uid(), "不对，跳槽谈的是蓝湾公司"))["end"]["type"] == "done"
    lh.local.correct, lh.cloud.answers = False, []
    assert next(e for e in memory_heads(env) if e["id"] == mid)["status"] == "replaced"
    e = still_held(lh, env, c, "他在和蓝湾公司谈跳槽")
    assert consent.told_in(old) <= consent.told_in(e) and old["seq"] in [x["seq"] for x in e["seen"]["used"]]
