"""认得出是干脆的吩咐、说时间的字都用上了，才建、才改；不然不动、问他一句。走完整的入口：真的 uvicorn + 真的数据库；模型、云端是假的，
话全是编的。一句一句的判断在 tests/test_orders.py（表是 orders.txt、time_phrases.txt）。"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from datetime import time as dtime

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


def test_the_second_thing_takes_the_day_of_the_first(lh, env):
    """「明天九点提醒我交表，十一点提醒我开会」：开会也是明天，上午十一点；「为什么」里写明日子接着哪几个字。隔了句号的不知道是哪天：不建，两种都说出来；
    他答「明天」：几点照上一句；只答了几点的：还是不知道是哪天，接着问。"""
    c, conv, tomorrow = lh.client(), uid(), datetime.now(when.zone("Europe/London")).date() + timedelta(days=1)
    say(lh, c, conv, "明天九点提醒我交表，十一点提醒我开会", items(("交表", "明天九点"), ("开会", "十一点")))
    assert {r["text"]: local(r["due_ms"]).replace(tzinfo=None) for r in reminders(env)} == {
        "交表": datetime.combine(tomorrow, dtime(9)), "开会": datetime.combine(tomorrow, dtime(11))}
    whys = lh.scalar("SELECT json_agg(payload->>'why') FROM records WHERE kind = 'chat.decision' AND payload->>'point' = 'time'")
    assert "你说“十一点”，日子接着前面说的“明天”" in whys
    note = say(lh, c, conv, "后天九点提醒我抽血。早上七点提醒我关暖气", items(("抽血", "后天九点"), ("关暖气", "早上七点")))
    assert note.count("07：00") == 2 and "没说清是哪个时候" in note and len(reminders(env)) == 3
    assert "没说是哪天的" in say(lh, c, conv, "早上八点", items(("关暖气", "早上八点"))) and len(reminders(env)) == 3
    say(lh, c, conv, "后天", items(("关暖气", "后天")))
    (r,) = [r for r in reminders(env) if r["text"] == "关暖气"]
    assert local(r["due_ms"]).replace(tzinfo=None) == datetime.combine(tomorrow + timedelta(days=1), dtime(8))


def test_morning_or_evening_when_it_comes_out_earlier_than_the_one_before(lh, env):
    """「明天九点交表，六点接孩子」：早上六点还是晚上六点，问；他说「下午六点」，还是明天的。"""
    c, conv, tomorrow = lh.client(), uid(), datetime.now(when.zone("Europe/London")).date() + timedelta(days=1)
    note = say(lh, c, conv, "明天九点提醒我交表，六点提醒我接孩子", items(("交表", "明天九点"), ("接孩子", "六点")))
    assert [r["text"] for r in reminders(env)] == ["交表"] and "06：00" in note and "18：00" in note
    say(lh, c, conv, "下午六点", items(("接孩子", "下午六点")))
    (r,) = [r for r in reminders(env) if r["text"] == "接孩子"]
    assert local(r["due_ms"]).replace(tzinfo=None) == datetime.combine(tomorrow, dtime(18))


def test_again_after_a_reminder_on_another_day(lh, env):
    """说过了 5 天后的提醒，接着「十一点五十再提醒我出门」：是今天还是那天，问；他说是哪天，照那天建。中间隔着一件没说清是哪天、还没建的，也一样。
    没带「再、还、也」的照平常算。"""
    c, conv, now = lh.client(), uid(), datetime.now(when.zone("Europe/London"))
    day = now.date() + timedelta(days=5)
    said, late = f"{day.month} 月 {day.day} 日", lambda name: next(r for r in reminders(env) if r["text"] == name)
    say(lh, c, conv, f"{day.month}月{day.day}号下午两点提醒我看牙", items(("看牙", f"{day.month}月{day.day}号下午两点")))
    note = say(lh, c, conv, "晚上十一点五十再提醒我出门", items(("出门", "晚上十一点五十")))
    assert [r["text"] for r in reminders(env)] == ["看牙"] and note.count("23：50") == 2 and said in note
    say(lh, c, conv, f"{day.day}号的", items(("出门", f"{day.day}号")))
    assert local(late("出门")["due_ms"]).replace(tzinfo=None) == datetime.combine(day, dtime(23, 50))
    say(lh, c, conv, "那天下午三点提醒我买菜", items(("买菜", "那天下午三点")))
    note = say(lh, c, conv, "晚上十一点五十五也提醒我关灯", items(("关灯", "晚上十一点五十五")))
    assert {r["text"] for r in reminders(env)} == {"看牙", "出门"} and note.count("23：55") == 2 and said in note
    say(lh, c, conv, "晚上十一点五十六提醒我锁门", items(("锁门", "晚上十一点五十六")))
    assert local(late("锁门")["due_ms"]).date() == now.date()
    say(lh, c, uid(), "晚上十一点五十七再提醒我睡觉", items(("睡觉", "晚上十一点五十七")))        # 别的对话里说的不算
    assert local(late("睡觉")["due_ms"]).date() == now.date()


@pytest.mark.parametrize("said, found, built, asks", [
    ("明天九点交表，六点接孩子", [("交表", "明天九点"), ("接孩子", "六点")], {"交表": "09:00"}, ["06:00", "18:00"]),
    ("每周三下午五点倒垃圾，六点做饭", [("倒垃圾", "下午五点", "每周三"), ("做饭", "六点", "每周三")], {"倒垃圾": "17:00"}, ["每周三 06:00", "每周三 18:00"]),
    ("周一到周五每天八点吃药，周六十点洗车", [("吃药", "八点", "周一到周五每天"), ("洗车", "十点", "周六")], {"吃药": "08:00"}, ["10:00", "每周六 10:00"]),
    ("明天九点交表，提前十分钟提醒我十一点的会", [("交表", "明天九点"), ("开会", "十一点")], {"交表": "09:00", "开会": "10:50"}, []),
    ("下周一九点交表，周日十点开会", [("交表", "下周一九点"), ("开会", "周日十点")], {"交表": "09:00"}, ["10:00，还是 "]),
    ("明天九点交表，再过两小时开会", [("交表", "明天九点"), ("开会", "再过两小时")], {"交表": "09:00"}, ["11:00"]),
    ("帮我设两个提醒，明天九点交表，十一点开会", [("交表", "明天九点"), ("开会", "十一点")], {"交表": "09:00", "开会": "11:00"}, []),
    ("明天九点交表，最后十一点开会", [("交表", "明天九点"), ("开会", "十一点")], {"交表": "09:00", "开会": "11:00"}, []),
    ("明天提醒我九点交表，后天提醒我十点体检，十一点拿报告", [("交表", "明天九点"), ("体检", "后天十点"), ("拿报告", "十一点")],
     {"交表": "09:00", "体检": "10:00", "拿报告": "11:00"}, []),
    ("明天九点提醒我交表，十一点开会不用提醒", [("交表", "明天九点"), ("开会", "十一点")], {"交表": "09:00"}, []),
    ("后天要办三件事，八点半遛狗，十点去邮局，两点剪头发", [("遛狗", "八点半"), ("去邮局", "十点"), ("剪头发", "两点")],
     {"遛狗": "08:30", "去邮局": "10:00", "剪头发": "14:00"}, [])])
def test_a_memo_asks_when_it_can_be_read_two_ways(lh, env, said, found, built, asks):
    """口述备忘走的是同一段代码：定得下来的建，两种读法的都说出来、不建。"""
    c = lh.client()
    lh.local.answers[MEMO] = {"reminders": [{**x, "type": 1, "after": "没有"} for x in items(*found)["reminders"]]}
    ext, _ = upload(lh, c, [said], datetime.now().astimezone() - timedelta(minutes=5))
    transcribe_all(lh)
    screened(lh, ext)
    assert {r["text"]: f"{local(r['due_ms']):%H:%M}" for r in reminders(env)} == built
    (m,) = proactive(env, "memo")
    assert all(a in m["text"] for a in asks)


def test_a_memo_with_two_things_and_one_day(lh, env):
    """口述备忘里也一样：同一句里后一件接着前一件的日子；隔了一句的问他，不建。"""
    c, t = lh.client(), datetime.now().astimezone() - timedelta(minutes=5)
    lh.local.answers[MEMO] = {"reminders": [
        {"type": 1, "what": x, "when": w, "repeat": None, "until": None, "deadline": False, "after": "没有"}
        for x, w in (("交水费", "后天上午十点"), ("取快递", "下午三点"), ("关暖气", "早上七点"))]}
    ext, _ = upload(lh, c, ["记一下后天上午十点交水费，下午三点取快递", "早上七点关暖气"], t)
    transcribe_all(lh)
    screened(lh, ext)
    day = t.date() + timedelta(days=2)
    assert {r["text"]: local(r["due_ms"]).replace(tzinfo=None) for r in reminders(env)} == {
        "交水费": datetime.combine(day, dtime(10)), "取快递": datetime.combine(day, dtime(15))}
    (m,) = proactive(env, "memo")
    assert "「关暖气」没说清什么时候（「早上七点」没说清是哪个时候：是 " in m["text"]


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


@pytest.mark.parametrize("text,said", [
    ("算了，交水费不用提前了", "不用提前了"), ("交水费别改了，取消吧", "别改了"), ("算了。交水费还是按原来的时间", "还是按原来的时间"), ("不用提前了，算了", "不用提前了"),
    ("算了，交水费不能再拖了", "不能再拖了"), ("交水费我请好假了，取消吧", "我请好假了"),
    ("算了，I still have to go to 交水费", "I still have to go to 交水费")])
def test_never_mind_may_be_about_the_change_and_not_the_reminder(lh, env, text, said):
    """「算了」没说不要的是什么，另一小句说的不是不去、不办：不动，备注里两种都写上。"""
    c, conv = lh.client(), uid()
    rid, _ = put(lh, env, "交水费", 48, None, conv)
    note = say(lh, c, conv, text, change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "active" and f"不知道是「{said}」，还是这一条不要了" in note and "改了：" not in note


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


# ───────────── 没说是哪一条：程序自己算，不听模型的 ─────────────

def two(lh, env, c, conv: str) -> tuple[str, str]:
    """两句话先后建两条：看牙（r2），开会（r1，后建的）。"""
    say(lh, c, conv, "后天下午3点提醒我看牙", items(("看牙", "后天下午3点")))
    say(lh, c, conv, "后天下午4点提醒我开会", items(("开会", "后天下午4点")))
    at = {r["text"]: r["reminder_id"] for r in reminders(env)}
    return at["看牙"], at["开会"]


def test_what_he_does_not_name_is_what_was_just_talked_about(lh, env):
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    was = head(env, meet)["due_ms"]
    note = say(lh, c, conv, "那条取消吧", change=changes({"target": "r2", "action": "cancel"}))
    assert head(env, tooth)["status"] == "active" and "没说清是哪一条（像是" in note and "，开会）" in note and "看牙" not in note
    note = say(lh, c, conv, "推迟一个小时", change=changes({"when": "推迟一个小时"}))          # 上一轮问的就是这一条
    assert head(env, meet)["due_ms"] == was + 3_600_000 and "改了：" in note
    say(lh, c, conv, "你好")
    note = say(lh, c, conv, "那条取消吧", change=changes({"action": "cancel"}))                # 刚才没说到哪条：这个对话里有两条
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and "，看牙" in note and "，开会" in note
    note = say(lh, c, conv, "刚才那条取消", change=changes({"action": "cancel"}))              # 刚说到的是两条
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and "没说清是哪一条" in note
    both = changes({"action": "cancel"}, {"target": "r2", "action": "cancel"})
    note = say(lh, c, conv, "取消吧", change=both)
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and note.count("没说清是哪一条") == 1
    say(lh, c, conv, "都取消", change=both)
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["cancelled"] * 2


def test_the_one_that_was_just_cancelled_is_what_he_means(lh, env):
    """刚取消了一条，接着说「推迟一个小时」：说的多半是那一条，剩下的那条不动。"""
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    was = head(env, tooth)["due_ms"]
    say(lh, c, conv, "开会取消吧", change=changes({"action": "cancel"}))
    assert head(env, meet)["status"] == "cancelled"
    note = say(lh, c, conv, "推迟一个小时", change=changes({"when": "推迟一个小时"}))
    assert head(env, tooth)["due_ms"] == was and "没说清是哪一条" in note


def test_the_one_that_has_just_rung_is_what_he_means(lh, env):
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    say(lh, c, conv, "你好")
    rung(lh, env, tooth)
    t, was = head(env, tooth)["fired_ms"], head(env, meet)["due_ms"]
    note = say(lh, c, conv, "推迟一个小时", change=changes({"target": "r2", "when": "推迟一个小时"}))      # r1 是刚响的看牙
    assert head(env, meet)["due_ms"] == was and "没说清是哪一条（像是" in note and "看牙" in note and "开会" not in note
    say(lh, c, conv, "推迟一个小时", change=changes({"when": "推迟一个小时"}))
    assert head(env, tooth)["due_ms"] > t + 3_000_000 and head(env, meet)["due_ms"] == was


def test_the_failed_turn_with_the_same_words_is_not_the_last_thing_he_said(lh, env, cloud_down):
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    cloud_down(True)
    lh.local.correct, lh.local.answers[CORRECT] = True, {"changes": []}
    assert follow(c.send(conv, uid(), "那条取消吧"))["end"]["type"] != "done"
    cloud_down(False)
    say(lh, c, conv, "那条取消吧", change=changes({"action": "cancel"}))
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active", "cancelled"]


def test_words_that_came_late_point_at_what_was_talked_about_when_he_said_them(lh, env):
    """手机断网攒着的「那条取消吧」是两小时前说的：那时候刚说到的是看牙，后来在 Mac 上又建的开会不算。"""
    c, conv, now = lh.client(), uid(), ledger.now_ms()
    lh.local.remind, lh.local.answers[ASKED] = True, items(("看牙", "后天下午3点"))
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "后天下午3点提醒我看牙", written_ms=now - 3 * 3_600_000))
    say(lh, c, conv, "后天下午4点提醒我开会", items(("开会", "后天下午4点")))
    at = {r["text"]: r["reminder_id"] for r in reminders(env)}
    lh.local.remind, lh.local.correct = False, True
    for target in ("r1", "r2"):
        lh.local.answers[CORRECT] = changes({"target": target, "action": "cancel"})
        lh.cloud.answers.append(["好"])
        assert [head(env, at[x])["status"] for x in ("看牙", "开会")] == ["active"] * 2
        follow(c.send(conv, uid(), "那条取消吧" if target == "r1" else "那条取消", written_ms=now - 2 * 3_600_000))
    assert [head(env, at[x])["status"] for x in ("看牙", "开会")] == ["cancelled", "active"]


def rung(lh, env, rid: str, ago_ms: int = 0) -> None:
    """这条到点响过了（ago_ms 以前）。"""
    t = ledger.now_ms() - ago_ms
    with env.pool.connection() as conn:
        p = ledger.head(conn, "chat.reminder", rid)["payload"]
        ledger.append(conn, env.ctx.blobs, server.SERVER, [ledger.record("chat.reminder", rid, {**p, "due_ms": t - 1, "fired_ms": t}, ledger.now_ms())], 1 << 20)
    lh.app.catch_up()


def listed(lh) -> list[str]:
    """最近一次认改动，给模型看的是哪几条提醒，照 r1、r2 的先后。"""
    return re.findall("^r[0-9]+：提醒「(.+?)」", lh.local.asked(CORRECT)[-1], re.M)


def test_the_one_he_was_asked_about_needs_no_name(lh, env):
    """别的对话里建的，问过他是不是它了：他接着说的就是它，不再问一遍同一句。"""
    c, x, y = lh.client(), uid(), uid()
    say(lh, c, x, "后天下午3点提醒我看牙", items(("看牙", "后天下午3点")))
    say(lh, c, y, "后天下午4点提醒我开会", items(("开会", "后天下午4点")))
    say(lh, c, y, "你好")
    tooth = next(r["reminder_id"] for r in reminders(env) if r["text"] == "看牙")
    note = say(lh, c, y, "提醒取消吧", change=changes({"target": "r2", "action": "cancel"}))
    assert head(env, tooth)["status"] == "active" and "开会" in note and "看牙" not in note      # 指的是别处的：这个对话里只有开会
    note = say(lh, c, y, "看牙是不是该取消", change=changes({"target": "r2", "action": "cancel"}))
    assert head(env, tooth)["status"] == "active" and "「看牙」没动" in note
    say(lh, c, y, "取消吧", change=changes({"target": "r2", "action": "cancel"}))
    assert head(env, tooth)["status"] == "cancelled"


def test_the_one_that_has_just_rung_elsewhere_is_shown_to_the_model(lh, env):
    c, x, y = lh.client(), uid(), uid()
    say(lh, c, x, "后天下午3点提醒我看牙", items(("看牙", "后天下午3点")))
    say(lh, c, y, "后天下午4点提醒我开会", items(("开会", "后天下午4点")))
    tooth = next(r["reminder_id"] for r in reminders(env) if r["text"] == "看牙")
    rung(lh, env, tooth)
    note = say(lh, c, y, "推迟一个小时", change=changes({"when": "推迟一个小时"}))
    assert listed(lh) == ["开会", "看牙"] and "没说清是哪一条" in note and "看牙" in note
    was = head(env, tooth)["fired_ms"]
    say(lh, c, y, "就是刚响的看牙那条，推迟一个小时", change=changes({"target": "r2", "when": "推迟一个小时"}))
    assert head(env, tooth)["due_ms"] > was + 3_000_000


def test_only_what_rang_within_a_day_has_just_rung(lh, env):
    """新开的对话头一句：很久以前响过的不算刚响。"""
    c, x = lh.client(), uid()
    old = [put(lh, env, name, 24, None, x)[0] for name in ("交甲表", "交乙表", "交丙表")]
    for i, rid in enumerate(old):
        rung(lh, env, rid, (i + 2) * DAY - 3_600_000)
    new, _ = put(lh, env, "看牙", 24, None, x)
    rung(lh, env, new, 3_600_000)
    was = head(env, new)["fired_ms"]
    lh.local.correct, lh.local.answers[CORRECT] = True, changes({"when": "推迟一个小时"})
    lh.cloud.answers.append(["好"])
    assert follow(c.send(uid(), uid(), "推迟一个小时"))["end"]["type"] == "done"
    assert listed(lh) == ["看牙"] and head(env, new)["due_ms"] > was


def test_all_of_them_is_more_than_the_one_just_built(lh, env):
    c, conv = lh.client(), uid()
    ids = two(lh, env, c, conv)
    say(lh, c, conv, "后天下午5点提醒我买鸡蛋", items(("买鸡蛋", "后天下午5点")))
    note = say(lh, c, conv, "全部取消", change=changes({"action": "cancel"}))                    # 模型只指了刚建的那条
    assert all(head(env, x)["status"] == "active" for x in ids) and all(x in note for x in ("看牙", "开会", "买鸡蛋"))
    say(lh, c, conv, "你好")
    say(lh, c, conv, "后天下午6点提醒我交表", items(("交表", "后天下午6点")))
    say(lh, c, conv, "所有提醒都取消", change=changes(*({"target": f"r{i}", "action": "cancel"} for i in range(1, 5))))
    assert {r["status"] for r in reminders(env)} == {"cancelled"}


WATER = "给绿萝浇水一周一次就够，土干透了再浇。"             # 随口说的一般的话，里面正好有别的对话里那条提醒的字


def heard(lh, c, conv: str, text: str, answer: str) -> None:
    """说一句，回答是 answer；什么都没让它改。"""
    lh.local.remind = lh.local.correct = False
    lh.local.answers[CORRECT] = {"changes": []}
    lh.cloud.answers.append([answer])
    assert follow(c.send(conv, uid(), text))["end"]["type"] == "done"


def every(env) -> dict:
    return {r["text"]: (r["status"], r["due_ms"], r["repeat"]) for r in reminders(env)}


@pytest.mark.parametrize("said, change, then", [
    ("那条取消吧", {"action": "cancel"}, "对，取消吧"), ("取消", {"action": "cancel"}, "取消"), ("推迟一个小时", {"when": "推迟一个小时"}, "推迟一个小时"),
    ("都取消", {"action": "cancel"}, "对，都取消"), ("全部删掉", {"action": "cancel"}, "全部删掉"), ("剩下的都删了", {"action": "cancel"}, "对，都删了"), ("那一条不要了", {"action": "cancel"}, "那条不要了")])
@pytest.mark.parametrize("mine", [False, True], ids=["这里没有提醒", "这里早先建过一条"])
def test_words_in_an_answer_do_not_make_it_the_one_he_means(lh, env, said, change, then, mine):
    """别的对话里的提醒，只是那几个字在回答里出现过：不管他怎么说、模型指哪一条，都不动，问他一次，写明是哪天几点、别的对话里建的。问过了，他接着说的才算。"""
    c, x, y = lh.client(), uid(), uid()
    rid, due = put(lh, env, "给绿萝浇水", 24, None, x)
    if mine:
        say(lh, c, y, "后天下午3点提醒我交表", items(("交表", "后天下午3点")))
        say(lh, c, y, "你好")
    heard(lh, c, y, "绿萝怎么养", WATER)
    was = every(env)
    for target in [f"r{i + 1}" for i in range(len(was))]:
        note = say(lh, c, y, said, change=changes({"target": target, **change}))
        assert every(env) == was and "没动" in note and "没说清是哪一条（像是" in note and "，给绿萝浇水，别的对话里建的" in note and "改了：" not in note
        assert ("，交表" in note) is mine and "交表，别的对话里建的" not in note
        heard(lh, c, y, "绿萝怎么养", WATER)                             # 问过以后又说了别的：回到原来那样
    note = say(lh, c, y, said, change=changes({"target": "r2" if mine else "r1", **change}))
    assert every(env) == was
    if not mine and "推迟" not in said:                               # 只问了这一条，他说是：模型没指出是哪一条，也就是它
        say(lh, c, y, "对，取消吧" if "都" not in then else then, change=changes({"target": None, **change}))
        assert head(env, rid)["status"] == "cancelled"
        return
    both = [{"target": f"r{i + 1}", **change} for i in range(len(was))] if "都" in then or "全部" in then else [{"target": "r2" if mine else "r1", **change}]
    say(lh, c, y, then if len(both) > 1 or not mine else f"绿萝那条，{then}", change=changes(*both))
    p = head(env, rid)
    assert (p["status"], p["due_ms"]) == (("active", ledger.ms(due) + 3_600_000) if "when" in change else ("cancelled", ledger.ms(due)))
    assert not mine or every(env)["交表"][0] == ("cancelled" if len(both) > 1 else "active")


def test_what_is_on_record_settles_it_whatever_the_answer_says(lh, env):
    """有记录为凭的（刚建的、刚响的、问过的），回答里又顺口说到别的对话里的：说的还是有凭的那一条；说「都」的，才连顺口说到的一起问。"""
    c, x, y = lh.client(), uid(), uid()
    rid, _ = put(lh, env, "给绿萝浇水", 24, None, x)

    def made(name: str, at: str) -> None:
        say(lh, c, y, "你好")
        lh.local.remind, lh.local.correct, lh.local.answers[ASKED] = True, False, items((name, at))
        lh.cloud.answers.append(["建好了。" + WATER])
        assert follow(c.send(y, uid(), f"{at}提醒我{name}"))["end"]["type"] == "done"
    made("交表", "后天下午3点")
    note = say(lh, c, y, "那条取消吧", change=changes({"target": "r2", "action": "cancel"}))          # 模型指了绿萝那条
    assert {x[0] for x in every(env).values()} == {"active"} and "，交表）" in note and "绿萝" not in note.split("本机备注")[-1]
    say(lh, c, y, "那条取消吧", change=changes({"action": "cancel"}))
    assert {k: v[0] for k, v in every(env).items()} == {"给绿萝浇水": "active", "交表": "cancelled"}
    made("开会", "后天下午4点")
    note = say(lh, c, y, "都取消", change=changes({"action": "cancel"}))                             # 模型只指了刚建的那条
    assert every(env)["开会"][0] == head(env, rid)["status"] == "active" and "，开会" in note and "，给绿萝浇水，别的对话里建的）" in note
    say(lh, c, y, "对，都取消", change=changes({"action": "cancel"}, {"target": "r2", "action": "cancel"}))
    assert {x[0] for x in every(env).values()} == {"cancelled"}
    again, _ = put(lh, env, "给绿萝浇水", 24, None, x)
    heard(lh, c, y, "绿萝怎么养", WATER)
    rung(lh, env, again)
    was = head(env, again)["fired_ms"]
    say(lh, c, y, "推迟一个小时", change=changes({"when": "推迟一个小时"}))                              # 刚响过：就是它
    assert head(env, again)["due_ms"] > was + 3_000_000


def test_what_the_record_leaves_when_the_model_names_none(lh, env):
    """模型认出他要改、没指出是哪一条：有记录为凭的只有一条，就是它；有两条的，说了「都」才两条都动；他说了是什么事、哪天的，问他。"""
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    none, was = changes({"target": None, "action": "cancel"}), every(env)
    for said in ("买鸡蛋那条取消", "三点那条取消吧", "不想去了，要不取消？"):                    # 刚建的是开会，后天四点：不拿它顶替，问
        note = say(lh, c, conv, said, change=none)
        assert every(env) == was and "改了：" not in note and "开会" in note, said
    note = say(lh, c, conv, "推迟一个小时", change=changes({"target": None, "when": "推迟一个小时"}))          # 上一句说的是开会
    assert head(env, meet)["due_ms"] == was["开会"][1] + 3_600_000 and head(env, tooth)["due_ms"] == was["看牙"][1] and "改了：" in note
    note = say(lh, c, conv, "看牙那条取消", change=none)
    assert head(env, tooth)["status"] == "active" and "看牙" in note
    say(lh, c, conv, "你好")
    say(lh, c, conv, "那条取消吧", change=none)                                                          # 刚才没说到哪条：两条都列出来
    say(lh, c, conv, "取消吧", change=none)
    assert {x[0] for x in every(env).values()} == {"active"}
    say(lh, c, conv, "都取消", change=none)
    assert {x[0] for x in every(env).values()} == {"cancelled"}


@pytest.mark.parametrize("said", ["给绿萝浇水那条取消", "绿萝浇水不用提醒了", "明天那条取消吧"])
def test_the_one_he_names_needs_no_record(lh, env, said):
    """说了是什么事、说了它是哪天的：说清了，在哪个对话里建的都照办。"""
    c, y, now = lh.client(), uid(), datetime.now(when.zone("Europe/London"))
    rid, _ = put(lh, env, "给绿萝浇水", ((now + timedelta(days=1)).replace(hour=12) - now) // timedelta(hours=1), None, uid())
    heard(lh, c, y, "绿萝怎么养", WATER)
    say(lh, c, y, said, change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "cancelled"


def test_the_one_made_here_and_named_in_the_answer_is_what_he_means(lh, env):
    """这个对话里早先建的两条，回答里说到了其中一条：说的就是它。"""
    c, y = lh.client(), uid()
    tooth, meet = two(lh, env, c, y)
    heard(lh, c, y, "我后天三点有什么事", "后天下午三点有一条：看牙。")
    say(lh, c, y, "取消吧", change=changes({"target": "r2", "action": "cancel"}))
    assert (head(env, tooth)["status"], head(env, meet)["status"]) == ("cancelled", "active")


def test_the_one_the_answer_just_named_is_asked_about_first(lh, env):
    """回答里列了别的对话里建的一条，接着「取消吧」：回答里的字不是记录，先问是不是它，答了才取消。"""
    c, x, y = lh.client(), uid(), uid()
    rid, _ = put(lh, env, "看牙", 24, None, x)
    put(lh, env, "交表", 48, None, x)
    heard(lh, c, y, "我明天有什么提醒", "明天有一条：看牙。")
    note = say(lh, c, y, "取消吧", change=changes({"action": "cancel"}))
    assert {x[0] for x in every(env).values()} == {"active"} and "，看牙，别的对话里建的）" in note and "交表" not in note
    say(lh, c, y, "对，取消吧", change=changes({"action": "cancel"}))
    assert {r["text"]: r["status"] for r in reminders(env)} == {"看牙": "cancelled", "交表": "active"} and head(env, rid)["status"] == "cancelled"


def test_the_rest_are_those_the_answer_listed_and_he_left_alone(lh, env):
    """回答里列了三条，他取消了一条，接着「剩下的都删了」：像是另外两条。它们在别的对话里建的，回答里的字不是记录：模型指得正好也先问，列全了，他答了才删。
    模型多指了没列出来的、少指了一条，都不动，问他；没列过，也问。"""
    c, x, y = lh.client(), uid(), uid()
    for i, name in enumerate(["看牙", "交表", "取快递", "买鸡蛋"], 2):
        say(lh, c, x, f"后天下午{i}点提醒我{name}", items((name, f"后天下午{i}点")))
    ids = {r["text"]: r["reminder_id"] for r in reminders(env)}

    def live() -> set[str]:
        return {k for k, v in ids.items() if head(env, v)["status"] == "active"}
    cut = [{"target": f"r{i}", "action": "cancel"} for i in range(1, 5)]
    say(lh, c, y, "剩下的都删了", change=changes(*cut))
    assert len(live()) == 4
    lh.local.correct = False
    lh.cloud.answers.append(["这几天有三条：看牙、交表、", "取快递。"])
    follow(c.send(y, uid(), "我这几天有什么提醒"))
    say(lh, c, y, "看牙取消", change=changes(cut[0]))
    assert live() == {"交表", "取快递", "买鸡蛋"}
    for wrong in (cut[:2], cut[:3], cut[:1]):
        note = say(lh, c, y, "剩下的都删了", change=changes(*wrong))
        assert len(live()) == 3 and "没说清是哪一条" in note and "交表" in note and "取快递" in note and "买鸡蛋" not in note
    say(lh, c, y, "对，剩下的都删了", change=changes(*cut[:2]))
    assert live() == {"买鸡蛋"}


def test_the_rest_made_here_beside_one_that_was_only_mentioned(lh, env):
    """这个对话里建了三条，取消了一条，那一轮的回答顺口说到别的对话里的：「剩下的都删了」先问，三条都列出来，顺口说到的写明。
    没有顺口说到的：一句话里一起建的，就是另外两条，照删；一句一句建的，没有哪一轮说到过两条，也问，列出来。"""
    c, x = lh.client(), uid()
    three = [("看牙", "后天下午2点"), ("交表", "后天下午3点"), ("取快递", "后天下午4点")]
    put(lh, env, "给绿萝浇水", 24, None, x)
    for conv, water, once in ((uid(), False, True), (uid(), True, True), (uid(), False, False), (uid(), True, False)):
        for some in [three] if once else [[x] for x in three]:
            say(lh, c, conv, "，".join(f"{at}提醒我{name}" for name, at in some), items(*some))
        lh.local.remind, lh.local.correct, lh.local.answers[CORRECT] = False, True, changes({"target": "r3", "action": "cancel"})
        lh.cloud.answers.append(["取消了。" + WATER * water])
        assert follow(c.send(conv, uid(), "看牙取消"))["end"]["type"] == "done"
        cut = changes({"action": "cancel"}, {"target": "r2", "action": "cancel"})
        note = say(lh, c, conv, "剩下的都删了", change=cut)
        left = sorted(r["text"] for r in reminders(env) if r["status"] == "active")
        if water or not once:
            assert left == sorted(["交表", "取快递", "给绿萝浇水"]) and "，交表" in note and "，取快递" in note
            assert note.count("，给绿萝浇水，别的对话里建的") == note.count("别的对话里建的") == water
            say(lh, c, conv, "对，都删了", change={"changes": [*cut["changes"], *changes({"target": "r3", "action": "cancel"})["changes"] * water]})
            left = sorted(r["text"] for r in reminders(env) if r["status"] == "active")
        assert left == ["给绿萝浇水"] * (not water)
        if water:
            put(lh, env, "给绿萝浇水", 24, None, x)


def test_the_day_before_and_one_more_thing_to_bring(lh, env):
    """「改成前一天」：它原来那天往前一天，几点不变；没弄明白的，引他的原话。刚改过它，「单子也写上」：加进它的内容。"""
    c, conv = lh.client(), uid()
    rid, due = put(lh, env, "看牙", 72, None, conv)
    note = say(lh, c, conv, "看牙是不是改成前一天", change=changes({"when": "前一天"}))
    assert head(env, rid)["due_ms"] == ledger.ms(due) and "（「看牙是不是改成前一天」这几个字没弄明白）" in note
    note = say(lh, c, conv, "看牙改成前一天", change=changes({"when": "前一天"}))
    assert local(head(env, rid)["due_ms"]).replace(tzinfo=None) == due.replace(tzinfo=None) - timedelta(days=1) and "改了：" in note
    say(lh, c, conv, "单子也写上", change=changes({"action": "reword", "what": "看牙，带单子"}))
    assert head(env, rid)["text"] == "看牙，带单子"
    say(lh, c, conv, "看牙那条提醒不用留了", change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "cancelled"
