"""秘书网关查资料、本机答（gateway.py 的 search、gather、open、here，when.py 里认他问的是哪段时间）。
假的本地模型见 test_gateway.py；例子都是编的。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from conftest import frame, ms
from psycopg.types.json import Jsonb
from test_gateway import fakes, said, utc, versions

from local_helper import gateway
from local_helper.gateway import Gateway
from local_helper.secretary import MESSAGE, SERVER, ledger, when

LONDON = ZoneInfo("Europe/London")


def asked(env, local, at: str, question: str, plan: dict, conv: str = "c", turn: int = 1, tz: str | None = None) -> tuple[str, dict]:
    """没配云端问一句：（本机答的那一次给模型的全文，这一轮的留底）。"""
    local.plan = {"keywords": [], "from": None, "to": None, **plan}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc(at))
    list(gw.ask(conv, turn, question, **({"tz": tz} if tz else {})))
    return next(x for x in reversed(local.others) if "这一轮只在他自己的电脑上答" in x), versions(env, f"{conv}/{turn}")[-1]


def event(i: str, a: str, b: str | None, title: str, **p) -> dict:
    """手机日历上的一条。"""
    return {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": i, "t_event_ms": ms(a), **({"t_event_end_ms": ms(b)} if b else {}),
            "payload": {"title": title, **p}}


def told(env, *texts: str, at: str = "2026-12-01T10:00:00") -> None:
    """他对秘书说过的话，一句一个对话。"""
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(MESSAGE, f"m-{at}-{i}", {"conversation_id": f"c-{i}", "message_id": f"m-{at}-{i}", "text": t, "turn": 1,
                                                                                         "tz": "Europe/London"}, ms(at) + i) for i, t in enumerate(texts)], 1 << 20)


def summed(conn, level: str, a: str, b: str, text: str, blocks: list[dict] | None = None, offset_min: int = 0) -> None:
    """写好了的一条总结。"""
    conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks, entities, done, open, model, prompt, took_ms)"
                 " VALUES ('mac:screen', %s, %s::timestamptz, %s::timestamptz, (%s::timestamptz AT TIME ZONE 'UTC' + make_interval(mins => %s))::date, %s, 1, 'x', %s, %s, '{}', '{}', '{}', 'm', 'p', 1)",
                 (level, a, b, a, offset_min, offset_min, text, Jsonb(blocks or [])))


# ───────────── 他问的是哪段时间 ─────────────

@pytest.mark.parametrize("q", [
    "2 号楼的快递柜密码是多少", "2 号线几点停运", "2 号会议室在哪", "三点的会改到几点了", "周一的例会每次几点开", "周一例会改到几点了", "5 号的机票是哪天买的",
    "3 月 5 号的机票是哪天买的", "8 点半的闹钟是干什么的", "8 点闹钟响了没有",                        # 说的是一样东西
    "去年这个时候我在做什么", "国庆假期我去哪了", "春节期间我在哪", "前两天我在干嘛", "8 点以后我做了什么", "每周一我几点到公司"])      # 只认出半截；说不准
def test_a_thing_named_after_a_time_is_not_the_time_he_asks(q):
    assert when.asked_span(q, datetime(2026, 12, 23, 15, 0, tzinfo=LONDON), True) is None


@pytest.mark.parametrize("q", ["2 号我有什么事", "5 号交房租了吗", "周一我在干嘛", "周一刘叔说了什么", "昨天晚上的时候我在干嘛", "2 号下午我在干嘛"])
def test_the_time_he_asks_is_still_worked_out(q):
    assert when.asked_span(q, datetime(2026, 12, 23, 15, 0, tzinfo=LONDON), True)


@pytest.mark.parametrize("q, past, span", [      # 现在是 12-23（星期三）14:20
    ("昨天三点我在干嘛", True, "12-22 03:00 12-22 16:00 12-22 04:00 12-22 15:00"), ("昨天 8:30 我在看什么", True, "12-22 08:30 12-22 20:31 12-22 08:31 12-22 20:30"),
    ("昨天三点到五点我在干嘛", True, "12-22 03:00 12-22 17:00 12-22 05:00 12-22 15:00"),
    *((q, past, "12-23 03:00 12-23 16:00 12-23 04:00 12-23 15:00") for q in ("三点我在干嘛", "三点我有什么事") for past in (True, False)),      # 没说哪天：今天的两个
    ("1 点我有什么事", False, "12-24 01:00 12-24 14:00 12-24 02:00 12-24 13:00"),                      # 都过了，问的是以后的：明天的
    *((q, True, f"{a} {b} None") for q, a, b in (("昨天下午三点我在干嘛", "12-22 15:00", "12-22 16:00"), ("昨天 15:00 我在干嘛", "12-22 15:00", "12-22 15:01"),
                                                  ("昨天 08:30 我在干嘛", "12-22 08:30", "12-22 08:31"), ("昨天 10 点到 14 点我在干嘛", "12-22 10:00", "12-22 14:00")))])
def test_an_hour_without_morning_or_afternoon_is_both(q, past, span):
    a, b, _, gap = when.asked_span(q, datetime(2026, 12, 23, 14, 20, tzinfo=LONDON), past)
    assert f"{a:%m-%d %H:%M} {b:%m-%d %H:%M} " + (f"{gap[0]:%m-%d %H:%M} {gap[1]:%m-%d %H:%M}" if gap else "None") == span


def test_after_midnight_the_last_ten_o_clock_is_yesterdays():
    a, b, *_ = when.asked_span("十点我在看什么", datetime(2026, 12, 23, 0, 30, tzinfo=LONDON), True)
    assert (f"{a:%m-%d %H:%M}", f"{b:%m-%d %H:%M}") == ("12-22 10:00", "12-22 23:00")


def test_both_halves_of_the_day_are_searched_and_nothing_between(env, tmp_path):
    env.w.upload([frame(f"2026-12-22T{h}:10:00", "Safari", f"第 {h} 页", f"{h} 点看的页面") for h in ("03", "09", "15", "20")])
    env.project()
    local, _ = fakes(env, tmp_path)
    prompt, v = asked(env, local, "2026-12-23T14:20:00", "昨天三点我在干嘛？", {"from": "2026-12-22T03:00", "to": "2026-12-22T04:00"})
    assert "第 03 页" in prompt and "第 15 页" in prompt and "第 09 页" not in prompt and "第 20 页" not in prompt
    assert "「昨天三点」是 12 月 22 日（星期二）03:00 到 12 月 22 日（星期二）04:00，或者 12 月 22 日（星期二）15:00 到 12 月 22 日（星期二）16:00" in prompt
    assert v["plan"]["gap"] == ["2026-12-22T04:00:00+00:00", "2026-12-22T15:00:00+00:00"]


def test_no_time_from_the_model_stays_no_time(env, tmp_path):
    """模型说他没说时间：程序不从话里替它填。"""
    env.w.upload([frame("2026-12-02T10:00:00", "微信", "物业", "快递柜今天停用检修")])
    env.project()
    local, _ = fakes(env, tmp_path)
    prompt, v = asked(env, local, "2026-12-23T14:00:00", "12 月 2 号我在干嘛", {"keywords": ["快递柜"]})
    assert (v["plan"]["from"], v["plan"]["to"]) == (None, None) and "said" not in v["plan"] and "程序算出来" not in prompt


@pytest.mark.parametrize("now, q, a, b", [
    ("2026-12-23T14:00:00", "7 月 14 号我在干嘛", "2026-07-14T00:00:00+01:00", "2026-07-15T00:00:00+01:00"),       # 冬天问夏天
    ("2026-07-14T14:00:00", "3 月 5 号我在干嘛", "2026-03-05T00:00:00+00:00", "2026-03-06T00:00:00+00:00"),        # 夏天问冬天
    ("2026-10-26T14:00:00", "昨天我在干嘛", "2026-10-25T00:00:00+01:00", "2026-10-26T00:00:00+00:00"),            # 改钟那天是 25 小时
    ("2026-03-30T14:00:00", "昨天我在干嘛", "2026-03-29T00:00:00+00:00", "2026-03-30T00:00:00+01:00")])           # 23 小时
def test_a_day_is_that_day_on_the_clock_of_that_day(env, tmp_path, now, q, a, b):
    """程序从话里认的、照模型写的，都按那一天的时差换算。"""
    a, b = datetime.fromisoformat(a), datetime.fromisoformat(b)
    local, _ = fakes(env, tmp_path)
    for i, text in enumerate((q, "那天呢"), 1):          # 第二句话里认不出时间：照模型写的
        _, v = asked(env, local, now, text, {"from": f"{a:%Y-%m-%dT%H:%M}", "to": f"{b:%Y-%m-%dT%H:%M}"}, turn=i)
        assert (datetime.fromisoformat(v["plan"]["from"]), datetime.fromisoformat(v["plan"]["to"])) == (a, b)
        assert ("said" in v["plan"]) == (i == 1)


def test_that_day_in_the_other_half_of_the_year(env, tmp_path):
    """冬天问夏天的一天：零点二十的在里面，第二天零点二十的不在，写的钟点是那天的钟。"""
    env.w.upload([frame("2026-07-13T23:20:00", "Safari", "夜里看的", "零点二十分看的那一页"), frame("2026-07-14T23:20:00", "Safari", "第二天夜里", "第二天零点二十分的那一页")])
    env.project()
    local, _ = fakes(env, tmp_path)
    prompt, _ = asked(env, local, "2026-12-23T14:00:00", "7 月 14 号我在干嘛", {"from": "2026-07-14T00:00", "to": "2026-07-15T00:00"})
    assert "07-14 周二 00:20–00:20 屏幕｜Safari｜夜里看的" in prompt and "第二天夜里" not in prompt


def test_the_clock_is_the_one_where_he_is(env, tmp_path):
    """他在外地问的：昨天、几点，都按这条消息带来的时区算，不按 Mac 的。总结里的钟点也换过来。"""
    env.w.upload([frame("2026-12-08T15:30:00", "Safari", "前天的", "北京已经是 8 号夜里"), frame("2026-12-08T17:00:00", "Safari", "昨天的", "北京已经是 9 号凌晨"),
                  frame("2026-12-09T15:30:00", "Safari", "昨天夜里的", "北京 9 号夜里"), frame("2026-12-09T17:00:00", "Safari", "今天的", "北京已经是 10 号")])
    env.project()
    with env.pool.connection() as conn:
        summed(conn, "hour", "2026-12-09T15:00Z", "2026-12-09T16:00Z", "在看网页", blocks=[{"start": "15:10", "end": "15:40", "title": "看网页"}])
    local, _ = fakes(env, tmp_path)
    prompt, v = asked(env, local, "2026-12-10T02:00:00", "昨天我在看什么？", {"from": "2026-12-09T00:00", "to": "2026-12-10T00:00"}, tz="Asia/Shanghai")
    assert v["plan"]["from"] == "2026-12-08T16:00:00+00:00" and "现在是 2026-12-10 10:00（星期四）" in prompt
    assert "12-09 周三 01:00–01:00 屏幕｜Safari｜昨天的" in prompt and "12-09 周三 23:30–23:30 屏幕｜Safari｜昨天夜里的" in prompt
    assert "前天的" not in prompt and "今天的" not in prompt
    assert "12-09 周三 23:00–00:00 这一小时的总结：在看网页；时间块：23:10–23:40 看网页" in prompt


@pytest.mark.parametrize("a, b, want", [("2026-12-08T00:00", "2026-12-08T24:00", ("2026-12-08T00:00:00+00:00", "2026-12-09T00:00:00+00:00")),
                                        ("2026-12-09T00:00", "2026-12-08T00:00", None), ("昨天", "2026-12-08T00:00", None), ("2026-12-08T00:00", "2026-02-30T00:00", None),
                                        ("2026-12-08T10:00", "2026-12-08T10:00", None)])
def test_an_odd_time_from_the_model_does_not_end_the_turn(env, tmp_path, a, b, want):
    """写了 24:00 是第二天零点；倒着的、认不出的：不按时间筛，照实告诉模型，这一轮照常答。"""
    env.w.upload([frame("2026-12-01T10:00:00", "Safari", "锅炉", "锅炉报价 2,140 镑")])
    env.project()
    local, _ = fakes(env, tmp_path)
    prompt, v = asked(env, local, "2026-12-09T14:20:00", "锅炉报价多少", {"keywords": ["锅炉"], "from": a, "to": b})
    assert v["status"] == "done" and "2,140 镑" in prompt
    assert (v["plan"]["from"], v["plan"]["to"]) == (want or (None, None)) and ("时间没认出来" in prompt) == (want is None)


@pytest.mark.parametrize("q, want", [("昨天锅炉报价多少", "2026-12-08T00:00:00+00:00"), ("周五锅炉报价多少", None)])
def test_when_the_model_is_unreadable_only_a_sure_time_is_used(env, tmp_path, q, want):
    """模型写的时间认不出：话里说的是哪天没有两种算法的，照话里的；「周五」可能是上一个也可能是下一个，不替他选。"""
    local, _ = fakes(env, tmp_path)
    prompt, v = asked(env, local, "2026-12-09T14:20:00", q, {"from": "不知道", "to": None})
    assert v["plan"]["from"] == want and ("时间没认出来" in prompt) == (want is None)


# ───────────── 去年的聊天 ─────────────

def test_last_years_chat_is_read_the_same(env, tmp_path):
    """不是今年的，日期带年份：跨过半夜的那一句照样写上日子，回答里引的话谁说的照样对。"""
    env.w.upload([said("2025-12-30T23:58:00", "老宋", "那个旧沙发我要了", "老宋"), said("2025-12-31T00:03:00", "江远", "行，你一个人抬得动吗", "老宋")])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.local = {"answer": "老宋说「行，你一个人抬得动吗」。"}
    prompt, v = asked(env, local, "2026-12-09T14:20:00", "沙发谁来搬？", {"keywords": ["沙发"]})
    assert "2025-12-30 周二 23:58 消息｜WeChat｜老宋：老宋：那个旧沙发我要了 / 2025-12-31 周三 00:03 江远：行，你一个人抬得动吗" in prompt
    assert v["answer"] == "你说「行，你一个人抬得动吗」。"


# ───────────── 日历 ─────────────

def material(env, plan: dict, now: str = "2026-12-09T12:00:00", question: str = "有什么安排") -> tuple[str, list[str]]:
    """只查资料，不问模型：（查到的资料，没查全的地方）。"""
    missing: list[str] = []
    with env.pool.connection() as conn:
        out = gateway.gather(conn, None, question, {"keywords": [], "from": None, "to": None, **plan}, utc(now).astimezone(LONDON), missing=missing)
    return out[0], missing


def test_what_is_going_on_that_day_is_there(env):
    """日历按重叠取：那天正在进行的（出差、全天、跨夜的）都在，头一天结束的、第二天才开始的不在。"""
    env.w.upload([event("trip", "2026-12-10T00:00:00", "2026-12-20T23:59:59", "去里斯本出差", all_day=True), event("tooth", "2026-12-15T09:00:00", "2026-12-15T09:30:00", "补牙"),
                  event("night", "2026-12-14T22:00:00", "2026-12-15T02:00:00", "跨夜的聚会"), event("open", "2026-12-15T18:00:00", None, "没写到几点的"),
                  event("camp", "2026-12-13T09:00:00", "2026-12-16T18:00:00", "露营"), event("long", "2026-12-15T00:00:00", "2026-12-16T00:00:00", "搬家", all_day=True),
                  event("before", "2026-12-14T00:00:00", "2026-12-14T23:59:59", "头一天的", all_day=True), event("till", "2026-12-14T20:00:00", "2026-12-15T00:00:00", "到零点为止的"),
                  event("after", "2026-12-16T00:00:00", "2026-12-16T01:00:00", "第二天的")])
    env.project()
    text, missing = material(env, {"from": utc("2026-12-15T00:00:00"), "to": utc("2026-12-16T00:00:00"), "days": [datetime(2026, 12, 15).date()]})
    assert "12-10 周四 到 12-20 周日 全天 日历｜去里斯本出差" in text and "12-15 周二 09:00–09:30 日历｜补牙" in text
    assert "12-14 周一 22:00–02:00 日历｜跨夜的聚会" in text and "12-15 周二 18:00 日历｜没写到几点的" in text
    assert "12-13 周日 09:00 到 12-16 周三 18:00 日历｜露营" in text and "12-15 周二 全天 日历｜搬家" in text
    assert not any(x in text for x in ("头一天的", "到零点为止的", "第二天的")) and missing == []
    got = env.r.get("/v1/events", type="calendar", **{"from": "2026-12-15T00:00:00Z", "to": "2026-12-16T00:00:00Z"})["events"]
    assert {e["title"] for e in got} == {"去里斯本出差", "补牙", "跨夜的聚会", "没写到几点的", "露营", "搬家"}


def test_what_comes_next_looks_four_weeks_ahead(env):
    """「接下来有什么安排」没有到哪天为止：日历往后看四周，再往后还有的照实说。正在进行的也在；重复的每一次一条。"""
    env.w.upload([event("trip", "2026-12-08T09:00:00", "2026-12-11T18:00:00", "去里斯本出差"), event("past", "2026-12-08T09:00:00", "2026-12-08T10:00:00", "过去了的"),
                  *(event(f"gym|{d}", f"2026-12-{d}T18:00:00", f"2026-12-{d}T19:00:00", "游泳课") for d in (11, 18, 25))])
    env.project()
    ask = {"from": utc("2026-12-09T12:00:00")}
    text, missing = material(env, ask)
    assert "去里斯本出差" in text and "过去了的" not in text and all(f"12-{d} 周五 18:00–19:00 日历｜游泳课" in text for d in (11, 18, 25)) and missing == []
    env.w.upload([event("far", "2027-03-01T09:00:00", "2027-03-01T10:00:00", "很久以后的")])
    env.project()
    text, missing = material(env, ask)
    assert "很久以后的" not in text and missing == ["他没说到哪天为止：日历上 2027-01-06 周三以后的没放进来"]


def test_only_an_end_looks_at_what_is_left_before_it(env):
    """只说了到哪天为止：以后的看从现在到那天，过去的看那以前四周。"""
    env.w.upload([event(i, a, b, t) for i, a, b, t in (("a", "2026-12-12T09:00:00", "2026-12-12T10:00:00", "交表"), ("b", "2026-12-20T09:00:00", "2026-12-20T10:00:00", "二十号的"),
                                                       ("c", "2026-11-20T09:00:00", "2026-11-20T10:00:00", "上个月的"), ("d", "2026-06-01T09:00:00", "2026-06-01T10:00:00", "半年前的"))])
    env.project()
    text, missing = material(env, {"to": utc("2026-12-15T00:00:00")})
    assert "交表" in text and "二十号的" not in text and "上个月的" not in text and missing == []
    text, missing = material(env, {"to": utc("2026-12-01T00:00:00")})
    assert "上个月的" in text and "半年前的" not in text and missing == ["他没说从哪天起：日历上 11-03 周二以前的没放进来"]


# ───────────── 他对秘书说过的话 ─────────────

@pytest.mark.parametrize("text, kept", [
    ("备用钥匙放在花盆底下，谁都别告诉", True), ("备用钥匙放在花盆底下，记住了吗？", True), ("备用钥匙我放在哪儿都不踏实，还是放花盆底下了", True), ("备用钥匙放花盆底下对吧？", True),
    ("备用钥匙是给楼下刘叔的，他人怎么样你知道", True), ("备用钥匙还在刘叔那儿呢", True), ("备用钥匙放花盆底下了对吗？", True),
    ("备用钥匙放哪了？", False), ("备用钥匙呢？", False), ("我的备用钥匙在哪呢", False), ("备用钥匙给谁了？是不是给了刘叔？", False), ("你知道备用钥匙放哪了吗", False)])
def test_what_he_told_is_kept_unless_it_only_asks(env, text, kept):
    """整句都在问的不是答案；只要有一句在说事，就留着。"""
    told(env, text)
    env.project()
    out, _ = material(env, {"keywords": ["备用钥匙"]}, question="备用钥匙放哪了")
    assert (text in out) == kept


def test_old_questions_do_not_crowd_out_the_answer(env):
    """同一句问过很多遍：不要的先去掉再取前几件，真的那一条不会被挤掉。"""
    env.w.upload([frame("2026-11-20T10:00:00", "备忘录", "家里", "锅炉报价：威能那家 2,140 镑")])
    told(env, *["锅炉报价是多少？"] * 420, at="2026-12-01T10:00:00")
    env.project()
    out, _ = material(env, {"keywords": ["锅炉报价"]}, question="锅炉报价是多少")
    assert "2,140 镑" in out and "他对秘书说的话" not in out
