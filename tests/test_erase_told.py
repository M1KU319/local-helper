"""彻底删除以后还留在别处的，预演和删完的报告里都要说出来；别处又要过的提醒不跟着没。
真的 uvicorn + 真的数据库 + 参考客户端，云端、本地模型是假的。数据全是编的。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import DSN, note
from late import everywhere
from test_erase import fake_screenpipe
from test_errand import SITE
from test_errand_ledger import RUN, ledger, rows  # noqa: F401 —— fixture（ledger：errand_lh 用它）
from test_errand_ledger import lh as errand_lh  # noqa: F401 —— fixture
from test_secretary import Lh, uid
from test_secretary_erase import heard, holding, preview, run, the_memo, turn
from test_secretary_learn import lh, remind, talk  # noqa: F401 —— fixture

from local_helper import erase
from local_helper.cli import main
from local_helper.secretary import INBOX, cli, errands

PASSPORT = "护照号码 EA1234567，2030 年到期"
OLD = "2026-12-01T08:00:00"
PAGE = {"state": "done", "url": f"https://{SITE}/apply", "site": SITE, "title": "签证申请", "page": "提交", "group": "", "on": None, "new_site": None, "why": None,
        "kind": None, "note": None, "insisted": None, "model": "编的模型", "prompt": "errand-2"}


def old(t: str) -> datetime:
    return datetime.fromisoformat(t).astimezone()


def cell(on: str, value: str, basis: str = "said", **more) -> dict:
    return PAGE | {"do": "fill", "on": on, "cell": f"提交|{on}", "value": value, "basis": basis, "source": "照这个填", "cites": [], "exact": True} | more


def put_in(lh: Lh, *payloads: dict, kind: str = "errand.step", at: str = "t", start: int = 1) -> list[dict]:
    """一条一条记进总账，等秘书后台读完、投影器跑完。回总账里的这几条。"""
    now = int(time.time() * 1000)
    lh.env.w.upload([{"source": "mac:errand", "kind": kind, "ext_id": f"{RUN}/{at}{n}", "t_event_ms": now + n, "t_captured_ms": now + n, "tz_offset_min": 0,
                      "payload": {"errand": RUN, **p}} for n, p in enumerate(payloads, start)])
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    lh.env.project()
    assert lh.scalar("SELECT count(*) FROM projection_errors") == 0
    return rows(lh, kind)


def cites(seq: int, line: str = PASSPORT) -> dict:
    return cell("护照号码", "EA1234567", "found", cites=[{"found": "mcp__local-helper__search", "seq": seq, "line": line}])


# ───────────── 办的事引着的 ─────────────

@pytest.mark.parametrize("how", ["range", "turns", "chat"])
def test_an_errand_that_quotes_an_erased_record_is_named(errand_lh, env, how):        # noqa: F811
    lh, c = errand_lh, errand_lh.client()                                               # noqa: F811
    if how == "chat":
        a = uid()
        talk(lh, c, a, PASSPORT, plan=False)
        scope, seq = erase.Scope(conversation=a), env.scalar("SELECT min(seq) FROM records WHERE kind = 'chat.message'")
    else:
        env.w.upload([note("p1", PASSPORT, OLD), note("p2", "编的别的一条", "2026-12-02T08:00:00")])
        scope = erase.Scope(old(OLD), old("2026-12-01T09:00:00"), source="iphone:notes", turns=how == "turns")
        seq = env.scalar("SELECT seq FROM records WHERE ext_id = 'p1'")
    put_in(lh, cites(seq))
    said = f"办的那件事 {RUN} 里引着要删的内容（不跟着删）：填「护照号码」；要连那件事一起删：local-helper erase errand {RUN}"
    rep = preview(env, scope)
    assert rep["cited"] == [{"errand": RUN, "at": ["填「护照号码」"]}] and said in erase.text(rep)
    assert said in erase.text(run(env, lh, scope))
    assert "2030 年到期" in lh.scalar("SELECT payload::text FROM records WHERE kind = 'errand.step' AND erased_by IS NULL")
    env.project()
    run(env, lh, erase.Scope(errand=RUN))
    env.project()
    assert everywhere(env, ["2030 年到期"]) == {}


@pytest.mark.parametrize("read, there", [
    (["r{n}"], True), (["r1-{n}"], True), (["f1", "file:/编的", "run:x"], False), (["r999999", "r999990-999999"], False), (["screen:昨天/"], False)])
def test_an_errand_that_only_looked_at_it_is_named_too(errand_lh, env, read, there):    # noqa: F811
    """没引，查到过：字可能在它说的话、问 Gemini 的话里。别的都没看过的不报。"""
    env.w.upload([note("p1", PASSPORT, OLD), note("p2", "编的别的一条", "2026-12-02T08:00:00")])
    n = env.scalar("SELECT seq FROM records WHERE ext_id = 'p1'")
    put_in(errand_lh, {"reply": "编的：它 2030 年到期", "read": [x.format(n=n) for x in read], "unfounded": [], "unsourced": [], "told": "", "prompt": None, "error": None},
           kind="errand.reply", at="a")
    rep = preview(env, erase.Scope(old(OLD), old("2026-12-01T09:00:00"), source="iphone:notes"))
    assert rep["cited"] == ([{"errand": RUN, "at": []}] if there else [])
    assert (f"办的那件事 {RUN} 里查到过要删的内容（不跟着删），它说的话里可能抄着" in erase.text(rep)) is there
    assert preview(env, erase.Scope(old("2026-12-02T07:00:00"), old("2026-12-02T09:00:00"), source="iphone:notes", app=None))["cited"] == []


def test_the_folder_of_an_errand_is_in_the_preview(env, tmp_path, monkeypatch, capsys):
    """一条都没进总账、文件夹还在的：预演说会删哪个文件夹；编号写错了的说没有这件事。"""
    folder = tmp_path / "errand"
    (folder / RUN).mkdir(parents=True)
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", str(env.ctx.blobs.root))
    monkeypatch.setenv("LOCAL_HELPER_ERRAND_DIR", str(folder))
    main(["erase", "errand", RUN])
    out = capsys.readouterr().out
    assert f"办事的文件夹 {folder / RUN} 一起删" in out and "没有这件事" not in out
    main(["erase", "errand", "2026-12-20-000000"])
    out = capsys.readouterr().out
    assert "没有这件事" in out and "文件夹 " not in out
    assert (folder / RUN).exists()


# ───────────── 别处又要过的提醒 ─────────────

@pytest.mark.parametrize("first, repeat", [("memo", None), ("chat", None), ("chat", "每天")])
def test_a_reminder_asked_for_again_elsewhere_stays(lh, env, first, repeat):            # noqa: F811
    """备忘里（或对话 A 里）建的，对话 B 里又要过一遍、没再建：删了备忘（A），它照常响，改成是 B 里要的；再删 B 才没有。"""
    c, a, b = lh.client(), uid(), uid()
    if first == "memo":
        rid, t = heard(lh, c, "去交表")
        scope = the_memo(t)
    else:
        rid = remind(lh, c, a, f"{repeat or '明天'}下午三点提醒我去交表", "去交表", f"{repeat or '明天'}下午三点", repeat=repeat and "每天下午三点")
        scope = erase.Scope(conversation=a)
    assert remind(lh, c, b, f"{repeat or '明天'}下午三点提醒我去交表", "去交表", f"{repeat or '明天'}下午三点", repeat=repeat and "每天下午三点") == rid
    was = lh.scalar("SELECT payload FROM records WHERE kind = 'chat.reminder' ORDER BY seq DESC LIMIT 1")
    said = f"从这里建的提醒有 1 条留着，照常响：你在别处又要过一遍（对话 {b} 第 1 轮），改成是那一次要的"
    assert said in erase.text(preview(env, scope))
    rep = run(env, lh, scope)
    assert said in erase.text(rep) and "chat.reminder" not in rep["records"]
    now = lh.scalar("SELECT payload FROM records WHERE kind = 'chat.reminder' AND erased_by IS NULL")
    assert (now["conversation_id"], now["turn"], now["due_ms"], now["repeat"], now["status"]) == (b, 1, was["due_ms"], was["repeat"], "active")
    assert "memo" not in now and a not in str(now)
    assert lh.scalar("SELECT count(*) FROM chat_reminders WHERE reminder_id = %s AND conversation_id = %s AND status = 'active'", rid, b) == 1
    assert "已经有了，没再建" in turn(env, b, 1)["local_note"]                             # 那句还是真的
    page = [i for i in c.sync("0")["items"] if i["type"] == "reminder"]
    assert [i["reminder"]["id"] for i in page] == [rid]
    c.reminder(rid, due_ms=int(time.time() * 1000) + 300)                               # 挪到马上：响在 B 里
    assert lh.wait(lambda: lh.scalar("SELECT payload->>'conversation_id' FROM records WHERE kind = 'chat.proactive' AND payload->>'reason' = 'reminder'")) == b
    run(env, lh, erase.Scope(conversation=b))
    assert holding(env, "交表") == {} and lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_a_reminder_goes_when_the_other_place_goes_too_or_it_is_over(lh, env):          # noqa: F811
    c, a, b = lh.client(), uid(), uid()
    ask = ("明天下午三点提醒我去交表", "去交表", "明天下午三点")
    rid = remind(lh, c, a, *ask)
    remind(lh, c, b, *ask)
    c.reminder(rid, status="cancelled")                                                 # 他自己取消了的不留
    assert preview(env, erase.Scope(conversation=a))["again"] == []
    run(env, lh, erase.Scope(conversation=b))                                            # 又要过的那边删了
    rid = remind(lh, c, a, *ask)
    remind(lh, c, b := uid(), *ask)
    run(env, lh, erase.Scope(conversation=b))
    assert lh.scalar("SELECT conversation_id FROM chat_reminders WHERE status = 'active'") == a
    rep = run(env, lh, erase.Scope(conversation=a))
    assert rep["again"] == [] and lh.scalar("SELECT count(*) FROM chat_reminders") == 0


# ───────────── 秘书的对话 ─────────────

def test_a_conversation_quoted_elsewhere_is_counted(lh, env):                            # noqa: F811
    """对话 B 的一轮查到了 A 里说的话：删 A 的时候说有几轮；加 --turns 跟着删。"""
    c, a, b = lh.client(), uid(), uid()
    talk(lh, c, a, "跟你说一声，青栎小区的门锁换成指纹的了", plan=False)
    env.project()
    lh.local.keywords = ["青栎"]
    talk(lh, c, a, "青栎小区的门锁，我刚才说了什么", plan=False)                             # 它自己的一轮不算
    talk(lh, c, b, "青栎小区的门锁现在怎么开", plan=False)
    lh.local.keywords = []
    rep = preview(env, erase.Scope(conversation=a))
    assert rep["turns"] == {"referencing": 1, "later": 0, "checks": 0, "erased": False}
    assert "引用过这段内容的问答：1 轮" in erase.text(rep) and "加 --turns 一并删掉" in erase.text(rep)
    rep = run(env, lh, erase.Scope(conversation=a))
    assert rep["turns"]["referencing"] == 1 and "指纹" in str(turn(env, b, 1))
    a = uid()
    talk(lh, c, a, "跟你说一声，赤松小区的门锁换成刷脸的了", plan=False)
    env.project()
    lh.local.keywords = ["赤松"]
    talk(lh, c, b2 := uid(), "赤松小区的门锁现在怎么开", plan=False)
    rep = run(env, lh, erase.Scope(conversation=a, turns=True))
    env.project()
    assert rep["turns"]["erased"] and turn(env, b2, 1) is None and everywhere(env, ["刷脸"]) == {}


def test_a_time_window_says_which_conversations_it_leaves(lh, env):              # noqa: F811
    c, a = lh.client(), uid()
    t0 = datetime.now().astimezone() - timedelta(seconds=1)
    remind(lh, c, a, "明天上午9点提醒我去青栎小区看房", "去青栎小区看房", "明天上午9点")
    env.project()
    scope = erase.Scope(t0, datetime.now().astimezone())
    rep = preview(env, scope)
    assert [x["conversation_id"] for x in rep["chats"]] == [a]
    said = "你和秘书的对话不按时间段删：这段时间里说过话的 1 个留着（" + a
    assert said in erase.text(rep) and "local-helper erase conversation --id" in erase.text(rep)
    assert said in erase.text(erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe([])))
    assert preview(env, erase.Scope(t0 - timedelta(hours=2), t0))["chats"] == []
    assert preview(env, erase.Scope(t0, datetime.now().astimezone(), source="mac:screen"))["chats"] == []
    assert [x["conversation_id"] for x in preview(env, erase.Scope(t0, datetime.now().astimezone(), source="secretary"))["chats"]] == [a]


# ───────────── 换夏令时的那一夜 ─────────────

def test_an_hour_that_comes_twice_has_to_be_spelled_out(env, tmp_path):
    z = ZoneInfo("Europe/London")
    for v in ("2026-10-25T01:00", "2026-10-25T01:59", "2026-03-29T01:30"):                # 有两个；跳过去了
        with pytest.raises(ValueError, match=r"写明是哪一个：.+\+0[01]:00 或 .+\+0[01]:00"):
            erase.local_time(v, z)
        with pytest.raises(ValueError, match="写明是哪一个"):
            cli.parse_at(v, z)
    assert erase.local_time("2026-10-25T01:00+00:00", z).timestamp() - erase.local_time("2026-10-25T01:00+01:00", z).timestamp() == 3600
    for v in ("2026-10-25T00:59", "2026-10-25T02:00", "2026-07-01T01:30", "2026-10-25"):
        assert erase.local_time(v, z).replace(tzinfo=None) == datetime.fromisoformat(v) == cli.parse_at(v, z).replace(tzinfo=None)
