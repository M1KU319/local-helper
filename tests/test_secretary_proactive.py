"""秘书的“主动”（docs/秘书后台.md）：明说的提醒、推断的跟进、心跳（系统检查、检查清单、每天 3 条），
停止马上生效，和入口复查后补的几处。真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端、APNs 是假服务。话全是编的。"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from basalt import MISTRAL, QWEN, Basalt, listing
from conftest import VISION_MODEL
from decision_fixture import apply, terminal
from psycopg.types.json import Jsonb
from test_agent_kernel import plan
from test_secretary import CHECK, FOLLOWUP, INFERRED, LOCAL_ANSWER, Lh, uid

from local_helper import auth, ingest
from local_helper.config import ROOT, Settings
from local_helper.errors import where
from local_helper.models import Choice
from local_helper.secretary import AUDIT_ASKED, AUDIT_CORRECT, INBOX, REMINDER, SERVER, cli, consent, heartbeat, ledger, rules, when
from local_helper.secretary.client import ApiError, follow
from local_helper.secretary.checklist import TEMPLATE
from local_helper.secretary.heartbeat import Health
from local_helper.secretary.keys import Keys
from local_helper.secretary.server import Entrance
from local_helper.vision import BadAnswer, ModelChoiceUnreadable, ModelUnavailable, Silent

SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def local(y, mo, d, h, mi=0) -> datetime:
    """这台 Mac 的时区里的一个时刻。"""
    return datetime(y, mo, d, h, mi).astimezone()


def proactive(env, reason: str | None = None) -> list[dict]:
    rows = env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.proactive'")
    return [r for r in rows if reason is None or r.get("reason") == reason]          # 彻底删了的内容是空的


def reminders(env) -> list[dict]:
    """每条提醒的当前版本。"""
    return env.scalar("SELECT coalesce(json_agg(p ORDER BY p->>'created_ms'), '[]') FROM (SELECT DISTINCT ON (ext_id) payload p"
                      " FROM records WHERE kind = 'chat.reminder' ORDER BY ext_id, t_captured DESC, seq DESC) x")


def outgoing_user(lh) -> str:
    """最近一次发给云端的那条用户消息（外发前做过 NFKC，比的时候把要找的也做一下：nk）。"""
    return lh.cloud.bodies[-1]["messages"][-1]["content"]


def nk(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def test_calendar_for_the_model():
    got = when.calendar(datetime(2026, 12, 9, 14, 20))
    assert got.startswith("上周：周一 11-30、") and "这周：周一 12-07、周二 12-08、周三 12-09" in got and got.endswith("周日 12-20")


def test_the_question_is_read_on_the_clock_where_he_is(lh, env):
    """他在外地问「昨天」：查的是他那里的昨天，不是 Mac 这里的。"""
    c, conv, t0 = lh.client(), uid(), datetime.now(SHANGHAI)
    day = (t0 - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    lh.local.span = (f"{day:%Y-%m-%dT%H:%M}", f"{day + timedelta(days=1):%Y-%m-%dT%H:%M}")
    lh.cloud.answers.append(["没查到。"])
    assert follow(c.send(conv, uid(), "昨天我看了什么", tz="Asia/Shanghai"))["end"]["type"] == "done"
    plan = env.scalar("SELECT payload->'plan' FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY seq DESC LIMIT 1", f"{conv}/1")
    assert datetime.fromisoformat(plan["from"]) == day and datetime.fromisoformat(plan["to"]) == day+timedelta(days=1)


# ───────────── 明说的提醒 ─────────────

def remind_at(text, at, repeat=None, until=None):
    schedule = dict(at=at.isoformat(), zone=at.tzinfo.key, repeat=repeat, until=until and until.isoformat())
    return dict(tool="remind", text=text, schedule=schedule)


def test_asked_reminder_is_made_with_the_time_computed_here(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    want = (datetime.now(SHANGHAI) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    lh.local.plan = dict(plan(remind_at("给张三打电话", want)).model_dump(), supplement=True)
    lh.cloud.answers.append(["好的，明天上午 9 点提醒你。"])
    conv = uid()
    st = follow(c.send(conv, uid(), "明天上午 9 点提醒我给张三打电话", tz="Asia/Shanghai"))
    assert st["end"]["type"] == "done"
    rem = [i["reminder"] for i in c.sync("0")["items"] if i["type"] == "reminder"]
    assert len(rem) == 1
    r = rem[0]
    assert (r["text"], r["due_ms"], r["tz"], r["origin"], r["turn"], r["status"], r["conversation_id"]) == (
        "给张三打电话", int(want.timestamp() * 1000), "Asia/Shanghai", "asked", 1, "active", conv)
    # 发给云端的那条用户消息后面有本机备注，也换了代号（词典里有张三）
    sent = outgoing_user(lh)
    assert "本机备注" in sent and "已建提醒" in sent and nk(f"{want.month} 月 {want.day} 日") in sent and "09:00" in sent
    assert "张三" not in sent and "<人物1>打电话" in sent
    # 结构化决定、写入证据与用户可见记录一致，留底不进同步。
    p = reminders(env)[0]
    assert p["when"] == want.isoformat() and p["how"]["planner"] and p["model"] and p["prompt"]
    a = env.scalar("SELECT payload FROM records WHERE kind = %s", AUDIT_ASKED)
    assert a["made"][0]["what"] == "给张三打电话"
    fixed = env.scalar("SELECT payload FROM records WHERE kind = %s", AUDIT_CORRECT)
    assert fixed["found"][0]["raw"] == lh.local.moves[0] == apply(lh.local.plan)
    assert fixed["result"]["evidence"]["effects"][0]["id"] == p["reminder_id"]
    assert all(i["type"] in ("conversation", "message", "turn", "reminder") for i in c.sync("0")["items"])
    gw = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1")
    assert "已建提醒" in gw["local_note"] and gw["took_ms"]["note"] >= 0
    # 建的时候不推送（到点才推）
    time.sleep(0.3)
    assert lh.apns.got == []
    # 留底不进检索、向量、时间序列
    env.project()
    for table in ("search_docs", "chunks", "ts_points"):
        assert env.scalar(f"SELECT count(*) FROM {table} WHERE kind LIKE 'audit.%%'" if table != "ts_points" else
                          "SELECT count(*) FROM ts_points t JOIN records r ON r.seq = t.record_seq"
                          " WHERE r.kind LIKE 'audit.%%'") == 0


def test_unclear_time_waits_for_the_next_message(lh, env):
    c, conv = lh.client(), uid()
    ask = "什么时候提醒你交报告？"
    lh.local.plan = plan(question=ask).model_dump()
    lh.cloud.answers += [["收到"], ["好的。"], ["嗯。"]]
    assert ask in follow(c.send(conv, uid(), "记得提醒我交报告"))["end"]["message"]["text"]
    assert reminders(env) == []
    want = (datetime.now(SHANGHAI)+timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    history = []

    def decide(prompt):
        history.extend(json.loads("{" + prompt.split("\n{")[-1])["input"]["history"])
        return dict(plan(remind_at("交报告", want)).model_dump(), supplement=True)

    lh.local.plan = decide
    follow(c.send(conv, uid(), "明天下午3点吧"))
    assert history[0]["question"] == ask and history[0]["user"] == "记得提醒我交报告"
    r, = reminders(env)
    assert r["text"] == "交报告" and r["turn"] == 2 and r["due_ms"] == ledger.ms(want)
    assert "已建提醒" in outgoing_user(lh)
    lh.local.plan = plan().model_dump()
    follow(c.send(conv, uid(), "谢谢"))
    assert len(reminders(env)) == 1 and "本机备注" not in outgoing_user(lh)


def test_made_up_time_and_repeats(lh, env):
    """同一批次的明确时间、重复规则和待澄清事项，分别核对持久化及用户可见结果。"""
    c = lh.client()
    tomorrow = (datetime.now(SHANGHAI)+timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    until = tomorrow.replace(hour=22)+timedelta(days=6)
    ask = "喝水每隔多久提醒一次？"
    lh.local.plan = plan(remind_at("吃药", tomorrow, "daily"),
                         remind_at("背单词", tomorrow.replace(hour=22), "daily", until),
                         remind_at("开会", tomorrow.replace(hour=15)), question=ask).model_dump()
    lh.local.plan["supplement"] = True
    lh.cloud.answers.append(["好"])
    end = follow(c.send(uid(), uid(), "明起每天早上八点吃药、晚上十点背单词一周，经常喝水，还有明天下午三点开会"))["end"]
    made = {r["text"]: r for r in reminders(env)}
    assert set(made) == {"吃药", "背单词", "开会"} and ask in end["message"]["text"]
    pill = made["吃药"]
    assert pill["repeat"]["text"] == "每天 08:00" and pill["repeat"]["until_ms"] is None
    assert pill["due_ms"] == ledger.ms(tomorrow) and pill["repeat"]["rule"].endswith("RRULE:FREQ=DAILY")
    assert made["背单词"]["repeat"]["text"].startswith("每天 22:00，到 ") and made["背单词"]["repeat"]["until_ms"] == ledger.ms(until)
    assert made["开会"]["due_ms"] == ledger.ms(tomorrow.replace(hour=15))
    note = outgoing_user(lh)
    assert all(x in note for x in ("吃药", "背单词", "开会")) and "喝水" not in note
    rem = {i["reminder"]["text"]: i["reminder"] for i in c.sync("0")["items"] if i["type"] == "reminder"}
    assert rem["吃药"]["repeat"]["text"] == "每天 08:00" and rem["吃药"]["due_ms"] == ledger.ms(tomorrow)


def test_invalid_plan_is_told_and_never_claims_a_write(lh, env):
    c = lh.client()
    forged = terminal(forged=True)
    lh.local.decision = lambda _: forged
    lh.cloud.answers.append(["提醒未创建。"])
    end = follow(c.send(uid(), uid(), "提醒我一下"))["end"]
    assert end["type"] == "error" and reminders(env) == []
    assert "未执行" in end["detail"] and "待补充" in end["detail"] and "invalid_schema" not in end["detail"]
    assert not lh.cloud.bodies
    audit = env.scalar("SELECT payload FROM records WHERE kind = %s", AUDIT_CORRECT)
    assert audit["result"]["code"] == "invalid_schema" and audit["outcome"]["effects"] == []
    assert audit["found"][0]["raw"] == forged


def test_screening_failure_is_told_once_a_day(lh, env):
    """单独验证后台错误去重、无原文的通知及收件箱。前台格式错误由本轮回执报告。"""
    c = lh.client()
    lh.now = datetime.now().astimezone().replace(hour=12)
    c.push_token("ab" * 32)
    failure = BadAnswer("无效格式", "私人原始输出")
    lh.app.job_error("asked", "筛提醒", failure)
    m, = proactive(env, "job_failed")
    assert m["conversation_id"] == INBOX and m["problem"] == "job:asked" and "筛提醒" in m["text"]
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    assert push["title"] == "秘书" and push["body"] == "筛提醒出错了：本地模型的回答格式不对"
    assert m["text"] == "筛提醒出错了：本地模型的回答格式不对，这一次没做成。详细的在 secretary.log 和总账的留底里。"
    convs = [i["conversation"] for i in c.sync("0")["items"] if i["type"] == "conversation"]
    assert {"id": INBOX, "title": "秘书"} in [{"id": x["id"], "title": x["title"]} for x in convs]
    lh.app.job_error("asked", "筛提醒", failure)
    assert len(proactive(env, "job_failed")) == 1


# ───────────── 推断的跟进 ─────────────

def inferred(env, what: str, due: datetime, conv: str | None = None, turn: int = 1) -> str:
    """直接建一条推断的跟进。"""
    rid = str(uuid.uuid4())
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": conv or str(uuid.uuid4()), "text": what, "due_ms": int(due.timestamp() * 1000),
            "tz": "Europe/London", "status": "active", "fired_ms": None, "turn": turn, "created_ms": ledger.now_ms() - 60_000,
            "origin": "inferred", "when": "明天上午", "how": {}, "repeat": None, "model": "m", "prompt": "inferred-1",
            "seen": consent.pack({(conv, turn)} if conv else set())}, ledger.now_ms())], 1 << 20)
    return rid


def test_inferred_followup_is_silent_then_checked(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    at = (datetime.now().astimezone()+timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    lh.local.answers[INFERRED] = {"followups": [{"what": "报告交了没有", "when": at.isoformat(), "segment": 0}]}
    lh.cloud.answers.append(["加油。"])
    conv = uid()
    follow(c.send(conv, uid(), "下周三要交报告，还没开始写"))
    r = lh.wait(lambda: [x for x in reminders(env) if x["origin"] == "inferred"])[0]
    assert (r["text"], r["turn"], r["conversation_id"], r["status"]) == ("报告交了没有", 1, conv, "active")
    assert "下周三要交报告" in lh.local.asked(INFERRED)[-1]
    time.sleep(0.3)
    assert lh.apns.got == [] and proactive(env) == []               # 建的时候不发消息、不推送
    rem = [i["reminder"] for i in c.sync("0")["items"] if i["type"] == "reminder"][-1]
    assert rem["origin"] == "inferred" and rem["turn"] == 1
    with env.pool.connection() as conn:
        from local_helper.secretary import AUDIT_INFERRED
        receipt = ledger.head(conn, AUDIT_INFERRED, conv + "/1")["payload"]
        assert receipt["items"] == [dict(tool="followup", id=rem["id"], status="executed")]
        assert receipt["effects"] == [dict(tool="followup", id=rem["id"], created=True)]
    lh.local.answers[INFERRED] = {"followups": []}
    # 用户在后来的消息里说已经交了：到点前心跳看一眼，悄悄标完成
    lh.cloud.answers.append(["好的"])
    follow(c.send(conv, uid(), "报告交了"))
    due = datetime.fromtimestamp(r["due_ms"] / 1000).astimezone()
    lh.local.answers[FOLLOWUP] = {"done": True, "message": "", "alert": ""}
    lh.beat(due.replace(hour=10))
    assert "报告交了" in lh.local.asked(FOLLOWUP)[-1] and "下周三要交报告" in lh.local.asked(FOLLOWUP)[-1]
    assert [x["status"] for x in reminders(env) if x["origin"] == "inferred"] == ["done"]
    assert proactive(env) == [] and lh.apns.got == []
    assert env.scalar("SELECT payload->>'decision' FROM records WHERE kind = 'audit.followup'") == "done"
    # 另一条没办：发一条（reason followup，带 reminder_id），推送用模型写的摘要
    rid = inferred(env, "面试怎么样了", due - timedelta(hours=1), conv)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "昨天的面试怎么样？", "alert": "面试怎么样"}
    lh.beat(due.replace(hour=10, minute=30))
    (m,) = proactive(env, "followup")
    assert (m["text"], m["reminder_id"], m["conversation_id"], m["summary"]) == ("昨天的面试怎么样？", rid, conv, "面试怎么样")
    assert c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])["body"] == "面试怎么样"
    assert [x["fired_ms"] for x in reminders(env) if x["reminder_id"] == rid][0]


def test_cancelled_followup_is_context_not_a_veto(lh, env):
    """不同来源可提出同名同刻的独立跟进，已取消的任务保留原状态。"""
    c, first, later = lh.client(), uid(), uid()
    item = dict(segment=0, what="归档回执", when="2042-05-08T17:13:14")
    lh.local.answers[INFERRED] = {"followups": [item]}
    lh.cloud.answers += [["好"], ["好"]]
    follow(c.send(first, uid(), "蓝色档案下周会有回执。", tz="Asia/Shanghai"))
    old, = lh.wait(lambda: reminders(env))
    c.reminder(old["reminder_id"], status="cancelled")
    follow(c.send(later, uid(), "另一份绿色档案下周也会有回执。", tz="Asia/Shanghai"))
    lh.wait(lambda: len(reminders(env)) == 2)
    by_conv = {r["conversation_id"]: r for r in reminders(env)}
    assert by_conv[first]["status"] == "cancelled" and by_conv[later]["status"] == "active"
    assert by_conv[first]["text"] == by_conv[later]["text"] == "归档回执"
    assert by_conv[first]["due_ms"] == by_conv[later]["due_ms"] and not proactive(env)
    data = json.loads("{" + lh.local.asked(INFERRED)[-1].split("\n{")[-1])["input"]
    assert [(r["id"], r["text"]) for r in data["cancelled"]] == [(old["reminder_id"], "归档回执")]


def test_followup_changed_while_the_model_is_asked(lh, env):
    """到点的跟进在问模型的那一会儿里你改了它（内容、时间、取消）：问完什么都不写，你的改动留着；下一次心跳照新的来。"""
    c = lh.client()
    conv, now = uid(), datetime.now().astimezone()
    day = (now + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
    head = lambda rid: [x for x in reminders(env) if x["reminder_id"] == rid][0]     # noqa: E731
    for change, done in (({"due_ms": int((day + timedelta(days=5)).timestamp() * 1000)}, False), ({"status": "cancelled"}, True)):
        rid = inferred(env, "报告交了没有", day - timedelta(hours=1), conv)

        def answer(prompt: str) -> dict:
            c.reminder(rid, **change)
            return {"done": done, "message": "" if done else "报告交了吗？", "alert": "" if done else "报告"}
        lh.local.answers[FOLLOWUP] = answer
        lh.beat(day)
        r = head(rid)
        assert {k: r[k] for k in change} == change and r["fired_ms"] is None and proactive(env, "followup") == []
        assert env.scalar("SELECT payload->>'decision' FROM records WHERE kind = 'audit.followup' ORDER BY seq DESC LIMIT 1") == "changed"
        lh.local.answers[FOLLOWUP] = {"done": False, "message": "报告交了吗？", "alert": "报告"}
        lh.beat(day + timedelta(minutes=30))
        assert proactive(env, "followup") == []                       # 改到五天后、取消了的：不问
    lh.beat(day + timedelta(days=5, minutes=30))
    assert [m["text"] for m in proactive(env, "followup")] == ["报告交了吗？"]


def test_daily_limit_window_and_the_next_day(lh, env):
    lh.client()
    day = datetime.now().astimezone() + timedelta(days=2)
    morning = day.replace(hour=10, minute=0, second=0, microsecond=0)
    rids = [inferred(env, f"跟进第 {i} 件事", morning - timedelta(hours=1, minutes=i)) for i in range(4)]
    lh.beat(morning.replace(hour=22))                                # 时段之外：什么都不做
    assert proactive(env) == [] and lh.local.asked(FOLLOWUP) == []
    lh.beat(morning)
    assert len(proactive(env, "followup")) == 3                      # 4 条到点只发 3 条
    lh.beat(morning + timedelta(minutes=30))
    assert len(proactive(env, "followup")) == 3
    # 明说的提醒到点照发，不占名额
    cli.remind(env.pool, lh.settings, "交房租", within="1s")
    lh.wait(lambda: proactive(env, "reminder"))
    lh.beat(morning + timedelta(days=1))                             # 第二天：剩下的那条发出去
    assert [m["reminder_id"] for m in proactive(env, "followup")] == rids[::-1]   # 先到的先发；第 0 件最晚到


# ───────────── 心跳：系统检查 ─────────────

def outages(env) -> list[dict]:
    """说过的后台毛病（job_failed）每一条现在的样子，先说的在前。"""
    return env.scalar("SELECT coalesce(json_agg(p ORDER BY first), '[]') FROM (SELECT DISTINCT ON (ext_id) payload p,"
                      " min(seq) OVER (PARTITION BY ext_id) AS first FROM records WHERE kind = 'chat.proactive'"
                      " AND payload->>'reason' = 'job_failed' ORDER BY ext_id, seq DESC) x")


def test_an_outage_is_told_once_and_then_marked_fixed(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    start = local(2027, 3, 1, 10)                                     # 入口起来时
    lh.app.started = start
    lh.down = {"local-helper.api"}
    lh.beat(start)
    assert outages(env) == []                                        # 拿不准的（常驻任务不在跑）要连着 25 分钟以上
    lh.beat(start + timedelta(minutes=5))                            # 中间手工跑一次也不提前说
    assert outages(env) == []
    lh.beat(start + timedelta(minutes=30))
    (m,) = outages(env)
    assert m["problem"] == "service:local-helper.api" and m["fixed_ms"] is None and m["since_ms"] == ledger.ms(start)
    assert m["text"] == ("常驻任务 local-helper.api 从 3 月 1 日 10:00 起没在干活，用 launchctl print gui/$(id -u)/local-helper.api "
                         "看它的状态，日志在 data/logs/ 下。")
    assert m["summary"] == "常驻任务 local-helper.api 从 3 月 1 日 10:00 起没在干活"
    lh.wait(lambda: len(lh.apns.got) == 1)
    said = c.sync("0")
    (was,) = [i["message"] for i in said["items"] if i["type"] == "message"]
    assert was["fixed_ms"] is None and was["created_ms"] == ledger.ms(start + timedelta(minutes=30))
    # 没好：同一天、隔天都不再说，也不改那一条
    lh.beat(start + timedelta(minutes=60))
    for day in (1, 2, 3):
        lh.beat(start + timedelta(days=day))
    assert len(proactive(env, "job_failed")) == 1
    b = env.scalar("SELECT payload->'health' FROM records WHERE kind = 'audit.beat' ORDER BY seq DESC LIMIT 1")
    assert b["told"] == b["fixed"] == b["watching"] == [] and [x["problem"] for x in b["known"]] == ["service:local-helper.api"]
    # 好了：同一条写成好了的，时刻、位置还认头一次说的；不另发，不推送
    lh.down = set()
    lh.beat(start + timedelta(days=3, minutes=30))
    (m,) = outages(env)
    assert m["text"] == "常驻任务 local-helper.api 3 月 1 日 10:00 到 3 月 4 日 10:30 没在干活，现在好了。"
    assert m["fixed_ms"] == ledger.ms(start + timedelta(days=3, minutes=30)) and m["since_ms"] == ledger.ms(start)
    (now,) = [i["message"] for i in c.sync(said["cursor"])["items"] if i["type"] == "message"]
    assert now["id"] == was["id"] and now["seq"] > was["seq"] and now["created_ms"] == was["created_ms"]
    assert now["text"] == m["text"] and now["fixed_ms"] == m["fixed_ms"]
    lh.beat(start + timedelta(days=3, minutes=60))                   # 好着：什么都不写
    assert len(proactive(env, "job_failed")) == 2 and len(lh.apns.got) == 1
    # 以后又断：另说一条，推送
    lh.down = {"local-helper.api"}
    lh.beat(start + timedelta(days=5))
    lh.beat(start + timedelta(days=5, minutes=30))
    assert [bool(x["fixed_ms"]) for x in outages(env)] == [True, False]
    lh.wait(lambda: len(lh.apns.got) == 2)


def test_model_down_again_the_same_day_reuses_the_message(lh, env):
    lh.client().push_token("ab" * 32)
    t = local(2027, 3, 1, 10)
    lh.app.started = t
    lh.local.down = True
    lh.beat(t)
    assert outages(env) == []                                        # 入口起来后头 10 分钟不算，之后连不上 30 分钟才说
    lh.beat(t + timedelta(minutes=30))
    assert outages(env) == []
    lh.beat(t + timedelta(minutes=60))
    (m,) = outages(env)
    assert m["problem"] == "model" and m["summary"] == "Windows 那台的本地模型从 3 月 1 日 10:00 起用不了"
    lh.local.down = False
    lh.beat(t + timedelta(minutes=90))
    (m,) = outages(env)
    assert m["text"] == "Windows 那台的本地模型 3 月 1 日 10:00 到 11:30 用不了，现在好了。"
    # 同一天又断：没到 30 分钟，那一条还是好了的；到了就接着用它，从新的时刻算起
    lh.local.down = True
    lh.beat(t + timedelta(minutes=240))
    (m,) = outages(env)
    assert m["fixed_ms"]
    lh.beat(t + timedelta(minutes=270))
    (again,) = outages(env)
    assert again["message_id"] == m["message_id"] and again["fixed_ms"] is None
    assert again["since_ms"] == ledger.ms(t + timedelta(minutes=240)) and "从 3 月 1 日 14:00 起用不了" in again["text"]
    assert again["created_ms"] == ledger.ms(t + timedelta(minutes=60))
    lh.beat(t + timedelta(days=1))                                   # 隔天还断着：还是那一条
    assert len(outages(env)) == 1
    lh.wait(lambda: lh.apns.got)
    assert len(lh.apns.got) == 1                                     # 一共只推送过一次


def test_an_outage_goes_on_after_a_restart(env, tmp_path):
    lh = Lh(env, tmp_path)
    t = local(2027, 3, 1, 10)
    lh.app.started = t
    lh.local.down, lh.down = True, {"com.screenpipe.agent"}
    with env.pool.connection() as conn:                              # 停着的投影器：后面有记录，不往前走
        conn.execute("INSERT INTO projections (name, version, cursor_seq) VALUES ('fake', 1, 0)")
    cli.remind(env.pool, lh.settings, "一个月后的事", within="30d")
    for m in (0, 30, 60):
        lh.beat(t + timedelta(minutes=m))

    def said() -> list[dict]:                                        # 问模型时回的是哪一句，重启以后可以不一样：别的都一样
        return [{k: x.get(k) for k in ("message_id", "problem", "summary", "since_ms", "fixed_ms")} for x in outages(env)]
    before = said()
    assert {x["problem"] for x in before} == {"service:com.screenpipe.agent", "model", "projector:fake"}
    lh.stop()
    (tmp_path / "again").mkdir()
    lh = Lh(env, tmp_path / "again")
    try:
        lh.app.started = t + timedelta(days=1)
        lh.local.down, lh.down = True, {"com.screenpipe.agent"}
        for m in (0, 30, 60, 90):                                    # 刚起来还不能算断的那一会儿：说过的那条不动，也不当好了
            lh.beat(t + timedelta(days=1, minutes=m))
        assert said() == before
        lh.local.down, lh.down = False, set()
        with env.pool.connection() as conn:
            conn.execute("UPDATE projections SET cursor_seq = 1 WHERE name = 'fake'")
        lh.beat(t + timedelta(days=1, minutes=120))
        assert {x["text"] for x in outages(env)} == {
            "常驻任务 com.screenpipe.agent 3 月 1 日 10:00 到 3 月 2 日 12:00 没在干活，现在好了。",
            "Windows 那台的本地模型 3 月 1 日 10:00 到 3 月 2 日 12:00 用不了，现在好了。",
            "投影器 fake 3 月 1 日 10:00 到 3 月 2 日 12:00 停着，现在好了。"}
    finally:
        lh.stop()


def standing(env, *names: str, at: int = 0, **state) -> None:
    """这几个投影器走到第 at 条；state：后台活的状态。"""
    with env.pool.connection() as conn:
        for name in names:
            conn.execute("INSERT INTO projections (name, version, cursor_seq, state) VALUES (%s, 1, %s, %s)"
                         " ON CONFLICT (name) DO UPDATE SET cursor_seq = EXCLUDED.cursor_seq, state = EXCLUDED.state", (name, at, json.dumps(state)))


def test_a_collector_that_stands_still_or_lost_something_is_told(lh, env):
    """采集器停住了、有收不进来的：进程还在，新数据一条没有，也说；好了改成好了的。丢了的找不回来，说一共几个，说过的不再说。"""
    t = local(2027, 3, 1, 10)

    def mark(**late) -> None:
        env.w.upload([], {}, cursors={"mac:screen": {"frame_id": 8, **late}, "mail:me@example.com": {"INBOX": {"uid": 5}}})
    mark(late={"frame_id": {"down": {"from": 9, "why": "编的：500", "day": "2027-03-01", "ids": [9]}}})
    for m in (0, 30, 60):
        lh.beat(t + timedelta(minutes=m))
    (m,) = outages(env)
    assert m["problem"] == "collector:mac:screen" and m["fixed_ms"] is None
    assert m["text"].startswith("采集器 mac:screen 从 3 月 1 日 10:00 起有收不进来的，") and "local-helper status" in m["text"]
    mark(lost={"frame_id": {"n": 2, "last": 9, "why": "编的：500", "day": "2027-03-01"}})
    lh.beat(t + timedelta(minutes=90))
    assert [x["text"] for x in outages(env)] == [
        "采集器 mac:screen 3 月 1 日 10:00 到 11:30 有收不进来的，现在好了。",
        "采集器 mac:screen 有丢了、找不回来的。frame_id 丢了 2 个，最后一个是第 9 个（2027-03-01）：编的：500。"]
    restart(lh)
    lh.beat(t + timedelta(days=1))
    assert len(outages(env)) == 2
    mark(lost={"frame_id": {"n": 5, "last": 30, "why": "编的：500", "day": "2027-03-02"}, "ui_event_id": {"n": 1, "last": 3, "why": "编的", "day": "2027-02-01"}})
    lh.beat(t + timedelta(days=1, minutes=30))
    assert outages(env)[-1]["text"].endswith("frame_id 丢了 5 个，最后一个是第 30 个（2027-03-02）：编的：500。") and len(outages(env)) == 3      # 一个月前丢的不说
    for d in range(2, 12):
        lh.beat(t + timedelta(days=d))
    assert len(outages(env)) == 3


def test_a_loss_is_told_once(lh, env):
    """丢了一次说一次：之后每半小时照样看，过一个星期也不再说一遍。"""
    lh.client().push_token("ab" * 32)
    t = local(2027, 3, 1, 10)
    env.w.upload([], {}, cursors={"mac:screen": {"frame_id": 8, "lost": {"frame_id": {"n": 2, "last": 9, "why": "编的：500", "day": "2027-03-01"}}}})
    lh.beat(t)
    assert len(outages(env)) == 1
    for d in (6, 7, 8):
        for m in range(-60, 660, 30):                                # 9 点到 20 点半
            lh.beat(t + timedelta(days=d, minutes=m))
    assert [x["problem"] for x in outages(env)] == ["lost:mac:screen"]
    lh.wait(lambda: lh.apns.got)
    assert len(lh.apns.got) == 1


def test_a_stopped_screenpipe_is_one_message(lh, env):
    """Screenpipe 停了：搬运器跟着停住，是同一件事，只说它没在干活。起来了搬运器还停着，才说搬运器。先前单说过的搬运器那一条不当好了。"""
    lh.client().push_token("ab" * 32)
    t = local(2027, 3, 1, 10)

    def mark(**late) -> None:
        env.w.upload([], {}, cursors={"mac:screen": {"frame_id": 8, **late}, "mail:me@example.com": {"INBOX": {"uid": 5}}})
    mark(late={"Screenpipe": {"down": {"why": "ConnectError：连不上", "day": "2027-03-01"}}})
    lh.down = {"com.screenpipe.agent"}
    for m in (0, 30, 60):
        lh.beat(t + timedelta(minutes=m))
    assert [x["problem"] for x in outages(env)] == ["service:com.screenpipe.agent"]
    lh.down = set()
    lh.beat(t + timedelta(minutes=90))                               # 刚起来，搬运器还没轮到下一轮：不急着说
    assert [(x["problem"], bool(x["fixed_ms"])) for x in outages(env)] == [("service:com.screenpipe.agent", True)]
    lh.beat(t + timedelta(minutes=120))
    assert [(x["problem"], bool(x["fixed_ms"])) for x in outages(env)] == [("service:com.screenpipe.agent", True), ("collector:mac:screen", False)]
    assert "从 3 月 1 日 11:30 起有收不进来的" in outages(env)[1]["text"]
    lh.down = {"com.screenpipe.agent"}
    for m in (150, 180):
        lh.beat(t + timedelta(minutes=m))
    assert [(x["problem"], bool(x["fixed_ms"])) for x in outages(env)] == [("service:com.screenpipe.agent", False), ("collector:mac:screen", False)]
    lh.down = set()
    mark()
    lh.beat(t + timedelta(minutes=210))
    assert all(x["fixed_ms"] for x in outages(env)) and len(outages(env)) == 2
    lh.wait(lambda: len(lh.apns.got) == 2)


def test_the_disk_is_told_before_it_is_full(lh, env, monkeypatch):
    t, free = local(2027, 3, 1, 10), [21e9]
    monkeypatch.setattr(heartbeat.shutil, "disk_usage", lambda path: type("U", (), {"free": free[0]}))
    lh.beat(t)
    assert outages(env) == []
    free[0] = 19e9
    lh.beat(t + timedelta(minutes=30))                               # 看得准的：当场就说
    (m,) = outages(env)
    assert m["text"] == "这台 Mac 的磁盘从 3 月 1 日 10:30 起快满了，只剩不到 20 GB。满了以后什么都记不进来，提醒也不响。腾出一些地方。"
    free[0] = 90e9
    lh.beat(t + timedelta(minutes=60))
    assert outages(env)[0]["text"] == "这台 Mac 的磁盘 3 月 1 日 10:30 到 11:00 快满了，现在好了。"


@pytest.mark.parametrize("running", [True, False])
def test_the_projector_process_standing_still_is_one_message(lh, env, running):
    """投影器都是一个进程跑的：它停了（或者还在、一步没走），说它一条，不把每个投影器各说一遍。先前单说过的那个不当好了。"""
    lh.client().push_token("ab" * 32)
    t = local(2027, 3, 1, 10)
    lh.app.started = t
    cli.remind(env.pool, lh.settings, "一个月后的事", within="30d")
    standing(env, "search")
    for m in (0, 30, 60):                                            # 只有它停着：说它
        lh.beat(t + timedelta(minutes=m))
    assert [x["problem"] for x in outages(env)] == ["projector:search"]
    names = [f"编的{i}" for i in range(12)]
    standing(env, *names)
    lh.down = set() if running else {"local-helper.projector"}
    for m in (90, 120, 150, 180):
        lh.beat(t + timedelta(minutes=m))
    assert [(x["problem"], x["fixed_ms"]) for x in outages(env)] == [("projector:search", None), ("service:local-helper.projector", None)]
    assert "常驻任务 local-helper.projector 从 " in outages(env)[1]["text"]
    lh.wait(lambda: len(lh.apns.got) == 2)
    restart(lh)
    lh.app.started = t
    lh.beat(t + timedelta(minutes=210))                              # 刚重启，看不出停没停：说过的不动
    assert [x["fixed_ms"] for x in outages(env)] == [None, None]
    lh.down = set()
    standing(env, "search", *names, at=10**9)
    lh.beat(t + timedelta(minutes=240))
    assert all(x["fixed_ms"] for x in outages(env)) and len(outages(env)) == 2 == len(lh.apns.got)


def test_what_the_deletion_job_could_not_do_is_told(lh, env):
    """删除规则写错、删除没做完、文件库少了文件：以前只在 status 里。他写的那一行不抄进来。"""
    t = local(2027, 3, 1, 10)
    standing(env, "erase_rules", at=10**9, rules_error="docs/删除规则.md 第 5 行认不出：- 编的 App 过 30 天删图",
             files_errors=[{"key": "ab", "error": "OSError"}], files_check={"at": "x", "files": 1, "batches": 0, "first": ["ab"]})
    for m in (0, 30):
        lh.beat(t + timedelta(minutes=m))
    assert {x["problem"] for x in outages(env)} == {"rules", "unerased", "missing"}
    assert "编的 App" not in env.scalar("SELECT string_agg(payload::text, '') FROM records WHERE kind IN ('chat.proactive', 'audit.beat')")
    assert "该删的图都没删" in outages(env)[[x["problem"] for x in outages(env)].index("rules")]["text"]
    standing(env, "erase_rules", at=10**9, rules_error=None, files_errors=None, files_check={"at": "x", "files": 0, "batches": 0, "first": []})
    lh.beat(t + timedelta(minutes=60))
    assert all(x["fixed_ms"] for x in outages(env)) and len(outages(env)) == 3


def test_a_failing_worker_says_what_stopped(lh, env):
    t = local(2027, 3, 1, 10)
    for m in (0, 30):
        at = (t + timedelta(minutes=m)).isoformat()
        standing(env, "voice_transcripts", at=10**9, error="FileNotFoundError", error_at=at)
        standing(env, "screen_summaries", at=10**9, error="FileNotFoundError", error_at=at)
        lh.beat(t + timedelta(minutes=m))
    texts = {x["problem"]: x["text"] for x in outages(env)}
    assert "口述备忘没转成文字" in texts["worker:voice_transcripts"] and "总结" not in texts["worker:voice_transcripts"]
    assert "总结和日记停着" in texts["worker:screen_summaries"]


def test_the_model_message_says_why(lh, env):
    """电脑开着、一问就不收：说的是它回了什么，不只叫他去看电脑开着没有。"""
    t = local(2027, 3, 1, 10)
    lh.app.started = t - timedelta(hours=1)
    lh.app.model_failed(ModelUnavailable("编的：头一次是断了"))
    lh.local.refusing = True                                         # 状态页是好的，一问就不收
    lh.beat(t + timedelta(minutes=30))
    (m,) = outages(env)
    assert "起用不了，" in m["text"] and "极小的请求也没问成：" in m["text"] and "400" in m["text"]


def test_a_service_that_runs_and_does_not_answer(monkeypatch):
    """收件接口的进程在、不回话：一样是没在干活。"""
    pid, answers = ['{ "PID" = 1; }'], [200]
    monkeypatch.setattr(heartbeat.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=pid[0]))

    def get(url, **_):
        assert url == "http://127.0.0.1:8090/healthz"
        if answers[0] is None:
            raise httpx.ReadTimeout("不回话")
        return httpx.Response(answers[0])
    monkeypatch.setattr(heartbeat.httpx, "get", get)
    assert heartbeat.working("local-helper.api") and heartbeat.working("local-helper.projector")
    answers[0] = 500
    assert not heartbeat.working("local-helper.api") and heartbeat.working("local-helper.projector")
    answers[0] = None
    assert not heartbeat.working("local-helper.api")
    pid[0], answers[0] = "{}", 200
    assert not heartbeat.working("local-helper.api") and not heartbeat.working("local-helper.projector")


def test_trouble_at_night_is_written_and_does_not_ring(lh, env, monkeypatch):
    """不找他的时段里，后台出错只写进对话；他定在夜里的提醒照常响，没响成也说。他说过别找他的：口述备忘的回话也不推送。"""
    from test_secretary import MEMO
    from test_secretary_memos import memo_item, screened, transcribe_all, upload
    from test_voice import FakeAsr

    from local_helper.contracts import Conflict

    c = lh.client()
    c.push_token("ab" * 32)
    lh.asr = FakeAsr()

    def spoken(text):
        due = (max(lh.now, datetime.now().astimezone()) + timedelta(days=2)).replace(microsecond=0)
        lh.local.answers[MEMO] = {"reminders": [memo_item(0, text, due)]}
        ext, _ = upload(lh, c, [text], datetime.now().astimezone() - timedelta(hours=1))
        transcribe_all(lh)
        screened(lh, ext)
        message = proactive(env, "memo")[-1]
        assert message["memo"]["ext_id"] == ext and text in message["text"]

    lh.now = local(2027, 3, 1, 3)
    lh.app.job_error("names", "判断名字", ValueError("x"))
    spoken("合成夜间备忘甲")
    lh.wait(lambda: len(lh.apns.got) == 1)                          # 默认的时段不是他说的：备忘的回话照推
    lh.app.say(INBOX, "reminder", "提醒：编的", "编的", since=None, seen=set(), anytime=True)
    lh.app.failed("reminder:x", "有一条提醒没发成。", since=None, seen=set(), anytime=True)
    lh.wait(lambda: len(lh.apns.got) == 3)
    lh.now = local(2027, 3, 1, 10)
    lh.app.job_error("push", "发推送", ValueError("x"))
    lh.wait(lambda: len(lh.apns.got) == 4)
    lh.now = local(2027, 3, 1, 21, 30)
    his = heartbeat.Limits((9, 21), rules.Way({"id": "h1", "line": "晚上 9 点到早上 9 点别找我"}), 3, rules.Way(None))
    monkeypatch.setattr(heartbeat, "limits", lambda app, day: his)
    spoken("合成夜间备忘乙")
    assert len(lh.apns.got) == 4 and len(proactive(env, "memo")) == 2
    lh.app.say(INBOX, "reminder", "提醒：编的", "编的", since=None, seen=set(), anytime=True)
    lh.wait(lambda: len(lh.apns.got) == 5)
    time.sleep(0.5)
    assert len(lh.apns.got) == 5 and len(proactive(env)) == 7
    # 回到允许推送的时段，没有原始采集来源仍不得写入或推送。
    lh.now = local(2027, 3, 2, 10)
    with pytest.raises(Conflict, match="unauthorized"):
        lh.app.say(INBOX, "memo", "没有来源的回执", "编的", since=None, seen=set())
    assert len(lh.apns.got) == 5 and len(proactive(env)) == 7


def test_events_are_told_once_a_day(lh, env):
    """推送被拒、有记录没处理成、后台任务出错：没有“好了”这一说，照旧一天一次。"""
    lh.client()
    t = local(2027, 3, 1, 10)
    lh.beat(t)

    def rejected(at: datetime) -> None:
        with env.pool.connection() as conn:
            ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("push.sent", uid(), {
                "device_id": "dev_x", "env": "sandbox", "k": 1, "message_id": "m", "alert_title": "秘书", "alert_body": "x",
                "status": 400, "reason": "BadDeviceToken"}, ledger.ms(at))], 1 << 20)
    rejected(t + timedelta(minutes=10))
    lh.beat(t + timedelta(minutes=30))
    rejected(t + timedelta(minutes=40))
    lh.beat(t + timedelta(minutes=60))
    lh.beat(t + timedelta(minutes=90))                               # 没有新的被拒：那一条还是原样
    (m,) = proactive(env, "job_failed")
    assert m["problem"] == "push" and "BadDeviceToken" in m["text"] and "fixed_ms" not in m
    rejected(t + timedelta(days=1, minutes=-10))
    lh.beat(t + timedelta(days=1))
    assert [x["problem"] for x in proactive(env, "job_failed")] == ["push", "push"]
    lh.app.job_error("followup", "处理到点的跟进", ValueError("x"))
    lh.app.job_error("followup", "处理到点的跟进", ValueError("x"))
    assert [x["problem"] for x in proactive(env, "job_failed")] == ["push", "push", "job:followup"]
    assert len({x["message_id"] for x in proactive(env)}) == 3       # 都是单独的一条，没有第二版


def lost_push(env, at: datetime, status: int | None = 400, message: str | None = None) -> None:
    """一条没送到的推送的回执。"""
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("push.sent", uid(), {
            "device_id": "dev_x", "env": "sandbox", "k": 1, "message_id": message or uid(), "alert_title": "秘书", "alert_body": "x",
            "status": status, "reason": "x"}, ledger.ms(at))], 1 << 20)


def restart(lh) -> None:
    """入口停了再起来：内存里的都没有了。"""
    lh.server.should_exit = True
    lh.thread.join(10)
    lh.app.health = Health()
    lh.start()


def test_what_went_wrong_later_that_day_is_told_the_next_day(lh, env):
    """一天说一次：说过以后又出的，第二天连着一起说，一条不少、说过的不再数。入口重启过也一样。"""
    lh.client()
    t = local(2026, 3, 2, 10)                                        # 过去的一天：出错的时刻自己写

    def wrong(name: str, n: int, at: datetime) -> None:
        with env.pool.connection() as conn:
            conn.execute("INSERT INTO projection_errors (name, record_seq, error, at) SELECT %s, m + i, 'x', %s"
                         " FROM (SELECT coalesce(max(record_seq), 0) AS m FROM projection_errors) x, generate_series(1, %s) i", (name, at, n))

    def said() -> list[str]:
        return [x["text"].split("。")[0] for x in proactive(env, "job_failed")]
    wrong("search", 1, t - timedelta(minutes=10))
    lost_push(env, t - timedelta(minutes=9))
    lh.beat(t)
    one = ["投影器 search 有 1 条记录没处理成", "有一条推送没发到手机（Apple 回 400 x，设备 dev_x）"]
    assert said() == one
    wrong("search", 3, t + timedelta(minutes=10))
    wrong("vectors", 2, t + timedelta(minutes=11))                   # 另一个投影器头一次出错：当场就说
    lost_push(env, t + timedelta(minutes=12))
    lost_push(env, t + timedelta(minutes=13), 410)
    lh.beat(t + timedelta(minutes=30))
    assert said() == [*one, "投影器 vectors 有 2 条记录没处理成"]
    lh.beat(t + timedelta(minutes=60))
    restart(lh)                                                      # 说到哪儿了不能忘
    lh.beat(t + timedelta(days=1))
    more = [*one, "投影器 vectors 有 2 条记录没处理成", "投影器 search 有 3 条记录没处理成", "有 2 条推送没发到手机（最近一条：Apple 回 410 x，设备 dev_x）"]
    assert said() == more
    lh.beat(t + timedelta(days=2))
    assert said() == more                                            # 没有新的：不再说


def test_an_error_written_by_a_transaction_that_began_before_the_beat_is_told(lh, env):
    """投影器的事务先开始、心跳看过以后才提交：那条错的时刻在说过的以前，下次照样数到。"""
    lh.client()
    now = datetime.now().astimezone()
    beat = lambda: {k: text.split("。")[0] for k, text, _ in lh.app.health.run(lh.app, datetime.now().astimezone())[3]}       # noqa: E731
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projection_errors (name, record_seq, error, at) VALUES ('search', 1, 'x', %s)", (now - timedelta(hours=1),))
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES ('search', 2, 'x')")
        *_, events = lh.app.health.run(lh.app, datetime.now().astimezone())
        (_, text, upto), = events
        assert "有 1 条" in text
        lh.app.write([ledger.record("audit.beat", "b", {"health": {"told": [{"problem": "records:search", "text": text, **upto}]}}, ledger.now_ms())], since=None)
    assert beat() == {"records:search": "投影器 search 有 1 条记录没处理成"}


def test_a_push_waiting_to_be_sent_again_when_it_restarts_is_told(lh, env):
    """Apple 忙（5xx、429）：过一会儿再送，等着的时候不算没送到。等着的时候入口重启了，没有人再送：说没送到。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.app.pusher.wait_5xx = lh.app.pusher.wait_429 = 1000

    def lost() -> list[str]:
        return [text for k, text, _ in lh.app.health.run(lh.app, datetime.now().astimezone())[3] if k == "push"]
    lh.apns.replies = [(503, "ServiceUnavailable"), (429, "TooManyRequests"), (200, None)]
    mids = [lh.app.say(INBOX, "learn", f"编的话 {i}", "编的话", since=None, seen=set(), extra={}) for i in range(3)]
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'") == 3)
    assert len(mids) == 3 and lost() == []                           # 都还有人管
    restart(lh)
    (text,) = lost()
    assert text.startswith("有 2 条推送没发到手机（最近一条：Apple 回 ") and len(lh.apns.got) == 3
    with env.pool.connection() as conn:
        auth.revoke_device(conn, c.device_id)
    assert lost() == []                                              # 解除了配对的手机：不用说


def test_stuck_projector_is_told(lh, env):
    lh.client()
    t = local(2027, 3, 2, 11)
    cli.remind(env.pool, lh.settings, "一个月后的事", within="30d")      # 总账里有一条记录
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projections (name, version, cursor_seq) VALUES ('fake', 1, 0)")
    lh.beat(t)
    lh.beat(t + timedelta(minutes=5))
    assert proactive(env, "job_failed") == []                        # 5 分钟没动不算卡住
    # 第一眼就落后的看不出停没停，不列；没往前走才列进“看到了”
    assert env.scalar("SELECT json_agg(payload->'health'->'watching' ORDER BY seq) FROM records WHERE kind = 'audit.beat'") == [
        [], ["projector:fake"]]
    lh.beat(t + timedelta(minutes=30))                               # 后面还有记录，位置 30 分钟没动
    assert [x["problem"] for x in proactive(env, "job_failed")] == ["projector:fake"]
    beats = env.scalar("SELECT json_agg(payload ORDER BY seq) FROM records WHERE kind = 'audit.beat'")
    assert [b["trigger"] for b in beats] == ["timer"] * 3 and beats[-1]["health"]["told"][0]["problem"] == "projector:fake"


def test_beat_command(lh, env, tmp_path):
    """local-helper secretary beat：让入口马上跑一次（时段外也跑，名额照算），打出这一次的结果。"""
    import io
    c = lh.client()
    c.push_token("ab" * 32)
    lh.now = local(2027, 3, 4, 23)                                    # 时段外
    lh.app.started = lh.now - timedelta(hours=1)
    inferred(env, "面试怎么样了", lh.now - timedelta(minutes=5))
    inferred(env, "报告交了没有", lh.now - timedelta(minutes=6))
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n"))
    lh.local.answers[CHECK] = {"tell": True, "message": "快递到驿站了。", "alert": "快递到了"}
    lh.down = {"local-helper.api"}
    out = io.StringIO()
    assert cli.beat(env.pool, wait=30, out=out) == 0
    text = out.getvalue()
    assert "到点的跟进：2 条；发了 2 条，悄悄完成 0 条。" in text
    assert "系统检查，看到了、连着 25 分钟都在才说：service:local-helper.api" in text
    assert "检查清单：共 1 条，这次到了该看的 1 条，说了 1 条。" in text and "今天还能说 0 条" in text
    assert len(proactive(env, "followup")) == 2 and len(proactive(env, "heartbeat")) == 1
    b = env.scalar("SELECT payload FROM records WHERE kind = 'audit.beat'")
    assert b["trigger"] == "command" and b["left"] == 0
    # 名额用完：再到点的留到明天，清单不看了
    inferred(env, "小李还钱了没有", lh.now - timedelta(minutes=1))
    out = io.StringIO()
    cli.beat(env.pool, wait=30, out=out)
    assert "到点的跟进：1 条；发了 0 条，悄悄完成 0 条，名额不够留到明天 1 条。" in out.getvalue()
    # 入口没在跑：等不到结果
    lh.stop()
    out = io.StringIO()
    assert cli.beat(env.pool, wait=1, out=out) == 1 and "入口在跑吗" in out.getvalue()


# ───────────── 心跳：检查清单 ─────────────

def test_checklist(lh, env, tmp_path):
    c = lh.client()
    c.push_token("ab" * 32)
    path = tmp_path / "检查清单.md"
    t = local(2027, 3, 3, 9)
    lh.beat(t)
    assert path.read_text() == TEMPLATE and lh.local.asked(CHECK) == []   # 文件不在：建一个，例子是关着的
    path.write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n"))
    lh.local.prepare = {"materials": ["15 点驿站发了取件码 8-3-1022"], "question": "快递", "entities": []}
    lh.local.answers[CHECK] = {"tell": True, "message": "快递到驿站了，取件码 8-3-1022。", "alert": "快递到了"}
    lh.beat(t + timedelta(minutes=30))
    (m,) = proactive(env, "heartbeat")
    assert m["conversation_id"] == INBOX and m["text"] == "快递到驿站了，取件码 8-3-1022。" and m["check_id"]
    assert c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])["body"] == "快递到了"
    a = env.scalar("SELECT payload FROM records WHERE kind = 'audit.check'")
    assert a["item"] == "快递到了没有" and a["tell"] is True and a["picked"] and a["took_ms"] >= 0 and a["error"] is None
    assert "快递到了没有" in lh.local.asked("定下怎么查")[-1]              # 用网关本机的三步找资料
    # 每小时一次：半小时后不看；一小时后看，判断时带着上次说过的
    lh.beat(t + timedelta(minutes=60))
    assert len(lh.local.asked(CHECK)) == 1
    lh.local.answers[CHECK] = {"tell": False, "message": "", "alert": ""}
    lh.beat(t + timedelta(minutes=90))
    assert len(lh.local.asked(CHECK)) == 2 and "快递到驿站了，取件码 8-3-1022。" in lh.local.asked(CHECK)[-1]
    assert len(proactive(env, "heartbeat")) == 1                     # 没有新的：不出声
    # 写错了：说一次（job_failed），整份不看；改对了，那一条写成好了的
    path.write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n快递\n"))
    lh.beat(t + timedelta(minutes=180))
    lh.beat(t + timedelta(minutes=210))
    (m,) = proactive(env, "job_failed")
    n = path.read_text().splitlines().index("快递") + 1
    assert m["problem"] == "checklist" and m["text"] == (
        f"检查清单从 3 月 3 日 12:00 起有一行写错，整份没看：第 {n} 行「快递」看不懂，要写成「- 每 2 小时：要看什么」。改好这一行就行。")
    assert m["summary"] == "检查清单从 3 月 3 日 12:00 起有一行写错" and "/" not in m["text"]
    assert len(lh.local.asked(CHECK)) == 2
    path.write_text(path.read_text().replace("\n快递\n", "\n%% 快递 %%\n药\n"))      # 改好一行，还有一行不对：还是那一条，说现在这一行
    lh.beat(t + timedelta(minutes=240))
    (m,) = outages(env)
    assert f"起有一行写错，整份没看：第 {n + 1} 行「药」看不懂" in m["text"] and m["since_ms"] == ledger.ms(t + timedelta(minutes=180))
    path.write_text(path.read_text().replace("\n药\n", "\n"))
    lh.beat(t + timedelta(minutes=270))
    (m,) = outages(env)
    assert m["text"] == "检查清单 3 月 3 日 12:00 到 13:30 有一行写错，现在好了。" and m["fixed_ms"]
    assert len(lh.local.asked(CHECK)) == 3


# ───────────── 停止马上生效 ─────────────

class Listing(BaseHTTPRequestHandler):
    """假的本地模型服务：有哪些型号马上回；问它的（do_POST）各写各的。"""

    def do_GET(self) -> None:
        data = json.dumps(listing(VISION_MODEL)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


class Slow(Listing):
    """很慢的本地模型和云端：收到请求后等很久才回。记下连接是不是被对面断开了。"""
    cut: list[str] = []

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.connection.settimeout(20)
        try:
            got = self.connection.recv(1)                            # 对面断开时马上读到空
            Slow.cut.append(self.path if got == b"" else "没断")
        except OSError:
            Slow.cut.append("超时")


def test_stop_returns_at_once_and_cuts_the_request(env, tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    lh = Lh(env, tmp_path, local_url=url + "/local/v1", cloud_url=url + "/cloud")
    try:
        c = lh.client()
        Slow.cut = []
        conv = uid()
        stream = c.send(conv, uid(), "随便问一句")
        assert next(stream)["type"] == "accepted"
        time.sleep(0.3)                                              # 这时卡在本地模型“定查什么”上
        t0 = time.monotonic()
        out = c.cancel(conv, 1)
        took = time.monotonic() - t0
        assert took < 0.5 and out["turn"]["status"] == "failed" and out["turn"]["error_code"] == "cancelled"
        assert out["turn"]["cloud_called"] is False
        assert lh.wait(lambda: Slow.cut) == ["/local/v1/chat/completions"]   # 那次请求被断开了
        assert follow(stream)["end"]["error"] == "cancelled"
        print(f"停止用了 {took * 1000:.0f} 毫秒")
    finally:
        lh.stop()
        srv.shutdown()


def test_stop_and_a_cut_line_halfway_through_an_answer_written_here(env, tmp_path):
    """本机的回答出了半句：点停止马上断开；线断了（Basalt 的流不写总长，断了看着像正常结束）记成失败。两样都不把半句记下来。"""
    cuts, hold = [], [True, False]

    class Half(Listing):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            got = lh.local.handle(httpx.Request("POST", "http://x" + self.path, content=raw)).content
            form = json.loads(raw)["response_format"]["json_schema"]["schema"]["properties"]
            answers = {"answer", "points"} <= form.keys()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(got[:-400] if answers else got)           # 少了最后几块和 [DONE]
            if answers and hold.pop(0):
                self.connection.settimeout(20)
                cuts.append(self.connection.recv(1))                   # 对面断开时马上读到空

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Half)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lh = Lh(env, tmp_path, local_url=f"http://127.0.0.1:{srv.server_address[1]}/v1")
    lh.app.cloud = None
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "先说前半句，再说后半句"}
    try:
        c, conv = lh.client(), uid()
        stream, st = c.send(conv, uid(), "随便问一句"), {"n": -1, "text": "", "end": None, "events": []}
        for ev in stream:
            if ev["type"] == "delta":
                break
        t0 = time.monotonic()
        out = c.cancel(conv, 1)
        assert time.monotonic() - t0 < 0.5 and out["turn"]["error_code"] == "cancelled" and lh.wait(lambda: cuts) == [b""]
        assert "先说前半句，再说后半句".startswith(ev["text"]) and follow(stream, st)["end"]["error"] == "cancelled"
        end = follow(c.send(conv, uid(), "再问一次"))["end"]
        assert end["error"] == "local_model" and "答到一半断了" in end["detail"]
        for turn in (1, 2):
            rec = c.turn(conv, turn)["record"]
            assert rec["status"] == "failed" and "answer" not in rec
    finally:
        lh.stop()
        srv.shutdown()


def test_stop_while_waiting_for_the_cloud(env, tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lh = Lh(env, tmp_path, cloud_url=f"http://127.0.0.1:{srv.server_address[1]}/cloud")
    try:
        c = lh.client()
        Slow.cut = []
        conv = uid()
        stream = c.send(conv, uid(), "随便问一句")
        for ev in stream:
            if ev["type"] == "stage" and ev["stage"] == "cloud":
                break
        time.sleep(0.3)                                              # 等云端的第一个字
        t0 = time.monotonic()
        out = c.cancel(conv, 1)
        assert time.monotonic() - t0 < 0.5 and out["turn"]["cloud_called"] is True
        assert lh.wait(lambda: Slow.cut) == ["/cloud/chat/completions"]
        rec = c.turn(conv, 1)["record"]
        assert (rec["status"], rec["error"], rec["error_code"]) == ("failed", "cancelled", "cancelled")
    finally:
        lh.stop()
        srv.shutdown()


# ───────────── 入口复查后补的 ─────────────

def test_8090_refuses_app_records_codes_and_conversations(lh, env):
    # 收件接口拒收只能由本机进程写的来源和种类
    for src, kind in (("secretary", "chat.reminder"), ("mac:gateway", "gateway.turn"), ("iphone:x", "chat.message"),
                      ("iphone:x", "push.sent")):
        with pytest.raises(Exception) as e:
            env.w.upload([{"source": src, "kind": kind, "ext_id": "x", "t_event_ms": ledger.now_ms(), "payload": {}}])
        assert "只能由这台 Mac 上的入口和秘书网关直接写" in str(e.value)
    # 秘书 App 的配对码在 8090 换不到令牌，码还能在 8091 用
    inv = json.loads(lh.invite())
    r = env.http.post("/v1/pair", json={"code": inv["code"], "name": "x"})
    assert r.status_code == 403 and "8091" in r.json()["detail"]
    from local_helper.secretary.client import Client
    Client.from_invite(json.dumps(inv)).pair("我的")
    # App 的对话在 8090 问：409（轮次由入口定）
    c = lh.client()
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    follow(c.send(conv, uid(), "你好"))
    with env.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "命令行", "server")
        tok = auth.create_token(conn, dev, ["chat"])
    r = env.http.post("/v1/gateway/ask", json={"text": "插一句", "conversation": conv},
                      headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 409


def test_untrusted_versions_are_ignored_by_the_chat_projector(lh, env):
    """采集端写的版本（就算采集时间填到将来）不清表、不算当前版本。8090 已经拒收，这里在进程里直接写来模拟。"""
    c = lh.client()
    r = cli.remind(env.pool, lh.settings, "交房租", within="1h")
    fake = {**r, "status": "cancelled"}
    dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")          # 采集端
    line = {"source": "secretary", "kind": REMINDER, "ext_id": r["reminder_id"], "t_event_ms": ledger.now_ms(),
            "t_captured_ms": ledger.now_ms() + 86_400_000, "payload": fake}
    raw = (json.dumps(line, ensure_ascii=False) + "\n").encode()
    with env.pool.connection() as conn:
        ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 20, local=True)
    lh.app.catch_up()
    assert env.scalar("SELECT status FROM chat_reminders WHERE reminder_id = %s", r["reminder_id"]) == "active"
    # 入口再改一版（标完成）：当前版本只在可信的里面挑
    c.reminder(r["reminder_id"], status="done")
    assert env.scalar("SELECT status FROM chat_reminders WHERE reminder_id = %s", r["reminder_id"]) == "done"


def test_append_returns_the_seq_of_its_own_write(env):
    """拿到的是这次写成的那一版的编号；和现在的一样、没存新的，是现在那一版的。改回旧的样子也是新的一版。"""
    t = ledger.now_ms()
    rec = ledger.record("chat.conversation", "c1", {"conversation_id": "c1", "title": "一"}, t)
    with env.pool.connection() as conn:
        (first,) = ledger.append(conn, env.ctx.blobs, SERVER, [rec], 1 << 20)
        (same,) = ledger.append(conn, env.ctx.blobs, SERVER, [{**rec, "t_captured_ms": t + 5}], 1 << 20)
        (second,) = ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record("chat.conversation", "c1",
                                                                              {"conversation_id": "c1", "title": "二"}, t)], 1 << 20)
        (back,) = ledger.append(conn, env.ctx.blobs, SERVER, [{**rec, "t_captured_ms": t + 10}], 1 << 20)
    assert same == first < second < back


def test_background_loops_exit_the_process(lh, env):
    # 等通知的连接被数据库断开：进程退出（测试里 die 只记一下）
    with psycopg.connect(env.pool.conninfo, autocommit=True) as conn:
        assert conn.execute(                        # 只断测试库里的：别的库（正式的、联调的）的常驻任务也在 LISTEN
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database()"
            " AND query LIKE 'LISTEN local_helper_%'").fetchall()
    lh.wait(lambda: lh.died)
    # 一直跑的循环抛错：同样退出

    async def broken():
        raise RuntimeError("坏了")
    n = len(lh.died)
    asyncio.run_coroutine_threadsafe(lh.app.forever("测试", broken()), lh.app.loop).result(5)
    assert len(lh.died) == n + 1


def test_logs_carry_no_content(lh, caplog):
    c = lh.client()
    lh.local.prepare = '{"materials": ["断在半截：张三的秘密 13800001111'
    with caplog.at_level(logging.INFO):
        st = follow(c.send(uid(), uid(), "张三的秘密是什么"))
    assert st["end"]["error"] == "local_model"
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "秘书网关：对话" in text and "local_model" in text and "BadAnswer" in text
    assert "秘密" not in text and "13800001111" not in text and "张三" not in text


def test_events_end_even_when_after_is_past_the_end(lh):
    c = lh.client()
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["慢", gate, "的回答"])
    stream = c.send(conv, uid(), "说点什么")
    for ev in stream:
        if ev["type"] == "delta":
            break
    got = {}
    t = threading.Thread(target=lambda: got.update(follow(c.events(conv, 1, after=500))))
    t.start()                                                        # after 比结尾的 n 还大，这一轮还没结束
    time.sleep(0.5)
    gate.set()
    t.join(10)
    assert not t.is_alive() and got["end"]["type"] == "done"
    assert follow(c.events(conv, 1, after=500))["end"]["type"] == "done"   # 已结束：也再给一次结尾


def test_nul_characters_are_bad_requests(lh):
    c = lh.client()
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), "a\u0000b"))
    assert (e.value.status, e.value.body["error"]) == (400, "bad_request")
    with pytest.raises(ApiError) as e:
        c.hello(app_version="1\u0000")
    assert e.value.status == 400
    from local_helper.secretary.client import Client
    p = Client.from_invite(lh.invite())
    with pytest.raises(ApiError) as e:
        p.pair("my\u0000phone")
    assert e.value.status == 400
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), "x", tz="Mars/Base"))
    assert e.value.status == 400


def test_one_revoke_for_all_devices(lh, env):
    """local-helper revoke 和 local-helper secretary revoke 是同一条路：令牌、推送令牌作废，正在跑的入口断开连接。"""
    c = lh.client()
    c.push_token("ab" * 32)
    result = {}

    def poll():
        from local_helper.secretary.client import OuterError
        try:
            c.sync(c.sync("0")["cursor"], wait=30)
        except OuterError as e:
            result["status"] = e.status
    t = threading.Thread(target=poll)
    t.start()
    time.sleep(0.5)
    with env.pool.connection() as conn:
        auth.revoke_device(conn, c.device_id)
    t.join(10)
    assert result["status"] == 401
    assert env.scalar("SELECT reason FROM push_tokens WHERE device_id = %s", c.device_id) == "revoked"


def test_turns_are_capped(lh):
    c = lh.client()
    gate = threading.Event()
    streams = []
    for _ in range(4):
        lh.cloud.answers.append(["慢", gate, "完"])
        s = c.send(uid(), uid(), "慢慢说")
        for ev in s:
            if ev["type"] == "delta":
                break
        streams.append(s)
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), "第五轮"))
    assert (e.value.status, e.value.body["error"]) == (429, "busy")
    gate.set()
    for s in streams:
        follow(s)


def test_second_entrance_on_the_same_database_exits(lh, env, tmp_path):
    other = Entrance(Settings(dsn=env.pool.conninfo, secretary_dir=str(tmp_path / "secretary"), dictionary=str(tmp_path / "词典.md"),
                              about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md"), checklist=str(tmp_path / "检查清单.md")))
    with pytest.raises(RuntimeError, match="已经有一个入口"):
        asyncio.run(other.startup())
    other.lock.close()
    assert env.scalar("SELECT count(*) FROM devices") >= 1           # 没动库：补写、换钥匙都在拿到锁之后


def test_keys_dir_is_excluded_on_every_start():
    root = ROOT / ".pytest_cache" / f"keys-{uid()}"               # 项目目录里：不在系统默认排除的路径下
    root.mkdir(parents=True)
    try:
        assert subprocess.run(["tmutil", "isexcluded", str(root)], capture_output=True, text=True).stdout.startswith(
            "[Included]")
        Keys(root).rotate()
        assert subprocess.run(["tmutil", "isexcluded", str(root)], capture_output=True, text=True).stdout.startswith(
            "[Excluded]")
    finally:
        shutil.rmtree(root)


def test_apns_non_json_answer_is_recorded(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    lh.apns.replies = [(502, b"<html>bad gateway</html>")]
    cli.remind(env.pool, lh.settings, "x", within="1s")
    rows = lh.wait(lambda: env.scalar("SELECT json_agg(payload ORDER BY seq) FROM records WHERE kind = 'push.sent'"))
    assert rows[0]["status"] == 502 and rows[0]["reason"].startswith("回答不是 JSON")
    assert rows[0]["alert_title"] == "提醒" and rows[0]["alert_body"] == "x" and "title" not in rows[0]
    env.project()                                                    # push.sent 不进检索
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'push.sent'") == 0


def test_hello_warms_the_embedder(lh, env):
    c = lh.client()
    n = env.embedder.texts_embedded
    c.hello()
    lh.wait(lambda: env.embedder.texts_embedded > n)


def test_launchd_flags():
    plist = (ROOT / "launchd" / "local-helper.secretary.plist").read_text()
    assert "<string>--no-server-header</string>" in plist
    assert "<string>--limit-concurrency</string>\n\t\t<string>32</string>" in plist


def test_cli_repeat_specs():
    z = ZoneInfo("Europe/London")
    first = datetime(2026, 12, 9, 8, 0, tzinfo=z)
    assert when.cli_repeat("daily", first, None)["text"] == "每天 08:00"
    assert when.cli_repeat("weekdays", first, None)["text"] == "工作日 08:00"
    assert when.cli_repeat("weekly", first, None)["text"] == "每周三 08:00"
    assert when.cli_repeat("monthly", first, None)["text"] == "每月 9 日 08:00"
    r = when.cli_repeat("30s", first, datetime(2026, 12, 9, 8, 2, tzinfo=z))
    assert r["text"] == "每 30 秒，到 12 月 9 日 08:02为止" and r["until_ms"] == ledger.ms(datetime(2026, 12, 9, 8, 2, tzinfo=z))
    assert when.next_time(r, "Europe/London", first) == first + timedelta(seconds=30)
    with pytest.raises(ValueError):
        when.cli_repeat("sometimes", first, None)


def fired(env) -> list[dict]:
    return proactive(env, "reminder")


def test_repeating_reminder_fires_again_done_and_cancel(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    r = cli.remind(env.pool, lh.settings, "喝水", within="1s", repeat="2s")
    assert r["repeat"]["text"] == "每 2 秒"
    lh.wait(lambda: len(fired(env)) >= 1)
    cur = reminders(env)[0]
    assert cur["status"] == "active" and cur["fired_ms"] and cur["due_ms"] > cur["fired_ms"]   # 发完推进到下一次
    lh.wait(lambda: len(fired(env)) >= 2)                                                     # 第二次照常来
    assert all(m["reminder_id"] == r["reminder_id"] and m["text"] == "提醒：喝水" for m in fired(env))
    assert len(lh.wait(lambda: lh.apns.got if len(lh.apns.got) >= 2 else None)) >= 2          # 每次都推
    # 同步里它只是一条提醒（同一个编号的新版本），带显示用的一句和下一次
    items = [i["reminder"] for i in c.sync("0")["items"] if i["type"] == "reminder"]
    assert {x["id"] for x in items} == {r["reminder_id"]} and items[-1]["repeat"]["text"] == "每 2 秒"
    # 标完成：只管已经到点的这一次（记下 done_ms），下一次照常来
    out = c.reminder(r["reminder_id"], status="done")["reminder"]
    assert out["status"] == "active" and out["done_ms"] >= out["fired_ms"] and out["repeat"]
    again = c.reminder(r["reminder_id"], status="done")["reminder"]         # 再点一次：这一次已经标过，什么都不变
    assert (again["due_ms"], again["done_ms"]) == (out["due_ms"], out["done_ms"]) or again["fired_ms"] != out["fired_ms"]
    n = len(fired(env))
    lh.wait(lambda: len(fired(env)) > n)
    # 取消：整条取消，以后不再来
    assert c.reminder(r["reminder_id"], status="cancelled")["reminder"]["status"] == "cancelled"
    n = len(fired(env))
    time.sleep(4.5)
    assert len(fired(env)) == n


def test_done_never_skips_skip_is_asked_for(lh, env):
    c = lh.client()
    r = cli.remind(env.pool, lh.settings, "吃药", within="1h", repeat="daily")
    seqs = env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder'")
    out = c.reminder(r["reminder_id"], status="done")["reminder"]          # 还没到点：没有可标的，什么都不变
    assert (out["status"], out["due_ms"], out["done_ms"]) == ("active", r["due_ms"], None)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder'") == seqs   # 没写新版本
    out = c.reminder(r["reminder_id"], skip="next", due_ms=r["due_ms"])["reminder"]      # 明说跳过下一次：跳到明天
    assert (out["status"], out["due_ms"], out["skipped_ms"], out["done_ms"]) == ("active", r["due_ms"] + 86_400_000, r["due_ms"], None)
    once = cli.remind(env.pool, lh.settings, "交房租", within="1h")
    with pytest.raises(ApiError) as e:                                     # 一次性的没有“下一次”
        c.reminder(once["reminder_id"], skip="next", due_ms=once["due_ms"])
    assert e.value.body["error"] == "bad_request"
    with pytest.raises(ApiError):
        c.reminder(r["reminder_id"], skip="all", due_ms=out["due_ms"])


def test_missed_times_fire_once(lh, env):
    lh.client()
    z = ZoneInfo(when.local_zone())
    first = (datetime.now(z) - timedelta(days=3)).replace(microsecond=0)
    rid = str(uuid.uuid4())
    with env.pool.connection() as conn:                      # 入口停了三天：每天的提醒错过了三次
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {
            "reminder_id": rid, "conversation_id": INBOX, "text": "吃药", "due_ms": ledger.ms(first), "tz": when.local_zone(),
            "status": "active", "fired_ms": None, "turn": None, "created_ms": ledger.ms(first), "origin": "asked",
            "repeat": when.cli_repeat("daily", first, None)}, ledger.ms(first))], 1 << 20)
    lh.app.notified("local_helper_records", "")
    lh.wait(lambda: fired(env))
    time.sleep(1)
    assert len(fired(env)) == 1                                # 只补最近的一次
    cur = reminders(env)[0]
    assert cur["due_ms"] > ledger.now_ms() and cur["due_ms"] - ledger.now_ms() <= 86_400_000


def test_repeat_ends_at_until(lh, env):
    lh.client()
    until = (datetime.now() + timedelta(seconds=2.5)).replace(microsecond=0).isoformat()
    r = cli.remind(env.pool, lh.settings, "看炉子", within="1s", repeat="1s", until=until)
    lh.wait(lambda: reminders(env)[0]["status"] == "done", timeout=15)
    cur = reminders(env)[0]
    assert cur["done_by"] == "repeat_end" and 1 <= len(fired(env)) <= 3
    n = len(fired(env))
    time.sleep(2)
    assert len(fired(env)) == n and r["repeat"]["until_ms"]


def test_time_libraries_stay_offline():
    """导入和结构化日期、重复计算都不能依赖联网。"""
    code = ("import socket\n"
            "def no(*a, **k): raise RuntimeError('联网了')\n"
            "socket.socket.connect = socket.socket.connect_ex = no\n"
            "socket.create_connection = socket.getaddrinfo = no\n"
            "from datetime import datetime\n"
            "from zoneinfo import ZoneInfo\n"
            "from local_helper.contracts import Schedule\n"
            "from local_helper.secretary import when, tools\n"
            "now = datetime(2026, 12, 9, 14, 20, tzinfo=ZoneInfo('Europe/London'))\n"
            "w = tools.schedule(Schedule(at='2026-12-11T07:00',zone='Europe/London',repeat='weekly:1,3,5',until='2026-12-31T23:59'),now)\n"
            "assert w.due and when.next_time(w.repeat, 'Europe/London', w.due)\n"
            "print('ok')\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)
    assert out.stdout.strip() == "ok", out.stderr


def test_two_times_in_one_message_make_two_reminders(lh, env):
    c = lh.client()
    tomorrow = (datetime.now(SHANGHAI)+timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    lh.local.plan = plan(*(remind_at("量血压", tomorrow.replace(hour=h), "daily") for h in [8, 20])).model_dump()
    lh.local.plan["supplement"] = True
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "每天早晚8点提醒我量血压"))
    rem = sorted((r["repeat"]["text"], r["text"]) for r in reminders(env))
    assert rem == [("每天 08:00", "量血压"), ("每天 20:00", "量血压")]
    note = outgoing_user(lh)
    assert note.count("量血压") == 2 and "每天 08:00" in note and "每天 20:00" in note


def test_a_choice_that_cannot_be_read_is_told_like_an_outage(lh, env, tmp_path):
    """在用哪个型号读不出来：什么都不发，状态也不看；过了半小时说一次、说得出怎么修，重新定了把那一条改成好了的。"""
    t, f = local(2027, 3, 1, 10), tmp_path / "choice.json"
    lh.app.started, lh.ctx.vision.choice = t, Choice(f, VISION_MODEL)
    f.write_text(json.dumps({"default": VISION_MODEL, "jobs": {}}))
    came, real = [], lh.ctx.vision._http._transport
    lh.ctx.vision._http._transport = httpx.MockTransport(lambda r: came.append(r) or real.handle_request(r))
    lh.beat(t)
    lh.judge()
    lh.beat(t + timedelta(minutes=60))
    (m,) = outages(env)
    assert came == [] and m["problem"] == "choice" and m["summary"] == "在用哪个本地模型从 3 月 1 日 10:00 起读不出来" and "local-helper model use" in m["text"]
    lh.ctx.vision.choice.use(VISION_MODEL)
    lh.beat(t + timedelta(minutes=90))
    (m,) = outages(env)
    assert came and m["fixed_ms"] and m["text"] == "在用哪个本地模型 3 月 1 日 10:00 到 11:30 读不出来，现在好了。"


def test_a_choice_that_breaks_while_the_model_is_down(lh, env, tmp_path):
    """说过模型连不上，选的型号又读不出来了：看不见模型好没好，不说它好了；读不出来从那时起另算。重新定了、模型也回来了，两条都改成好了的。"""
    t, f = local(2027, 3, 1, 10), tmp_path / "choice.json"
    at = lambda minutes: lh.beat(t + timedelta(minutes=minutes))           # noqa: E731
    told = lambda: {m["problem"]: (m["since_ms"], m["fixed_ms"]) for m in outages(env)}                                 # noqa: E731
    ms = lambda minutes: ledger.ms(t + timedelta(minutes=minutes))         # noqa: E731
    lh.app.started, lh.ctx.vision.choice = t - timedelta(hours=5), Choice(f, VISION_MODEL)
    lh.local.down = True
    at(0), at(45)
    assert told() == {"model": (ms(0), None)}
    f.write_text("{}")
    at(75)
    assert told() == {"model": (ms(0), None)}
    at(105)
    assert told() == {"model": (ms(0), None), "choice": (ms(75), None)}
    lh.ctx.vision.choice.use(VISION_MODEL)
    at(135)                                                                # 读得出来了，模型还断着
    assert told() == {"model": (ms(0), None), "choice": (ms(75), ms(135))}
    lh.local.down = False
    at(165)
    assert told() == {"model": (ms(0), ms(165)), "choice": (ms(75), ms(135))}


@pytest.mark.parametrize("how", ["服务上没有这个型号", "一问就出错"])
def test_a_model_that_answers_nothing_is_an_outage(env, tmp_path, how):
    """状态页好好的，在用的型号却答不了，看图描述一直停着：没有人问过它话，过了半小时也说一次；好了改成好了的。"""
    s = Basalt(lambda model, body: {}, loaded=QWEN)
    if how == "一问就出错":
        s.heard = lambda n: setattr(s, "refuse", 500 if n.path.endswith("completions") else None)
    else:
        s.missing = (MISTRAL,)
    h = Lh(env, tmp_path, local_url=s.url)
    try:
        t = local(2027, 3, 1, 10)
        h.app.started, h.ctx.vision.choice = t - timedelta(hours=5), Choice(tmp_path / "choice.json", MISTRAL)

        def beat(minutes: int) -> list[dict]:
            now = t + timedelta(minutes=minutes)
            env.project()                                                  # 投影器都没停着
            with env.pool.connection() as conn:                            # 后台活每次再试都写一次
                conn.execute("UPDATE projections SET state = %s WHERE name = 'screen_descriptions'",
                             (Jsonb({"error": "ModelUnavailable：服务上没有它", "error_at": now.isoformat()} if minutes < 60 else {}),))
            h.beat(now)
            return outages(env)
        assert beat(0) == []
        (m,) = beat(30)
        assert m["problem"] == "model" and m["fixed_ms"] is None
        s.heard, s.refuse, s.missing = lambda n: None, None, ()
        (m,) = beat(60)
        assert m["fixed_ms"] and {b["model"] for b in s.asked} == {MISTRAL}
    finally:
        h.stop()
        s.shutdown()
        s.server_close()


@pytest.fixture()
def health(env, tmp_path):
    """真的一问一答的模型服务，后台活每次再试都把错写进状态：照真的那个客户端看状态、数 token。"""
    s = Basalt(lambda model, body: {}, loaded=MISTRAL)
    h = Lh(env, tmp_path, local_url=s.url)
    t = local(2027, 3, 1, 10)
    h.app.started, h.ctx.vision.choice = t - timedelta(hours=5), Choice(tmp_path / "choice.json", MISTRAL)

    def beat(minutes: int) -> dict[str, tuple[int, int | None]]:
        """这一次心跳以后，说过的每一条：{毛病: (从第几分钟起, 第几分钟好的)}。"""
        now, error = t + timedelta(minutes=minutes), None
        env.project()                                                      # 投影器都没停着
        try:
            h.ctx.vision.status(), h.ctx.vision.tokens("字")
        except ModelUnavailable as e:
            error = {"error": f"{type(e).__name__}：{e}", "error_at": now.isoformat()}
        with env.pool.connection() as conn:
            conn.execute("UPDATE projections SET state = %s WHERE name = 'screen_descriptions'", (Jsonb(error or {}),))
        h.beat(now)
        since = lambda ms: ms and (ms - ledger.ms(t)) // 60_000            # noqa: E731
        return {m["problem"]: (since(m["since_ms"]), since(m["fixed_ms"])) for m in outages(env)}
    yield s, beat
    h.stop()
    s.shutdown()
    s.server_close()


WORKER = "worker:screen_descriptions"


@pytest.mark.parametrize("how", ["状态里缺东西", "没有状态页", "数不了 token"])
def test_background_work_stopped_while_the_model_still_answers(health, monkeypatch, how):
    """模型一问就答，后台活要用的状态页、数 token 却用不了：看图描述、总结一直停着，和它出别的错一样说一次；好了改成好了的。"""
    s, beat = health
    real = s.status
    if how == "状态里缺东西":
        monkeypatch.setattr(s, "status", lambda: {k: v for k, v in real().items() if k != "loaded"})
    else:
        path, code = ("status", 404) if how == "没有状态页" else ("tokenize", 500)
        s.heard = lambda n: setattr(s, "refuse", code if n.path.endswith(path) else None)
    assert beat(0) == {}
    assert beat(30) == beat(60) == {WORKER: (0, None)}
    monkeypatch.undo()
    s.heard, s.refuse = lambda n: None, None
    assert beat(90) == {WORKER: (0, 90)}


def test_background_work_that_only_just_met_an_outage_is_not_told(health):
    """模型断过，刚好：后台活还留着断的时候的错，下一次再试就好了，不另说它。断着的时候说的是模型。"""
    s, beat = health
    s.refuse = 503
    assert beat(0) == {} and beat(30) == {"model": (0, None)}
    s.heard = lambda n: setattr(s, "refuse", None if n.path.endswith(("completions", "models")) else 503)       # 这一次心跳看见的：模型答了，错还在
    assert beat(60) == {"model": (0, 60)}
    s.heard, s.refuse = lambda n: None, None
    assert beat(90) == {"model": (0, 60)}


def test_a_model_that_goes_down_does_not_mend_the_background_work(health):
    """说过后台活停着，模型后来也断了：看不见后台活好没好，那一条不说好了。"""
    s, beat = health
    s.heard = lambda n: setattr(s, "refuse", 500 if n.path.endswith("tokenize") else None)
    assert beat(0) == {} and beat(30) == {WORKER: (0, None)}
    s.heard, s.refuse = lambda n: None, 503
    assert beat(60) == {WORKER: (0, None)}
    assert beat(90) == {WORKER: (0, None), "model": (60, None)}
    s.refuse = None
    assert beat(120) == {WORKER: (0, 120), "model": (60, 120)}


def test_long_messages_still_fit_the_model(lh, env):
    """默认跟进提案的预算内保留完整短消息。到点复查的历史摘要仍需保留本轮重点。"""
    c, conv, long = lh.client(), uid(), "头" + "编" * 6500 + "尾"
    lh.local.answers[INFERRED] = {"followups": []}
    history = [long, "我妹下个月搬家", long, long]
    for n, text in enumerate([*history, "好的"], 1):
        lh.cloud.answers.append(["好"])
        assert follow(c.send(conv, uid(), text))["end"]["type"] == "done"
        lh.wait(lambda: len(lh.local.asked(INFERRED)) == n)
    p = lh.local.asked(INFERRED)[-1]
    data = json.loads("{" + p.split("\n{")[-1])["input"]
    assert data["segments"][0]["text"] == "好的" and data["history"] == history
    assert len(p) <= 48_000
    inferred(env, "搬家怎么样了", datetime.now().astimezone() - timedelta(minutes=5), conv)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "搬家怎么样了？", "alert": "搬家"}
    lh.beat((datetime.now().astimezone() + timedelta(days=1)).replace(hour=10))
    (p,) = lh.local.asked(FOLLOWUP)
    assert "我妹下个月搬家" in p and "好的" in p and p.count("头编") == p.count("编尾") == 3
    assert len(p) <= 48_000


@pytest.mark.parametrize("name", ["decide", "errand", "infer", "search"])
def test_context_limit_is_explicit_without_inference_or_write(name):
    from types import SimpleNamespace
    from local_helper import agent, gateway, runtime
    from local_helper.contracts import Followups, LocalBatch, Search
    from local_helper.secretary.turn import Turn

    class Never:
        def infer(self, request, abort):
            pytest.fail("预算超限时不得悄悄截短并继续推理")

    def execute(decision):
        pytest.fail("预算超限时不得执行工具")

    assistant, trace = runtime.configured(Never(), None, url=None), []
    context = {"text": "甲" * 48_001}
    if name == "decide":
        gw = SimpleNamespace(assistant=assistant, history_limit=6)
        turn = Turn(gw, dict(question=context["text"]), datetime.now(SHANGHAI), gateway._Clock(),
                    None, {"done": []}, None)
        with pytest.raises(gateway.ContextLimit) as exc:
            turn.execute()
        trace = turn.trace
        assert not turn.steps and exc.value.evidence["size"] > 48_000
    else:
        forms = {"errand": LocalBatch, "infer": Followups, "search": Search}
        output = agent.structured(assistant, name, context, forms[name], execute, trace)
        assert trace[0]["result"]["code"] == output.code
    assert len(trace) == 1 and trace[0]["raw"] is None and trace[0]["usage"] == {}
    result = trace[0]["result"]
    assert result["code"] == "context_limit" and not result["retryable"]
    assert result["evidence"]["size"] > result["evidence"]["limit"] == 48_000
    assert "甲" not in json.dumps(trace, ensure_ascii=False)


def broken_choice(lh, f):
    """在用哪个型号的文件写成旧的样子（读不出来）。返回再定一次的那一下。"""
    f.write_text(json.dumps({"default": VISION_MODEL, "jobs": {}}))
    return lambda: lh.ctx.vision.choice.use(VISION_MODEL)


def test_the_choice_breaks_while_the_model_is_down(lh, env, tmp_path):
    """说过模型用不了，它还没好，在用哪个型号又读不出来了：不说模型好了；读不出来的那一条从它坏的时候算起。重新定了，模型还是不答：
    读不出来的那一条好了，模型的那一条还是从头一次算起，写着这时候为什么。"""
    t = local(2027, 3, 1, 10)
    lh.app.started, lh.ctx.vision.choice = t - timedelta(hours=1), Choice(tmp_path / "choice.json", VISION_MODEL)
    lh.ctx.vision.choice.use(VISION_MODEL)
    lh.local.down = True
    lh.beat(t)
    lh.beat(t + timedelta(minutes=30))
    (m,) = outages(env)
    assert m["problem"] == "model" and "从 3 月 1 日 10:00 起用不了" in m["text"]
    mend = broken_choice(lh, tmp_path / "choice.json")
    lh.beat(t + timedelta(minutes=60))
    lh.beat(t + timedelta(minutes=90))
    by = {x["problem"]: x for x in outages(env)}
    assert by["model"]["text"] == m["text"] and by["model"]["fixed_ms"] is None
    assert by["choice"]["summary"] == "在用哪个本地模型从 3 月 1 日 11:00 起读不出来"
    mend()
    lh.beat(t + timedelta(minutes=120))
    by = {x["problem"]: x for x in outages(env)}
    assert by["choice"]["text"] == "在用哪个本地模型 3 月 1 日 11:00 到 12:00 读不出来，现在好了。"
    assert by["model"]["fixed_ms"] is None and "从 3 月 1 日 10:00 起用不了" in by["model"]["text"] and "问它时：。" not in by["model"]["text"]
    lh.local.down = False
    lh.beat(t + timedelta(minutes=150))
    assert all(x["fixed_ms"] for x in outages(env))


def test_the_choice_is_mended_and_the_model_does_not_answer(lh, env, tmp_path):
    """在用哪个型号读不出来，说过了；重新定了，模型不答：那一条好了，过半小时另说模型用不了，从问不成的时候算起、写着为什么。"""
    t = local(2027, 3, 1, 10)
    lh.app.started, lh.ctx.vision.choice = t - timedelta(hours=1), Choice(tmp_path / "choice.json", VISION_MODEL)
    mend = broken_choice(lh, tmp_path / "choice.json")
    lh.beat(t)
    lh.beat(t + timedelta(minutes=30))
    assert [x["problem"] for x in outages(env)] == ["choice"]
    mend()
    lh.local.down = True
    lh.beat(t + timedelta(minutes=60))
    (m,) = outages(env)
    assert m["problem"] == "choice" and m["fixed_ms"]
    lh.beat(t + timedelta(minutes=90))
    by = {x["problem"]: x for x in outages(env)}
    assert by["choice"]["fixed_ms"] and "从 3 月 1 日 11:00 起用不了" in by["model"]["text"] and "问它时：。" not in by["model"]["text"]


def test_the_model_message_says_why_it_is_down_now(lh, env):
    """先是报错，后来那台上没有这个型号了：那一条换成这时候的原因，起头的时刻不变，不另说、不再推送。"""
    lh.client().push_token("ab" * 32)
    t, why = local(2027, 3, 1, 10), ["极小的请求返回 503：busy"]
    lh.app.started = t - timedelta(hours=1)

    def ping():
        raise ModelUnavailable(why[0])
    lh.ctx.vision.ping = ping
    lh.app.model_failed(ModelUnavailable("问的时候断了"))
    lh.app.model_down = (t, lh.app.model_down[1])
    lh.beat(t + timedelta(minutes=30))
    (m,) = outages(env)
    assert why[0] in m["text"]
    why[0] = "服务上没有编的型号"
    lh.beat(t + timedelta(minutes=60))
    (now,) = outages(env)
    assert now["message_id"] == m["message_id"] and why[0] in now["text"] and "503" not in now["text"] and now["since_ms"] == ledger.ms(t)
    lh.wait(lambda: lh.apns.got)
    assert len(lh.apns.got) == 1


def test_a_model_that_went_away_is_one_outage(lh, env):
    """模型断着，看图描述那个线程也说用不了：只算模型断了，不另说它的后台活出错。连不上、没有动静了都是；它自己出的错照说。"""
    now = datetime.now().astimezone()
    env.project()
    lh.local.down = True
    for e, own in ((ModelUnavailable("x"), False), (Silent("x"), False), (ModelChoiceUnreadable("x"), False), (RuntimeError("x"), True)):
        with env.pool.connection() as conn:
            conn.execute("UPDATE projections SET state = %s WHERE name = 'screen_descriptions'", (Jsonb({"error": where(e), "error_at": now.isoformat()}),))
        _, watching, _, _ = lh.app.health.run(lh.app, now)
        assert ("worker:screen_descriptions" in watching) is own, type(e)


def test_followup_replans_instead_of_discarding_an_unknown_habit(lh, env):
    c, conv, calls = lh.client(), uid(), []
    at = (datetime.now().astimezone() + timedelta(days=2)).replace(microsecond=0)
    def propose(prompt):
        calls.append(prompt)
        return {"followups": [{"segment": 0, "what": "核对到期时间", "when": at.isoformat(),
                                "habit": "h999999" if len(calls) == 1 else None}]}
    lh.local.answers[INFERRED] = propose
    lh.cloud.answers.append(["好的。"])
    assert follow(c.send(conv, uid(), "后天办完续期"))["end"]["type"] == "done"
    (saved,) = lh.wait(lambda: [x for x in reminders(env) if x["origin"] == "inferred"])
    assert len(calls) == 2 and "invalid_habit_reference" in calls[1] and "h999999" in calls[1]
    assert saved["due_ms"] == int(at.timestamp() * 1000)
