"""主动那几步（做一步记一步、重发不做两遍、没答完告诉他办了什么）碰上彻底删除、重启：删的是别的记录，他要的事一件不丢、一件不多；
删的是它自己，一个字不留。真的 uvicorn + 真的数据库；模型、云端是假的，话全是编的。"""

from __future__ import annotations
from privacy_decision import ORDINARY

import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from late import everywhere
from test_secretary import ASKED, CORRECT, FILL, HUSH, INFERRED, JUDGE, MEMO, REMEMBER, SENSITIVE, Lh, fill_none, uid
from test_secretary_again import RENT, items
from test_secretary_consent import blind, chat, grants, head as turn_of, item, later, line_of, mine, put_line, remind as asked_for   # noqa: F401
from test_secretary_memory import explain
from test_secretary_erase import erase_conversation, run, the_memo
from test_secretary_erase_late import WORD, first_erase, forget, keep, nowhere
from test_secretary_learn import corrs, remind, retimed
from test_secretary_memos import memo_messages, reminders as listed, screened, transcribe_all, upload
from test_secretary_names import judged, seen
from test_secretary_proactive import nk, outgoing_user, proactive
from test_secretary_steps import BAD, left, rent, said
from test_voice import FakeAsr

from local_helper import erase
from local_helper.projections import errand as work
from local_helper.secretary import AUDIT_CORRECT, AUDIT_INFERRED, cli, consent, ledger, names
from local_helper.secretary.client import follow
from local_helper.vision import ModelUnavailable


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


@pytest.fixture()
def other(lh):
    """另一个对话，里面有一条提醒：要删的就是它。返回（对话，客户端）。"""
    c, conv = lh.client(), uid()
    remind(lh, c, conv, f"后天提醒我接{WORD}", f"接{WORD}", "后天")
    lh.local.remind = False
    return conv, c


def memo(lh, c, *said: str) -> str:
    ext, _ = upload(lh, c, list(said), datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    return ext


# ───────────── 写以前别的记录删了：重新读，照样做，只做一次 ─────────────

def test_what_an_unanswered_turn_did_is_still_said(lh, env, other, monkeypatch):
    """云端没答出来，正要说“已经办了”，别的对话删了：照样说，只说一次。"""
    conv, c = other
    lh.local.answers[ASKED], lh.local.remind = items(("交房租", "明天上午九点")), True
    lh.app.cloud._http._transport.handler = lambda r: httpx.Response(500, text="boom")
    first_erase(monkeypatch, lh.app, "say", lambda: erase_conversation(env, conv))
    here = uid()
    assert follow(c.send(here, uid(), RENT))["end"]["type"] == "error"
    (m,) = proactive(env, "made")
    assert m["conversation_id"] == here and "交房租" in m["text"]
    nowhere(lh)


def test_a_reminder_still_rings_once(lh, env, other, monkeypatch):
    """正要发，别的对话删了：同一趟里重新读、发出去，不等下一分钟；再看一趟不多发。"""
    conv, _ = other
    look = lh.app.fire_due
    monkeypatch.setattr(lh.app, "fire_due", lambda: None)            # 不让后台那一圈来补：看的是这一趟
    first_erase(monkeypatch, lh.app, "say", lambda: erase_conversation(env, conv))
    cli.remind(env.pool, lh.settings, "关火", within="1s")
    time.sleep(1.2)
    for _ in range(2):
        look()
        assert ["关火" in m["text"] for m in proactive(env, "reminder")] == [True]
    nowhere(lh)


def test_the_last_line_of_a_memo_is_still_said(lh, env, other, monkeypatch):
    """两步都做完了，正要说“记下了什么”，别的对话删了：只重来收尾，提醒不重建，模型不重问。"""
    conv, c = other
    lh.local.answers[MEMO] = rent()
    first_erase(monkeypatch, lh.app, "say", lambda: erase_conversation(env, conv))
    screened(lh, memo(lh, c, "明天上午九点提醒我交房租"))
    assert [r["text"] for r in listed(lh)] == ["交房租"] and len(memo_messages(lh)) == 1 and left(env) == 0
    assert len(lh.local.asked(MEMO)) == 1
    nowhere(lh)


def test_only_the_step_that_was_running_is_done_again(lh, env):
    """第二步问着模型，它看过的一条习惯删了：第一步不重来，第二步重新看、照样建。"""
    c = lh.client()
    h, asked = keep(lh), []

    def answer(prompt: str) -> dict:
        asked.append(prompt)
        if len(asked) == 1:
            assert WORD in prompt
            forget(lh, h)
            return {"followups": [{"what": f"{WORD}的面试怎么样了", "when": "明天上午", "said": "后天面试", "habit": h}]}
        return {"followups": [{"what": "面试怎么样了", "when": "两周后", "said": "后天面试"}]}
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent(), answer
    screened(lh, memo(lh, c, "明天上午九点提醒我交房租，后天面试"))
    assert len(lh.local.asked(MEMO)) == 1 and len(asked) == 2 and WORD not in asked[1]
    assert sorted(r["text"] for r in listed(lh)) == ["交房租", "面试怎么样了"] and len(memo_messages(lh)) == 1
    assert left(env) == 0
    nowhere(lh)


def test_a_change_made_before_the_erase_is_not_made_again(lh, env, other, monkeypatch):
    """一句话改两处，都是在原来的上面挪：第一处写好了，第二处写以前别的对话删了。第一处不再挪一遍，第二处没动、请云端问他。"""
    conv, c = other
    here = uid()
    a = remind(lh, c, here, "明天提醒我交水费", "交水费", "明天")
    b = remind(lh, c, here, "明天提醒我倒垃圾", "倒垃圾", "明天")
    was = {r["reminder_id"]: r["due_ms"] for r in listed(lh)}
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = {"changes": [{**retimed("r1", "晚一个小时"), "what": None, "reason": None},
                                             {**retimed("r2", "晚一个小时"), "what": None, "reason": None}]}
    real, n = lh.app.write, []

    def write(recs, **kw):
        if any(r["kind"] == "chat.correction" for r in recs):
            n.append(1)
            if len(n) == 2:
                erase_conversation(env, conv)
        return real(recs, **kw)
    monkeypatch.setattr(lh.app, "write", write)
    lh.cloud.answers.append(["好"])
    follow(c.send(here, uid(), "交水费和倒垃圾都晚一个小时"))
    moved = sorted(r["due_ms"] - was[r["reminder_id"]] for r in listed(lh) if r["reminder_id"] in (a, b))
    assert moved == [0, 3_600_000] and [x["action"] for x in corrs(env)] == ["retime"]
    note = outgoing_user(lh)
    assert note.count("刚才已经改了") == 1 and nk("没来得及做，没动") in note and len(lh.local.asked(CORRECT)) == 1
    audit = env.scalar("SELECT payload FROM records WHERE kind = %s", AUDIT_CORRECT)
    assert audit["again"] == [] and [m["id"] for m in audit["made"]] == [corrs(env)[0]["correction_id"]]
    assert "没有还能改的提醒" not in str(explain(c, here, 3)["改"])
    nowhere(lh)


# ───────────── 用到的资料删了：这一轮停下，办了的照样告诉他 ─────────────

def test_a_turn_stopped_by_an_erase_says_what_it_did(lh, env):
    """提醒建好了，云端正在答，发出去的话里带着的一条习惯删了：对话、他那句都在，这一轮记成没答完（照擦过的那一版写），每台设备都知道它完了；
    对话里说一句已经建了。同一个编号再发来，说的还是没答完；他用原话再问一遍，是新的一轮，不再建。"""
    c, h, conv, mid, gate = lh.client(), keep(lh), uid(), uid(), threading.Event()
    lh.local.answers[ASKED], lh.local.remind = items(("交房租", "明天上午九点")), True
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, mid, RENT)
    for ev in stream:
        if ev["type"] == "delta":
            break
    forget(lh, h)
    gate.set()
    end = follow(stream)["end"]
    assert (end["error"], end["detail"]) == ("material_erased", "用到的一样资料刚彻底删了，这一轮没答完。可以再问一遍")
    p = turn_of(env, conv, 1)
    assert (p["status"], p["error_code"], p["error"], p["question"], p["cloud_called"]) == ("failed", "material_erased", end["detail"], RENT, True)
    assert "outgoing" in p and "answer" not in p and (conv, 1) not in lh.app.runs
    nowhere(lh)
    other = lh.client().sync("0")["items"]                             # 另一台设备
    assert [i["turn"]["error_code"] for i in other if i["type"] == "turn"][-1] == "material_erased"
    assert [i["message"]["text"] for i in other if i["type"] == "message" and i["message"]["role"] == "user"] == [RENT]
    assert not any(i["type"] == "erased" and (i["erased"]["messages"] or i["erased"]["turns"] or i["erased"]["conversations"]) for i in other)
    (m,) = proactive(env, "made")
    assert m["conversation_id"] == conv and m["turn"] == 1 and "交房租" in m["text"]
    again = follow(c.send(conv, mid, RENT))["end"]                    # App 没等到结尾，同一个编号再发
    assert (again["error"], again["detail"]) == (end["error"], end["detail"]) and lh.cloud.calls == 1
    lh.cloud.answers.append(["好"])
    end = follow(c.send(conv, uid(), RENT))["end"]                    # 他自己又说一遍
    assert end["type"] == "done" and end["turn"]["turn"] == 2
    assert [r["text"] for r in listed(lh)] == ["交房租"] and len(proactive(env, "made")) == 1 and "已经有了" in outgoing_user(lh)


# ───────────── 没做完的步子里不留被删的字 ─────────────

@pytest.mark.parametrize("answer", ["照抄了已经记着的", "格式不对"])
def test_a_waiting_memo_holds_nothing_of_what_was_erased(lh, env, other, answer):
    """一条备忘还差一步没做成，它那几行留在表里；模型的回答里抄着别的对话的提醒。那个对话删了：表里没有它的字，做完的留底里也没有。"""
    conv, c = other
    copied = f"接{WORD}"
    ok = {"followups": [{"what": copied, "when": "明天上午", "said": "明天的事"}]}
    lh.local.answers[MEMO] = rent()
    if answer == "格式不对":
        lh.local.answers[INFERRED] = {"followups": [{"what": copied}]}
    else:                                                             # 第一块的跟进抄了，第二块摘不成：整条还没收尾
        lh.local.answers[INFERRED] = ok
        lh.local.answers[MEMO] = lambda p: rent() if "交房租" in p else BAD
    long = "明天上午九点提醒我交房租" + "。今天走了很多路" * 400
    ext = memo(lh, c, long, "后面还有一段" * 300)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM job_steps WHERE NOT done"))
    lh.wait(lambda: lh.local.asked(INFERRED) and env.scalar("SELECT count(*) FROM job_steps") >= 2)
    time.sleep(0.3)
    assert any(copied in p for p in lh.local.asked(INFERRED)) and lh.scalar("SELECT count(*) FROM memo_screens") == 0
    erase_conversation(env, conv)
    nowhere(lh)
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent(), {"followups": []}
    with env.pool.connection() as conn:
        conn.execute("UPDATE job_steps SET tried_at = now() - interval '1 hour'")
    lh.app.screen_memos()
    screened(lh, ext)
    nowhere(lh)


def test_erasing_a_memo_halfway_clears_its_steps(lh, env):
    """第一步做成了、第二步还等着再试，这条备忘删了：各步的记录当场清空，建了的提醒跟着删，不再试。"""
    c = lh.client()
    lh.local.answers[MEMO], lh.local.answers[INFERRED] = rent(what=f"接{WORD}"), BAD
    t = datetime.now().astimezone() - timedelta(hours=1)
    upload(lh, c, [f"明天上午九点提醒我接{WORD}"], t)
    transcribe_all(lh)
    lh.wait(lambda: left(env) == 3)                                          # 认他说没说别往外说、摘提醒，和没做成的找跟进
    assert everywhere(env, [WORD])["job_steps.result"] == 1
    run(env, lh, the_memo(t))
    assert left(env) == 0 and listed(lh) == []
    asked = len(lh.local.prompts)
    lh.app.screen_memos()
    assert len(lh.local.prompts) == asked
    nowhere(lh)


def test_erasing_an_errand_clears_its_step(lh, env):
    """办事时说的一句读不成、等着再试，这一条删了：那一行跟着清。"""
    lh.client()
    lh.local.answers[REMEMBER] = lambda p: httpx.Response(400, text="too long")
    seq = said(env, f"{WORD}住在三楼", 1)
    lh.wait(lambda: left(env) == 1)
    now = datetime.now().astimezone()
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(now - timedelta(minutes=1), now, source=work.SOURCE), by="测试", screenpipe=None)
    assert env.scalar("SELECT erased_by FROM records WHERE seq = %s", seq)
    assert left(env) == 0
    nowhere(lh)


# ───────────── 一个坏的不挡后面的 ─────────────

def test_one_name_the_model_cannot_answer_does_not_hold_up_the_rest(lh, env, monkeypatch):
    """一个名字一问就 5xx，别的问得成：先当他的隐私，排到队尾，一次只判一个也轮得到后面的；不当成模型断了，满 3 次不再问。"""
    monkeypatch.setattr(names, "PER_PASS", 1)
    seen(env, "松果科技", "周五约了松果科技", n=3)
    seen(env, "蓝鲸书店", "周六去蓝鲸书店", day=10)
    bad = lambda p: "「松果科技」" in p.split("\n", 1)[0]     # noqa: E731
    lh.local.answers[JUDGE] = lambda p: httpx.Response(500, text="x") if bad(p) else {"what": "一家书店", "kind": "机构", "verdict": "隐私"}
    for _ in range(6):
        lh.judge()
    assert [d["detail"]["verdict"] for d in judged(env, "蓝鲸书店")] == ["隐私"]
    assert [(d["detail"]["verdict"], d["detail"]["failed"]) for d in judged(env, "松果科技")] == [("拿不准", n) for n in (1, 2, 3)]
    assert "本地模型没答完这个请求" in judged(env, "松果科技")[0]["why"] and len([p for p in lh.local.asked(JUDGE) if bad(p)]) == names.FAILS
    assert lh.app.model_down is None and [m["problem"] for m in proactive(env, "job_failed")] == ["job:names"]


# ───────────── 发不发云端 ─────────────

def cut_before_he_is_known(lh) -> None:
    """认私事那一步一问就出错：这一轮没答完，没认过。备注（建了的提醒）在它以前已经写好了。"""
    lh.local.answers[SENSITIVE] = lambda p: httpx.Response(500, text="boom")


def test_saying_it_again_still_goes_to_the_cloud(lh, env):
    """没认过私事就断了的一轮里建了提醒，他把原话又发一遍：备注里的「已经有了」说的就是这一句，不算以前的话，照常发。"""
    c, conv = lh.client(), uid()
    asked_for(lh, ("交房租", "明天早上8点"))
    cut_before_he_is_known(lh)
    assert follow(c.send(conv, uid(), "明天早上8点提醒我交房租"))["end"]["error"] == "local_model"
    blind(lh)
    chat(lh, c, conv, "明天早上8点提醒我交房租", cloud=["好的。"])
    assert "已经有了（上一轮建的），没再建" in turn_of(env, conv, 2)["local_note"]


def test_remembering_it_again_still_goes_to_the_cloud(lh, env):
    """一样，记的是一件事：备注里的「以前就记着」也是这一句说的，照常发。"""
    c, conv = lh.client(), uid()
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [item("fact", "周日练琴")]}
    cut_before_he_is_known(lh)
    assert follow(c.send(conv, uid(), "记住我周日练琴"))["end"]["error"] == "local_model"
    blind(lh)
    chat(lh, c, conv, "记住我周日练琴", cloud=["好的。"])
    assert "这件事以前就记着" in turn_of(env, conv, 2)["local_note"]


def test_a_reminder_from_a_held_turn_stays_held_when_said_again(lh, env):
    """第一轮的事扣下了（健康），第二轮补了时间、建了、没答完，第三轮把补的那句又发一遍：备注里是第一轮的事，照样先问，不发。"""
    c, conv = lh.client(), uid()
    lh.local.answers[SENSITIVE] = mine
    asked_for(lh, ("拿降压药", None))
    chat(lh, c, conv, "提醒我去拿降压药")
    asked_for(lh, ("拿降压药", "明天早上8点"))
    cut_before_he_is_known(lh)
    assert follow(c.send(conv, uid(), "明天早上8点"))["end"]["error"] == "local_model"
    blind(lh)
    chat(lh, c, conv, "明天早上8点")
    p = turn_of(env, conv, 3)
    assert "已经有了" in p["local_note"] and "拿降压药" in p["local_note"] and p["sensitive"]["found"] == ["health"]
    assert lh.cloud.calls == 0


def test_a_piece_of_a_memo_the_model_cannot_answer_counts_as_said(lh, env):
    """备忘里的一段，问它有没有别往外说的意思就 5xx，别的问得成：当他说了，停下来；备忘照样筛，不会一直卡在这一段。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = lambda p: httpx.Response(500, text="boom")
    ext, _ = upload(lh, c, ["降压药吃完了"], datetime.now().astimezone())          # 开着以后才说的：以前说的不停
    transcribe_all(lh)
    screened(lh, ext)
    assert {x["topic"]: x["send"] for x in c.consent()}["health"] is None and lh.app.model_down is None
    assert "先不发给云端了" in memo_messages(env)[-1]["text"]


def test_one_remembered_line_the_model_cannot_answer_does_not_hold_up_the_rest(lh, env, later):       # noqa: F811
    """记住的一条，看它有没有别往外说的意思、填它里面的名字都一问就 5xx，别的问得成：当它有，停下来；别的几条照样看、照样填，授权不会一直不算数。"""
    c = lh.client()
    c.set_consent("money", True)
    bad = lambda p, ok: httpx.Response(500, text="boom") if "体检报告" in p else ok     # noqa: E731
    lh.local.answers[HUSH] = lambda p: bad(p, ORDINARY)
    lh.local.answers[FILL] = lambda p: bad(p, fill_none(p))
    mid, other = put_line(lh, "体检报告都存成 PDF", None, None), put_line(lh, "回答都写短一点", None, None)
    c.set_consent("health", True)
    for _ in range(3):
        later()
    assert (line_of(env, mid)["hush"], line_of(env, mid)["values"], line_of(env, mid)["tries"]) == (True, None, 3)
    assert (line_of(env, other)["hush"], line_of(env, other)["values"]) == (False, [])
    with env.pool.connection() as conn:
        now = consent.sendable(conn, [])
        assert [(now[k]["send"], now[k]["wait"]) for k in ("money", "health")] == [(None, None), (True, None)]          # 写那一条以前开的停了，以后开的不动
    assert lh.app.model_down is None and len([p for p in lh.local.asked(HUSH) if "体检报告" in p]) == 3


def test_a_model_that_refuses_everything_counts_on_nothing(lh, env, later):       # noqa: F811
    """服务换了参数，什么都不收（400）：算断了。记住的一条不当它说过别往外说、不算没填上；办的事不算试过一次。好了以后照样做。"""
    c = lh.client()
    c.set_consent("health", True)
    lh.wait(lambda: lh.app.model_down is None)
    lh.local.refusing = True
    assert follow(c.send(uid(), uid(), "在吗"))["end"]["error"] == "local_model"          # 他问一句就看得出来，不用等后台哪件活碰上
    lh.wait(lambda: lh.app.model_down is not None)
    lh.app.model_ok()
    mid = put_line(lh, "体检报告都存成 PDF", None, None)
    later()
    assert (line_of(env, mid)["hush"], line_of(env, mid)["values"], line_of(env, mid).get("tries")) == (None, None, None)
    assert grants(lh)["health"] is True and lh.app.model_down is not None
    with pytest.raises(ModelUnavailable):
        lh.app.asking(lambda: lh.ctx.vision.ask([{"type": "text", "text": ASKED}], 16, schema={"type": "object"}))
    said(env, "把水费交了", 1)
    lh.app.read_errands()
    assert env.scalar("SELECT count(*) FROM job_steps") == 0
    lh.local.refusing = False
    later()
    assert (line_of(env, mid)["hush"], line_of(env, mid)["values"]) == (False, [])


def test_the_note_of_what_was_sent_is_written_after_a_restart(lh, env, tmp_path, monkeypatch):
    """他一句话让授权停了（那时就写了一条决定），答完、收尾以前入口停了：再起来，这一轮发没发的那一条决定照样补上，只有一条。"""
    c, conv, cut = lh.client(), uid(), []
    c.set_consent("health", True)
    monkeypatch.setattr(lh.app, "after", lambda *a, **kw: cut.append(1) or True)
    chat(lh, c, conv, "健康的事别发给云端")
    lh.wait(lambda: cut)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        again.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = %s", AUDIT_INFERRED) == 1)
        assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'cloud'"
                          " AND payload->>'conversation_id' = %s AND payload->>'chose' LIKE '这一轮只在本机答%%'", conv) == 1
    finally:
        again.stop()


# ───────────── 小处 ─────────────

def test_undoing_a_change_made_on_the_page(lh, env):
    """在提醒页里取消的（不在哪个对话里）也能撤销：回 200，不是 500。"""
    c, conv = lh.client(), uid()
    rid = remind(lh, c, conv, "明天提醒我交水费", "交水费", "明天")
    c.reminder(rid, status="cancelled")
    (k,) = corrs(env)
    got = c.correction(k["correction_id"], status="undone")
    assert (got["status"], got["conversation_id"], got["turn"]) == ("undone", None, None)
    assert [r["status"] for r in listed(lh)] == ["active"]


@pytest.mark.parametrize("gap, late", [(-5_000, False), (0, False), (59_999, False), (60_000, True), (3_600_000, True)])
def test_a_minute_is_late_everywhere(gap, late):
    """晚了多久才算“早就说了、现在才到”：收下时和认改动时用同一个数、同一个比法。"""
    assert ledger.late(1_000_000_000, 1_000_000_000 + gap) is late
