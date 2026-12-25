"""秘书入口收下一句话：同一个编号发两次、总名额、收下以后断在哪一步、重启以后每一轮是什么样（docs/秘书接口.md 第 3.3 节）。真的 HTTP、真的数据库，本地模型和云端是假的；话全是编的。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as clock, timedelta

import pytest
from private import private
from test_secretary import ASKED, FILL, LOCAL_ANSWER, REMEMBER, SENSITIVE, Lh, lh, uid  # noqa: F401 —— lh 是夹具
from test_secretary_memory import fact

from local_helper import cli, gateway
from local_helper.secretary import AUDIT_ASKED, CONVERSATION, GATEWAY, MESSAGE, SERVER, ledger, server, when
from local_helper.secretary.client import ApiError, follow
from local_helper.secretary.server import MAX_RUNNING


def post(c, conv: str, mid: str, text: str, **k) -> tuple[int, dict]:
    """发一句，收到结尾：（状态码，结尾的事件或错误）。15 秒没有结尾：这一轮一直转圈，算没过。"""
    got = []

    def run() -> None:
        try:
            got.append((200, follow(c.send(conv, mid, text, **k))["end"]))
        except ApiError as e:
            got.append((e.status, e.body))
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(15)
    assert got, "一直没有结尾"
    return got[0]


def together(*calls) -> list:
    with ThreadPoolExecutor(len(calls)) as ex:
        return [f.result(30) for f in [ex.submit(x) for x in calls]]


def messages(lh) -> int:
    return lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.message'")


def meet(monkeypatch, name: str, n: int):
    """入口的这个方法：头 n 个人都做完了才一起往下走（两件事挤在同一个空档里）。"""
    real, gate = getattr(server.Entrance, name), threading.Barrier(n)

    def slow(self, *a, **k):
        out = real(self, *a, **k)
        try:
            gate.wait(2)
        except threading.BrokenBarrierError:
            pass
        return out
    monkeypatch.setattr(server.Entrance, name, slow)


# ───────────── 同一个编号（B15）─────────────

def test_cross_conversation_id(lh, monkeypatch):
    """两个对话同时用同一个编号、不同的话：只收下一个，另一个 409 id_conflict，不多起一次活，不留下空对话。"""
    c, mac, mid = lh.client(), lh.client("macos", "Mac"), uid()
    a, b = uid(), uid()
    lh.cloud.answers += [["好的。"], ["好的。"]]
    meet(monkeypatch, "_head", 2)
    got = sorted(together(lambda: post(c, a, mid, "第一句"), lambda: post(mac, b, mid, "另一句")), key=lambda x: x[0])
    assert [s for s, _ in got] == [200, 409] and got[0][1]["type"] == "done" and got[1][1]["error"] == "id_conflict"
    assert messages(lh) == 1 and lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.conversation'") == 1
    assert lh.scalar("SELECT count(*) FROM chat_turns") == 1 and len(lh.app.runs) == 1


def test_the_same_message_twice_at_once(lh, monkeypatch):
    """同一句同时来两份（断线重发、两台设备）：一轮，两边收到同一个回答。"""
    c, mac, conv, mid = lh.client(), lh.client("macos", "Mac"), uid(), uid()
    lh.cloud.answers += [["好的。"], ["多出来的"]]
    real = server.Entrance._head
    monkeypatch.setattr(server.Entrance, "_head", lambda self, *a: None)        # 都当成没见过：写以前那一眼要认出来
    got = together(lambda: post(c, conv, mid, "一句"), lambda: post(mac, conv, mid, "一句"))
    monkeypatch.setattr(server.Entrance, "_head", real)
    assert sorted(s for s, _ in got) in ([200, 200], [200, 409])               # 第一份还在答：第二份要么接着收，要么说正在答
    assert post(mac, conv, mid, "一句")[1]["message"]["text"] == "好的。" and messages(lh) == 1 and len(lh.app.runs) == 1


# ───────────── 总名额（B23）─────────────

def test_admission(lh, monkeypatch):
    """五个对话同时各来一句：收下四个，第五个 429；满着的时候重发不占名额，照样回；答完名额都还了。"""
    cs = [lh.client() for _ in range(5)]
    gate, said = threading.Event(), [(uid(), uid(), f"第 {i} 句") for i in range(5)]
    lh.cloud.answers += [["慢", gate, "完"] for _ in range(5)]
    meet(monkeypatch, "_accept", 5)
    with ThreadPoolExecutor(6) as ex:
        fs = [ex.submit(post, c, *s) for c, s in zip(cs, said)]
        lh.wait(lambda: any(f.done() for f in fs) and len(lh.app.running) >= MAX_RUNNING)
        (full,) = [f.result() for f in fs if f.done()]
        assert (full[0], full[1]["error"]) == (429, "busy") and len(lh.app.running) == MAX_RUNNING == 4 == messages(lh)
        i = next(i for i, f in enumerate(fs) if not f.done())
        again = ex.submit(post, cs[i], *said[i])                               # 满着，重发一句在答的
        time.sleep(0.3)
        assert not again.done() and len(lh.app.running) == MAX_RUNNING
        gate.set()
        assert again.result(20)[1]["type"] == "done"
        assert sorted(f.result(20)[0] for f in fs) == [200, 200, 200, 200, 429]
    assert post(cs[0], uid(), uid(), "空出来了")[0] == 200


def test_slots_come_back(lh, monkeypatch):
    """收下时出错、编号撞了、请求半路取消：占住的名额都还回去，以后照样能同时答四句。"""
    c, real = lh.client(), server.Entrance._accept
    lh.cloud.answers += [["好的。"] for _ in range(9)]

    def broken(self, *a):
        raise OSError("磁盘满了")
    monkeypatch.setattr(server.Entrance, "_accept", broken)
    assert [post(c, uid(), uid(), "一句")[0] for _ in range(6)] == [500] * 6 and messages(lh) == 0
    monkeypatch.setattr(server.Entrance, "_accept", real)
    mid = uid()
    assert post(c, uid(), mid, "一句")[0] == 200
    head = server.Entrance._head
    monkeypatch.setattr(server.Entrance, "_head", lambda self, *a: None)
    assert [post(c, uid(), mid, "一句")[0] for _ in range(6)] == [409] * 6
    monkeypatch.setattr(server.Entrance, "_head", head)
    # 收下的半路上请求被取消：已经写进总账的那一句照样答完
    conv, mid, go, came = uid(), uid(), threading.Event(), threading.Event()

    def slow(self, *a):
        out = real(self, *a)
        came.set()
        go.wait(10)
        return out
    monkeypatch.setattr(server.Entrance, "_accept", slow)

    async def cut():
        async def receive():
            await asyncio.sleep(60)
        body = {"conversation_id": conv, "message_id": mid, "text": "半路断了"}
        t = asyncio.ensure_future(lh.app.do_messages(server.Caller(c.device_id, "ios", "", b"", server.Listener()), None, body, receive))
        await asyncio.to_thread(came.wait, 10)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run_coroutine_threadsafe(cut(), lh.app.loop).result(20)
    go.set()
    monkeypatch.setattr(server.Entrance, "_accept", real)
    lh.wait(lambda: lh.scalar("SELECT status FROM chat_turns WHERE conversation_id = %s", conv) == "done")
    lh.wait(lambda: not lh.app.running)
    lh.cloud.answers.clear()
    gate = threading.Event()
    lh.cloud.answers += [["慢", gate, "完"] for _ in range(4)]
    with ThreadPoolExecutor(4) as ex:
        fs = [ex.submit(post, lh.client(), uid(), uid(), "一句") for _ in range(4)]
        lh.wait(lambda: len(lh.app.running) == 4)
        gate.set()
        assert [f.result(20)[0] for f in fs] == [200] * 4


# ───────────── 收下了、没起活（R1 第 14 条）─────────────

def break_once(monkeypatch, where: str):
    """收下以后、起线程以前断一次：投影出错、线程起不来。"""
    left = [1]
    if where == "投影":
        real = server.Entrance.catch_up

        def catch_up(self):
            if left and lh_messages(self):
                left.clear()
                raise RuntimeError("投影出错")
            return real(self)

        def lh_messages(app) -> int:
            with app.pool.connection() as conn:
                return conn.execute("SELECT count(*) AS n FROM records WHERE kind = 'chat.message'").fetchone()["n"]
        monkeypatch.setattr(server.Entrance, "catch_up", catch_up)
    else:
        real = threading.Thread.start

        def start(self):
            if left and self.name.startswith("turn "):
                left.clear()
                raise RuntimeError("can't start new thread")
            return real(self)
        monkeypatch.setattr(threading.Thread, "start", start)


@pytest.mark.parametrize("where", ["投影", "线程"])
def test_a_message_kept_but_never_started_is_started_again(lh, monkeypatch, where):
    """消息已经写进总账，这一轮没起来：原样重发就把它跑起来，不再写一遍；同时来两份只起一个。"""
    c, mac, conv, mid = lh.client(), lh.client("macos", "Mac"), uid(), uid()
    lh.cloud.answers += [["好的。"], ["多出来的"]]
    break_once(monkeypatch, where)
    assert post(c, conv, mid, "一句")[0] == 500 and messages(lh) == 1 and not lh.app.running
    got = together(lambda: post(c, conv, mid, "一句"), lambda: post(mac, conv, mid, "一句"))
    assert [(s, e["type"], e["message"]["text"]) for s, e in got] == [(200, "done", "好的。")] * 2
    assert messages(lh) == 1 and lh.cloud.answers == [["多出来的"]]
    assert c.turn(conv, 1)["turn"]["status"] == "done"


def test_a_half_done_turn_is_not_run_twice(lh, env):
    """这一轮以前跑过一半（已经发到云端；或者已经照这句话记过别的）、没有结果：重发不再跑一遍（不再发一次、不建两条提醒），
    补写成中断，说得清，这个对话能接着问。"""
    c, t = lh.client(), ledger.now_ms()
    for sent in (True, False):
        conv, mid = uid(), uid()
        with env.pool.connection() as conn:
            ledger.append(conn, env.ctx.blobs, c.device_id, [
                ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "问"}, t),
                ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": "问", "turn": 1, "tz": "Europe/London"}, t)], 1 << 20)
            if sent:
                ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record("gateway.turn", f"{conv}/1", {
                    "conversation": conv, "turn": 1, "status": "sent", "error": None, "error_code": None, "cloud_called": True,
                    "question": "问", "codes": [], "outgoing": {"model": "m", "messages": []}, "took_ms": {}, "models": {"local": "l", "cloud": "m"}}, t, source="mac:gateway")], 1 << 20)
            else:
                ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(AUDIT_ASKED, f"{conv}/1", {"error": None, "made": [], "unclear": [], "pending_out": [], "message": "问"}, t)], 1 << 20)
        s, end = post(c, conv, mid, "问")
        assert (s, end["type"], end["error"]) == (200, "error", "interrupted") and lh.cloud.calls == 0
        rec = c.turn(conv, 1)["record"]
        assert (rec["status"], rec["cloud_called"], rec["took_ms"]) == ("failed", sent, {}) and rec["models"].keys() == {"local", "cloud"}
        lh.cloud.answers.append(["接着说。"])
        assert post(c, conv, uid(), "再问")[1]["message"]["text"] == "接着说。"
        lh.cloud.calls = 0


def test_an_old_message_is_not_started_after_later_turns(lh, monkeypatch):
    """第 1 轮收下了没起来，他换了一句问了第 2 轮；这时第 1 句又重发：不再跑（回答会排到第 2 轮前头），写成中断。"""
    c, conv, mid = lh.client(), uid(), uid()
    break_once(monkeypatch, "线程")
    assert post(c, conv, mid, "第一句")[0] == 500
    lh.cloud.answers += [["第二轮的回答。"], ["多出来的"]]
    assert post(c, conv, uid(), "第二句")[1]["message"]["text"] == "第二轮的回答。"
    assert post(c, conv, mid, "第一句")[1]["error"] == "interrupted" and lh.cloud.calls == 1
    assert c.turn(conv, 1)["turn"]["status"] == "failed" and c.turn(conv, 2)["turn"]["status"] == "done"


# ───────────── 断网攒着的（written_ms）─────────────

HOUR = 3600_000


def test_a_message_written_offline_counts_from_when_he_wrote_it(lh):
    """手机断着网，他说“五天后上午九点提醒我”，二十几个小时以后才到：按他说的那天算。消息的时刻也是那时。"""
    lh.local.answers[ASKED] = {"reminders": [{"what": "交报告", "when": "五天后上午九点", "repeat": None, "until": None}]}
    lh.cloud.answers.append(["记着了。"])
    c, conv, mid, wrote = lh.client(), uid(), uid(), ledger.now_ms() - 26 * HOUR
    s, end = post(c, conv, mid, "五天后上午九点提醒我交报告", tz="Europe/London", written_ms=wrote)
    assert (s, end["type"]) == (200, "done")
    (m,) = [i["message"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"]["role"] == "user"]
    assert m["created_ms"] == wrote
    tz = when.zone("Europe/London")
    day = datetime.fromtimestamp(wrote / 1000, tz).date() + timedelta(days=5)
    due = lh.scalar("SELECT payload->>'due_ms' FROM records WHERE kind = 'chat.reminder' ORDER BY seq LIMIT 1")
    assert datetime.fromtimestamp(int(due) / 1000, tz) == datetime.combine(day, clock(9), tz)
    assert post(c, conv, mid, "五天后上午九点提醒我交报告", written_ms=wrote)[1]["type"] == "done" and messages(lh) == 1


def test_a_question_written_offline_is_looked_up_from_when_he_wrote_it(lh):
    """断着网问的“昨天”，过了两天才到：查的是他问的那天的昨天，写给模型的“现在”也是那时，这一轮的时刻也是。"""
    lh.cloud.answers.append(["没做什么。"])
    c, conv, wrote = lh.client(), uid(), ledger.now_ms() - 50 * HOUR
    then = datetime.fromtimestamp(wrote / 1000, when.zone("Asia/Tokyo"))
    day = datetime.combine(then.date() - timedelta(days=1), clock(0), then.tzinfo)
    lh.local.span = [f"{x:%Y-%m-%dT%H:%M}" for x in (day, day + timedelta(days=1))]
    assert post(c, conv, uid(), "我昨天做了什么", tz="Asia/Tokyo", written_ms=wrote)[1]["type"] == "done"
    r = lh.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'status' = 'done'")
    assert (datetime.fromisoformat(r["plan"]["from"]), datetime.fromisoformat(r["plan"]["to"])) == (day, day + timedelta(days=1))
    assert f"{then:%Y-%m-%d %H} 点" in lh.cloud.bodies[0]["messages"][0]["content"]
    assert lh.scalar("SELECT round(extract(epoch FROM t_event) * 1000) FROM records WHERE kind = 'gateway.turn' LIMIT 1") == wrote


@pytest.mark.parametrize("early, used", [(None, False), (59_000, False), (-5 * HOUR, False), (61_000, True), (400 * 24 * HOUR, True)])
def test_when_the_written_time_is_used(lh, early, used):
    """早一分钟以上才算断网攒着的；差得不多、比现在还晚（手机的钟快了）、没带：算收到的时刻。"""
    lh.cloud.answers.append(["好的。"])
    c, conv, t0 = lh.client(), uid(), ledger.now_ms()
    k = {} if early is None else {"written_ms": t0 - early}
    assert post(c, conv, uid(), "一句", **k)[0] == 200
    t = lh.scalar("SELECT extract(epoch FROM t_event) * 1000 FROM records WHERE kind = 'chat.message'")
    assert round(t) == t0 - early if used else t0 <= round(t) <= ledger.now_ms()


@pytest.mark.parametrize("bad", ["1", 1.5, -1, True, [], {}])
def test_a_written_time_that_is_not_one(lh, bad):
    c = lh.client()
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), "一句", written_ms=bad))
    assert e.value.status == 400 and messages(lh) == 0


def test_a_message_started_again_keeps_its_time(lh, monkeypatch):
    """断网攒着的一句收下了、没起来：重发时照它原来的时刻跑。"""
    lh.local.answers[ASKED] = {"reminders": [{"what": "交报告", "when": "五天后上午九点", "repeat": None, "until": None}]}
    lh.cloud.answers.append(["记着了。"])
    c, conv, mid, wrote = lh.client(), uid(), uid(), ledger.now_ms() - 50 * HOUR
    break_once(monkeypatch, "线程")
    assert post(c, conv, mid, "五天后上午九点提醒我交报告", tz="Europe/London", written_ms=wrote)[0] == 500
    assert post(c, conv, mid, "五天后上午九点提醒我交报告", tz="Europe/London", written_ms=wrote)[1]["type"] == "done"
    tz = when.zone("Europe/London")
    due = lh.scalar("SELECT payload->>'due_ms' FROM records WHERE kind = 'chat.reminder' ORDER BY seq LIMIT 1")
    assert datetime.fromtimestamp(int(due) / 1000, tz).date() == datetime.fromtimestamp(wrote / 1000, tz).date() + timedelta(days=5)


# ───────────── 断在半路 ─────────────

def test_a_turn_that_breaks_before_the_gateway_ends(lh, monkeypatch):
    """起了线程、还没交给网关就出错：这一轮有结尾（记成出错），名额还了，能接着问。"""
    c, conv, mid = lh.client(), uid(), uid()

    def broken(self):
        raise RuntimeError("连告诉用户都做不到")
    with monkeypatch.context() as m:
        m.setattr(server.Entrance, "sync_memory", broken)
        s, end = post(c, conv, mid, "一句")
    assert (s, end["type"], end["error"]) == (200, "error", "internal") and not lh.app.running
    assert c.turn(conv, 1)["turn"]["status"] == "failed"
    lh.app.runs.clear()
    assert post(c, conv, mid, "一句")[1]["error"] == "internal"
    lh.cloud.answers.append(["好的。"])
    assert post(c, conv, uid(), "再问")[1]["type"] == "done"


# ───────────── 入口被杀在每一步（B24）─────────────

STEPS = {"收下了没起活": None, "起了活没写": "定下怎么查", "在整理资料": "把问题交给云端的大模型回答", "要发以前": "马上要发给云端的大模型",
         "发到云端没回来": 0, "云端答了一半": 1}


# 被杀的入口留下的线程：库的连接池、事件循环都关了，它写什么都出错
killed = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")


@killed
@pytest.mark.parametrize("step", STEPS)
def test_recovery_cli(lh, env, tmp_path, capsys, monkeypatch, step):
    """入口断在这一步，重新起来：那一轮写着中断（和平常的一轮同一个结构），App 收得到结尾、不会一直转圈，留底看得了，
    `local-helper turns` 读得出，能接着问。"""
    c, conv, mid, at = lh.client(), uid(), uid(), STEPS[step]
    hold = threading.Event()
    if at is None:
        with env.pool.connection() as conn:
            t = ledger.now_ms()
            ledger.append(conn, env.ctx.blobs, c.device_id, [
                ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "问"}, t),
                ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": "张三在吗", "turn": 1, "tz": "Europe/London"}, t)], 1 << 20)
    else:
        if isinstance(at, str):
            lh.local.hold = (at, hold)
        else:
            lh.cloud.answers.append([hold, "不该出现"] if at == 0 else ["前半段", hold, "不该出现"])
        s = c.send(conv, mid, "张三在吗")
        assert next(s)["type"] == "accepted"
        if isinstance(at, str):
            lh.wait(lambda: lh.local.asked(at))
        elif at == 0:
            lh.wait(lambda: lh.cloud.calls)
        else:
            next(e for e in s if e["type"] == "delta")
        s.close()
    lh.stop()                                                                  # 库的连接池关了：那个线程以后什么都写不进去
    hold.set()
    called = isinstance(at, int)
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        c.url = again.url
        end = follow(c.events(conv, 1))["end"]
        assert (end["type"], end["error"]) == ("error", "interrupted")
        assert post(c, conv, mid, "张三在吗")[1]["error"] == "interrupted"      # App 原样重发：回同一个结尾，不再跑一遍
        turn = [i["turn"] for i in c.sync("0")["items"] if i["type"] == "turn"][-1]
        assert (turn["status"], turn["error_code"], turn["cloud_called"]) == ("failed", "interrupted", called)
        got = c.turn(conv, 1)
        assert (got["record"]["outgoing"] is not None) == called and isinstance(got["explain"], list)
        assert env.scalar("SELECT count(*) FROM chat_turns WHERE status IS NULL OR status NOT IN ('done', 'failed')") == 0
        with env.pool.connection() as conn:
            (r,) = gateway.list_turns(conn, conversation=conv)
        want = {"conversation", "turn", "status", "error", "error_code", "question", "asked_by", "cloud_called", "codes", "models", "usage", "took_ms",
                "missing", "freshness"}
        assert want <= r.keys() and cli._brief(r)["error"] == "interrupted" and r["models"].keys() == {"local", "cloud"}
        monkeypatch.setenv("LOCAL_HELPER_DSN", again.settings.dsn)
        assert cli.main(["turns", "-c", conv]) in (0, None)
        assert "interrupted" in capsys.readouterr().out
        again.cloud.answers.append(["在的。"])
        assert post(c, conv, uid(), "那他呢")[1]["message"]["text"] == "在的。"
    finally:
        again.stop()


def test_brief_reads_old_and_empty_records():
    """以前的中断轮次没有 took_ms、models；没发出去的 messages 是空的：摘要照样读得出，写着为什么。"""
    old = {"t_event": "t", "seq": 3, "conversation": "c", "turn": 1, "status": "failed", "error": "interrupted",
           "error_code": "interrupted", "question": "问", "codes": []}
    assert cli._brief(old)["error"] == "interrupted"
    for out in ({"model": "m", "messages": []}, None):
        assert "sent" not in cli._brief({**old, "outgoing": out})


@killed
def test_a_killed_resend_does_not_stay_sending(lh, env, tmp_path):
    """先在本机答了、他点了发，发到一半入口被杀：重启以后不再写着“正在发”，写着没发成，回答还是本机的。"""
    from test_secretary_consent import click
    c, conv = lh.client(), uid()
    lh.local.answers[SENSITIVE] = private({"血压": "健康"})
    lh.local.prepare = {"materials": [], "question": "我的血压怎么样", "entities": []}
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "本机答的"}
    assert post(c, conv, uid(), "我的血压怎么样")[1]["turn"]["answered_by"] == "local"
    (q,) = lh.wait(lambda: [i["learn"] for i in c.sync("0")["items"] if i["type"] == "learn"])
    hold = threading.Event()
    lh.cloud.answers.append([hold, "不该出现"])
    click(lh, c, q["id"], "once")
    lh.wait(lambda: lh.cloud.calls)
    lh.stop()
    hold.set()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        c.url = again.url
        got = c.turn(conv, 1)
        assert (got["turn"]["status"], got["turn"]["answered_by"], got["turn"]["cloud_called"]) == ("done", "local", True)
        assert got["record"]["resent"]["state"] == "interrupted" and got["record"]["answer"] == "本机答的"
        assert "正在发给云端重答" not in json.dumps(got["explain"], ensure_ascii=False)
        n = env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn'")
        again.app.recover()
        assert env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn'") == n
    finally:
        again.stop()


# ───────────── 填值、摘要不挡着这一轮（R1 第 9、10 条）─────────────

def test_a_turn_does_not_wait_for_values(lh):
    """他刚改了记忆的文件，本地模型填值要很久：这一轮照样答；点停止马上停。"""
    c, go = lh.client(), threading.Event()
    lh.local.hold = (FILL, go)
    (lh.tmp / "关于我.md").write_text("- 妈妈叫王芳\n")
    lh.cloud.answers.append(["好的。"])
    t0 = time.monotonic()
    assert post(c, uid(), uid(), "一句")[1]["type"] == "done" and time.monotonic() - t0 < 3
    lh.wait(lambda: lh.local.asked(FILL))
    assert c.memory()[0]["values_filled"] is False
    go.set()
    lh.wait(lambda: c.memory()[0]["values_filled"])


def test_stop_cuts_the_remembering(lh):
    """正在问本地模型要记什么的时候点停止：马上停，什么都没记，也不说出错。"""
    c, conv, go = lh.client(), uid(), threading.Event()
    lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [fact("对花生过敏", "健康")]}
    lh.local.hold = (REMEMBER, go)
    t = threading.Thread(target=lambda: follow(c.send(conv, uid(), "记住我对花生过敏")))
    t.start()
    lh.wait(lambda: lh.local.asked(REMEMBER))
    threading.Timer(0.5, go.set).start()                                       # 假的本地模型断不开：半秒后答，答了也不许记
    assert c.cancel(conv, 1)["turn"]["error_code"] == "cancelled"
    t.join(10)
    lh.wait(lambda: lh.scalar("SELECT payload->>'error' FROM records WHERE kind = 'audit.remember'") == "cancelled")
    assert c.memory() == [] and lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive'") == 0
    assert any("点了停止" in x for sec in c.turn(conv, 1)["explain"] if sec["title"] == "记住" for x in sec["lines"])


def test_many_edits_do_not_fill_the_threads(lh):
    """连着加十六条，本地模型一直没答：别的请求照样马上回；答了以后都填上，只问了两三次。"""
    c, go = lh.client(), threading.Event()
    lh.local.hold = (FILL, go)
    for i in range(16):
        c.remember("fact", f"第 {i} 件小事")
    lh.wait(lambda: lh.local.asked(FILL))
    t0 = time.monotonic()
    for _ in range(3):
        c.hello()
    assert time.monotonic() - t0 < 1
    go.set()
    lh.wait(lambda: all(m["values_filled"] for m in c.memory()))
    assert len(lh.local.asked(FILL)) <= 3
