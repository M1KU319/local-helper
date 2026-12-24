"""认得出是干脆的吩咐、说时间的字都用上了，才建、才改；不然不动、问他一句。走完整的入口：真的 uvicorn + 真的数据库；模型、云端是假的，
话全是编的。一句一句的判断在 tests/test_orders.py（表是 orders.txt、time_phrases.txt）。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from test_secretary import ASKED, CORRECT, MEMO, Lh, uid
from test_secretary_again import changes, cloud_down, items, outgoing_user, put  # noqa: F401 —— 夹具
from test_secretary_learn import head
from test_secretary_memos import screened, transcribe_all, upload
from test_secretary_proactive import proactive, reminders
from test_voice import FakeAsr

from local_helper.secretary import asked, consent, correct, ledger, memos, server, when
from local_helper.secretary.client import follow
from local_helper.vision import BadAnswer

DAY = 86_400_000


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


@pytest.fixture()
def skew(monkeypatch):
    """钟拨快多少毫秒。"""
    by = [0]
    monkeypatch.setattr(ledger, "now_ms", lambda: int(time.time() * 1000) + by[0])
    return by


def say(lh, c, conv: str, text: str, asked: dict | None = None, change: dict | None = None) -> str:
    """说一句（假模型摘出 asked、change），返回发给云端的最后一条：里面有给模型看的备注。"""
    lh.local.remind, lh.local.correct = asked is not None, change is not None
    lh.local.answers[ASKED], lh.local.answers[CORRECT] = asked or {"reminders": []}, change or {"changes": []}
    lh.cloud.answers.append(["好"])
    assert follow(c.send(conv, uid(), text))["end"]["type"] == "done"
    return outgoing_user(lh)


def local(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, when.zone("Europe/London"))


def test_so_long_ahead_is_worked_out_here(lh, env):
    """模型只摘了「明天下午3点」：「提前半小时」由程序减，回他的话里写明。"""
    note = say(lh, lh.client(), uid(), "明天下午3点开会，提前半小时提醒我", items(("开会", "明天下午3点")))
    (r,) = reminders(env)
    assert f"{local(r['due_ms']):%H:%M}" == "14:30" and local(r["due_ms"]).date() == datetime.now(when.zone("Europe/London")).date() + timedelta(days=1)
    assert "提前 30 分钟" in note
    (why,) = lh.scalar("SELECT json_agg(payload->>'why') FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'time'")
    assert why == "你说“明天下午3点”，“提前半小时”提醒"


def test_a_day_left_out_of_a_repeating_one(lh, env):
    """模型只摘了「每天」：接得上的（周三不用）去掉，接不上的（吃完这盒为止）不建、问他。"""
    c, conv = lh.client(), uid()
    say(lh, c, conv, "每天早上8点提醒我吃药，周三不用", items(("吃药", "早上8点", "每天")))
    (r,) = reminders(env)
    assert r["repeat"]["text"] == "每周一、二、四、五、六、日 08:00"
    note = say(lh, c, conv, "每天早上9点提醒我涂药膏，涂完这盒为止", items(("涂药膏", "早上9点", "每天")))
    assert len(reminders(env)) == 1 and "涂完这盒为止" in note and "没建" in note


@pytest.mark.parametrize("text", ["看牙那个不需要取消", "看牙可以取消吗", "要是下雨就把看牙取消", "他们说看牙取消了"])
def test_not_an_order_to_cancel(lh, env, text):
    c, conv = lh.client(), uid()
    rid, _ = put(lh, env, "看牙", 24, None, conv)
    note = say(lh, c, conv, text, change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "active" and "没动：不能确定他是不是要取消" in note
    say(lh, c, conv, "看牙不去了，取消吧", change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "cancelled"


def test_not_an_order_to_remind(lh, env):
    note = say(lh, lh.client(), uid(), "明天下午3点开会，你别提醒我了", items(("开会", "明天下午3点")))
    assert reminders(env) == [] and "没建" in note


def test_the_model_says_he_went_on_to_take_it_back(lh, env):
    """词表认不出的（「主任又变卦了」）：模型说他接着又说不办了、还没定，就不动、问他；说的是缘由的照办。"""
    c, conv = lh.client(), uid()
    text, it = "明天下午3点提醒我开会，主任又变卦了", items(("开会", "明天下午3点"))
    note = say(lh, c, conv, text, {"reminders": [{**it["reminders"][0], "after": "不办了"}]})
    assert reminders(env) == [] and "没建提醒：说完又像是这件事不办了" in note and "要不要到时候提醒" in note
    (why,) = lh.scalar("SELECT json_agg(payload->>'why') FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'unclear'")
    assert "说完又像是这件事不办了" in why and "没有把握就不建" in why
    say(lh, c, conv, "还是要，明天下午3点提醒我", it)
    assert [r["text"] for r in reminders(env)] == ["开会"]
    rid = reminders(env)[0]["reminder_id"]
    note = say(lh, c, conv, "开会取消吧，老板那边八字没一撇", change=changes({"action": "cancel", "after": "没定"}))
    assert head(env, rid)["status"] == "active" and "不能确定他是不是要取消（说完又像是还没定）" in note
    say(lh, c, conv, "开会取消吧，老板出差了", change=changes({"action": "cancel", "after": "没有"}))
    assert head(env, rid)["status"] == "cancelled"


@pytest.mark.parametrize("after", [None, "", "有", "不办了吧"])
def test_an_answer_that_does_not_say_what_came_after_is_not_used(after):
    more = {} if after is None else {"after": after}
    with pytest.raises(BadAnswer):
        asked.check({"reminders": [{**items(("开会", "明天下午3点"))["reminders"][0], **more}]})
    with pytest.raises(BadAnswer):
        memos.check({"reminders": [{**items(("开会", "明天下午3点"))["reminders"][0], "type": 2, **more}]})
    with pytest.raises(BadAnswer):
        correct.check({"changes": [{**changes({"action": "cancel"})["changes"][0], **more}]})
    with pytest.raises(BadAnswer):                    # 改动没有「不办了」这一个
        correct.check({"changes": [{**changes({"action": "cancel"})["changes"][0], "after": "不办了"}]})


def test_the_day_he_named_belongs_to_the_other_one(lh, env):
    """两条「开会」，他说明天的，模型指了四天后的：不动，两条都列出来。"""
    c, conv = lh.client(), uid()
    a, _ = put(lh, env, "开会", 24, None, conv)
    b, due = put(lh, env, "开会", 96, None, conv)
    for target in ("r1", "r2"):                       # 指对了的那一条照取消
        with env.pool.connection() as conn:
            order = [r["reminder_id"] for r in conn.execute("SELECT reminder_id FROM chat_reminders ORDER BY due_ms").fetchall()]
        assert order == [a, b]
        note = say(lh, c, conv, "把明天的开会取消", change=changes({"action": "cancel", "target": target}))
        status = head(env, a)["status"], head(env, b)["status"]
        if status == ("cancelled", "active"):
            return
        assert status == ("active", "active") and "没动" in note and f"{due.month} 月 {due.day} 日" in note
    pytest.fail("指对了也没取消")


def test_the_same_words_the_day_after(lh, env, skew, cloud_down):  # noqa: F811
    """「把今天吃药的推迟半小时」没答完；第二天那一次响过了，又说同一句：说的是今天这一次，照改。"""
    c, conv, text = lh.client(), uid(), "把今天吃药的推迟半小时"
    rid, due = put(lh, env, "吃药", 3, "每天")
    lh.local.remind, lh.local.correct = False, True
    lh.local.answers[CORRECT] = changes({"when": "推迟半小时", "once": True, "which": "今天"})
    if due.date() != datetime.now(due.tzinfo).date():
        pytest.skip("晚上九点以后，下一次是明天")
    cloud_down(True)
    follow(c.send(conv, uid(), text))
    lh.wait(lambda: proactive(env, "made"))
    assert head(env, rid)["due_ms"] == ledger.ms(due + timedelta(minutes=30))
    cloud_down(False)
    skew[0] = DAY
    lh.app.now = lambda: datetime.now().astimezone() + timedelta(days=1)
    lh.app.fire_due()
    assert head(env, rid)["due_ms"] == ledger.ms(due + timedelta(days=1))
    note = say(lh, c, conv, text, change=changes({"when": "推迟半小时", "once": True, "which": "今天"}))
    assert head(env, rid)["due_ms"] == ledger.ms(due + timedelta(days=1, minutes=30)) and "刚才已经改了" not in note


def test_a_day_that_has_just_passed_is_asked_about_and_another_year_is_shown(lh, env):
    c, conv, now = lh.client(), uid(), datetime.now(when.zone("Europe/London"))
    past = now - timedelta(days=2)
    note = say(lh, c, conv, f"{past.month}月{past.day}号上午9点提醒我取快递", items(("取快递", f"{past.month}月{past.day}号上午9点")))
    assert reminders(env) == [] and "已经过了，是说明年的吗" in note
    note = say(lh, c, conv, f"{now.year + 1}年3月5号上午9点提醒我续签证", items(("续签证", f"{now.year + 1}年3月5号上午9点")))
    assert len(reminders(env)) == 1 and f"{now.year + 1} 年 3 月 5 日" in note


def test_a_follow_up_moved_into_the_quiet_hours_says_when_it_will_be_asked(lh, env):
    c, conv, t = lh.client(), uid(), ledger.now_ms()
    rid = uid()
    now = datetime.now(when.zone("Europe/London"))
    due = (now + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, server.SERVER, [ledger.record("chat.reminder", rid, {
            "reminder_id": rid, "conversation_id": uid(), "text": "面试怎么样", "due_ms": ledger.ms(due), "tz": "Europe/London", "status": "active", "fired_ms": None,
            "turn": None, "created_ms": t, "origin": "inferred", "when": "x", "how": {}, "repeat": None, "model": "m", "prompt": "p", "seen": consent.pack(set())}, t)], 1 << 20)
    lh.app.catch_up()
    note = say(lh, c, conv, "面试那个跟进改到明晚十点再问我", change=changes({"when": "明晚十点"}))
    assert f"{local(head(env, rid)['due_ms']):%H:%M}" == "22:00"
    after = due + timedelta(days=1)
    assert "这个点不主动说话" in note and f"{after.month} 月 {after.day} 日" in note


def test_a_memo_and_a_chat_do_not_build_the_same_one_twice(lh, env):
    """备忘查有没有一样的、写进去，和对话里建提醒用同一把锁：等锁的时候对话里建了，备忘就不再建。"""
    c, now = lh.client(), datetime.now(when.zone("Europe/London"))
    tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    lh.local.answers[MEMO] = {"reminders": [{**x, "type": 1} for x in items(("交房租", "明天上午九点"))["reminders"]]}
    with lh.app.reminder_lock:
        ext_id, _ = upload(lh, c, ["明天上午九点提醒我交房租"], now - timedelta(minutes=5))
        transcribe_all(lh)
        lh.wait(lambda: lh.local.asked(MEMO))
        time.sleep(0.5)
        assert reminders(env) == []
        put(lh, env, "交房租", int((tomorrow - now).total_seconds() // 3600) + 1, None)
    screened(lh, ext_id)
    assert [r["due_ms"] for r in reminders(env)] == [ledger.ms(tomorrow)]


def test_the_model_says_a_memo_went_on_to_take_it_back(lh, env):
    """备忘里说完一件又说不办了的：模型写了「不办了」，不建，在「秘书」对话里说清；同一条备忘里别的照建。"""
    c, now = lh.client(), datetime.now(when.zone("Europe/London"))
    (a, b) = items(("去看牙", "明天下午三点"), ("交水电费", "明天上午十点"))["reminders"]
    lh.local.answers[MEMO] = {"reminders": [{**a, "type": 2, "after": "不办了"}, {**b, "type": 2}]}
    ext_id, _ = upload(lh, c, ["明天下午三点去看牙，诊所那边又变卦了", "明天上午十点交水电费"], now - timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, ext_id)
    assert [r["text"] for r in reminders(env)] == ["交水电费"]
    (m,) = [p for p in proactive(env, "memo")]
    assert "「去看牙」没建：说完又像是这件事不办了" in m["text"] and "交水电费" in m["text"]


def test_after_a_restart_the_turns_that_need_no_model_come_first():
    done: list = []

    def after(conv, *_):
        done.append(conv)
        return True
    app = SimpleNamespace(after=after, unanswered=lambda conv, turn: done.append(conv))
    row = {"turn": 1, "text": "x", "tz": "Europe/London", "t_ms": 0, "message_id": "m", "did": []}
    asyncio.run(server.Entrance.leftovers(app, [{**row, "conv": "要问模型的", "status": "done"}, {**row, "conv": "没答完的", "status": "failed"}]))
    assert done == ["没答完的", "要问模型的"]
