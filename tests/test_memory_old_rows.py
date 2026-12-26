"""装新版以前记下的（tests/vectors/memory-before.json：照 2026-12-25 装着的那一版、走真的入口记的，话全是编的）：没有 terms、moved_from、ended、
about 的那些行。换上新版以后，记着的一条不少、照旧管着、他能看能改能去掉；那时候的改动、问过的「以后都这样吗」接着算。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_installed_rows import start, was  # noqa: F401
from test_secretary import FILL, LEARN, uid
from test_secretary_learn import corrs, fill_rules, head, learns, read
from local_helper.secretary.client import follow
from local_helper.secretary import when
from test_secretary_memory import fact, heads, say
from test_secretary_proactive import proactive

from local_helper.secretary import learn, memory, rules


@pytest.fixture()
def raw() -> str:
    """「上一周的数」是那一周的（2026-W51），挪成此刻的上一周。"""
    return (Path(__file__).parent / "vectors" / "memory-before.json").read_text().replace("2026-W51", f"{learn._week(datetime.now().astimezone()):%G-W%V}")


@pytest.fixture()
def lh(start):  # noqa: F811
    return start()


@pytest.fixture()
def old(lh, was):  # noqa: F811
    """库是那一版写的，新版在它上面起来了，他的手机是新配的一台。"""
    lh.app.sync_memory()
    return lh.client(), was


def act(lh, c, conv, text, action, *, target=None):
    def decide(prompt):
        context = json.loads(prompt.splitlines()[-1])["input"]
        seen = context["memory"]
        if target:
            # 自动候选不保证含旧资料。按编号核对当前有效版本，不能把没预载当成已删除。
            if "page" not in context:
                return dict(actions=[], question=None, read=dict(resource="memory", ids=[target], status="active"))
            page = context["page"]
            assert page["resource"] == "memory" and page["next"] is None
            assert [x["id"] for x in page["items"]] + page["missing"] == [target]
            assert all(x["current"] and x["status"] == "active" for x in page["items"])
            if page["missing"]:
                assert target not in {x["id"] for x in seen}
            seen = page["items"]
        return {"actions": [action({x["id"]: x for x in seen})], "question": None}
    lh.local.plan = decide
    lh.cloud.answers.append(["好的。"])
    try:
        assert follow(c.send(conv, uid(), text))["end"]["type"] == "done"
    finally:
        lh.local.plan = {"actions": [], "question": None}


def scheduled(lh, c, text, hour, days=1):
    def decide(memory):
        if days == 1:
            if hour == 9:
                assert "h1" not in memory
            else:
                assert memory["h1"]["rule"]["at"] == f"{hour:02}:00"
        day = datetime.now().date() + timedelta(days=days)
        schedule = dict(zone=when.local_zone(), at=f"{day}T{hour:02}:00:00", repeat=None, until=None)
        return dict(tool="remind", text=text, schedule=schedule)
    act(lh, c, uid(), text, decide, target="h1" if days == 1 else None)
    return lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text=%s ORDER BY record_seq DESC LIMIT 1", text)


def rows(env) -> int:
    return env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit')")


def test_everything_remembered_before_is_still_there_and_governs(lh, env, old):
    """那一页一条不少、一字不差、次序一样；读回文件不多写一版。管着程序的几样和以前一样；他不许的还是不许的。"""
    c, was = old
    # Let background provenance and private-value backfills finish before measuring a read.
    lh.app.fill_memory()
    n = rows(env)
    now = c.memory()
    assert [{k: m[k] for k in ("id", "kind", "line", "section", "status", "origin")} for m in now] == [
        {k: m[k] for k in ("id", "kind", "line", "section", "status", "origin")} for m in was["memory"]]
    assert [m["rule"] for m in now if m["id"] != "h2"] == [m["rule"] for m in was["memory"] if m["id"] != "h2"]
    assert rows(env) == n and Path(lh.settings.habits).read_text() == was["files"]["我的习惯.md"]
    h = heads(env)
    with env.pool.connection() as conn:
        hs, day = memory.governing(conn), datetime.now().date()
        assert {e["id"] for e in hs if memory.banned(e)} >= {"h3"}
        assert any(e.get("rule", {}) and e["rule"]["kind"] == "time" for e in hs)
        assert rules.window(hs, (9, 21), day)[0] == (8, 22) and rules.daily(hs, 5, day)[0] == 6
    assert {i: e["rule"]["kind"] for i, e in h.items() if e["rule"]} == {"h1": "time", "h6": "hours", "h7": "daily", "h9": "lead"}
    rid = scheduled(lh, c, "寄快递", 8)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 8
    c.sync("0")


def test_he_can_edit_and_drop_what_was_remembered_before(lh, env, old):
    """以前记的一条：改了的、去掉的，下一次就照改过的来；撤销去掉的那条也行。"""
    c, was = old
    lh.local.answers[FILL] = fill_rules({"没说几点的提醒都定在早上 7 点": {**rules.NONE, "kind": "time", "at": "07:00"}})
    c.rewrite("h1", "没说几点的提醒都定在早上 7 点")
    read(lh)
    rid = scheduled(lh, c, "寄快递", 7)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 7
    c.rewrite("h1", None)
    rid = scheduled(lh, c, "洗车", 9)
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 9
    c.rewrite("h3", None)
    assert "h3" not in {m["id"] for m in c.memory()} and "别给房东打电话" not in Path(lh.settings.habits).read_text()
    # 搬家：以前记的一条被换掉，成了以前的，那一页照旧看得到
    say(lh, c, "我搬到约克了", [fact("住在约克", "住处和联系方式", ("约克", "地点"), replaces="f3")])
    h = heads(env)
    assert (h["f3"]["status"], h["f3"]["replaced_by"]) == ("replaced", "f5") and h["f5"]["status"] == "active"
    assert "住在约克" in Path(lh.settings.about_me).read_text()


def test_the_card_asked_before_can_still_be_answered(lh, env, old):
    """装以前问出去、还没答的那张：答「是」照旧记成习惯；答过不是的，同样的不再问。写好了还没发出去的那张，装上以后的头一次心跳就问（这几张是现在的样子：test_installed_rows.was）；
    那一版写的上一周的数里没有推后的（pushed），也不耽误。"""
    c, was = old
    (card,) = [x for x in learns(env) if x["status"] == "asked"]
    got = c.learn(card["learn_id"], answer="yes")
    assert got["status"] == "yes" and heads(env)[got["habit_id"]]["line"] == "家里的事不用跟进"
    assert "家里的事不用跟进" in Path(lh.settings.habits).read_text()
    n = len(proactive(env, "learn"))
    lh.local.answers[LEARN] = {"habit": "没说几点的提醒都定在上午 10 点"}
    now = datetime.now().astimezone().replace(hour=12, minute=0)
    for _ in range(2):
        lh.beat(now)
    assert not proactive(env, "job_failed") and [m["text"].split("以后都这样吗：")[-1].split("（是：")[0] for m in proactive(env, "learn")[n:]] == ["修东西的事晚上再问我"]
    assert [x["status"] for x in learns(env) if x["line"] == "修东西的事晚上再问我"] == ["asked"]
    # 装上以后他又改一处，照样看
    rid = scheduled(lh, c, "修门铃", 8, days=2)
    c.rewrite("f3", "住在约克")
    seen = env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.learn'")
    c.reminder(rid, due_ms=head(env, rid)["due_ms"] + 7_200_000)
    c.undo("f1", "妹妹叫佟芷兮")
    lh.beat(now)
    assert not proactive(env, "job_failed") and env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.learn'") > seen


def test_changes_from_before_count_with_new_ones(lh, env, old):
    """以前的改动记录看得到、撤得掉；新的改动接着记。"""
    c, was = old
    before = {k["correction_id"] for k in corrs(env)}
    assert len(before) == len({r["ext_id"] for r in was["tables"]["records"] if r["kind"] == "chat.correction"})
    conv = was["conversation"]
    def forget(memory):
        assert memory["f1"]["line"] == "妹妹叫佟芷兮"
        return dict(tool="forget", target="f1", version=memory["f1"]["version"])
    act(lh, c, conv, "妹妹那条不对", forget, target="f1")
    assert heads(env)["f1"]["status"] == "removed" and len(corrs(env)) == len(before) + 1
    (k,) = [k for k in corrs(env) if k["correction_id"] not in before]
    c.correction(k["correction_id"], status="undone")
    assert heads(env)["f1"]["status"] == "active"
