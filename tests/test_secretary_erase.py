"""删除（erase.py，docs/删除.md）在秘书这边的收尾：删掉一个秘书对话以后，再往里发消息、同步、到点的跟进、回答到一半，
都不出 500，也不留下被删的内容；同步里带删除通知（docs/秘书接口.md 第 3.2 节）。真的 uvicorn + 真的数据库 + 参考客户端。
数据全是编的。"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

import pytest
from conftest import note
from test_secretary import ASKED, FOLLOWUP, INFERRED, Lh, uid

from local_helper import erase
from local_helper.secretary import INBOX, cli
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


def a_conversation(lh, c) -> tuple[str, dict]:
    """一个对话：一句带提醒的话（明说的提醒、推断的跟进各一条），答完。返回（对话编号，同步的一页）。"""
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": "给张三打电话", "when": "明天上午9点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["好的。"])
    conv = uid()
    follow(c.send(conv, uid(), "明天上午9点提醒我给张三打电话，下午还有个面试"))
    lh.wait(lambda: lh.env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 2)
    lh.local.remind = False
    lh.local.answers[ASKED] = {"reminders": []}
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
    assert followups.handle(lh.app, rid, datetime.now().astimezone() + timedelta(days=3)) == "skipped"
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


def test_erased_later_turns_only(lh, env):
    """第 2 轮查到的资料被删了，加 --turns：从第 2 轮起删（那一轮、你那句、回答、那一轮建的提醒）。同步里列出这些；
    对话还在，第 1 轮还在；被删的轮次编号不再用，接着问是第 3 轮。"""
    c = lh.client()
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    follow(c.send(conv, uid(), "第一句"))
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])       # 第 1 轮以后才有
    env.project()
    lh.local.keywords, lh.local.remind = ["暗号甲乙丙"], True
    lh.local.answers[ASKED] = {"reminders": [{"what": "查暗号", "when": "明天上午9点", "repeat": None, "until": None}]}
    lh.cloud.answers.append(["嗯嗯"])
    second = follow(c.send(conv, uid(), "暗号是什么，明天上午9点提醒我查暗号"))
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders WHERE conversation_id = %s", conv) == 1)
    lh.local.keywords, lh.local.remind, lh.local.answers[ASKED] = [], False, {"reminders": []}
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
    lh.app.failed("test", "测试的问题出了一次。")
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
    assert c.upload([rec]) == {"records": 1, "new": 1, "refused": 0}
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime.fromtimestamp(1_796_699_999).astimezone(),
                                                       datetime.fromtimestamp(1_796_700_001).astimezone(),
                                                       source="iphone:health"), by="测试", screenpipe=None)
    assert c.upload([{**rec, "t_captured_ms": 1_796_700_070_000}]) == {"records": 1, "new": 0, "refused": 1}


def test_chat_projection_clears_by_full_identity(lh, env):
    """投影器 chat 清除时认完整的身份（来源、种类、编号）：别的来源同名的种类和编号清不到秘书的对话。"""
    from local_helper.projections.chat import ChatProjector
    c = lh.client()
    conv = uid()
    lh.cloud.answers.append(["嗯"])
    mid = follow(c.send(conv, uid(), "你好"))["events"][0]["message"]["id"]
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
    lh.app.say(INBOX, "followup", "编的：面试怎么样了？", "面试怎么样了？")
    lh.app.say(INBOX, "reminder", "提醒：编的：交房租", "交房租")
    now = datetime.now().astimezone()
    assert heartbeat.left(lh.app, now) == heartbeat.DAILY - 1
    erase_conversation(env, INBOX)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND erased_by IS NULL") == 0
    assert heartbeat.left(lh.app, now) == heartbeat.DAILY - 2          # 宁可少发：提醒那条也算进去了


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
    lh.local.answers[INFERRED] = {"followups": [{"what": "暗号对上了没有", "when": "明天上午"}]}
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
    lh.wait(lambda: lh.apns.got)
    time.sleep(1.5)                      # 不停的话 0.3、0.6 秒后各重试一次
    assert len(lh.apns.got) == 1 and len(lh.apns.replies) == 2
    assert env.scalar("SELECT count(*) FROM tombstones WHERE kind = 'chat.proactive'") == 1
