"""删除（erase.py，docs/删除.md）在秘书这边的收尾：删掉一个秘书对话以后，再往里发消息、同步、到点的跟进、回答到一半，
都不出 500，也不留下被删的内容；同步里带删除通知（docs/秘书接口.md 第 3.2 节）。真的 uvicorn + 真的数据库 + 参考客户端。
数据全是编的。"""

from __future__ import annotations
from privacy_decision import ORDINARY, LOCAL

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import pytest
from conftest import ms, note
from late import Job, everywhere, stop
from test_erase import fake_screenpipe
from test_secretary import FOLLOWUP, INFERRED, Lh, uid

from local_helper import erase
from local_helper.secretary import INBOX, cli, heartbeat, server
from local_helper.secretary.client import ApiError, follow


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def erase_conversation(env, conv: str, turns: bool = False) -> dict:
    return erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv, turns=turns), by="测试", screenpipe=None)


def left(env, conv: str) -> int:
    """这个对话还剩多少没删的记录（App 这层、每一轮、留底、推送）。"""
    return env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND (payload->>'conversation_id' = %s"
                      " OR payload->>'conversation' = %s OR ext_id = %s OR ext_id LIKE %s)", conv, conv, conv, f"{conv}/%%")


def tomorrow():
    return (datetime.now().astimezone()+timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0).isoformat()


def schedule(text):
    return dict(actions=[dict(tool="remind", text=text, schedule=dict(at=tomorrow(), zone="Europe/London", repeat=None, until=None))], question=None, supplement=True)


def a_conversation(lh, c) -> tuple[str, dict]:
    """一个对话：一句带提醒的话（明说的提醒、推断的跟进各一条），答完。返回（对话编号，同步的一页）。"""
    lh.local.plan = schedule("给张三打电话")
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": tomorrow(), "segment": 0}]}
    lh.cloud.answers.append(["好的。"])
    conv = uid()
    follow(c.send(conv, uid(), "明天上午9点提醒我给张三打电话，下午还有个面试"))
    lh.wait(lambda: lh.env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 2)
    lh.local.plan = {"actions": [], "question": None}
    lh.local.answers[INFERRED] = {"followups": []}
    return conv, c.sync("0")


def test_erased_conversation_sync_and_new_messages(lh, env):
    c = lh.client()
    conv, page = a_conversation(lh, c)
    ids = {i["type"]: i for i in page["items"]}
    assert {"conversation", "message", "turn", "reminder"} <= set(ids)
    rep = erase_conversation(env, conv)
    assert rep["seq"] and left(env, conv) == 0
    # 同步：在删除记录的位置上一条 erased，列出这个对话、它的消息、提醒、每一轮
    got = c.sync(page["cursor"])
    (item,) = got["items"]
    assert item["type"] == "erased" and item["seq"] == rep["seq"]
    gone = item["erased"]
    assert gone["conversations"] == [conv] and len(gone["reminders"]) == 2
    assert {"conversation_id": conv, "turn": 1} in gone["turns"]
    message_ids = {i["message"]["id"] for i in page["items"] if i["type"] == "message"}
    assert message_ids <= set(gone["messages"])                       # 你发的那句和回答（编号「对话/1」）都在
    assert c.sync("0")["items"] == [i for i in c.sync("0")["items"] if i["type"] == "erased"]   # 从头同步：只剩通知
    # 再往里发消息（App 还没同步到删除）：410 erased，什么都不写
    n = env.scalar("SELECT count(*) FROM records")
    with pytest.raises(ApiError) as e:
        list(c.send(conv, uid(), "还在吗"))
    assert (e.value.status, e.value.body["error"]) == (410, "erased")
    assert env.scalar("SELECT count(*) FROM records") == n
    # 被删的那句原样重发（同一个 message_id）：也是 410，不是 500
    first = [i["message"]["id"] for i in page["items"] if i["type"] == "message" and i["message"]["role"] == "user"][0]
    with pytest.raises(ApiError) as e:
        list(c.send(conv, first, "明天上午9点提醒我给张三打电话，下午还有个面试"))
    assert e.value.status == 410
    # 别的对话照常
    lh.cloud.answers.append(["嗯"])
    assert follow(c.send(uid(), uid(), "你好"))["end"]["type"] == "done"


def test_erased_followup_and_reminder_are_not_fired(lh, env):
    c = lh.client()
    conv, page = a_conversation(lh, c)
    due = datetime.fromtimestamp(env.scalar("SELECT max(due_ms) FROM chat_reminders WHERE conversation_id = %s",
                                            conv) / 1000).astimezone()
    erase_conversation(env, conv)
    lh.app.catch_up()
    lh.beat(due.replace(hour=10) + timedelta(days=1))                 # 跟进到点：已经删了，不问模型、不发
    assert lh.local.asked(FOLLOWUP) == []
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL"
                      " AND payload->>'conversation_id' = %s", conv) == 0
    assert left(env, conv) == 0 and lh.died == []
    for r in (i["reminder"]["id"] for i in page["items"] if i["type"] == "reminder"):   # App 还没同步到删除，点了完成
        with pytest.raises(ApiError) as e:
            c.reminder(r, status="done")
        assert (e.value.status, e.value.body["error"]) == (410, "erased")


def test_reminder_head_gone_between_two_steps(lh, env, monkeypatch):
    """提醒刚好在“列出到点的”（投影表）和“读它的当前版本”（总账）之间被删：跳过，不出错，什么都不发。
    到点的明说的提醒（fire_due）、心跳里的跟进（followups.handle）都一样。"""
    from local_helper.secretary import followups
    c = lh.client()
    conv, _ = a_conversation(lh, c)
    rid = env.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred' AND conversation_id = %s", conv)
    erase_conversation(env, conv)                                       # 投影器还没跟上：chat_reminders 里还在
    assert followups.handle(lh.app, rid, datetime.now().astimezone() + timedelta(days=3), partial(heartbeat.limits, lh.app)) == "skipped"
    r = cli.remind(env.pool, lh.settings, "交房租", within="1h")
    lh.app.catch_up()
    with env.pool.connection() as conn:                                 # 投影表里让它到点
        conn.execute("UPDATE chat_reminders SET due_ms = 0 WHERE reminder_id = %s", (r["reminder_id"],))
    t = datetime.fromtimestamp(r["created_ms"] / 1000).astimezone()
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(seconds=1), source="secretary"), by="测试",
                  screenpipe=None)
    monkeypatch.setattr(lh.app, "catch_up", lambda: None)               # 投影器还没跟上
    lh.app.fire_due()
    assert lh.died == [] and env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive'"
                                        " AND payload->>'reminder_id' = %s", r["reminder_id"]) == 0


def test_erased_while_answering(lh, env):
    """回答到一半，这个对话被彻底删了：入口看到删除记录马上停下这一轮（像点了停止），流里出 erased，
    什么都不再写（也不写 failed），不出 500。之后接着收、看这一轮、停止都回 410 erased。"""
    c = lh.client()
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, uid(), "讲个长故事")
    for ev in stream:
        if ev["type"] == "delta":
            break
    erase_conversation(env, conv)
    threading.Timer(0.5, gate.set).start()
    st = follow(stream)
    assert (st["end"]["type"], st["end"]["error"]) == ("error", "erased") and "后半句" not in st["text"]
    time.sleep(0.5)
    assert left(env, conv) == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND erased_by IS NULL") == 0
    for call in (lambda: list(c.events(conv, 1)), lambda: c.turn(conv, 1), lambda: c.cancel(conv, 1)):
        with pytest.raises(ApiError) as e:
            call()
        assert (e.value.status, e.value.body["error"]) == (410, "erased")
    assert (conv, 1) not in lh.app.runs                            # 内存里的事件也扔了


def test_erased_before_the_first_write(lh, env):
    """查资料时就被删了（那一轮的身份还不在总账里，删除记不到它）：发给云端之前那一版也不写。"""
    c = lh.client()
    conv = uid()
    gate = threading.Event()
    lh.local.hold = ("定下怎么查", gate)          # 本地模型定查什么的时候删
    stream = c.send(conv, uid(), "我昨天在干什么")
    assert next(stream)["type"] == "accepted"
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_turns WHERE conversation_id = %s", conv))
    erase_conversation(env, conv)
    gate.set()
    assert follow(stream)["end"]["error"] == "erased"
    time.sleep(0.5)
    assert left(env, conv) == 0 and env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn'"
                                                " AND erased_by IS NULL") == 0
    assert lh.cloud.calls == 0


def test_erased_between_written_and_told(lh, env, monkeypatch):
    """回答写进了总账，还没读回来告诉 App，对话就被删了：结尾是“已经删了”，不是出错；内存里也不留。"""
    c, conv = lh.client(), uid()
    lh.cloud.answers.append(["嗯"])
    gate = stop(monkeypatch, server.Entrance, "_done")
    turn = Job(lambda: follow(c.send(conv, uid(), "讲个故事")))
    gate.reached()
    erase_conversation(env, conv)
    gate.go.set()
    end = turn.done()["end"]
    assert (end["type"], end["error"]) == ("error", "erased") and (conv, 1) not in lh.app.runs and left(env, conv) == 0


def test_a_line_it_carried_is_erased_between_written_and_told(lh, env, monkeypatch):
    """回答写进了总账，还没读回来告诉 App，它带着的一条记住的事删了：总账里这一轮是答完的（擦过的那一版），流里说的也是答完，给的是擦过的。"""
    from test_secretary_erase_late import WORD, forget, keep
    c, conv, line = lh.client(), uid(), keep(lh)
    lh.cloud.answers.append(["晴。"])
    gate = stop(monkeypatch, server.Entrance, "_done")
    job = Job(lambda: follow(c.send(conv, uid(), "今天天气怎么样")))
    gate.reached()
    assert WORD in str(turn(env, conv, 1)["outgoing"])
    forget(lh, line)
    gate.go.set()
    end = job.done()["end"]
    assert (end["type"], end["message"]["text"], end["turn"]["status"]) == ("done", "晴。", "done") and WORD not in str(end)
    assert end["outgoing"] == turn(env, conv, 1)["outgoing"] and turn(env, conv, 1)["status"] == "done"


def test_the_end_is_told_when_it_cannot_be_written(lh, env, monkeypatch):
    """用到的资料删了，记这一轮没答完的时候数据库出了错：流照样有结尾，不说这一轮删了（App 会把他那句删掉）。"""
    from test_secretary_erase_late import forget, keep
    c, conv, line, gate = lh.client(), uid(), keep(lh), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, uid(), "今天天气怎么样")
    for ev in stream:
        if ev["type"] == "delta":
            break
    forget(lh, line)

    def broken(*a):
        raise RuntimeError("数据库断了")
    monkeypatch.setattr(lh.app, "_erased_midway", broken)
    monkeypatch.setattr(threading, "excepthook", lambda e: None)
    gate.set()
    assert follow(stream)["end"]["error"] == "material_erased"


def test_erased_later_turns_only(lh, env):
    """第 2 轮查到的资料被删了，加 --turns：从第 2 轮起删（那一轮、你那句、回答、那一轮建的提醒）。同步里列出这些；
    对话还在，第 1 轮还在；被删的轮次编号不再用，接着问是第 3 轮。"""
    c = lh.client()
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    follow(c.send(conv, uid(), "第一句"))
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])       # 第 1 轮以后才有
    env.project()
    lh.local.keywords, lh.local.plan = ["暗号甲乙丙"], schedule("查暗号")
    lh.cloud.answers.append(["嗯嗯"])
    second = follow(c.send(conv, uid(), "暗号是什么，明天上午9点提醒我查暗号"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 1)
    lh.local.keywords, lh.local.plan = [], {"actions": [], "question": None}
    page = c.sync("0")
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime.fromisoformat("2026-12-01T07:59:00+00:00"),
                                                             datetime.fromisoformat("2026-12-01T08:01:00+00:00"),
                                                             source="iphone:notes", turns=True), by="测试", screenpipe=None)
    assert rep["turns"]["referencing"] == 1
    (item,) = c.sync(page["cursor"])["items"]
    gone = item["erased"]
    assert gone["conversations"] == [] and gone["turns"] == [{"conversation_id": conv, "turn": 2}]
    assert set(gone["messages"]) == {second["events"][0]["message"]["id"], f"{conv}/2"}
    reminder = [i["reminder"]["id"] for i in page["items"] if i["type"] == "reminder"]
    assert gone["reminders"] == reminder and len(reminder) == 1
    lh.cloud.answers.append(["第三轮"])
    st = follow(c.send(conv, uid(), "第三句"))
    assert st["end"]["type"] == "done" and st["events"][0]["turn"] == 3


def test_inbox_is_emptied_not_removed(lh, env):
    """“秘书”对话只清空：删掉到下令那一刻为止的主动消息、提醒、推送记录，对话本身那条留着、不进拒收名单。
    同步里的删除通知只列消息和提醒（conversations 是空的）；之后主动消息照常发进来，往里发消息照常收，App 不用补对话。
    往里问过的话（轮次）删了以后，原样重发那一句回 410。"""
    c = lh.client()
    c.push_token("ab" * 32)
    cli.remind(env.pool, lh.settings, "交房租", within="1s")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'"))
    page = c.sync("0")
    assert [i["conversation"]["id"] for i in page["items"] if i["type"] == "conversation"] == [INBOX]
    rep = erase_conversation(env, INBOX)
    assert rep["records"] == {"chat.proactive": 1, "chat.reminder": 1, "push.sent": 1}
    (item,) = c.sync(page["cursor"])["items"]
    assert item["type"] == "erased"
    gone = item["erased"]
    assert gone["conversations"] == [] and gone["turns"] == []
    assert len(gone["messages"]) == 1 and len(gone["reminders"]) == 1
    assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND kind = 'chat.conversation'"
                      " AND ext_id = %s", INBOX) == 1
    assert env.scalar("SELECT count(*) FROM tombstones WHERE kind = 'chat.conversation'") == 0
    assert left(env, INBOX) == 1                                         # 只剩对话本身
    # 之后：主动消息照常进来，往里发消息照常收；同步里没有补出来的对话
    lh.app.failed("test", "测试的问题出了一次。", since=None, seen=set())
    lh.cloud.answers.append(["在"])
    mid = uid()
    assert follow(c.send(INBOX, mid, "你好"))["end"]["type"] == "done"
    after = c.sync(str(item["seq"]))["items"]
    assert not [i for i in after if i["type"] in ("conversation", "erased")]
    assert {i["message"]["text"] for i in after if i["type"] == "message"} >= {"测试的问题出了一次。", "你好"}
    # 再清空一次：这回有往里问过的一轮；被删的那一句原样重发回 410，新的一句照常
    erase_conversation(env, INBOX)
    with pytest.raises(ApiError) as e:
        list(c.send(INBOX, mid, "你好"))
    assert (e.value.status, e.value.body["error"]) == (410, "erased")
    lh.cloud.answers.append(["还在"])
    assert follow(c.send(INBOX, uid(), "还在吗"))["end"]["type"] == "done"
    assert left(env, INBOX) > 1


def test_upload_answer_has_refused(lh, env):
    c = lh.client()
    rec = {"source": "iphone:health", "kind": "health.sample", "ext_id": "H-1", "t_event_ms": 1_796_700_000_000,
           "t_captured_ms": 1_796_700_060_000, "payload": {"type": "heart_rate", "value": 62}}
    assert c.upload([rec]) == {"records": 1, "new": 1, "same": 0, "refused": 0}
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime.fromtimestamp(1_796_699_999).astimezone(),
                                                       datetime.fromtimestamp(1_796_700_001).astimezone(),
                                                       source="iphone:health"), by="测试", screenpipe=None)
    assert c.upload([{**rec, "t_captured_ms": 1_796_700_070_000}]) == {"records": 1, "new": 0, "same": 0, "refused": 1}


def test_chat_projection_clears_by_full_identity(lh, env):
    """投影器 chat 清除时认完整的身份（来源、种类、编号）：别的来源同名的种类和编号清不到秘书的对话。"""
    from local_helper.projections.chat import ChatProjector
    c = lh.client()
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    mid = follow(c.send(conv, uid(), "你好"))["events"][0]["message"]["id"]
    lh.app.catch_up()
    p = ChatProjector()
    with env.pool.connection() as conn, conn.transaction():
        cur = conn.cursor()
        for kind, ext_id in (("chat.conversation", conv), ("chat.message", mid), ("gateway.turn", f"{conv}/1")):
            p.clear(cur, {"source_id": "local-helper", "kind": kind, "ext_id": ext_id}, [])
        assert cur.execute("SELECT count(*) AS n FROM chat_turns WHERE conversation_id = %s AND status = 'done'",
                           (conv,)).fetchone()["n"] == 1
        assert cur.execute("SELECT count(*) AS n FROM chat_conversations WHERE conversation_id = %s",
                           (conv,)).fetchone()["n"] == 1
        p.clear(cur, {"source_id": "secretary", "kind": "chat.conversation", "ext_id": conv}, [])
        assert cur.execute("SELECT count(*) AS n FROM chat_conversations WHERE conversation_id = %s",
                           (conv,)).fetchone()["n"] == 0


def test_heartbeat_after_an_erased_conversation(lh, env):
    """删过一个秘书对话（它的主动消息有推送记录）以后跑心跳：系统检查挑推送记录的当前版本时不算删掉的版本，不出错。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.cloud.answers.append(["嗯"])
    conv = uid()
    follow(c.send(conv, uid(), "你好"))
    cli.remind(env.pool, lh.settings, "交房租", within="1s", conversation=conv)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'"))
    erase_conversation(env, conv)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent' AND erased_by IS NOT NULL") >= 1
    lh.beat(datetime.now().astimezone().replace(hour=12))           # 时段之内
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL"
                      " AND payload->>'reason' = 'job_failed'") == 0
    beat = env.scalar("SELECT payload FROM records WHERE kind = 'audit.beat' ORDER BY seq DESC LIMIT 1")
    assert beat["health"]["told"] == []


def test_quota_counts_erased_proactive_messages(lh, env):
    """清空“秘书”对话以后，当天的名额照发出过的算：删掉的主动消息看不出是哪一种，也算进去。"""
    from local_helper.secretary import heartbeat
    lh.app.say(INBOX, "followup", "编的：面试怎么样了？", "面试怎么样了？", since=None, seen=set())
    lh.app.say(INBOX, "reminder", "提醒：编的：交房租", "交房租", since=None, seen=set())
    now = datetime.now().astimezone()
    assert heartbeat.left(lh.app, now, heartbeat.DAILY) == heartbeat.DAILY - 1
    erase_conversation(env, INBOX)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL") == 0
    assert heartbeat.left(lh.app, now, heartbeat.DAILY) == heartbeat.DAILY - 2          # 宁可少发：提醒那条也算进去了


def test_quota_counts_a_rewritten_message_on_its_first_day(lh, env):
    """以前说的后台毛病今天改成好了的，再清空“秘书”对话：它是以前那天说的，不占今天的名额。"""
    from local_helper.secretary import heartbeat, ledger
    now = datetime.now().astimezone().replace(hour=12)                # 心跳只在时段里
    mid, old = uid(), now - timedelta(days=5)
    p = {"conversation_id": INBOX, "message_id": mid, "text": "Windows 那台的本地模型从那天起连不上。", "summary": "x",
         "reason": "job_failed", "reminder_id": None, "problem": "model", "since_ms": ledger.ms(old), "fixed_ms": None}
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, ledger.SERVER, [ledger.record("chat.proactive", mid, p, ledger.ms(old))], 1 << 20)
    lh.beat(now)
    versions = "SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND ext_id = %s"
    assert env.scalar(versions, mid) == 2
    erase_conversation(env, INBOX)
    assert env.scalar(versions + " AND erased_by IS NOT NULL", mid) == 2
    assert heartbeat.left(lh.app, now, heartbeat.DAILY) == heartbeat.DAILY


def test_turns_erased_while_the_followup_asks_the_model(lh, env):
    """--turns 删掉了建跟进的那一轮（对话本身还在）：跟进到点、正在问本地模型时删的，答回来以后什么都不写。"""
    c = lh.client()
    c.push_token("ab" * 32)
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    follow(c.send(conv, uid(), "第一句"))
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    lh.local.answers[INFERRED] = {"followups": [{"what": "暗号对上了没有", "when": tomorrow(), "segment": 0}]}
    lh.cloud.answers.append(["嗯嗯"])
    follow(c.send(conv, uid(), "暗号是什么，明天要去对一下"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 1)
    lh.local.keywords, lh.local.answers[INFERRED] = [], {"followups": []}
    due = env.scalar("SELECT due_ms FROM chat_reminders WHERE conversation_id = %s", conv)
    gate = threading.Event()
    lh.local.hold = (FOLLOWUP, gate)
    beat = threading.Thread(target=lh.beat, args=(datetime.fromtimestamp(due / 1000).astimezone() + timedelta(hours=1),))
    beat.start()
    lh.wait(lambda: lh.local.asked(FOLLOWUP))
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime.fromisoformat("2026-12-01T07:59:00+00:00"),
                                                             datetime.fromisoformat("2026-12-01T08:01:00+00:00"),
                                                             source="iphone:notes", turns=True), by="测试", screenpipe=None)
    assert rep["turns"]["erased"]
    gate.set()
    beat.join(30)
    time.sleep(0.5)
    for kind in ("chat.proactive", "push.sent", "audit.followup"):
        assert env.scalar("SELECT count(*) FROM records WHERE kind = %s AND erased_by IS NULL", kind) == 0, kind
    assert lh.died == []


def test_push_retry_stops_once_the_message_is_erased(lh, env):
    """推送失败、等着重试的这一阵里，这条消息被彻底删了：不再发（只发过删之前那一次）。"""
    c = lh.client()
    c.push_token("ab" * 32)

    class EraseOnFirst(list):            # Apple 第一次回 503 的时候，“秘书”对话被清空了
        def pop(self, i=-1):
            if len(self) == 3:
                erase_conversation(env, INBOX)
            return super().pop(i)

    lh.apns.replies = EraseOnFirst([(503, "ServiceUnavailable")] * 3)
    cli.remind(env.pool, lh.settings, "交房租", within="1s")
    lh.wait(lambda: len(lh.apns.replies) == 2)       # 删完了，那一次也回了
    time.sleep(1.5)                      # 不停的话 0.3、0.6 秒后各重试一次
    assert len(lh.apns.got) == 1 and len(lh.apns.replies) == 2
    assert env.scalar("SELECT count(*) FROM tombstones WHERE kind = 'chat.proactive'") == 1


# ───────────── 正在跑的问答、看清单，用到的资料被 --turns 删了 ─────────────

PREPARE_ASKED = "你在帮一个人把问题交给云端的大模型回答"      # 网关第 3 步（挑资料）：这时已经查完资料（found）
UTC = timezone.utc


def at(t: str) -> datetime:
    return datetime.fromisoformat(t).replace(tzinfo=UTC)


def screen(env, t: str, text: str) -> int:
    """一帧屏幕记录（Claude 的窗口），投影器跑完。返回它的编号。"""
    from test_screen_descriptions import shot
    rec = shot(env, t, "Claude", "Claude", text)
    env.w.upload([rec])
    env.project()
    return env.scalar("SELECT max(seq) FROM records WHERE kind = 'screen.frame' AND ext_id = %s", rec["ext_id"])


def ask_while_erasing(lh, env, scope: erase.Scope) -> tuple[str, dict]:
    """问一句；网关查完资料、在等本地模型挑资料时删（scope）。返回（对话编号，follow 的结果）。"""
    c = lh.client()
    conv, gate = uid(), threading.Event()
    lh.local.hold = (PREPARE_ASKED, gate)
    lh.cloud.answers.append(["照着资料答：", "天王盖地虎"])
    stream = c.send(conv, uid(), "暗号是什么")
    assert next(stream)["type"] == "accepted"
    lh.wait(lambda: lh.local.asked(PREPARE_ASKED))
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    gate.set()
    got = follow(stream)
    lh.local.hold = None
    env.project()
    return conv, got


def nothing_of(env, conv: str, got: dict) -> None:
    """删的是它用到的资料，对话、他那句都在：这一轮只有一版没答完，里面只有他问的；检索、代号对照表里没有被删的字。"""
    assert got["end"]["error"] == "material_erased" and got["text"] == ""
    (p,) = env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'gateway.turn' AND split_part(ext_id, '/', 1) = %s", conv)
    assert (p["status"], p["error_code"], p["error"], p["cloud_called"]) == ("failed", "material_erased", got["end"]["detail"], False)
    assert p["question"] == "暗号是什么" and not {"found", "outgoing", "held", "local_materials", "answer"} & p.keys()
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []
    assert env.scalar("SELECT count(*) FROM gateway_codes") == 0


def test_turn_in_flight_uses_a_frame_erased_with_turns(lh, env):
    """问答在等本地模型时，带 --turns 删掉它查到的一帧：查到的不写（发出前那一版也不写，云端没被叫），这一轮记成没答完。"""
    screen(env, "2026-12-08T13:00:00", "暗号 天王盖地虎")
    lh.local.keywords = ["天王盖地虎"]
    conv, got = ask_while_erasing(lh, env, erase.Scope(at("2026-12-08T12:59:00"), at("2026-12-08T13:01:00"),
                                                       app="Claude", turns=True))
    assert lh.cloud.calls == 0
    nothing_of(env, conv, got)


def test_turn_in_flight_uses_a_memo_erased_with_turns(lh, env):
    """同上，查到的是一条口述备忘（手机带来的文字）。"""
    from test_voice import memo
    env.w.upload([memo(env, "m-1", "2026-12-08T13:00:00", transcript="暗号是天王盖地虎")])
    env.project()
    lh.local.keywords = ["天王盖地虎"]
    conv, got = ask_while_erasing(lh, env, erase.Scope(at("2026-12-08T12:59:00"), at("2026-12-08T13:01:00"),
                                                       source="iphone:voice", turns=True))
    assert lh.cloud.calls == 0
    nothing_of(env, conv, got)


def test_turn_in_flight_uses_an_hour_summary_whose_frame_is_erased(lh, env):
    """只查到一条小时总结（它的编号是那一小时没删的第一帧），删的是那一小时里的另一帧：照样认出来，不写。"""
    from local_helper.projections import summary, touch
    first = screen(env, "2026-12-08T13:00:00", "公开 苹果派")
    screen(env, "2026-12-08T13:20:00", "暗号 天王盖地虎")
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary,"
                     " blocks, entities, model, prompt, took_ms) VALUES ('mac:screen', 'hour', %s, %s, '2026-12-08', 0, %s,"
                     " 'x', '下午开了西瓜大会，对了暗号天王盖地虎。', '[]', '{}', 'm', 'p', 0)",
                     (at("2026-12-08T13:00:00"), at("2026-12-08T14:00:00"), first))
        touch(conn, ["search"], "mac:screen", at("2026-12-08T13:00:00"))
    env.project()
    lh.local.keywords = ["西瓜大会"]
    assert [h["kind"] for h in env.r.get("/v1/search", q="西瓜大会", mode="keyword")["results"]] == [summary.HOUR]
    conv, got = ask_while_erasing(lh, env, erase.Scope(at("2026-12-08T13:19:00"), at("2026-12-08T13:21:00"),
                                                       app="Claude", turns=True))
    assert lh.cloud.calls == 0
    nothing_of(env, conv, got)


def test_turn_in_flight_without_turns_is_not_written_either(lh, env):
    """不带 --turns 的删除：以前答完的问答不动；正在跑的、用到了被删内容的，查到的一样不写（写进去就是删完以后又多出一份）。"""
    screen(env, "2026-12-08T13:00:00", "暗号 天王盖地虎")
    lh.local.keywords = ["天王盖地虎"]
    conv, got = ask_while_erasing(lh, env, erase.Scope(at("2026-12-08T12:59:00"), at("2026-12-08T13:01:00"),
                                                       app="Claude"))
    assert lh.cloud.calls == 0
    nothing_of(env, conv, got)


def test_turn_sent_then_erased_while_the_cloud_answers(lh, env):
    """发出前那一版写下以后、云端在答的时候带 --turns 删：发出去的收不回；本机这边，那一版被删除命令照常找到、删掉，
    答完那一版不写。"""
    screen(env, "2026-12-08T13:00:00", "暗号 天王盖地虎")
    lh.local.keywords = ["天王盖地虎"]
    c = lh.client()
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(conv, uid(), "暗号是什么")
    for ev in stream:
        if ev["type"] == "delta":
            break
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(at("2026-12-08T12:59:00"), at("2026-12-08T13:01:00"),
                                                             app="Claude", turns=True), by="测试", screenpipe=None)
    assert rep["turns"]["referencing"] == 1 and lh.cloud.calls == 1
    gate.set()
    assert follow(stream)["end"]["error"] == "erased"
    time.sleep(0.5)
    env.project()
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND ext_id = %s", f"{conv}/1") == 1
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND ext_id = %s AND erased_by IS NULL",
                      f"{conv}/1") == 0
    assert env.scalar("SELECT count(*) FROM gateway_codes") == 0
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []


def test_check_in_flight_uses_content_erased_with_turns(lh, env, tmp_path):
    """心跳看清单在等本地模型判断时，带 --turns 删掉它查到的一帧：这一次作废，不发消息、不推送、不留底。"""
    from test_secretary import CHECK
    from local_helper.secretary.checklist import TEMPLATE
    c = lh.client()
    c.push_token("ab" * 32)
    screen(env, "2026-12-08T13:00:00", "暗号 天王盖地虎")
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：暗号变了没有\n"))
    lh.local.keywords = ["天王盖地虎"]
    lh.local.answers[CHECK] = {"tell": True, "message": "暗号还是天王盖地虎。", "alert": "暗号"}
    gate = threading.Event()
    lh.local.hold = (CHECK, gate)

    def eraser():
        lh.wait(lambda: lh.local.asked(CHECK))
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(at("2026-12-08T12:59:00"), at("2026-12-08T13:01:00"),
                                                           app="Claude", turns=True), by="测试", screenpipe=None)
        gate.set()
    t = threading.Thread(target=eraser)
    t.start()
    lh.beat(datetime.now().astimezone().replace(hour=12))
    t.join(10)
    assert lh.local.asked(CHECK)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive'") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.check'") == 0
    time.sleep(0.3)
    assert lh.apns.got == [] and lh.died == []


def test_turn_right_after_an_erase_reads_no_erased_frame(lh, env):
    """删一帧（它片段的第一帧没删）以后、投影器还没跟上就开始的一轮问答（给了时间段：查资料时读片段表、描述表）：
    留底里没有被删帧的字。片段表当场就重切好了。"""
    from test_screen_descriptions import shot
    env.w.upload([shot(env, "2026-12-08T13:00:00", "Claude", "Claude", "公开 西瓜"),
                  shot(env, "2026-12-08T13:00:30", "Claude", "Claude", "暗号 天王盖地虎")])
    env.project()
    with env.pool.connection() as conn:          # 这一段已经描述过（描述里有被删那一帧的字）
        conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, app, window_name,"
                     " what, details, entities, model, prompt, image_width, image_seqs, took_ms)"
                     " SELECT source_id, ext_id, frame_seqs, t_start, t_end, app, window_name, '在 Claude 里对暗号天王盖地虎',"
                     " '{}', '{}', 'm', 'p', 640, frame_seqs, 0 FROM screen_segments")
    before = env.r.get("/v1/segments", order="asc")["segments"]
    assert len(before) == 1 and "天王盖地虎" in before[0]["description"]["what"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(at("2026-12-08T13:00:20"), at("2026-12-08T13:00:40"), app="Claude"),
                  by="测试", screenpipe=None)
    lh.local.span = ("2026-12-08T12:50:00+00:00", "2026-12-08T13:10:00+00:00")
    lh.cloud.answers.append(["嗯"])
    conv = uid()
    assert follow(lh.client().send(conv, uid(), "那时候屏幕上有什么"))["end"]["type"] == "done"
    turn = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY seq DESC LIMIT 1",
                      f"{conv}/1")
    assert "屏幕｜Claude｜Claude" in turn["local_materials"] and "天王盖地虎" not in json.dumps(turn, ensure_ascii=False)
    (seg,) = env.r.get("/v1/segments", order="asc")["segments"]
    assert len(seg["frames"]) == 1 and seg["description"] is None          # 当场重切；对不上的描述删了
    assert all("天王盖地虎" not in p for p in lh.local.prompts)


def test_check_message_and_its_record_are_one_write(lh, env, tmp_path):
    """看清单要说的：消息和留底同一批写（要么都有，要么都没有），推送在写成之后才发。"""
    from test_secretary import CHECK
    from local_helper.secretary.checklist import TEMPLATE
    c = lh.client()
    c.push_token("ab" * 32)
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n"))
    lh.local.answers[CHECK] = {"tell": True, "message": "快递到驿站了。", "alert": "快递到了"}
    lh.beat(datetime.now().astimezone().replace(hour=12))
    msg = env.scalar("SELECT row_to_json(r) FROM records r WHERE kind = 'chat.proactive'")
    audit = env.scalar("SELECT row_to_json(r) FROM records r WHERE kind = 'audit.check'")
    assert msg["batch_sha256"] == audit["batch_sha256"] and audit["payload"]["message_id"] == msg["ext_id"]
    assert audit["payload"]["tell"] is True and audit["payload"]["took_ms"] >= 0
    lh.wait(lambda: lh.apns.got)


def test_turn_in_flight_uses_a_segment_whose_later_frame_is_erased(lh, env):
    """查到的是一个片段（它的第一帧没删、后面一帧删了）：删除当场重切了片段，这一轮照样认出它用过（删除记录里记着重切以前
    含被删帧的片段），不写。"""
    from test_screen_descriptions import shot
    env.w.upload([shot(env, "2026-12-08T13:00:00", "Claude", "Claude", "公开 西瓜"),
                  shot(env, "2026-12-08T13:00:30", "Claude", "Claude", "暗号 天王盖地虎")])
    env.project()
    lh.local.keywords = ["天王盖地虎"]
    conv, got = ask_while_erasing(lh, env, erase.Scope(at("2026-12-08T13:00:20"), at("2026-12-08T13:00:40"),
                                                       app="Claude", turns=True))
    assert lh.cloud.calls == 0
    nothing_of(env, conv, got)


def followup_with_a_later_turn(lh, env) -> tuple[str, str]:
    """一个对话：第 1 轮建了一条推断的跟进；第 2 轮你说了一句（“暗号甲乙丙”，那一轮查到了一条笔记）。返回（对话，提醒编号）。"""
    c = lh.client()
    conv = uid()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": tomorrow(), "segment": 0}]}
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "下午有个面试"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 1)
    lh.local.answers[INFERRED] = {"followups": []}
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    lh.cloud.answers.append(["嗯"])
    follow(c.send(conv, uid(), "面试官说暗号甲乙丙"))
    lh.local.keywords = []
    lh.app.catch_up()
    return conv, env.scalar("SELECT reminder_id FROM chat_reminders WHERE conversation_id = %s", conv)


def erase_while_asked(lh, env, marker: str, source: str = "iphone:notes") -> threading.Thread:
    """本地模型下一次问到 marker 那一步时，带 --turns 删掉 source 在 2026-12-01 08:00 的那条（引用它的问答、看清单从那一次起
    都删），再让模型答。"""
    gate, asked = threading.Event(), len(lh.local.asked(marker))
    lh.local.hold = (marker, gate)

    def eraser():
        lh.wait(lambda: len(lh.local.asked(marker)) > asked)
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(at("2026-12-01T07:59:00"), at("2026-12-01T08:01:00"),
                                                           source=source, turns=True), by="测试", screenpipe=None)
        gate.set()
    t = threading.Thread(target=eraser)
    t.start()
    return t


def test_followup_in_flight_read_a_message_erased_with_turns(lh, env):
    """到点的跟进在问本地模型时（给它看了“后来又说了什么”），带 --turns 删掉了后来那一轮：跟进这一次什么都不写，提醒照旧等着。"""
    from local_helper.secretary import followups
    conv, rid = followup_with_a_later_turn(lh, env)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "面试官说的暗号甲乙丙记住了吗？", "alert": "面试"}
    t = erase_while_asked(lh, env, FOLLOWUP)
    assert followups.handle(lh.app, rid, datetime.now().astimezone() + timedelta(days=3), partial(heartbeat.limits, lh.app)) == "skipped"
    t.join(10)
    assert "暗号甲乙丙" in lh.local.asked(FOLLOWUP)[-1]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.followup'") == 0
    head = env.scalar("SELECT payload FROM records WHERE kind = 'chat.reminder' AND ext_id = %s AND erased_by IS NULL"
                      " ORDER BY seq DESC LIMIT 1", rid)
    assert head["status"] == "active" and head["fired_ms"] is None


def test_followup_bad_answer_quoting_an_erased_message_leaves_no_record(lh, env):
    """跟进的回答不合格，里面复述了读过的一句；那一句在问模型的时候被 --turns 删了：出错的留底不写，出的错照样报，话里没有那一句。"""
    from local_helper.secretary import followups
    from local_helper.vision import BadAnswer
    conv, rid = followup_with_a_later_turn(lh, env)
    lh.local.answers[FOLLOWUP] = {"done": "不知道", "message": "他说面试官说暗号甲乙丙"}
    t = erase_while_asked(lh, env, FOLLOWUP)
    with pytest.raises(BadAnswer, match="^跟进的回答不对$") as e:
        followups.handle(lh.app, rid, datetime.now().astimezone() + timedelta(days=3), partial(heartbeat.limits, lh.app))
    t.join(10)
    assert "暗号甲乙丙" in e.value.answer and "暗号甲乙丙" not in str(e.value)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.followup'") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE %s", "%暗号甲乙丙%") == 0


def test_check_bad_answer_quoting_an_erased_message_leaves_no_record(lh, env, tmp_path):
    """看清单的回答不合格，里面复述了“以前说过的”一句；那一句（和引出它的上一次看清单）在问模型的时候被 --turns 删了：
    出错的留底不写，出的错照样报（在“秘书”对话里说一句看清单出错了）。上一次看清单用的是一条不进检索的记录（心率），
    这一次查资料查不到它：拦住它的只有“读过的消息”这一查。"""
    from test_secretary import CHECK
    from local_helper.secretary import AUDIT_CHECK, PROACTIVE, consent, ledger
    from local_helper.secretary.checklist import TEMPLATE, load
    env.w.upload([{"source": "iphone:health", "kind": "health.sample", "ext_id": "h1", "t_event_ms": ms("2026-12-01T08:00:00"),
                   "payload": {"type": "heart_rate", "value": 62}}])
    sample = env.scalar("SELECT seq FROM records WHERE ext_id = 'h1'")
    path = tmp_path / "检查清单.md"
    path.write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：心率怎么样\n"))
    (item,) = load(path)
    t0 = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    t0_ms, mid = int(t0.timestamp() * 1000), uid()
    lh.app.write([ledger.record(PROACTIVE, mid, {"conversation_id": INBOX, "message_id": mid, "text": "心率 62，暗号甲乙丙。",
                                                 "summary": "心率", "reason": "heartbeat", "reminder_id": None,
                                                 "check_id": item.id, "seen": consent.pack(set())}, t0_ms),
                  ledger.record(AUDIT_CHECK, f"{item.id}/{t0_ms}", {
                      "item_id": item.id, "tell": True, "message_id": mid, "error": None,
                      "found": [{"kind": "health.sample", "seq": sample, "t": "2026-12-01T08:00:00+00:00"}]}, t0_ms)], since=None)
    lh.local.answers[CHECK] = {"tell": "也许", "message": "上次说过心率 62，暗号甲乙丙"}
    t = erase_while_asked(lh, env, CHECK, source="iphone:health")
    lh.beat(t0 + timedelta(hours=1))
    t.join(10)
    assert "心率 62，暗号甲乙丙。" in lh.local.asked(CHECK)[-1]                  # 读给模型的“以前说过的”
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.check' AND erased_by IS NULL") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE %s", "%暗号甲乙丙%") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL"
                      " AND payload->>'problem' = 'job:check'") == 1


# ───────────── 检查清单上的一行：那几个字记在 audit.typed 里 ─────────────

def on_the_list(tmp_path, *lines: str) -> None:
    from local_helper.secretary.checklist import TEMPLATE
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n" + "".join(f"- 每小时：{x}\n" for x in lines)))


def test_a_line_on_the_check_list_is_erased_with_everything_said_from_it(lh, env, tmp_path):
    """他在清单上写过一行，看过、说过话，后来去掉了。按时间段删碰到它的随便哪一版：每一版、看它的留底、说的话都没了，哪儿都找不到那几个字。
    别的一行、只删屏幕记录的窗，不动它。"""
    from test_secretary import CHECK
    from local_helper.secretary import consent
    lh.local.answers[CHECK] = {"tell": True, "message": "青栎公司还没回信。", "alert": "青栎公司"}
    from test_secretary import HUSH
    lh.local.answers[HUSH] = LOCAL
    on_the_list(tmp_path, "青栎公司给信了没有，别告诉别人")
    lh.beat(datetime.now().astimezone().replace(hour=12))
    lh.local.answers[HUSH] = ORDINARY
    on_the_list(tmp_path, "快递到了没有")
    lh.app.hear_typed()
    assert set(everywhere(env, ["青栎"], tmp_path)) >= {"records.payload"}
    now = datetime.now(timezone.utc)
    assert preview(env, erase.Scope(now - timedelta(hours=1), source="mac:screen"))["lines"] == {"erased": 0, "listed": 0}
    first = env.scalar("SELECT min(t_event) FROM records WHERE kind = 'audit.typed' AND payload->>'line' LIKE '青栎%%'")
    scope = erase.Scope(first, first + timedelta(milliseconds=1))                            # 只碰到头一版
    rep = preview(env, scope)
    assert rep["lines"] == {"erased": 1, "listed": 0} and "检查清单上的：1 行" in erase.text(rep) and "还写在" not in erase.text(rep)
    lh.wait(lambda: not lh.app.pusher.tasks)
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe([]))
    env.project()
    assert everywhere(env, ["青栎"], tmp_path) == {}
    lh.app.hear_typed()
    with env.pool.connection() as conn:
        assert [p["line"] for p in consent._lines(conn).values()] == ["快递到了没有"] and consent.ever(conn, "") is None
    assert everywhere(env, ["青栎"], tmp_path) == {}


def test_a_line_still_on_the_check_list_is_read_again(lh, env, tmp_path):
    """还写在清单上的一行，按时间段删：预演说清文件不动、又会记下来。删完再读到，照样记下、照样算他说过，不报错。"""
    from local_helper.secretary import consent
    from test_secretary import HUSH
    lh.local.answers[HUSH] = LOCAL
    on_the_list(tmp_path, "青栎公司给信了没有，别告诉别人")
    lh.app.hear_typed()
    scope = erase.Scope(datetime.now(timezone.utc) - timedelta(hours=1), source="secretary")
    assert "其中 1 行还写在 检查清单.md 里" in erase.text(preview(env, scope))
    seq = run(env, lh, scope)["seq"]
    lh.app.hear_typed()
    assert env.scalar("SELECT min(seq) FROM records WHERE erased_by IS NULL AND payload::text LIKE '%%青栎%%'") > seq
    with env.pool.connection() as conn:
        assert consent.ever(conn, "") == "检查清单"
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND payload->>'reason' = 'job_failed'") == 0


def test_a_line_erased_while_the_model_reads_it(lh, env, tmp_path):
    """后台正在问本机模型那一行说没说别往外说，这几秒里它被删了：答案不写，那几个字没有跟着写回来。"""
    from test_secretary import HUSH
    on_the_list(tmp_path, "青栎公司给信了没有，只有天知地知")
    path = tmp_path / "检查清单.md"

    def erased(prompt: str) -> dict:
        path.unlink()
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime.now(timezone.utc) - timedelta(hours=1), source="secretary"), by="测试", screenpipe=None)
        return ORDINARY
    lh.local.answers[HUSH] = erased
    lh.app.hear_typed()
    lh.app.hear_typed()
    assert lh.local.asked(HUSH) and everywhere(env, ["青栎"], tmp_path) == {}
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND payload->>'reason' = 'job_failed'") == 0


# ───────────── 从被删的东西建的提醒，在别处的对话里改过、问过 ─────────────

def heard(lh, c, what: str) -> tuple[str, datetime]:
    """一条口述备忘，从里面建了一条提醒（what）。返回（提醒的编号，开始录的时刻）。"""
    from test_secretary import MEMO
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    lh.local.answers[MEMO] = {"reminders": [dict(origin="heard", segment=0, text=what,
        schedule=dict(at=tomorrow(), zone="Europe/London", repeat=None, until=None))]}
    now = datetime.now().astimezone()
    t = max(now - timedelta(hours=1), now.replace(hour=0, minute=0, second=0, microsecond=0))      # 半夜跑也是今天录的：「明天」才是明天
    ext, _ = upload(lh, c, [f"明天下午三点{what}"], t)
    transcribe_all(lh)
    screened(lh, ext)
    return lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", what), t


def the_memo(t: datetime, turns: bool = False) -> erase.Scope:
    return erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:voice", turns=turns)


def run(env, lh, scope: erase.Scope) -> dict:
    rep = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    lh.app.catch_up()
    env.project()
    return rep


def preview(env, scope: erase.Scope) -> dict:
    with env.pool.connection() as conn:
        return erase.report(erase.plan(conn, scope, env.ctx.blobs))


def turn(env, conv: str, n: int) -> dict:
    return env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s AND erased_by IS NULL"
                      " ORDER BY t_captured DESC, seq DESC LIMIT 1", f"{conv}/{n}")


def holding(env, word: str) -> dict[str, int]:
    """还有哪几种没删的记录里有这几个字。"""
    return env.scalar("SELECT coalesce(json_object_agg(kind, n), '{}') FROM (SELECT kind, count(*) AS n FROM records"
                      " WHERE erased_by IS NULL AND payload::text LIKE %s GROUP BY kind) x", f"%{word}%")


def reminder(lh, rid):
    from test_agent_kernel import head
    return head(lh, rid)


def edit(lh, rid, tool, **fields):
    return dict(tool=tool, target=rid, version=reminder(lh, rid)["seq"], **fields)


def move(lh, rid, days=2, hour=16):
    zone = reminder(lh, rid)["payload"]["tz"]
    at = (datetime.now() + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return edit(lh, rid, "move", scope="once", schedule=dict(at=at.isoformat(), zone=zone, repeat=None, until=None))


def talk(lh, c, conv, text, *actions, question=None):
    def decide(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        ids = [a["target"] for a in actions if a.get("target")]
        if ids and "page" not in view and set(ids) - {r["id"] for r in view["reminders"]}:
            return dict(actions=[], question=None, read=dict(resource="reminders", ids=ids))
        return dict(actions=list(actions), question=question, supplement=True)
    lh.local.plan = decide
    lh.cloud.answers.append(["好的。"])
    try:
        end = follow(c.send(conv, uid(), text))["end"]
        assert end["type"] == "done", end
        return end["message"]["text"]
    finally:
        lh.local.plan = dict(actions=[], question=None)


def eggs(lh, c, conv):
    talk(lh, c, conv, "明天提醒我买鸡蛋", *schedule("买鸡蛋")["actions"])
    rid = lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = '买鸡蛋'")
    assert rid
    return rid


def corrs(env):
    from local_helper.secretary import corrections
    with env.pool.connection() as conn:
        return [r["payload"] for r in sorted(corrections.heads(conn), key=lambda r: r["seq"])]


def dentist(lh, env, c) -> tuple[str, datetime]:
    """备忘里建的「陪杭一舟看牙」，在“秘书”对话里：第 1 轮改了时间，第 2 轮没改成、问他，第 3 轮说别的（发出去的历史里抄着前两轮）。"""
    Path(lh.settings.dictionary).write_text("# 词典\n\n## 人物\n\n- 杭一舟\n")
    rid, t = heard(lh, c, "陪杭一舟看牙")
    talk(lh, c, INBOX, "那条提醒改到后天下午四点", move(lh, rid))
    talk(lh, c, INBOX, "那条提醒再改个时间", question="提醒「陪杭一舟看牙」改到几点？")
    talk(lh, c, INBOX, "今天天气怎么样")
    return rid, t


def test_erasing_a_memo_wipes_its_words_from_the_turns_that_changed_its_reminder(lh, env):
    """删口述备忘，不带 --turns：改过、问过它那条提醒的两轮留着，他说的话、独立答复不动，移除已删对象的回执；本机备注、发出去的全文（连同后面一轮抄着的
    历史）、代号表、认改动的留底、更正里都没有那条提醒的字。预演数得出是哪几轮。App 收到这几轮的新样子，不当成删了。
    备忘里别的提醒、同一轮里改的别的提醒照旧写着。"""
    c = lh.client()
    rid, t = dentist(lh, env, c)
    other = eggs(lh, c, INBOX)
    # 由模型明确问目标，执行器不会因隔了几轮擅自要求再确认。
    asked = talk(lh, c, INBOX, "那两条都改到大后天上午十点，家里谁有空？",
                 question="是「陪杭一舟看牙」和「买鸡蛋」这两条吗？")
    assert "看牙" in asked and "买鸡蛋" in asked
    talk(lh, c, INBOX, "对", move(lh, rid, 3, 10), move(lh, other, 3, 10))
    assert set(holding(env, "看牙")) >= {
        "audit.correct", "audit.memo", "chat.correction", "chat.reminder", "gateway.turn"}
    assert [x["value"] for x in turn(env, INBOX, 3)["codes"]] == ["杭一舟"]
    rep = preview(env, the_memo(t))
    # 第 1、6 轮写了提醒。第 2、5 轮只在澄清中提到它，必须擦除引用，无权触发跨对话删除。
    assert (rep["turns"]["referencing"], rep["turns"]["later"], rep["turns"]["erased"]) == (2, 4, False)
    assert rep["scrubbed"] == [f"{INBOX}/{n}" for n in range(1, 7)] and "gateway.turn" not in rep["records"]
    assert f"留着 6 轮（{INBOX}/1、" in erase.text(rep)
    assert holding(env, "看牙")["gateway.turn"] and env.scalar("SELECT count(*) FROM tombstones") == 0           # 预演什么都不改
    was, cursor = turn(env, INBOX, 1), c.sync("0")["cursor"]
    run(env, lh, the_memo(t))
    assert holding(env, "看牙") == {} and holding(env, "杭一舟") == {}
    one = turn(env, INBOX, 1)
    assert rid in was["answer"] and "看牙" in was["answer"] and was["answer"].endswith("好的。")
    assert (one["question"], one["answer"], one["status"], one["local_note"]) == (was["question"], "附加答复（仅供参考）\n\n> 好的。", "done", None)
    assert rid not in one["answer"] and rid not in one.get("receipt_targets", [])
    assert follow(c.events(INBOX, 1))["text"] == one["answer"]
    assert [turn(env, INBOX, n)["codes"] for n in range(1, 7)] == [[]] * 6
    five = turn(env, INBOX, 5)                                                   # 程序自己写的问他的那几行也擦掉了
    assert (five["question"], five["answer"], five["ask"]) == ("那两条都改到大后天上午十点，家里谁有空？", "好的。", None)
    sent = [turn(env, INBOX, n)["outgoing"]["messages"] for n in range(1, 7)]
    assert "本机备注(" not in "".join(m["content"] for x in sent[:3] for m in x if m["role"] == "user")
    assert not turn(env, INBOX, 2)["ask"] and turn(env, INBOX, 2)["answer"] == "好的。"
    assert "买鸡蛋" in turn(env, INBOX, 6)["local_note"] and "买鸡蛋" in sent[5][-1]["content"].split("本机备注(")[1]
    assert env.scalar("SELECT count(*) FROM gateway_codes") == 0
    kept = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' AND ext_id = %s AND erased_by IS NULL", f"{INBOX}/6")
    assert len(kept["made"]) == 2 and rid in kept["reminder_ids"] and kept["found"] == []
    # 清空了的旧版本里什么都没有；封存的批次里也没有
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE '%%看牙%%'") == 0
    assert {x["title"]: x["lines"] for x in c.turn(INBOX, 1)["explain"]}["改"][1:] == ["说的那条提醒已经彻底删了，改了什么不留"]
    items = c.sync(cursor)["items"]
    (gone,) = [i["erased"] for i in items if i["type"] == "erased"]
    assert gone["turns"] == [] and gone["messages"] == [m for m in gone["messages"] if "/" not in m] and gone["reminders"] == [rid]
    assert {i["turn"]["turn"] for i in items if i["type"] == "turn"} == {1, 2, 3, 4, 5, 6}
    # 接着问：发出去的历史里没有
    count = len(lh.cloud.bodies)
    talk(lh, c, INBOX, "明天呢")
    current = turn(env, INBOX, 7)
    assert len(lh.cloud.bodies) == count + 1, {k: current.get(k) for k in ("stay", "note_from", "why", "sensitive", "refused", "steps")}
    assert "看牙" not in json.dumps(lh.cloud.bodies[-1], ensure_ascii=False) and turn(env, INBOX, 6)["codes"] == []
    # 再跑一遍同一个窗：没有要擦的了
    assert preview(env, the_memo(t))["scrubbed"] == []


def test_erasing_a_memo_with_turns_takes_the_turns_that_changed_its_reminder(lh, env):
    """带 --turns：从改它的那一轮起一起删；那几轮里建的提醒又在别的对话里改过的，那边从改它的那一轮起也删。"""
    c = lh.client()
    a, b = uid(), uid()
    rid, t = heard(lh, c, "去看牙")
    talk(lh, c, a, "你好")
    talk(lh, c, a, "看牙改成洗牙", edit(lh, rid, "rename", text="洗牙"))                          # 甲对话第 2 轮用到了
    other = eggs(lh, c, a)                            # 第 3 轮：跟着删
    talk(lh, c, b, "在吗")
    talk(lh, c, b, "买鸡蛋那条改成买牛奶", edit(lh, other, "rename", text="买牛奶"))                   # 乙对话第 2 轮：改了要跟着删的提醒
    rep = preview(env, the_memo(t, turns=True))
    assert (rep["turns"]["referencing"], rep["turns"]["later"], rep["turns"]["erased"], rep["scrubbed"]) == (1, 2, True, [])
    assert "加 --turns" not in erase.text(rep)
    run(env, lh, the_memo(t, turns=True))
    assert [env.scalar("SELECT json_agg(DISTINCT ext_id) FROM records WHERE kind = 'gateway.turn' AND erased_by IS NULL"
                       " AND ext_id LIKE %s", f"{x}/%") for x in (a, b)] == [[f"{a}/1"], [f"{b}/1"]]
    assert [holding(env, w) for w in ("看牙", "洗牙", "买鸡蛋", "买牛奶")] == [{}] * 4
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_erasing_the_conversation_that_changed_or_built_a_reminder(lh, env):
    """甲对话建的提醒，在乙对话里改了内容。删乙：提醒还在，内容是改过以后的，更正没了。删甲：提醒没了，乙那一轮留着，
    本机写的字里没有它。"""
    c = lh.client()
    a, b1, b2 = uid(), uid(), uid()
    rid = eggs(lh, c, a)
    talk(lh, c, b1, "鸡蛋那条改成买牛奶", edit(lh, rid, "rename", text="买牛奶"))
    talk(lh, c, b2, "牛奶那条再加上酸梅汤", edit(lh, rid, "rename", text="买牛奶和酸梅汤"))
    (k1, k2) = corrs(env)
    assert preview(env, erase.Scope(conversation=b2))["scrubbed"] == []
    run(env, lh, erase.Scope(conversation=b2))
    assert reminder(lh, rid)["payload"]["text"] == "买牛奶和酸梅汤" and [k["correction_id"] for k in corrs(env)] == [k1["correction_id"]]
    with pytest.raises(ApiError) as e:
        c.correction(k2["correction_id"], status="undone")
    assert e.value.status == 410
    rep = run(env, lh, erase.Scope(conversation=a))
    assert rep["scrubbed"] == [f"{b1}/1"] and "要连它们一起删：加 --turns" in erase.text(rep)
    assert corrs(env) == [] and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    assert holding(env, "买鸡蛋") == {} and turn(env, b1, 1)["local_note"] is None
    assert turn(env, b1, 1)["question"] == "鸡蛋那条改成买牛奶"                       # 他自己说的话跟着那一轮走


def unanswered(lh, c, conv: str, text: str, changes: list[dict]) -> None:
    """说一句改提醒的话，云端出错，这一轮没答完；改动做了，在那个对话里说一句办了什么（made）。"""
    import httpx
    lh.local.plan = dict(actions=changes, question=None, supplement=True)
    tr = lh.app.cloud._http._transport
    real, tr.handler = tr.handler, lambda r: httpx.Response(500, text="boom")
    try:
        assert follow(c.send(conv, uid(), text))["end"]["type"] != "done"
    finally:
        tr.handler = real
        lh.local.plan = dict(actions=[], question=None)


@pytest.mark.parametrize("turns", [False, True])
def test_what_an_unanswered_turn_said_it_did_goes_with_the_reminder(lh, env, turns):
    """改了提醒、没答完的一轮，秘书另说了一句“已经办了：……”。提醒彻底删了：那一句跟着删，留底里也没有它的字。"""
    c = lh.client()
    rid, t = heard(lh, c, "去看牙")
    unanswered(lh, c, INBOX, "那条提醒改到后天下午四点", [move(lh, rid)])
    lh.wait(lambda: holding(env, "看牙").get("chat.proactive") == 2)                # “记下了什么”和这一句
    run(env, lh, the_memo(t, turns))
    assert holding(env, "看牙") == {} and lh.scalar("SELECT count(*) FROM chat_reminders") == 0


def test_sent_again_after_one_of_the_changed_reminders_was_erased(lh, env):
    """一句话改了两条、没答完，其中一条彻底删了，他把原话又发一遍：没删的那条不改第二遍，说改过了；别的请云端问他。"""
    c = lh.client()
    original, t = heard(lh, c, "去看牙")
    rid = eggs(lh, c, INBOX)
    text = "那两条都晚一个小时"
    both = []
    for key in (original, rid):
        p = reminder(lh, key)["payload"]
        at = datetime.fromtimestamp(p["due_ms"]/1000 + 3600, timezone.utc)
        both.append(edit(lh, key, "move", scope="once",
                         schedule=dict(at=at.isoformat(), zone=p["tz"], repeat=None, until=None)))
    unanswered(lh, c, INBOX, text, both)
    lh.wait(lambda: holding(env, "买鸡蛋").get("chat.proactive") == 1)
    due = reminder(lh, rid)["payload"]["due_ms"]
    run(env, lh, the_memo(t))
    assert holding(env, "看牙") == {}
    # 规划器重放仍可见的目标和绝对时间。内核回读后报告未改，不产生第二次更正。
    before = reminder(lh, rid)
    answer = talk(lh, c, INBOX, text, dict(both[1], version=before["seq"]), question="另一条是哪一条？")
    assert reminder(lh, rid)["seq"] == before["seq"] and before["payload"]["due_ms"] == due
    assert "另一条是哪一条？" in answer
    ack = env.scalar("SELECT payload->'outcome' FROM records WHERE kind='audit.correct' "
                     "AND ext_id=%s AND erased_by IS NULL", f"{INBOX}/3")
    assert ack["effects"] == [dict(tool="move", id=rid, unchanged=True)]
    assert len(corrs(env)) == 1
    assert holding(env, "看牙") == {}


def test_turn_in_flight_that_changed_a_reminder_erased_meanwhile(lh, env):
    """正在答的这一轮刚改了一条提醒，云端在答的时候它出自的备忘被删了（不带 --turns）：备注里有它的字，答的不写；写过的那一版擦掉了，
    记成没答完的那一版照擦过的写。"""
    c = lh.client()
    rid, t = heard(lh, c, "去看牙")
    lh.local.plan = dict(actions=[move(lh, rid)], question=None, supplement=True)
    gate = threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(INBOX, uid(), "那条提醒改到后天下午四点")
    for ev in stream:
        if ev["type"] == "delta":
            break
    assert "看牙" in turn(env, INBOX, 1)["local_note"]
    erase.execute(env.pool, env.ctx.blobs, the_memo(t), by="测试", screenpipe=None)
    gate.set()
    assert follow(stream)["end"]["error"] == "material_erased"
    p = turn(env, INBOX, 1)
    assert holding(env, "看牙") == {} and (p["status"], p["error_code"], p["cloud_called"]) == ("failed", "material_erased", True)


def test_later_turn_in_flight_with_a_wiped_history(lh, env):
    """正在答的这一轮，历史里抄着刚擦掉的那一轮：答的不写，记成没答完。"""
    c = lh.client()
    rid, t = heard(lh, c, "去看牙")
    talk(lh, c, INBOX, "那条提醒改到后天下午四点", move(lh, rid))
    gate = threading.Event()
    lh.cloud.answers.append(["前半句", gate, "后半句"])
    stream = c.send(INBOX, uid(), "今天天气怎么样")
    for ev in stream:
        if ev["type"] == "delta":
            break
    erase.execute(env.pool, env.ctx.blobs, the_memo(t), by="测试", screenpipe=None)
    gate.set()
    assert follow(stream)["end"]["error"] == "material_erased"
    assert holding(env, "看牙") == {} and turn(env, INBOX, 2)["error_code"] == "material_erased"
