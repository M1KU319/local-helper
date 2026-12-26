"""认得出是干脆的吩咐、说时间的字都用上了，才建、才改；不然不动、问他一句。走完整的入口：真的 uvicorn + 真的数据库；模型、云端是假的，
话全是编的。一句一句的判断在 tests/test_orders.py（表是 orders.txt、time_phrases.txt）。"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from datetime import time as dtime

import pytest
from test_secretary import ASKED, CORRECT, LOCAL_ANSWER, MEMO, Lh, uid
from test_secretary_again import changes, cloud_down, items, outgoing_user, put  # noqa: F401 —— 夹具
from test_secretary_learn import head, remind
from test_secretary_memos import screened, transcribe_all, upload
from test_secretary_proactive import inferred, proactive, reminders
from test_voice import FakeAsr

from local_helper.secretary import INBOX, asked, consent, correct, ledger, memos, plain, server, when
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
    """说一句（假模型摘出 asked、change），返回发给云端的最后一条（里面有给模型看的备注）和回答：程序自己问他的写在回答的末尾，只有这一问的不问云端。"""
    lh.local.remind, lh.local.correct = asked is not None, change is not None
    lh.local.answers[ASKED], lh.local.answers[CORRECT] = asked or {"reminders": []}, change or {"changes": []}
    lh.cloud.answers.append(["好"])
    calls, end = lh.cloud.calls, follow(c.send(conv, uid(), text))["end"]
    assert end["type"] == "done"
    if lh.cloud.calls == calls:                                                  # 没发云端的：备注从记录里拿
        lh.cloud.answers.pop()
        note = lh.scalar("SELECT payload->>'local_note' FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1") or ""
    return (outgoing_user(lh) if lh.cloud.calls > calls else note) + "\n" + end["message"]["text"]


def which(env, note: str) -> list[str]:
    """最近一次认改动，程序问他是不是、是哪一条的，照次序是哪几条（内容）；没问是空的。问的那几行和记下的编号对得上：一条一行，先到点的在前，照记录写在回答里。"""
    p = env.scalar("SELECT payload FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")
    asks = [u for u in p["unclear"] if "ask" in u]
    if not asks:
        assert "说第几条就行" not in note and "条吗？" not in note
        return []
    ps = [head(env, i) for i in asks[0]["ids"]]
    assert all(u["ids"] == asks[0]["ids"] for u in asks) and asks[0]["ask"]["line"] in note and set(asks[0]["ids"]) <= set(p["reminder_ids"])
    lines = asks[0]["ask"]["line"].split("\n")[1:]
    assert len(lines) == len(ps) and all(p["text"] in x and when.day_time(local(p["due_ms"])).split("日")[1] in x for p, x in zip(ps, lines)), (lines, ps)
    assert [p["due_ms"] for p in ps] == sorted(p["due_ms"] for p in ps)
    return [p["text"] for p in ps]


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
    say(lh, c, conv, "后天上午9点提醒我交水费", items(("交水费", "后天上午9点")))
    rid = reminders(env)[0]["reminder_id"]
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
    assert head(env, tooth)["status"] == "active" and which(env, note) == ["开会"]
    note = say(lh, c, conv, "推迟一个小时", change=changes({"when": "推迟一个小时"}))          # 上一轮问的就是这一条
    assert head(env, meet)["due_ms"] == was + 3_600_000 and "改了：" in note
    say(lh, c, conv, "你好")
    note = say(lh, c, conv, "那条取消吧", change=changes({"action": "cancel"}))                # 刚才没说到哪条：这个对话里有两条
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and {*which(env, note)} == {"看牙", "开会"}
    note = say(lh, c, conv, "刚才那条取消", change=changes({"action": "cancel"}))              # 刚说到的是两条
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and {*which(env, note)} == {"看牙", "开会"}
    both = changes({"action": "cancel"}, {"target": "r2", "action": "cancel"})
    note = say(lh, c, conv, "取消吧", change=both)
    assert [head(env, x)["status"] for x in (tooth, meet)] == ["active"] * 2 and {*which(env, note)} == {"看牙", "开会"} and note.count("你要取消的是哪一条") == 1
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
    assert head(env, tooth)["due_ms"] == was and which(env, note) == ["看牙"]


def test_the_one_that_has_just_rung_is_what_he_means(lh, env):
    c, conv = lh.client(), uid()
    tooth, meet = two(lh, env, c, conv)
    say(lh, c, conv, "你好")
    rung(lh, env, tooth)
    t, was = head(env, tooth)["fired_ms"], head(env, meet)["due_ms"]
    note = say(lh, c, conv, "推迟一个小时", change=changes({"target": "r2", "when": "推迟一个小时"}))      # r1 是刚响的看牙
    assert head(env, meet)["due_ms"] == was and which(env, note) == ["看牙"]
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
    assert head(env, tooth)["status"] == "active" and which(env, note) == ["看牙", "开会"]      # 刚才没说到哪条：还在等的都列出来，在哪个对话里建的都一样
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
    assert listed(lh) == ["开会", "看牙"] and "看牙" in which(env, note)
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
    assert all(head(env, x)["status"] == "active" for x in ids) and {*which(env, note)} == {"看牙", "开会", "买鸡蛋"}
    say(lh, c, conv, "你好")
    say(lh, c, conv, "后天下午6点提醒我交表", items(("交表", "后天下午6点")))
    four = changes(*({"target": f"r{i}", "action": "cancel"} for i in range(1, 5)))
    note = say(lh, c, conv, "所有提醒都取消", change=four)                                      # 刚说到的只有交表：先问，四条都列出来
    assert {r["status"] for r in reminders(env)} == {"active"} and {*which(env, note)} == {"看牙", "开会", "买鸡蛋", "交表"}
    say(lh, c, conv, "对，都取消", change=four)
    assert {r["status"] for r in reminders(env)} == {"cancelled"}


WATER = "给绿萝浇水一周一次就够，土干透了再浇。"             # 随口说的一般的话，里面正好有别的对话里那条提醒的字


def heard(lh, c, conv: str, text: str, answer: str, *shows: str) -> str:
    """说一句，在本机答（提醒清单都给它看过），模型写的是 answer；shows：他问的是哪几条（清单里写着这几个字的，还在等的先，照这个次序给编号），程序列在后面。什么都没让它改。返回列的那几行。"""
    lh.local.remind = lh.local.correct = False

    def local_answer(prompt: str) -> dict:
        rows = re.findall(r"^(\d+)\. ((?:还没到点|到点提醒过|办完了|取消了)：.+)$", prompt, re.M)
        return {"points": [], "open": [], "list": [n for x in shows for n in [int(n) for n, line in rows if x in line and line.startswith("还没到点")] or [int(n) for n, line in rows if x in line]], "answer": answer}
    lh.local.answers[CORRECT], lh.local.answers[LOCAL_ANSWER] = {"changes": []}, local_answer
    cloud, lh.app.cloud = lh.app.cloud, None
    got = follow(c.send(conv, uid(), text))["end"]["message"]["text"]
    lh.app.cloud = cloud
    assert got.startswith(answer) and bool(shows) is (got != answer)
    return got[len(answer):].strip()


def every(env) -> dict:
    return {r["text"]: (r["status"], r["due_ms"], r["repeat"]) for r in reminders(env)}


@pytest.mark.parametrize("said, change, then", [
    ("那条取消吧", {"action": "cancel"}, "对，取消吧"), ("取消", {"action": "cancel"}, "取消"), ("推迟一个小时", {"when": "推迟一个小时"}, "推迟一个小时"),
    ("都取消", {"action": "cancel"}, "对，都取消"), ("全部删掉", {"action": "cancel"}, "全部删掉"), ("剩下的都删了", {"action": "cancel"}, "对，都删了"), ("那一条不要了", {"action": "cancel"}, "那条不要了")])
@pytest.mark.parametrize("mine", [False, True], ids=["这里没有提醒", "这里早先建过一条"])
def test_words_in_an_answer_do_not_make_it_the_one_he_means(lh, env, said, change, then, mine):
    """别的对话里的提醒，只是那几个字在回答里出现过：不管他怎么说、模型指哪一条，都不动，问他一次，还在等的都照记录列出来。问过了，他接着说的才算。"""
    c, x, y = lh.client(), uid(), uid()
    rid, due = put(lh, env, "给绿萝浇水", 24, None, x)
    if mine:
        say(lh, c, y, "后天下午3点提醒我交表", items(("交表", "后天下午3点")))
        say(lh, c, y, "你好")
    heard(lh, c, y, "绿萝怎么养", WATER)
    was = every(env)
    for target in [f"r{i + 1}" for i in range(len(was))]:
        note = say(lh, c, y, said, change=changes({"target": target, **change}))
        assert every(env) == was and "还没动" in note and "改了：" not in note and which(env, note) == ["给绿萝浇水", "交表"][:1 + mine]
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
    """有记录为凭的（刚建的、刚响的、问过的），回答里又顺口说到别的对话里的：说的还是有凭的那一条；说「都」、有凭的只有一条的，还在等的都列出来问。"""
    c, x, y = lh.client(), uid(), uid()
    rid, _ = put(lh, env, "给绿萝浇水", 24, None, x)

    def made(name: str, at: str) -> None:
        say(lh, c, y, "你好")
        lh.local.remind, lh.local.correct, lh.local.answers[ASKED] = True, False, items((name, at))
        lh.cloud.answers.append(["建好了。" + WATER])
        assert follow(c.send(y, uid(), f"{at}提醒我{name}"))["end"]["type"] == "done"
    made("交表", "后天下午3点")
    note = say(lh, c, y, "那条取消吧", change=changes({"target": "r2", "action": "cancel"}))          # 模型指了绿萝那条
    assert {x[0] for x in every(env).values()} == {"active"} and which(env, note) == ["交表"]
    say(lh, c, y, "那条取消吧", change=changes({"action": "cancel"}))
    assert {k: v[0] for k, v in every(env).items()} == {"给绿萝浇水": "active", "交表": "cancelled"}
    made("开会", "后天下午4点")
    note = say(lh, c, y, "都取消", change=changes({"action": "cancel"}))                             # 模型只指了刚建的那条
    assert every(env)["开会"][0] == head(env, rid)["status"] == "active" and which(env, note) == ["给绿萝浇水", "开会"]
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
    assert head(env, tooth)["status"] == "active" and which(env, note) == ["看牙"]
    say(lh, c, conv, "你好")
    say(lh, c, conv, "那条取消吧", change=none)                                                          # 刚才没说到哪条：两条都列出来
    say(lh, c, conv, "取消吧", change=none)
    assert {x[0] for x in every(env).values()} == {"active"}
    say(lh, c, conv, "都取消", change=none)
    assert {x[0] for x in every(env).values()} == {"cancelled"}


OTHER_NAMED = [("看牙取消", {"action": "cancel"}), ("看牙不用提醒了", {"action": "cancel"}), ("看牙改到下午两点", {"action": "retime", "when": "下午两点"}),
               ("把看牙挪到下午两点吧", {"action": "retime", "when": "下午两点"}), ("看牙那条改到下午两点", {"action": "retime", "when": "下午两点"}),
               ("看牙往后推一个小时", {"action": "retime", "when": "往后推一个小时"}), ("看牙改成洗牙", {"action": "reword", "what": "洗牙"})]


@pytest.mark.parametrize("text, change", OTHER_NAMED)
def test_another_one_he_names_is_not_the_one_just_spoken_of(lh, env, text, change):
    """他说了名字的是另外一条，模型指的是刚说到的这一条：两条都不动，问的就是他说到的那一条；他说对，动的是那一条。"""
    c, conv, blank = lh.client(), uid(), {"what": None, "when": None, "once": False, "which": None, "reason": None, "after": "没有"}
    remind(lh, c, uid(), "大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    remind(lh, c, conv, "后天提醒我交水费", "交水费", "后天")
    was = {p["text"]: p for p in reminders(env)}
    note = say(lh, c, conv, text, change={"changes": [{**blank, "target": "r1", **change}]})
    assert which(env, note) == ["看牙"] and {p["text"]: p for p in reminders(env)} == was
    say(lh, c, conv, "对", change={"reply": correct.YES, "changes": []})
    now = {p["reminder_id"]: p for p in reminders(env)}
    assert now[was["看牙"]["reminder_id"]] != was["看牙"] and now[was["交水费"]["reminder_id"]] == was["交水费"]


def keyed_as(lh, monkeypatch, names: list[str | None], action: str = "cancel", **more) -> None:
    """下一次认改动，模型指的是这几条（内容；None：没指），编号照那一次给它看的。"""
    real = correct.prompt

    def shown_to_it(now, text, shown, *a, **k):
        key = {x["p"]["text"]: i for i, x in shown.items() if "p" in x}
        lh.local.answers[CORRECT] = {**({"reply": correct.OTHER} if a and a[0] else {}), "changes": [
            {"target": n and key[n], "action": action, "what": None, "when": None, "once": False, "which": None, "reason": None, "after": "没有", **more} for n in names]}
        return real(now, text, shown, *a, **k)
    monkeypatch.setattr(correct, "prompt", shown_to_it)


@pytest.mark.parametrize("last", [True, False, None])
@pytest.mark.parametrize("text", ["看牙留着，剩下的都取消", "除了看牙都取消", "那两条取消，看牙不动"])
def test_one_he_names_to_keep_is_not_asked_about(lh, env, monkeypatch, text, last):
    """说「剩下的」「都」「那两条」，说到名字、模型没指的那一条是要留着的：不动它，问的里面也没有它；他说一声对，动的只有别的。last：看牙是最后建的、最先建的、在别的对话里建的。"""
    c, conv = lh.client(), uid()
    tooth = ("大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    if last is not True:
        remind(lh, c, uid() if last is None else conv, *tooth)
    remind(lh, c, conv, "后天提醒我交水费", "交水费", "后天")
    remind(lh, c, conv, "后天提醒我交报告", "交报告", "后天")
    if last:
        remind(lh, c, conv, *tooth)
    with monkeypatch.context() as m:
        keyed_as(lh, m, ["交水费", "交报告"])
        note = say(lh, c, conv, text, change={"changes": []})
    assert "看牙" not in which(env, note)
    left = {p["text"] for p in reminders(env) if p["status"] == "active"}
    assert left == ({"看牙"} if text.startswith("那两条") else {"看牙", "交水费", "交报告"})
    if left != {"看牙"}:
        say(lh, c, conv, "对", change={"reply": correct.YES, "changes": []})
        assert "看牙" in {p["text"] for p in reminders(env) if p["status"] == "active"}


def three(lh, c, *names: str) -> tuple[str, dict[str, str]]:  # noqa: F811
    """一个对话里先后建的几条：（对话，内容 → 编号）。"""
    conv = uid()
    return conv, {x: remind(lh, c, conv, f"后天提醒我{x}", x, "后天") for x in names}


@pytest.mark.parametrize("name", ["看牙", "还书", "叫车", "还钱"])
@pytest.mark.parametrize("pointed", [True, False])
@pytest.mark.parametrize("reason", [False, True])
def test_the_rest_never_holds_the_one_he_names(lh, env, monkeypatch, name, pointed, reason):
    """「还书留着，剩下的都取消」：模型连要留着的那一条也指了（2026-12-26 真的 Qwen 答的）、把那几个字写成了原因，列给他的里面也没有它，说什么都动不到它。
    内容去掉常用字只剩一个字的（还书、叫车），整个写在他话里就是说到了它。模型连它也指了的，另外还问一句它是不是要取消：光一声「对」不知道答的是哪一问，都不动；说了名字的照办。"""
    c = lh.client()
    conv, ids = three(lh, c, name, "寄快递", "买鱼食")
    with monkeypatch.context() as m:
        keyed_as(lh, m, [*([name] if pointed else []), "寄快递", "买鱼食"], reason=f"{name}留着" if reason else None)
        note = say(lh, c, conv, f"{name}留着，剩下的都取消", change={"changes": []})
    assert set(which(env, note)) == {"寄快递", "买鱼食"} and all(head(env, i)["status"] == "active" for i in ids.values())
    say(lh, c, conv, "对", change={"reply": correct.YES, "changes": []})
    assert {x for x, i in ids.items() if head(env, i)["status"] == "active"} == (set(ids) if pointed else {name})
    if pointed:
        with monkeypatch.context() as m:
            keyed_as(lh, m, ["寄快递", "买鱼食"])
            say(lh, c, conv, "寄快递和买鱼食取消", change={"changes": []})
        assert {x for x, i in ids.items() if head(env, i)["status"] == "active"} == {name}


@pytest.mark.parametrize("name", ["还书", "叫车"])
@pytest.mark.parametrize("text, also, gone, asks", [("那两条取消，{}不动", False, {"寄快递", "买鱼食"}, set()), ("{}取消，剩下的也都取消", True, set(), {"寄快递", "买鱼食"})])
def test_a_short_name_beside_an_order_for_two(lh, env, monkeypatch, name, text, also, gone, asks):
    """「那两条取消，还书不动」：取消的是那两条，不问「还书不动」是什么。「还书取消，剩下的也都取消」：还书取消了，问的是剩下的两条。"""
    c = lh.client()
    conv, ids = three(lh, c, name, "寄快递", "买鱼食")
    with monkeypatch.context() as m:
        keyed_as(lh, m, [*([name] if also else []), "寄快递", "买鱼食"])
        note = say(lh, c, conv, text.format(name), change={"changes": []})
    assert {x for x, i in ids.items() if head(env, i)["status"] == "cancelled"} == (gone or {name}) and set(which(env, note)) == asks


def test_a_filler_character_alone_is_no_name():
    """「还是取消吧」没说到还书，「把车叫来」没说到叫车：要整个写着才算。光是一个字的内容，照旧不算（「别忘了」没说到「别」）。"""
    for text, line in (("还是取消吧", "还书"), ("还是买书吧", "还书"), ("把车叫来", "叫车"), ("叫他来", "叫车"), ("我要还，书不买了", "还书"), ("还没定", "还"), ("别忘了交表", "别")):
        assert not plain.mentions(text, line), (text, line)
    for text, line in (("还书留着", "还书"), ("把还书那条取消", "还书"), ("不叫车了", "叫车"), ("还钱改到十点", "还钱")):
        assert plain.mentions(text, line), (text, line)


def test_a_name_the_model_wrote_down_as_the_reason_still_counts(lh, env):
    """他说的是「看牙取消」，模型指错了一条，还把「看牙」写成原因：照样不动，问的是看牙。"""
    c, conv = lh.client(), uid()
    remind(lh, c, uid(), "大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    remind(lh, c, conv, "后天提醒我交水费", "交水费", "后天")
    was = reminders(env)
    for reason in ("看牙", "看牙取消"):
        note = say(lh, c, conv, "看牙取消", change=changes({"action": "cancel", "reason": reason}))
        assert which(env, note) == ["看牙"] and reminders(env) == was
        lh.local.answers[CORRECT] = {"reply": correct.NO, "changes": []}
        say(lh, c, conv, "都不用改", change={"reply": correct.NO, "changes": []})


@pytest.mark.parametrize("text, change, moved", [
    ("那条取消吧，我要去看牙", [{"target": "r1", "action": "cancel", "reason": "我要去看牙"}], ["交水费"]),
    ("改成看牙", [{"target": "r1", "action": "reword", "what": "看牙"}], ["交水费"]),
    ("看牙取消，刚才那条改到下午两点", [{"target": "r2", "action": "cancel"}, {"target": "r1", "action": "retime", "when": "下午两点"}], ["交水费", "看牙"]),
    ("那条取消吧", [{"target": "r1", "action": "cancel"}], ["交水费"])])
def test_the_name_of_another_one_beside_an_order_does_not_stop_it(lh, env, text, change, moved):
    """别的一条的名字出现在原因里、是改成的内容、那一条这次也改了：照着改，不问。"""
    c, conv, blank = lh.client(), uid(), {"what": None, "when": None, "once": False, "which": None, "reason": None, "after": "没有"}
    remind(lh, c, uid(), "大后天下午三点提醒我看牙", "看牙", "大后天下午三点")
    remind(lh, c, conv, "后天提醒我交水费", "交水费", "后天")
    was = {p["reminder_id"]: p for p in reminders(env)}
    note = say(lh, c, conv, text, change={"changes": [{**blank, **x} for x in change]})
    now = {p["reminder_id"]: p for p in reminders(env)}
    assert which(env, note) == [] and sorted(was[i]["text"] for i in was if now[i] != was[i]) == sorted(moved)


@pytest.mark.parametrize("said", ["给绿萝浇水那条取消", "绿萝浇水不用提醒了", "明天那条取消吧"])
def test_the_one_he_names_needs_no_record(lh, env, said):
    """说了是什么事、说了它是哪天的：说清了，在哪个对话里建的都照办。"""
    c, y, now = lh.client(), uid(), datetime.now(when.zone("Europe/London"))
    rid, _ = put(lh, env, "给绿萝浇水", ((now + timedelta(days=1)).replace(hour=12) - now) // timedelta(hours=1), None, uid())
    heard(lh, c, y, "绿萝怎么养", WATER)
    say(lh, c, y, said, change=changes({"action": "cancel"}))
    assert head(env, rid)["status"] == "cancelled"


def points(*which: str, **change):
    """认改动的回答：指着写了这几个字的几条提醒；一个都没给：认出他要改，没指出是哪一条。"""
    return lambda prompt: changes(*({"target": k, **change} for k, line in re.findall("^(r[0-9]+)：(提醒.+)$", prompt, re.M) if any(x in line for x in which))) if which else changes({"target": None, **change})


JIA, YI, BING, DING = "给绿萝浇水", "交表", "取快递", "买鸡蛋"
ANSWERS = {      # 回答的模型写的字：说到 xs 这几件事（名字 → 哪天几点；other：另外一条的时刻）。写成什么样都不算他看见了哪几条，算不算只看程序列没列
    "没说到": lambda xs, other: "好的。", "讲做法，字一样": lambda xs, other: "".join(f"{x}不用赶，挑个有空的时候就行。" for x in xs),
    "一条一行，时刻也对": lambda xs, other: "你有这几条提醒：\n" + "\n".join(f"{n}. {x}：{when.day_time(t, datetime.now())}" for n, (x, t) in enumerate(xs.items(), 1)),
    "写的是另外一条": lambda xs, other: f"只有一条：{DING}，{when.day_time(other, datetime.now())}。"}
CUT, LATER = {"action": "cancel"}, {"when": "推迟一个小时"}
SAYS = {         # 他说的 →（他问的是哪几件，改法，列出来过的话动哪几条，模型指错成哪几条）
    "给绿萝浇水那条取消": ([JIA], CUT, [JIA], [YI]), "那条取消吧": ([JIA], CUT, [JIA], [YI]), "那条推迟一个小时": ([JIA], LATER, [JIA], [YI]),
    "那两条都取消": ([JIA, YI], CUT, [JIA, YI], [JIA, BING]), "都取消": ([JIA, YI], CUT, [JIA, YI], [JIA]), "剩下的都取消": ([JIA, YI, BING], CUT, [JIA, BING], [JIA])}


def clear(lh, env) -> None:
    """在用的提醒都不要了（直接写）：重新来一遍。"""
    t = ledger.now_ms()
    with env.pool.connection() as conn:
        ps = [ledger.head(conn, "chat.reminder", r["reminder_id"])["payload"] for r in conn.execute("SELECT reminder_id FROM chat_reminders WHERE status = 'active'").fetchall()]
        ledger.append(conn, env.ctx.blobs, server.SERVER, [ledger.record("chat.reminder", p["reminder_id"], {**p, "status": "cancelled"}, t) for p in ps], 1 << 20)
    lh.app.catch_up()


@pytest.mark.parametrize("here", [True, False], ids=["这里建的", "别处建的"])
@pytest.mark.parametrize("there", [True, False], ids=["列了", "没列"])
@pytest.mark.parametrize("kind", ANSWERS)
@pytest.mark.parametrize("said", SAYS)
def test_only_the_record_says_which_ones_he_means(lh, env, said, kind, there, here):
    """他没说是哪几条的，凭记录：程序列给他看过的才算，在哪个对话里建的都一样，照办；没列过的先问一句。回答的模型写的字换成什么样，结果都一样。
    说了是哪一条的总是照办。模型一条没指，照记录；指得和记录不一样：不动，问他。每一格都看全部几条提醒最后的样子。"""
    c = lh.client()
    about, change, told, wrong = SAYS[said]
    answer = ANSWERS[kind]
    want = told if there or said.startswith(JIA) else []
    for aim in (told, [], wrong):
        clear(lh, env)
        y, z = uid(), uid()
        made = {name: put(lh, env, name, 24 * i, None, y if here and name != DING else z) for i, name in enumerate((JIA, YI, BING, DING), 1)}
        heard(lh, c, y, "你好", "你好。")
        heard(lh, c, y, "你好", "你好。")
        heard(lh, c, y, "跟我说说", answer({x: made[x][1] for x in about}, made[DING][1]), *(about if there else ()))
        assert env.scalar("SELECT payload->'displayed' FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1") == [made[x][0] for x in about if there]
        if said.startswith("剩下的"):
            say(lh, c, y, "交表那条取消", change=points(YI, **CUT))
        was = {k: head(env, rid) for k, (rid, _) in made.items()}
        note = say(lh, c, y, said, change=points(*aim, **change))
        does = [] if aim == wrong or not aim and said.startswith(JIA) and not there else want              # 说了是哪一条、模型却没指出来，又不是刚说到的：问
        assert {k: (p["status"], p["due_ms"]) for k, (rid, _) in made.items() for p in [head(env, rid)]} == {
            k: (p["status"], p["due_ms"]) if k not in does else (("active", p["due_ms"] + 3_600_000) if change is LATER else ("cancelled", p["due_ms"])) for k, p in was.items()}, aim
        assert ("改了：" in note) is bool(does) and bool(which(env, note)) is not bool(does), aim


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (1, 2, 0), (2, 1, 0)])
@pytest.mark.parametrize("said, about, does", [("那条取消吧", [JIA], [JIA]), ("剩下的都取消", [JIA, YI, BING], [JIA, BING]), ("那两条都取消", [JIA, YI], [JIA, YI])])
def test_the_order_of_the_reminders_does_not_matter(lh, env, said, about, does, order):
    """同样的几条提醒，先后建的次序、排在哪天、在哪个对话里建的换一换：动的还是那几条。"""
    c, y = lh.client(), uid()
    three = (JIA, YI, BING)
    made = {three[i]: put(lh, env, three[i], 24 * (1 + (i + n) % 3), None, uid() if (i + n) % 2 else y) for n, i in enumerate(order)}
    heard(lh, c, y, "你好", "你好。")
    heard(lh, c, y, "你好", "你好。")
    heard(lh, c, y, "跟我说说", "有这几条。", *about)
    if said.startswith("剩下的"):
        say(lh, c, y, "交表那条取消", change=points(YI, **CUT))
    say(lh, c, y, said, change=points(*does, **CUT))
    assert {k for k, (rid, _) in made.items() if head(env, rid)["status"] == "cancelled"} == {*does, *([YI] if said.startswith("剩下的") else [])}


@pytest.mark.parametrize("change", [CUT, {"when": "傍晚六点半"}], ids=["取消", "改时间"])
@pytest.mark.parametrize("aim", ["指对了", "没指", "指错了"])
@pytest.mark.parametrize("just", ["刚建了一条", "刚列了一条", "刚列了两条", "回答里写着一条，没列", "都没说到"])
def test_words_that_fit_three_reminders_mean_the_one_on_record(lh, env, just, aim, change):
    """「浇水那条」：三天各有一条，照他的话都说得通。记录里刚说到的只有一条、模型指的也是它：就是它，不问。一条都没有、不止一条、模型指了别的：问他，三条都不动。"""
    c, y, now = lh.client(), uid(), datetime.now(when.zone("Europe/London"))
    old = [put(lh, env, JIA, 24 * i, None, uid())[0] for i in (1, 2)]
    heard(lh, c, y, "你好", "你好。")
    if just == "刚建了一条":
        third = f"{now + timedelta(days=12):%-m月%-d号}下午3点"
        say(lh, c, y, f"{third}提醒我{JIA}", items((JIA, third)))
        (new,) = {r["reminder_id"] for r in reminders(env)} - {*old}
    else:
        new = put(lh, env, JIA, 24 * 12, None, uid())[0]
    day = {k: when.day_time(local(head(env, k)["due_ms"])) for k in (new, *old)}          # 给模型看的那一行不写哪一年
    if just != "刚建了一条":
        heard(lh, c, y, "绿萝怎么养", f"{JIA}有一条提醒，{day[new]}。" if just == "回答里写着一条，没列" else WATER, *{"刚列了一条": [day[new]], "刚列了两条": [day[new], day[old[0]]]}.get(just, []))
    was = {k: head(env, k) for k in day}
    said = "浇水那条取消" if change is CUT else "浇水那条改到傍晚六点半"
    note = say(lh, c, y, said, change=points(*{"指对了": [day[new]], "没指": [], "指错了": [day[old[1]]]}[aim], **change))
    does = just in ("刚建了一条", "刚列了一条") and aim != "指错了"
    at = datetime.combine(local(was[new]["due_ms"]).date(), dtime(18, 30), when.zone("Europe/London"))
    assert {k: (head(env, k)["status"], head(env, k)["due_ms"]) for k in day} == {
        k: (p["status"], p["due_ms"]) if not does or k != new else ("cancelled", p["due_ms"]) if change is CUT else ("active", ledger.ms(at)) for k, p in was.items()}
    assert ("改了：" in note) is does and which(env, note) == ([] if does else [JIA] * 3)         # 问的时候三条都列出来


@pytest.mark.parametrize("said, then, change", [("那条取消吧", "对，取消吧", CUT), ("都取消", "对，都取消", CUT), ("那条推迟一个小时", "对，推迟一个小时", LATER), ("剩下的都删了", "对，都删了", CUT)])
@pytest.mark.parametrize("where", ["这里建的", "别处建的", "别处建的，早先在这里改过"])
def test_one_old_reminder_is_asked_about_and_his_yes_counts(lh, env, where, said, then, change):
    """只有一条提醒，上一轮没说到它：那是早先的事，不当成说的就是它，先问；问的时候写着是哪一条，他说对，才动。在哪个对话里建的都一样。"""
    c, y = lh.client(), uid()
    rid, _ = put(lh, env, JIA, 48, None, y if where == "这里建的" else uid())
    heard(lh, c, y, "你好", "你好。")
    if "改过" in where:
        say(lh, c, y, "给绿萝浇水那条推迟一个小时", change=points(JIA, **LATER))
    heard(lh, c, y, "绿萝怎么养", "土干透了再浇。")
    was = head(env, rid)
    note = say(lh, c, y, said, change=points(JIA, **change))
    assert head(env, rid) == was and which(env, note) == [JIA] and "改了：" not in note
    say(lh, c, y, then, change=points(**change))                           # 模型没指出是哪一条，也就是问的那一条
    p = head(env, rid)
    assert (p["status"], p["due_ms"]) == (("active", was["due_ms"] + 3_600_000) if change is LATER else ("cancelled", was["due_ms"]))


def test_two_made_one_after_the_other_are_those_two(lh, env):
    """先后两句话建的两条，「那两条都取消」：一轮挨着一轮往回，正好两条。说「都」的，还不知道连不连前面那条，问；中间隔了别的话的，也问。"""
    c = lh.client()
    for said, gap, does in (("那两条都取消", False, True), ("都取消", False, False), ("那两条都取消", True, False)):
        clear(lh, env)
        conv = uid()
        ids = two(lh, env, c, conv)
        if gap:
            heard(lh, c, conv, "你好", "你好。")
        note = say(lh, c, conv, said, change=points("看牙", "开会", **CUT))
        assert {head(env, x)["status"] for x in ids} == {"cancelled" if does else "active"} and {*which(env, note)} == (set() if does else {"看牙", "开会"}), said


@pytest.mark.parametrize("how", ["没指名", "指了名", "指了名又没指名"])
@pytest.mark.parametrize("n", [1, 2, 3])
@pytest.mark.parametrize("said, change", [("那两条都推迟一个小时", LATER), ("那两条都取消", CUT)], ids=["推迟", "取消"])
def test_the_same_change_written_twice_is_done_once(lh, env, said, change, n, how):
    """模型把同一处改动写了几遍，指着名字的、没指名的混着写也一样：一条只改一次，备注里也只说一次。"""
    c, y = lh.client(), uid()
    made = {x: put(lh, env, x, 24 * i, None, uid())[0] for i, x in enumerate((JIA, YI), 1)}
    was = {x: head(env, i)["due_ms"] for x, i in made.items()}
    heard(lh, c, y, "我有哪些提醒", "有这几条：", JIA, YI)

    def model(prompt: str) -> dict:
        bare, named = points(**change)(prompt)["changes"], points(JIA, YI, **change)(prompt)["changes"]
        return {"changes": {"没指名": bare * n, "指了名": named * n, "指了名又没指名": named + bare * n}[how]}
    note = say(lh, c, y, said, change=model)
    now = {x: head(env, i) for x, i in made.items()}
    assert {x: (p["status"], p["due_ms"] - was[x]) for x, p in now.items()} == dict.fromkeys(made, ("active", 3_600_000) if change is LATER else ("cancelled", 0))
    assert note.count("改了：") == 2 and "刚响过" not in note


@pytest.mark.parametrize("answer, reply, more, does", [
    ("对", "YES", (), "全部"), ("是的", "YES", (0, 1), "全部"), ("对的，取消吧", "YES", (), "全部"), ("取消吧", "YES", (0, 1), "全部"), ("都取消", "YES", (0, 1), "全部"), ("都取消", "OTHER", (0, 1), "全部"),
    ("那两条都取消", "YES", (), "全部"), ("第二条", "YES", (1,), "第二条"), ("第二条", "YES", (0, 1), "第二条"), ("第二条", "YES", (), "第二条"), ("还雨伞那条", "YES", (0,), "第一条"),
    ("不是", "NO", (), ""), ("算了", "NO", (), ""), ("不是", "YES", (0, 1), "再问"), ("留一条吧", "YES", (), "再问"), ("留一条吧", "YES", (0, 1), "再问"), ("对，可是先别动", "YES", (), "再问"), ("那条", "YES", (), "再问"),
    ("今天星期几", "OTHER", (), "")])
def test_several_he_spoke_of_are_asked_about_together(lh, env, answer, reply, more, does):
    """「都取消」，先后两句话建的两条，别的对话里还有三条：程序知道他说的是哪几条，不知道的只是对不对，问的是「是这 2 条吗」。他说对就是这两条，说第几条就是那一条，说不是就都不动；
    别的对话里的三条，说什么都不动。照他的话定，模型多指了、没指都一样。"""
    c, y = lh.client(), uid()
    others = [put(lh, env, name, 24 * i, None, uid())[0] for i, name in enumerate((JIA, YI, BING), 1)]
    mine = []
    for name, at in (("还雨伞", "后天下午3点"), ("寄快递", "后天下午4点")):
        say(lh, c, y, f"{at}提醒我{name}", items((name, at)))
        mine.append(next(r["reminder_id"] for r in reminders(env) if r["text"] == name))
    was = {i: head(env, i) for i in (*others, *mine)}
    note = say(lh, c, y, "都取消", change=points("还雨伞", "寄快递", **CUT))
    assert which(env, note) == ["还雨伞", "寄快递"] and "你要取消的是这 2 条吗？都还没动。\n1. 还雨伞" in note and {i: head(env, i) for i in was} == was
    u = env.scalar("SELECT payload->'unclear' FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")
    assert [(x["needs"], x["ids"]) for x in u] == [(correct.THESE, mine)]          # 两处问的是同一句：记一处

    def model(prompt: str) -> dict:
        return {"reply": getattr(correct, reply), **(points(*(["还雨伞", "寄快递"][n] for n in more), **CUT)(prompt) if more else {"changes": []})}
    note = say(lh, c, y, answer, change=model)
    gone = {"全部": mine, "第二条": mine[1:], "第一条": mine[:1]}.get(does, [])
    assert {i for i in was if head(env, i)["status"] == "cancelled"} == {*gone} and all(head(env, i) == was[i] for i in was if i not in gone)
    assert which(env, note) == (["还雨伞", "寄快递"] if does == "再问" else []) and note.count("改了：") == len(gone)
    if does == "再问":                                                            # 还是同一问，他说对就是这两条
        say(lh, c, y, "对", change={"reply": correct.YES, "changes": []})
        assert {i for i in was if head(env, i)["status"] == "cancelled"} == {*mine}


def test_a_set_that_was_asked_about_and_passed_is_shown_again(lh, env):
    """问过是不是这几条，他说了别的事：再说「对」，先照样问一遍，说对才动。说了几条、列出来的不是那么多的：不是问是不是这几条，还是问哪一条，光一声「对」不动。"""
    c, y = lh.client(), uid()
    ids = [*two(lh, env, c, y)]
    assert "是这 2 条吗" in say(lh, c, y, "都取消", change=points("看牙", "开会", **CUT))
    heard(lh, c, y, "今天星期几", "星期六。")
    note = say(lh, c, y, "对", change={"reply": correct.YES, "changes": []})
    assert which(env, note) == ["看牙", "开会"] and "是这 2 条吗" in note and [head(env, i)["status"] for i in ids] == ["active"] * 2
    say(lh, c, y, "对", change={"reply": correct.YES, "changes": []})
    assert [head(env, i)["status"] for i in ids] == ["cancelled"] * 2
    three = [put(lh, env, name, 24 * i, None, uid())[0] for i, name in enumerate((JIA, YI, BING), 1)]
    y = uid()
    assert "你要取消的是哪一条" in say(lh, c, y, "那两条都取消", change=points(JIA, YI, **CUT))
    note = say(lh, c, y, "对", change=lambda p: {"reply": correct.YES, **points(JIA, YI, BING, **CUT)(p)})
    assert "你要取消的是哪一条" in note and [head(env, i)["status"] for i in three] == ["active"] * 3


NOTHING = "没有改动、取消任何一条提醒"


def test_the_answer_is_told_when_nothing_was_changed(lh, env):
    """他要改、上一轮还问着他，这一轮一条都没动也没问他：备注里照实说，回答的模型不能说已经取消了。没在改的、只定以后怎么办的、另要一条的：没有这一句。"""
    c, y = lh.client(), uid()
    ids = [*two(lh, env, c, y)]
    say(lh, c, y, "那条取消吧，明天天气怎么样？", change=points("看牙", "开会", **CUT))
    note = say(lh, c, y, "对，明天天气怎么样？", change={"reply": correct.OTHER, "changes": []})
    assert NOTHING in note and [head(env, i)["status"] for i in ids] == ["active"] * 2
    note = say(lh, c, uid(), "取消那个会员", change={"changes": []})                    # 定查什么说他在改，没认出来改哪一条
    assert NOTHING in note
    for text, change in (("明天天气怎么样？", None), ("开会一般要带什么？", None), ("后天的两条我都看到了", None)):
        note = say(lh, c, uid(), text, change=change)
        assert NOTHING not in note, text
    note = say(lh, c, uid(), "看牙那条取消", change=points("看牙", **CUT))
    assert "改了：" in note and NOTHING not in note
    note = say(lh, c, uid(), "以后没说几点的提醒都放在上午九点", change={"changes": []})
    assert NOTHING not in note


@pytest.mark.parametrize("said, change", [("那条取消吧", CUT), ("都取消", CUT), ("那条推迟一个小时", LATER)])
@pytest.mark.parametrize("aim", [(), ("取大提琴",)], ids=["没指名", "指着它"])
def test_a_follow_up_he_never_saw_is_not_what_he_means(lh, env, said, change, aim):
    """后台从上一句里听出来的跟进，没告诉过他：不算刚说到的，只有这一条也先问他。列给他看过、来问过他以后，说的就是它。"""
    c, y = lh.client(), uid()
    ask = lambda: say(lh, c, y, said, change=points(*aim, **change))          # noqa: E731
    say(lh, c, y, "下周事情多")
    rid = inferred(env, "取大提琴", datetime.now().astimezone() + timedelta(days=3), y)
    was = head(env, rid)
    note = ask()
    assert head(env, rid) == was and which(env, note) == ["取大提琴"] and "你要" in note and "是这一条吗" in note
    clear(lh, env)
    y = uid()
    say(lh, c, y, "下周事情多")
    mine = inferred(env, "取大提琴", datetime.now().astimezone() + timedelta(days=3), y)
    heard(lh, c, y, "我后天以后有什么事", "有一条。", "取大提琴")
    note = ask()
    p = head(env, mine)
    if said == "都取消":                                                         # 看见的只有一条，说的是「都」：还是先问
        assert which(env, note) == ["取大提琴"] and p["status"] == "active"
    else:
        assert which(env, note) == [] and (p["status"] == "cancelled" if change is CUT else p["due_ms"] > ledger.now_ms() + 3 * DAY)


@pytest.mark.parametrize("later", [False, True], ids=["第一句以前", "第一句以后"])
def test_what_a_memo_message_showed_him_is_what_he_means(lh, env, later):
    """「秘书」对话里说备忘记下了什么的那条消息，列着的提醒就是给他看过的：在他说第一句以前、以后都算。接着他建了一条，「那两条」就是这两条，各推一次；别的对话里的不动。"""
    c = lh.client()
    far = put(lh, env, BING, 24, None, uid())[0]

    def memo() -> None:
        lh.local.answers[MEMO] = {"reminders": [{**x, "type": 2} for x in items(("去看牙", "后天下午三点"))["reminders"]]}
        ext_id, _ = upload(lh, c, ["后天下午三点去看牙"], datetime.now(when.zone("Europe/London")) - timedelta(minutes=5))
        transcribe_all(lh)
        screened(lh, ext_id)
    if not later:
        memo()
    say(lh, c, INBOX, "后天下午4点提醒我开会", items(("开会", "后天下午4点")))
    if later:
        memo()
    was = {r["text"]: head(env, r["reminder_id"]) for r in reminders(env)}
    (m,) = proactive(env, "memo")
    assert m["displayed"] == [was["去看牙"]["reminder_id"]] and was["去看牙"]["origin"] == "heard"
    note = say(lh, c, INBOX, "那两条都推迟一个小时", change=points("去看牙", "开会", **LATER))
    now = {x: head(env, p["reminder_id"]) for x, p in was.items()}
    assert {x: now[x]["due_ms"] - p["due_ms"] for x, p in was.items()} == {"去看牙": 3_600_000, "开会": 3_600_000, BING: 0} and note.count("改了：") == 2 and which(env, note) == []
    assert head(env, far) == was[BING]


@pytest.mark.parametrize("said", ["都取消", "剩下的都取消", "那条取消吧"])
def test_a_follow_up_he_never_saw_beside_one_he_asked_for(lh, env, said):
    """同一句话里他要了一条提醒，后台又听出来一条跟进：没列给他看过的那一条，不跟着一起动。"""
    c, y = lh.client(), uid()
    mine = put(lh, env, "买鸡蛋", 24, None, y)[0]
    turn = env.scalar("SELECT max((payload->>'turn')::int) FROM records WHERE kind = 'chat.message' AND payload->>'conversation_id' = %s", (y,))
    other = inferred(env, "取大提琴", datetime.now().astimezone() + timedelta(days=3), y, turn)
    note = say(lh, c, y, said, change=points("买鸡蛋", "取大提琴", **CUT))
    assert head(env, other)["status"] == "active" and (which(env, note) or head(env, mine)["status"] == "cancelled")


def test_the_one_that_was_listed_is_what_he_means(lh, env):
    """程序列给他看的只有一条：说的就是它，这个对话里建的、别的对话里建的一样。回答里只是写到它的不算，写着它的时刻也不算，云端答的也一样：问他。"""
    c, x, y = lh.client(), uid(), uid()
    tooth, meet = two(lh, env, c, y)
    heard(lh, c, y, "看牙要注意什么", "看牙以前别吃太饱。")
    note = say(lh, c, y, "取消吧", change=points("看牙", **CUT))
    assert (head(env, tooth)["status"], head(env, meet)["status"]) == ("active", "active") and {*which(env, note)} == {"看牙", "开会"}
    heard(lh, c, y, "我后天三点有什么事", "有一条。", "看牙")
    say(lh, c, y, "取消吧", change=points("看牙", **CUT))
    assert (head(env, tooth)["status"], head(env, meet)["status"]) == ("cancelled", "active")
    rid, due = put(lh, env, "体检", 24, None, x)
    env.project()
    lh.local.keywords, lh.local.correct = ["体检"], False                       # 云端答的：给它看过的资料里有这一条，回答里也写着
    lh.cloud.answers.append([f"体检定在{when.day_time(due, datetime.now())}。"])
    assert follow(c.send(y, uid(), "体检是什么时候"))["end"]["type"] == "done"
    lh.local.keywords = []
    note = say(lh, c, y, "取消吧", change=points("体检", **CUT))
    assert head(env, rid)["status"] == head(env, meet)["status"] == "active" and which(env, note) == ["体检", "开会"]
    say(lh, c, y, "第一条", change={"reply": correct.YES, **points("体检", **CUT)(lh.local.asked(CORRECT)[-1])})
    assert head(env, rid)["status"] == "cancelled" and head(env, meet)["status"] == "active"


def test_the_program_writes_the_list_and_keeps_which_ones(lh, env):
    """他问有哪些提醒：模型只给清单里的编号，那几行由程序照记录写，写了哪几条、什么次序记在那一轮里；没有的编号丢掉，重复的写一次。他说「第二条取消」，就是第二行那条。"""
    c, y = lh.client(), uid()
    made = {name: put(lh, env, name, 24 * i, each, uid())[0] for i, (name, each) in enumerate(((JIA, None), (YI, None), (BING, "每天"), (DING, None)), 1)}
    rung(lh, env, made[DING])
    answers = lh.local.answers
    heard(lh, c, y, "你好", "你好。")
    lines = heard(lh, c, y, "我有哪些提醒", "有这几条。", BING, YI, DING).split("\n")
    p = {k: head(env, i) for k, i in made.items()}
    at = {k: when.day_time(local(x["due_ms"]), datetime.now()) for k, x in p.items()}
    assert lines == [f"1. {BING}：每天，下一次 {at[BING]}".replace("每天", p[BING]["repeat"]["text"]), f"2. {YI}：{at[YI]}", f"3. {DING}：{when.day_time(local(p[DING]['fired_ms']), datetime.now())} 提醒过"]
    shown = lambda: env.scalar("SELECT payload->'displayed' FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1")          # noqa: E731
    assert shown() == [made[x] for x in (BING, YI, DING)]
    say(lh, c, y, "第二条取消", change=points(JIA, **CUT))                          # 模型不知道第二条是哪条，指了别的
    assert [k for k, i in made.items() if head(env, i)["status"] == "cancelled"] == [YI]
    heard(lh, c, y, "我有哪些提醒", "有这几条。", BING, JIA, DING)
    note = say(lh, c, y, "第五条取消", change=points(JIA, **CUT))                    # 没有第五条
    assert head(env, made[JIA])["status"] == "active" and "改了：" not in note
    heard(lh, c, y, "我有哪些提醒", "有这几条。", BING, JIA, DING)
    was = head(env, made[JIA])["due_ms"]
    say(lh, c, y, "第二条推迟一个小时", change=points(BING, **LATER))
    assert head(env, made[JIA])["due_ms"] == was + 3_600_000 and head(env, made[BING])["due_ms"] == p[BING]["due_ms"]
    lh.local.remind = lh.local.correct = False
    answers[LOCAL_ANSWER] = {"points": [], "open": [], "list": [0, 99, 2, 2, -1], "answer": "一条。"}
    cloud, lh.app.cloud = lh.app.cloud, None
    text = follow(c.send(y, uid(), "还有呢"))["end"]["message"]["text"]
    lh.app.cloud = cloud
    assert len(shown()) == 1 and text.count("\n") == 2 and text.startswith("一条。\n\n1. ")


def test_two_with_the_same_name_and_time_are_two(lh, env):
    """同名、同一个时刻的两条：程序列的是哪一条，记着编号，「那条取消吧」就是那一条；模型指的是另一条，问他，都不动。两条都没列过，也问。"""
    c, y = lh.client(), uid()
    a, _ = put(lh, env, JIA, 24, None, y)
    b, _ = put(lh, env, JIA, 24, None, uid())
    later, _ = put(lh, env, JIA, 48, None, uid())
    heard(lh, c, y, "你好", "你好。")
    heard(lh, c, y, "你好", "你好。")
    note = say(lh, c, y, "那条取消吧", change=changes({"target": "r1", **CUT}))
    assert {head(env, x)["status"] for x in (a, b, later)} == {"active"} and which(env, note) == [JIA] * 3
    at = when.day_time(local(head(env, later)["due_ms"]), datetime.now())
    heard(lh, c, y, "后面那条呢", "有一条。", at)
    note = say(lh, c, y, "那条取消吧", change=changes({"target": "r1", **CUT}))                     # 列的是后天那条，模型指了别的
    assert {head(env, x)["status"] for x in (a, b, later)} == {"active"} and which(env, note) == [JIA]
    say(lh, c, y, "对", change={"reply": correct.YES, "changes": []})
    assert [head(env, x)["status"] for x in (a, b, later)] == ["active", "active", "cancelled"]


def test_the_rest_are_those_that_were_listed_and_he_left_alone(lh, env):
    """列了三条，他取消了一条，接着「剩下的都删了」：就是另外两条，在哪个对话里建的都一样。模型多指了没列出来的、少指了一条，都不动，问他；没列过、列过还一条都没动的，也问。"""
    c, x, y = lh.client(), uid(), uid()
    for i, name in enumerate(["看牙", "交表", "取快递", "买鸡蛋"], 2):
        say(lh, c, x, f"后天下午{i}点提醒我{name}", items((name, f"后天下午{i}点")))
    ids = {r["text"]: r["reminder_id"] for r in reminders(env)}

    def live() -> set[str]:
        return {k for k, v in ids.items() if head(env, v)["status"] == "active"}
    say(lh, c, y, "剩下的都删了", change=points(*ids, **CUT))
    assert len(live()) == 4
    heard(lh, c, w := uid(), "我这几天有什么提醒", "有三条。", "看牙", "交表", "取快递")
    note = say(lh, c, w, "剩下的都删了", change=points("看牙", "交表", "取快递", **CUT))                 # 列过，一条都还没动：没有什么是剩下的
    assert len(live()) == 4 and which(env, note) == ["看牙", "交表", "取快递"]
    for wrong in (["交表"], ["交表", "取快递", "买鸡蛋"], ["买鸡蛋"]):
        z = uid()
        heard(lh, c, z, "我这几天有什么提醒", "有三条。", "看牙", "交表", "取快递")
        if "看牙" in live():
            say(lh, c, z, "看牙取消", change=points("看牙", **CUT))
        note = say(lh, c, z, "剩下的都删了", change=points(*wrong, **CUT))
        assert len(live()) == 3 and {*which(env, note)} >= {"交表", "取快递"}
    heard(lh, c, y, "我这几天有什么提醒", "看牙取消过了，还有三条。", "看牙", "交表", "取快递")
    say(lh, c, y, "剩下的都删了", change=points("交表", "取快递", **CUT))
    assert live() == {"买鸡蛋"}


def test_the_rest_made_here_beside_one_that_was_only_mentioned(lh, env):
    """这个对话里建了三条，取消了一条，接着「剩下的都删了」：一句话里一起建的，就是另外两条，照删，那一轮的回答顺口说没说到别的都一样，顺口说到的那条不动；
    一句一句建的，没有哪一轮说到过两条：问，记录里说到过的列出来，顺口说到的那条不在里面，他答了才删。"""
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
        if not once:
            assert left == sorted(["交表", "取快递", "给绿萝浇水"]) and {*which(env, note)} == {"交表", "取快递"}
            say(lh, c, conv, "对，都删了", change=cut)
            left = sorted(r["text"] for r in reminders(env) if r["status"] == "active")
        assert left == ["给绿萝浇水"]


FILM = items(("买电影票", "明天下午三点"))
HALF = {"when": "下午五点半"}
ASKING = "那一轮听出来他要改，没动，问了他"             # 提示词里写着上一轮问了他什么的那一段


def due(p: dict, h: int, m: int) -> int:
    """它原来那天的几点几分。"""
    return ledger.ms(datetime.combine(local(p["due_ms"]).date(), dtime(h, m), when.zone("Europe/London")))


@pytest.mark.parametrize("first, change, answer, reply, names, more, does", [
    ("那条取消吧", CUT, "交表那条", "YES", [YI], {}, [YI]), ("那条取消吧", CUT, "交表", "YES", [YI], {}, [YI]), ("那条取消吧", CUT, "第二条", "YES", [YI], {}, [YI]),
    ("那条取消吧", CUT, "交表和取快递", "YES", [YI, BING], {}, [YI, BING]), ("那条取消吧", CUT, "第一条和第三条", "YES", [JIA, BING], {}, [JIA, BING]), ("那条取消吧", CUT, "都取消", "YES", [JIA, YI, BING, DING], {}, [JIA, YI, BING, DING]),
    ("那条取消吧", CUT, "不是绿萝，是交表那条", "YES", [YI], {}, [YI]), ("那条取消吧", CUT, "对", "YES", [JIA], {}, "问"), ("那条取消吧", CUT, "对", "YES", [], {}, "问"),
    ("那条取消吧", CUT, "第二条", "YES", [JIA], {}, "第二条"), ("那条取消吧", CUT, "第二条", "YES", [], {}, "第二条"), ("那条取消吧", CUT, "交表那条", "YES", [BING], {}, "问"), ("那条取消吧", CUT, "那条", "YES", [YI], {}, "问"), ("那条取消吧", CUT, "刚才那条取消", "YES", [YI], {}, "问"), ("那条取消吧", CUT, "最早的那条", "YES", [JIA], {}, "问"),
    ("那条取消吧", CUT, "交表是不是该取消", "YES", [YI], {}, "没动"), ("那条取消吧", CUT, "交表那条先别取消", "YES", [YI], {}, "没动"), ("那条取消吧", CUT, "要是下雨就交表那条", "YES", [YI], {}, "没动"),
    ("那条取消吧", CUT, "都不是", "NO", [], {}, []), ("那条取消吧", CUT, "算了，不取消了", "NO", [], {}, []), ("那条取消吧", CUT, "明天下午三点提醒我买电影票", "OTHER", [], {}, "建"),
    ("那条取消吧", CUT, "绿萝叶子发黄是怎么回事", "OTHER", [], {}, []), ("那条取消吧", CUT, "绿萝叶子发黄是怎么回事", "OTHER", [JIA], {}, "没动"),
    ("那条改到下午五点半", HALF, "交表那条", "YES", [YI], {}, [YI]), ("那条改到下午五点半", HALF, "交表，改到下午六点吧", "YES", [YI], {"when": "下午六点"}, [YI]),
    ("那条改到下午五点半", HALF, "交表那条", "YES", [YI], {"when": "下午六点"}, "没动"),
    ("交表那条提醒改个时间", {}, "推迟一个小时", "YES", [YI], {"when": "推迟一个小时"}, [YI]), ("交表那条提醒改个时间", {}, "下午六点", "YES", [], {"when": "下午六点"}, [YI]),
    ("交表那条提醒改个时间", {}, "今天超市开到几点", "OTHER", [], {}, []), ("交表那条提醒改个时间", {}, "算了", "NO", [], {}, [])])
def test_a_short_answer_settles_the_question_he_was_asked(lh, env, first, change, answer, reply, names, more, does):
    """程序问了他是哪一条、改到什么时候，他答一句短的：和上一轮说过的合起来就够，不用整件事再说一遍。凭得上的照办；说不准的再问一次；
    说不改了、说的是别的事、口气不是干脆的：一条都不动。第几条照他看见的次序数，模型数错了、没数也一样；别的指错了、改的时候写了他没说的：不动。每一格都看全部几条提醒最后的样子。"""
    c, y = lh.client(), uid()
    made = {name: put(lh, env, name, 24 * i, None, uid() if i % 2 else y)[0] for i, name in enumerate((JIA, YI, BING, DING), 1)}
    heard(lh, c, y, "你好", "你好。")
    heard(lh, c, y, "你好", "你好。")
    note = say(lh, c, y, first, change=points(YI, **{"action": "retime", **change}) if "交表" in first else points(JIA, **change))
    assert "还没动" in note or "没动" in note
    order = which(env, note)                                                     # 照程序问他的次序，不照这里写的次序
    assert "交表" in first or {*order} == {*made}
    if does == "第二条":                                                          # 模型指错了、没指
        names, does = [x for x in order if names and x != order[1]][:1], [order[1]]
    elif answer in ("第二条", "第一条和第三条"):
        names = does = [order[int(x) - 1] for x in answer.translate(str.maketrans("一二三", "123")) if x.isdigit()]
    was = {k: head(env, i) for k, i in made.items()}
    act = {"action": change.get("action", "retime"), **more}

    def model(prompt: str) -> dict:
        assert ASKING in prompt and first in prompt                      # 问了他什么、他上一轮说的，都给它看
        return {"reply": getattr(correct, reply), **(points(*names, **act)(prompt) if names else changes({"target": None, **act}) if reply == "YES" else {"changes": []})}
    note = say(lh, c, y, answer, FILM if does == "建" else None, change=model)
    now, film = {k: head(env, i) for k, i in made.items()}, [r for r in reminders(env) if r["text"] == "买电影票"]
    moved = [k for k in made if (now[k]["status"], now[k]["due_ms"]) != (was[k]["status"], was[k]["due_ms"])]
    assert sorted(moved) == sorted(does if isinstance(does, list) else []) and bool(film) is (does == "建") and ("改了：" in note) is bool(moved)
    for k in moved:
        want = ("cancelled", was[k]["due_ms"]) if act["action"] == "cancel" else ("active", {"推迟一个小时": was[k]["due_ms"] + 3_600_000}.get(more.get("when")) or due(was[k], *((18, 0) if more else (17, 30))))
        assert (now[k]["status"], now[k]["due_ms"]) == want
    assert bool(which(env, note)) is (does == "问")
    if does == "问":                                                              # 再问的那一次，也是等他答的：他说清了就办
        say(lh, c, y, "取快递那条", change=lambda p: {"reply": correct.YES, **points(BING, **act)(p)})
        assert [k for k, i in made.items() if head(env, i)["status"] == "cancelled"] == [BING]


@pytest.mark.parametrize("change", [CUT, LATER], ids=["取消", "改时间"])
@pytest.mark.parametrize("said, aim", [("早的那条", 0), ("早的那条", 1), ("在医院的那个", 1)])
def test_a_choice_only_the_model_can_tell_is_shown_first(lh, env, said, aim, change):
    """问他是哪一条，他说的是名字、第几条、日子钟点以外的：程序核不了模型指得对不对，不动，先把那几行写给他看，模型指的在里面。只写了一条的，他说对就动它；写了两条的，说第几条。"""
    c, y = lh.client(), uid()
    ids = [put(lh, env, "看牙", h, None, uid())[0] for h in (72, 240)]
    was = [head(env, i) for i in ids]
    assert which(env, say(lh, c, y, "看牙那条提醒取消" if change is CUT else "看牙那条提醒推迟一个小时", change=changes({"target": None, **change}))) == ["看牙", "看牙"]
    key = lambda p: next(k for k, line in re.findall("^(r[0-9]+)：(提醒.+)$", p, re.M) if local(was[aim]["due_ms"]).strftime("%-d 日") in line)          # noqa: E731
    note = say(lh, c, y, said, change=lambda p: {"reply": correct.YES, **changes({"target": key(p), **CUT})} if change is CUT else {"reply": correct.YES, **changes({"target": key(p), **LATER})})
    lines = which(env, note) and env.scalar("SELECT payload->'unclear'->0->'ids' FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1")
    assert [head(env, i) for i in ids] == was and ids[aim] in lines and {*lines} <= {*ids}
    say(lh, c, y, "对" if len(lines) == 1 else f"第{'一二'[lines.index(ids[aim])]}条", change={"reply": correct.YES, "changes": []})
    now = [head(env, i) for i in ids]
    assert now[1 - aim] == was[1 - aim] and (now[aim]["status"] == "cancelled" if change is CUT else now[aim]["due_ms"] == was[aim]["due_ms"] + 3_600_000)


def test_an_answer_is_worked_out_like_any_other_change(lh, env):
    """答的是哪一条，改法和平常一样算：「前一天」是那一条原来那天的前一天；一句话说的一个提醒，拆成了几条的，说的是它就是那几条。"""
    c, y = lh.client(), uid()
    (one, a), (two, b) = (put(lh, env, "看牙", h, None, uid()) for h in (72, 120))
    assert which(env, say(lh, c, y, "看牙那条改成前一天", change=changes({"target": None, "when": "前一天"}))) == ["看牙", "看牙"]
    say(lh, c, y, "第二条", change={"reply": correct.YES, "changes": []})
    assert head(env, one)["due_ms"] == ledger.ms(a) and head(env, two)["due_ms"] == ledger.ms(b - timedelta(days=1))
    for split in (False, True):
        y, z = uid(), uid()
        play = [put(lh, env, "练琴", 24, each, z)[0] for each in ("每周三", "每周六")]
        if split:                                                                 # 他说的是「每周三和周六提醒我练琴」
            with env.pool.connection() as conn:
                ps = [ledger.head(conn, "chat.reminder", i)["payload"] for i in play]
                ledger.append(conn, env.ctx.blobs, server.SERVER, [ledger.record("chat.reminder", p["reminder_id"], {**p, "how": {**p["how"], "said": ["每周三和周六", "x", None]}}, ledger.now_ms()) for p in ps], 1 << 20)
            lh.app.catch_up()
        assert sorted(which(env, say(lh, c, y, "那条取消吧", change=changes({"target": None, "action": "cancel"})))) == ["看牙", "看牙", "练琴", "练琴"]
        note = say(lh, c, y, "练琴那条", change=lambda p: {"reply": correct.YES, **changes({"target": points("练琴", **CUT)(p)["changes"][0]["target"], "action": "cancel"})})
        assert [head(env, i)["status"] for i in play] == ["cancelled" if split else "active"] * 2 and which(env, note) == ([] if split else ["练琴", "练琴"])
        assert head(env, one)["status"] == head(env, two)["status"] == "active"
        if not split:
            say(lh, c, y, "都取消", change={"reply": correct.YES, "changes": []})
            assert {head(env, i)["status"] for i in play} == {"cancelled"}


def test_a_question_passed_by_another_subject_no_longer_acts_by_itself(lh, env):
    """问过以后他说了别的：那一问还开着，不用整件事再说一遍，可是不再自己起作用：他说「交表那条」，先问一句是不是这一条，他说对才动。中间那句话不多问模型。
    他不改了、又问了新的、问的那几条都不在等了：就没有了。这一句自己就说全了的，不用问。"""
    c = lh.client()

    def start() -> tuple[str, dict]:
        clear(lh, env)
        y = uid()
        made = {name: put(lh, env, name, 24 * i, None, uid())[0] for i, name in enumerate((JIA, YI, BING), 1)}
        assert which(env, say(lh, c, y, "那条取消吧", change=points(JIA, **CUT))) == [JIA, YI, BING]
        seen = len(lh.local.asked(CORRECT))
        heard(lh, c, y, "今天星期几", "星期六。")                                    # 刚问过：看一眼是不是在答
        assert len(lh.local.asked(CORRECT)) == seen + 1
        heard(lh, c, y, "天气怎么样", "晴。")                                        # 隔了一句：不看
        assert len(lh.local.asked(CORRECT)) == seen + 1
        return y, made
    states = lambda made: [k for k, i in made.items() if head(env, i)["status"] == "cancelled"]          # noqa: E731
    yes = lambda *names: lambda p: {"reply": correct.YES, **points(*names, **CUT)(p)}          # noqa: E731
    for said, names in (("交表那条", [YI]), ("第二条", [YI]), ("第二条", [BING])):
        y, made = start()
        note = say(lh, c, y, said, change=yes(*names))
        assert states(made) == [] and which(env, note) == [YI] and "你要取消的是这一条吗" in note
        assert ASKING in lh.local.asked(CORRECT)[-1] and "那条取消吧" in lh.local.asked(CORRECT)[-1]
        say(lh, c, y, "对", change={"reply": correct.YES, "changes": []})
        assert states(made) == [YI]
    y, made = start()                                                             # 说全了：直接办
    note = say(lh, c, y, "交表那条取消", change=yes(YI))
    assert states(made) == [YI] and which(env, note) == []
    y, made = start()                                                             # 不改了：放下，再说「交表那条」不是在答
    say(lh, c, y, "刚才说的取消算了", change={"reply": correct.NO, "changes": []})
    say(lh, c, y, "交表那条", change=points(YI, **CUT))
    assert states(made) == [] and ASKING not in lh.local.asked(CORRECT)[-1]
    y, made = start()                                                             # 问的几条都不在等了
    clear(lh, env)
    put(lh, env, DING, 24, None, uid())
    say(lh, c, y, "交表那条", change={"changes": []})
    assert ASKING not in lh.local.asked(CORRECT)[-1]


def test_a_question_he_never_saw_is_not_open(lh, env, cloud_down):  # noqa: F811
    """问他的那一轮没答完，他没看见：不算问过，「第一条」不动任何一条。"""
    c, y = lh.client(), uid()
    made = [put(lh, env, name, 24 * i, None, uid())[0] for i, name in enumerate((JIA, YI, BING), 1)]
    cloud_down(True)
    lh.local.correct, lh.local.answers[CORRECT] = True, points(JIA, **CUT)
    assert follow(c.send(y, uid(), "那条取消吧，还有周末天气怎么样？"))["end"]["type"] != "done"
    cloud_down(False)
    say(lh, c, y, "第一条", change=points(JIA, **CUT))
    assert ASKING not in lh.local.asked(CORRECT)[-1] and {head(env, i)["status"] for i in made} == {"active"}


def test_an_answer_sent_twice_counts_once(lh, env, cloud_down):  # noqa: F811
    """答了一句，那一轮没答完，他又发了一遍：推迟一个小时只推一次。"""
    c, y = lh.client(), uid()
    rid, _ = put(lh, env, YI, 48, None, uid())
    was = head(env, rid)["due_ms"]
    say(lh, c, y, "交表那条提醒改个时间", change=points(YI, action="retime"))
    cloud_down(True)
    lh.local.correct, lh.local.answers[CORRECT] = True, lambda p: {"reply": correct.YES, **points(YI, **LATER)(p)}
    assert follow(c.send(y, uid(), "推迟一个小时"))["end"]["type"] != "done"
    cloud_down(False)
    assert head(env, rid)["due_ms"] == was + 3_600_000
    say(lh, c, y, "推迟一个小时", change=lambda p: {"reply": correct.YES, **points(YI, **LATER)(p)} if ASKING in p else points(YI, **LATER)(p))
    assert head(env, rid)["due_ms"] == was + 3_600_000


def test_only_the_question_and_no_model_is_asked_to_say_it(lh, env):
    """他这句话只说了要取消、没说是哪一条：问他的话全由程序写，一个字不经回答的模型，云端也不问。还说了别的：那一样照常办，问他的写在末尾。"""
    c, y = lh.client(), uid()
    for i, name in enumerate((JIA, YI), 1):
        put(lh, env, name, 24 * i, None, uid())
    calls, written = lh.cloud.calls, len(lh.local.asked(LOCAL_ANSWER))
    note = say(lh, c, y, "那条取消吧", change=points(JIA, **CUT))
    assert (lh.cloud.calls, len(lh.local.asked(LOCAL_ANSWER))) == (calls, written) and note.strip().startswith("你要取消的是哪一条？都还没动，说第几条就行。\n1. ") and which(env, note) == [JIA, YI]
    note = say(lh, c, uid(), "那条取消吧，明天下午三点提醒我买电影票", FILM, points(JIA, **CUT))
    assert lh.cloud.calls == calls + 1 and [r["status"] for r in reminders(env)] == ["active"] * 3 and which(env, note) and "买电影票" in outgoing_user(lh)
    assert "你要取消的是哪一条" not in outgoing_user(lh)                             # 备注里只说程序自己会问，不叫它再问一遍


def test_without_an_open_question_the_prompt_is_as_it_was(lh, env):
    """上一轮没问他什么的，认改动的提示词一个字不多：量过的那一版还算数。"""
    c, y = lh.client(), uid()
    put(lh, env, YI, 48, None, uid())
    say(lh, c, y, "交表那条取消", change=points(YI, **CUT))
    now, shown = datetime(2026, 12, 26, 10, tzinfo=when.zone("Europe/London")), {"r1": {"kind": "chat.reminder", "show": "提醒「交表」"}}
    p = correct.prompt(now, "交表那条取消", shown)
    assert p == correct.PROMPT.replace("{last}", "").format(now=correct.day_time(now), text="交表那条取消", targets="r1：提醒「交表」") and "上一轮" not in lh.local.asked(CORRECT)[-1]
    assert env.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.correct' ORDER BY seq DESC LIMIT 1") == correct.PROMPT_VERSION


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
