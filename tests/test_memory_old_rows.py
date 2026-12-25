"""装新版以前记下的（tests/vectors/memory-before.json：照 2026-12-25 装着的那一版、走真的入口记的，话全是编的）：没有 terms、moved_from、ended、
about 的那些行。换上新版以后，记着的一条不少、照旧管着、他能看能改能去掉；那时候的改动、问过的「以后都这样吗」接着算。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_secretary import FILL, LEARN, uid
from test_secretary_learn import corrs, fill_rules, head, learns, lh, read, remind, talk  # noqa: F401
from test_secretary_memory import fact, heads, say
from test_secretary_proactive import proactive

from local_helper.secretary import SERVER, ledger, memory, rules

DAY = 86_400_000


@pytest.fixture()
def old(lh, env):
    """库里是那一版写的（整天整天地挪到今天，时间照旧；手机换成这一台），两个文件和它写出去过哪几版也是。"""
    raw = (Path(__file__).parent / "vectors" / "memory-before.json").read_text()
    c, was = lh.client(), json.loads(raw)
    on = -(-(ledger.now_ms() - was["now_ms"]) // DAY) * DAY - DAY                  # 都在此刻以前

    def moved(x):
        if isinstance(x, dict):
            return {k: v + first - 1 if k in ("seq", "since") and v is not None else moved(v) for k, v in x.items()}      # 出处里的记录编号
        if isinstance(x, list):
            return [moved(v) for v in x]
        if isinstance(x, int) and not isinstance(x, bool) and x > 1_700_000_000_000:
            return x + on
        return str(int(x) + on) if isinstance(x, str) and len(x) == 13 and x.isdigit() else c.device_id if x in phones else x
    phones = {r["device_id"] for r in was["rows"]} - {SERVER, "dev_gateway"}
    with env.pool.connection() as conn:
        first = conn.execute("SELECT coalesce(max(seq), 0) + 1 AS n FROM records").fetchone()["n"]
        for r in was["rows"]:
            row = moved({k: v for k, v in r.items() if k not in ("seq", "device_id")})
            assert ledger.append(conn, lh.ctx.blobs, moved(r["device_id"]), [row], 1 << 20) == [r["seq"] + first - 1]
        conn.execute("DELETE FROM memory_exports")
        conn.execute("INSERT INTO memory_exports SELECT * FROM jsonb_populate_recordset(NULL::memory_exports, %s::jsonb)", (json.dumps(was["exports"]),))
    Path(lh.settings.about_me).write_text(was["files"]["about_me"])
    Path(lh.settings.habits).write_text(was["files"]["habits"])
    lh.app.sync_memory()
    return c, was


def rows(env) -> int:
    return env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit')")


def test_everything_remembered_before_is_still_there_and_governs(lh, env, old):
    """那一页一条不少、一字不差、次序一样；读回文件不多写一版。管着程序的几样和以前一样；他不许的还是不许的。"""
    c, was = old
    n = rows(env)
    now = c.memory()
    assert [{k: m[k] for k in ("id", "kind", "line", "section", "status", "origin")} for m in now] == [
        {k: m[k] for k in ("id", "kind", "line", "section", "status", "origin")} for m in was["memory"]]
    assert [m["rule"] for m in now if m["id"] != "h2"] == [m["rule"] for m in was["memory"] if m["id"] != "h2"]
    assert rows(env) == n and Path(lh.settings.habits).read_text() == was["files"]["habits"]
    h = heads(env)
    with env.pool.connection() as conn:
        hs, day = memory.governing(conn), datetime.now().date()
        assert {e["id"] for e in hs if memory.banned(e)} >= {"h3"}
        ways = rules.clocks(hs)
        assert ways.about is not None
        assert rules.window(hs, (9, 21), day)[0] == (8, 22) and rules.daily(hs, 5, day)[0] == 6
    assert {i: e["rule"]["kind"] for i, e in h.items() if e["rule"]} == {"h1": "time", "h6": "hours", "h7": "daily", "h9": "lead"}
    rid = remind(lh, c, uid(), "明天提醒我寄快递", "寄快递", "明天")
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 8
    c.sync("0")


def test_he_can_edit_and_drop_what_was_remembered_before(lh, env, old):
    """以前记的一条：改了的、去掉的，下一次就照改过的来；撤销去掉的那条也行。"""
    c, was = old
    lh.local.answers[FILL] = fill_rules({"没说几点的提醒都定在早上 7 点": {**rules.NONE, "kind": "time", "at": "07:00"}})
    c.rewrite("h1", "没说几点的提醒都定在早上 7 点")
    read(lh)
    rid = remind(lh, c, uid(), "明天提醒我寄快递", "寄快递", "明天")
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 7
    c.rewrite("h1", None)
    rid = remind(lh, c, uid(), "明天提醒我洗车", "洗车", "明天")
    assert datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).hour == 9
    c.rewrite("h3", None)
    assert "h3" not in {m["id"] for m in c.memory()} and "别给房东打电话" not in Path(lh.settings.habits).read_text()
    # 搬家：以前记的一条被换掉，成了以前的，那一页照旧看得到
    say(lh, c, "我搬到约克了", [fact("住在约克", "住处和联系方式", ("约克", "地点"), replaces="f3")])
    h = heads(env)
    assert (h["f3"]["status"], h["f3"]["replaced_by"]) == ("replaced", "f5") and h["f5"]["status"] == "active"
    assert "住在约克" in Path(lh.settings.about_me).read_text()


def test_the_card_asked_before_can_still_be_answered(lh, env, old):
    """装以前问出去、还没答的那张：答「是」照旧记成习惯；答过不是的，同样的不再问。"""
    c, was = old
    (card,) = [x for x in learns(env) if x["status"] == "asked"]
    got = c.learn(card["learn_id"], answer="yes")
    assert got["status"] == "yes" and heads(env)[got["habit_id"]]["line"] == "家里的事不用跟进"
    assert "家里的事不用跟进" in Path(lh.settings.habits).read_text()
    n = len(proactive(env, "learn"))
    lh.local.answers[LEARN] = {"habit": "没说几点的提醒都定在上午 10 点"}
    lh.beat(datetime.now().astimezone().replace(hour=12, minute=0))
    assert len(proactive(env, "learn")) == n


def test_changes_from_before_count_with_new_ones(lh, env, old):
    """以前的改动记录看得到、撤得掉；新的改动接着记。"""
    c, was = old
    before = {k["correction_id"] for k in corrs(env)}
    assert len(before) == len({r["ext_id"] for r in was["rows"] if r["kind"] == "chat.correction"})
    conv = was["conversation"]
    talk(lh, c, conv, "妹妹那条不对", [{"target": "f1", "action": "undo"}])
    assert heads(env)["f1"]["status"] == "removed" and len(corrs(env)) == len(before) + 1
    (k,) = [k for k in corrs(env) if k["correction_id"] not in before]
    c.correction(k["correction_id"], status="undone")
    assert heads(env)["f1"]["status"] == "active"
