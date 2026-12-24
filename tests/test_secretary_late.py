"""话是几个小时以前说的（手机断网时攒着的、早先录的备忘）：时刻按他说的那一刻算；算出来到现在已经过了的不建、不改、问他，不挪到明天，
也不当场就响；改哪一次对着他说话那一刻的那一次，别的那一次不动。对话和备忘走同一段代码。话全是编的。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_secretary import ASKED, CORRECT, FOLLOWUP, INFERRED, MEMO, Lh, uid
from test_secretary_again import changes, items, outgoing_user, put
from test_secretary_learn import head
from test_secretary_memos import memo_messages, screened, transcribe_all, upload
from test_secretary_proactive import proactive, reminders
from test_time_phrases import cases, item
from test_voice import FakeAsr

from local_helper.secretary import MESSAGE, REMINDER, SERVER, asked, consent, correct, ledger, retime, when
from local_helper.secretary.client import follow

LONDON = ZoneInfo("Europe/London")
NOON = datetime(2026, 12, 9, 12, 0, tzinfo=LONDON)         # 星期三
HOURS = timedelta(hours=3)

NOWHERE = consent.pack(set())          # 手写的提醒的出处：没有别的来处，能发


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


def later(lh, by: timedelta = HOURS) -> None:
    """入口现在的时刻比收到的话晚这么久：和话晚到了这么久一样。"""
    lh.app.now = lambda: datetime.now().astimezone() + by


def one(what: str, said: str | None, repeat: str | None = None, until: str | None = None) -> dict:
    return {"what": what, "when": said, "deadline": False, "repeat": repeat, "until": until, "after": "没有"}


def settled(text: str, *its: dict, now: datetime = NOON, real: datetime = NOON + HOURS, **kw) -> tuple[list[str], list[dict]]:
    made, unclear = asked.settle(list(its), text, now, real=real, **kw)
    return [f"{it['what']} {w.due:%m-%d %H:%M}" for it, w in made], unclear


# ───────────── 建提醒：三小时里面的不建，外面的照建 ─────────────

@pytest.mark.parametrize("said, real, want", [
    ("两小时后", NOON + HOURS, "12 月 9 日（星期三）14:00"),
    ("四小时后", NOON + HOURS, ["x 12-09 16:00"]),
    ("下午两点", NOON + HOURS, "12 月 9 日（星期三）14:00"),                 # 不挪到明天
    ("两点", NOON + HOURS, "14:00"),
    ("下午四点", NOON + HOURS, ["x 12-09 16:00"]),
    ("今晚八点", NOON + HOURS, ["x 12-09 20:00"]),
    ("明天九点", NOON + HOURS, ["x 12-10 09:00"]),
    ("明天九点", NOON + timedelta(hours=22), "12 月 10 日（星期四）09:00"),    # 隔了一天才到
    ("明天九点", NOON + timedelta(hours=14), ["x 12-10 09:00"]),              # 过了半夜才到：还是他说的那个明天
    ("周五下午三点", NOON + timedelta(days=3), "12 月 11 日（星期五）15:00"),  # 不挪到下周五
    ("下午三点前", NOON + HOURS - timedelta(minutes=30), "14:00"),            # 截止提前 1 小时的那一刻过了
    ("下午两点和下午五点", NOON + HOURS, "14:00"),                            # 有一个过了，就都不建
])
def test_a_time_counts_from_when_he_said_it(said, real, want):
    made, unclear = settled(f"{said}提醒我x", one("x", said), real=real)
    if isinstance(want, list):
        assert made == want and unclear == []
    else:
        (u,) = unclear
        assert made == [] and u["gone"] and f"「{said}」" in u["why"] and want in u["why"] and "已经过了" in u["why"]


@pytest.mark.parametrize("its, text, real, want, first", [
    ([one("吃药", "下午两点", "每天")], "每天下午两点提醒我吃药", HOURS, ["吃药 12-10 14:00"], "2026-12-09T14:00"),
    ([one("吃药", "下午四点", "每天")], "每天下午四点提醒我吃药", HOURS, ["吃药 12-09 16:00"], None),
    ([one("站起来", None, "每两个小时")], "每两个小时提醒我站起来", HOURS, ["站起来 12-09 16:00"], "2026-12-09T14:00"),      # 起点还是他说的那一刻
    ([one("开会", "上午十点", "每周四")], "每周四上午十点提醒我开会", timedelta(days=1), ["开会 12-17 10:00"], "2026-12-10T10:00"),
    ([one("浇花", "上午十点", "每隔一天")], "从明天开始每隔一天上午十点提醒我浇花", timedelta(days=2), ["浇花 12-12 10:00"], "2026-12-10T10:00"),
    ([one("吃药", "下午两点", "每天", "今天")], "每天下午两点提醒我吃药，到今天为止", HOURS, "截止已经过了", None),
])
def test_a_repeating_one_goes_on_from_now_and_starts_where_he_said(its, text, real, want, first):
    made, unclear = asked.settle(its, text, NOON, real=NOON + real)
    if isinstance(want, str):
        assert made == [] and want in unclear[0]["why"]
        return
    ((it, w),) = made
    assert [f"{it['what']} {w.due:%m-%d %H:%M}"] == want and unclear == []
    assert (w.how.get("first") or "")[:16] == (first or "")


@pytest.mark.parametrize("hours", [3, 30])
def test_the_whole_table_said_hours_ago(hours):
    """说法的那张表（time_phrases.txt）整个当成几小时以前说的再过一遍：没过的和刚说时一样；过了的一次性的不建、写清该在几点；
    重复的规则不变，下一次在现在以后。"""
    seen = {"建": 0, "过了": 0, "重复往后": 0}
    for case in cases():
        now, left, _ = case.values
        base = datetime.fromisoformat(now).replace(tzinfo=LONDON)
        real, (it, text) = datetime.fromtimestamp(ledger.ms(base) / 1000 + hours * 3600, LONDON), item(left)
        fresh, _ = asked.settle([dict(it)], text, base)
        made, unclear = asked.settle([dict(it)], text, base, real=real)
        if not fresh:
            assert not made and not unclear[0]["gone"], left
            continue
        rules = [w.repeat for _, w in fresh]
        if made:
            assert unclear == [] and [w.repeat for _, w in made] == rules and all(w.due > real for _, w in made), left
            for (_, was), (_, w) in zip(fresh, made):
                moved = was.due <= real
                assert (w.how.get("first") == was.due.isoformat() and was.repeat) if moved else w.due == was.due, left
                seen["重复往后" if moved else "建"] += 1
        else:
            (u,) = unclear
            assert u["gone"] and "已经过了" in u["why"] and any(w.due <= real for _, w in fresh), left
            seen["过了"] += 1
    assert all(n > 5 for n in seen.values()), seen


def test_what_is_filled_in_later_keeps_the_day_he_meant():
    """昨天说「明天提醒我交表」没说几点，今天才补「下午五点」：是今天，不是后天。已经过了的问过以后，原来那天不再留着。"""
    at = {"said_ms": ledger.ms(NOON), "rest": [], "gone": False, "turns": [1]}
    day = NOON + timedelta(days=1)
    kw = {"pending": [{**one("交表", "明天"), **at}], "before": "明天提醒我交表"}
    assert settled("下午五点", one("交表", "下午五点"), now=day, real=day, **kw) == (["交表 12-10 17:00"], [])
    made, (u,) = settled("上午十点", one("交表", "上午十点"), now=day, real=day, **kw)
    assert made == [] and "12 月 10 日（星期四）10:00" in u["why"] and (u["gone"], u["when"]) == (True, None)
    kw = {"pending": [{**{k: u[k] for k in ("what", "when", "repeat", "until", "deadline", "rest", "said_ms", "gone")}, "turns": [1, 2]}],
          "before": "明天提醒我交表\n上午十点"}
    assert settled("那下午六点吧", one("交表", "下午六点"), now=day, real=day, **kw) == (["交表 12-10 18:00"], [])


@pytest.mark.parametrize("repeat, until, echoed, want", [
    ("从明天开始每天", None, None, "12-10 20:00"),                   # 「明天」是上一轮说的：就是今天
    ("从明天开始每天", None, "从明天开始每天", "12-10 20:00"),        # 模型照着上文又写了一遍
    ("每天", "明天", None, "12-10 20:00"),
])
def test_a_start_or_an_end_said_the_turn_before_counts_from_then(repeat, until, echoed, want):
    day, old = NOON + timedelta(days=1), one("吃药", None, repeat, until)
    kw = {"pending": [{**old, "said_ms": ledger.ms(NOON), "rest": [], "gone": False, "turns": [1]}],
          "before": f"{repeat}提醒我吃药" + (f"，到{until}为止" if until else "")}
    made, unclear = asked.settle([one("吃药", "晚上八点", echoed)], "晚上八点", day, real=day, **kw)
    assert unclear == [] and [f"{w.due:%m-%d %H:%M}" for _, w in made] == [want]
    if until:
        assert when.next_time(made[0][1].repeat, "Europe/London", made[0][1].due) is None


@pytest.mark.parametrize("said, built", [("两小时后", False), ("四小时后", True)])
def test_said_three_hours_ago_in_a_chat(lh, env, said, built):
    c, conv, t = lh.client(), uid(), ledger.now_ms()
    later(lh)
    lh.local.remind = True
    lh.local.answers[ASKED] = items(("收衣服", said))
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), f"{said}提醒我收衣服"))
    rs, note = reminders(env), outgoing_user(lh)
    if built:
        (r,) = rs
        assert abs(r["due_ms"] - t - 4 * 3_600_000) < 60_000 and r["fired_ms"] is None and "已建提醒" in note
    else:
        assert rs == [] and f"「{said}」该在" in note and "已经过了，没建" in note and "问他还要不要提醒" in note
        assert [d["point"] for d in c.decisions()["decisions"]] == ["unclear"]
    assert proactive(env, "reminder") == []


@pytest.mark.parametrize("said, built", [("两小时后", False), ("四小时后", True)])
def test_said_three_hours_ago_in_a_memo(lh, env, said, built):
    c, t = lh.client(), datetime.now().astimezone() - HOURS
    lh.local.answers[MEMO] = {"reminders": [{"type": 1, "what": "收衣服", "when": said, "repeat": None, "until": None}]}
    ext, _ = upload(lh, c, [f"{said}提醒我收衣服"], t)
    transcribe_all(lh)
    screened(lh, ext)
    (m,) = memo_messages(lh)
    rs = reminders(env)
    if built:
        (r,) = rs
        assert abs(r["due_ms"] - ledger.ms(t) - 4 * 3_600_000) < 60_000 and r["fired_ms"] is None
    else:
        assert rs == [] and f"「收衣服」没建：「{said}」该在" in m["text"] and "已经过了" in m["text"]
    assert proactive(env, "reminder") == []


def test_a_follow_up_from_words_that_came_late_is_asked_anyway(lh, env):
    """跟进是它自己要问的，晚了也问：建在他说的那一刻算的时候，下次心跳就来问，写明为什么晚。"""
    c = lh.client()
    later(lh, timedelta(days=3))
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["好"])
    follow(c.send(uid(), uid(), "明天有个面试"))
    (r,) = lh.wait(lambda: [r for r in reminders(env) if r["origin"] == "inferred"])
    assert r["status"] == "active" and "late" in [d["point"] for d in lh.wait(lambda: c.decisions()["decisions"])]


def test_what_he_said_right_after_counts_even_if_it_came_first(lh, env):
    """断网时说了「明天有个面试」，五分钟后又说「面试取消了」，一起到：跟进建在两句都说完以后，第二句也算后来说的。"""
    c, conv = lh.client(), uid()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "明天有个面试"))
    (r,) = lh.wait(lambda: [r for r in reminders(env) if r["origin"] == "inferred"])
    mid = uid()
    with env.pool.connection() as conn:
        t = ledger.ms(ledger.question(conn, conv, 1)["t_event"]) + 1
        assert t < r["created_ms"]
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(MESSAGE, mid, {
            "conversation_id": conv, "message_id": mid, "text": "面试取消了", "turn": 2, "tz": "Europe/London"}, t)], 1 << 20)
    lh.app.catch_up()
    lh.local.answers[FOLLOWUP] = {"done": True, "message": "", "alert": ""}
    lh.app.started = datetime.now().astimezone() - timedelta(hours=5)
    lh.beat(datetime.fromtimestamp(r["due_ms"] / 1000).astimezone() + timedelta(minutes=5))
    assert "面试取消了" in lh.local.asked(FOLLOWUP)[-1] and head(env, r["reminder_id"])["status"] == "done"


# ───────────── 改提醒：对着他说话那一刻的那一次 ─────────────

def fix(lh, text: str, *chs: dict, conv: str | None = None) -> str:
    """话是三小时以前说的。返回发给云端的备注。"""
    c = lh.client()
    later(lh)
    lh.local.correct, lh.local.answers[CORRECT] = True, changes(*chs)
    lh.cloud.answers.append(["好"])
    follow(c.send(conv or uid(), uid(), text))
    return outgoing_user(lh)


@pytest.mark.parametrize("hours, repeat, text, ch, why", [
    (2, "每天", "吃药这次不用了", {"action": "cancel", "once": True, "which": "这次"}, "那次，已经过去了"),
    (2, "每天", "吃药这次晚五个小时", {"when": "晚五个小时", "once": True, "which": "这次"}, "那次，已经过去了"),
    (5, "每天", "吃药这次改到两小时后", {"when": "两小时后", "once": True, "which": "这次"}, "已经过了"),
    (48, None, "吃药改到两小时后", {"when": "两小时后"}, "已经过了"),
])
def test_an_occurrence_that_has_passed_is_not_changed_nor_is_the_next_one(lh, env, hours, repeat, text, ch, why):
    rid, due = put(lh, env, "吃药", hours, repeat)
    if hours < 3:                                            # 他说完两小时后响过了
        p = head(env, rid)
        rung = {**p, "seen": NOWHERE, "fired_ms": p["due_ms"], "due_ms": ledger.ms(when.next_time(p["repeat"], "Europe/London", due))}
        lh.app.write([ledger.record(REMINDER, rid, rung, p["due_ms"])], since=None)
    was = head(env, rid)
    note = fix(lh, text, ch)
    assert head(env, rid) == was and why in note and "没动" in note and "- 改了" not in note


@pytest.mark.parametrize("hours", [5, 2])
def test_an_occurrence_that_has_not_rung_yet_is_skipped(lh, env, hours):
    """还没到点的；到点了、入口刚起来还没来得及响的：他说了这次不用，就不响。"""
    lh.app.fire_due = lambda: None
    rid, due = put(lh, env, "吃药", hours, "每天")
    note = fix(lh, "吃药这次不用了", {"action": "cancel", "once": True, "which": "这次"})
    p = head(env, rid)
    assert "- 改了" in note and p["due_ms"] == ledger.ms(when.next_time(p["repeat"], "Europe/London", due)) > ledger.ms(due)


@pytest.mark.parametrize("repeat, ch", [("每天", {"action": "cancel", "once": True, "which": "这次"}), (None, {"action": "cancel"})])
def test_ringing_while_the_message_is_being_read(lh, env, monkeypatch, repeat, ch):
    """他说「这次不用了」，还没读到这条提醒，它就响了：说的是响了的那一次，不跳到下一次去。"""
    conv = uid()
    rid, due = put(lh, env, "吃药", 3, repeat, conv)
    real, p = correct.targets, head(env, rid)

    def rings(conn, *a):
        nxt = ledger.ms(when.next_time(repeat and p["repeat"], "Europe/London", due)) if repeat else p["due_ms"]
        lh.app.write([ledger.record(REMINDER, rid, {**p, "seen": NOWHERE, "due_ms": nxt, "fired_ms": ledger.ms(due)}, ledger.now_ms())], since=None)
        lh.app.catch_up()
        return real(conn, *a)
    monkeypatch.setattr(correct, "targets", rings)
    c = lh.client()
    lh.local.correct, lh.local.answers[CORRECT] = True, changes(ch)
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "吃药这次不用了"))
    was, note = head(env, rid), outgoing_user(lh)
    assert was["status"] == "active" and was["fired_ms"] == ledger.ms(due) and "EXDATE" not in json.dumps(was["repeat"])
    assert "没动" in note and "- 改了" not in note and ("已经过去了" in note or "已经响过了" in note)


def test_later_changes_win_over_words_that_came_late(lh, env):
    """他说完以后，在别的地方又改过的：晚到的这句不盖上去。"""
    rid, due = put(lh, env, "交房租", 48, None)
    p, t = head(env, rid), ledger.now_ms() + 3_600_000
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {**p, "seen": NOWHERE, "due_ms": p["due_ms"] + 3_600_000}, t)], 1 << 20)
    was = head(env, rid)
    note = fix(lh, "交房租改到后天晚上八点", {"when": "后天晚上八点"})
    assert head(env, rid) == was and "没动" in note and "现在才收到" in note


def test_cancelling_a_single_one_that_has_rung_since(lh, env):
    conv = uid()
    rid, due = put(lh, env, "交房租", 2, None, conv)
    p = head(env, rid)
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, rid, {**p, "seen": NOWHERE, "fired_ms": p["due_ms"]}, p["due_ms"])], 1 << 20)
    was = head(env, rid)
    note = fix(lh, "交房租那个取消吧", {"action": "cancel"}, conv=conv)
    assert head(env, rid) == was and "已经" in note and "没动" in note and "- 改了" not in note


def test_two_messages_kept_back_together(lh, env):
    """断网时先说「每天八点提醒我吃药」，一分钟后又说「吃药改成九点」：两句一起到，后一句照样认前一句建的。比的是说的时刻，不是写进来的时刻。"""
    c, conv = lh.client(), uid()
    lh.local.remind, lh.local.answers[ASKED] = True, items(("吃药", "早上8点", "每天"))
    lh.cloud.answers.append(["好"])
    follow(c.send(conv, uid(), "每天早上8点提醒我吃药"))
    (r,) = reminders(env)
    said = ledger.now_ms()                                   # 前一句说完以后、它建的提醒写进来以前
    p = head(env, r["reminder_id"])
    with env.pool.connection() as conn:
        first = ledger.question(conn, conv, 1)
        q = {**p, "reminder_id": uid()}
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, q["reminder_id"], q, said + 3_600_000)], 1 << 20)
        assert ledger.ms(first["t_event"]) < said
        assert correct.as_of(conn, q, said) is not None and correct.as_of(conn, {**q, "turn": 1}, ledger.ms(first["t_event"]) - 1) is None


def test_the_moment_is_the_one_he_spoke_at():
    """「明天那次」说的是他说话那天的明天；以后都改的，从现在往后算。"""
    w = when.repeating("每天", "上午九点", None, NOON)
    p = {"text": "吃药", "repeat": w.repeat, "due_ms": ledger.ms(w.due), "fired_ms": None, "status": "active", "tz": "Europe/London"}
    real = NOON + timedelta(days=1, hours=-1)                # 第二天 11 点才到：他说的「明天」就是今天，9 点已经响过
    now_p = {**p, "due_ms": ledger.ms(NOON + timedelta(days=1, hours=21)), "fired_ms": ledger.ms(NOON + timedelta(hours=21))}
    with pytest.raises(retime.Past, match="12 月 10 日"):
        retime.skip("明天那次", "明天那次吃药不用了", now_p, NOON, p, real)
    change, gone = retime.skip("后天那次", "后天那次吃药不用了", now_p, NOON, p, real)
    assert gone == [datetime(2026, 12, 11, 9)] and change["due_ms"] == ledger.ms(datetime(2026, 12, 12, 9, tzinfo=LONDON))
    out = retime.every("十点", "吃药以后都改到十点", now_p, NOON, {}, real)
    assert out["due_ms"] == ledger.ms(datetime(2026, 12, 11, 10, tzinfo=LONDON))
