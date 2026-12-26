"""只管一部分的习惯（secretary/rules.py 的 on、choose，docs/秘书后台.md「只管哪几天、哪一类事」）：平常的一条和例外一起在用，照说得最具体的一条；
是不是那一类，摘这件事的那一次调用顺带说；没照的一条和为什么写在依据里。都走真的入口。话是编的。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest
from test_secretary import ASKED, CORRECT, FILL, FOLLOWUP, INFERRED, LEARN, MEMO, uid
from test_secretary_learn import cloud_user, head, learns, moved, on, sees, talk, ten
from test_secretary_learn import lh  # noqa: F401
from test_secretary_memory import found, habit, heads, say
from test_secretary_period import days  # noqa: F401
from test_secretary_proactive import inferred, proactive

from local_helper import erase
from local_helper.secretary import asked, followups, ledger, memory, memos, period, rules, when
from local_helper.secretary.client import follow

GEN = "没说几点的提醒定在早上 8 点"
WEEKEND = "周末没说几点的提醒定在上午 11 点"
STUDY = "周末学习的提醒，没说几点的定在中午 12 点"
ASKS = "他有几条规矩只管某一类事、某种时候"            # 提示词里只有这种习惯才有的那一段


def answered(line: str) -> dict:
    """本机模型看一条习惯管着哪一样，答对了：不报条件（那是程序读的）。"""
    rule = rules.read(line) or {}
    return {**rules.NONE, **{k: rules.PART_NAME[v] if k == "part" else v for k, v in rule.items() if k != "on"}}


def keep(lh, c, *lines: str) -> None:
    """在 App 里加几条习惯，本机模型也认过它们管什么。"""
    def fill(prompt: str) -> dict:
        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        return {"lines": [{"id": i, "values": [], "rule": answered(x)} for i, x in (r.split("：", 1) for r in body.splitlines())]}
    lh.local.answers[FILL] = fill
    for x in lines:
        c.remember("habit", x)
    lh.app.fill_memory()


def fits(prompt: str, by_topic: dict[str, str]) -> list[dict]:
    """提示词里问到的每一类，照 by_topic 答；没写的答看不出。"""
    return [{"id": i, "fits": by_topic.get(t, "看不出")} for i, t in re.findall(r"^(h\d+)：(.+)$", prompt.split(ASKS, 1)[1].split(">>>", 1)[0], re.M)] if ASKS in prompt else []


def remind(lh, c, what: str, day: str | None, by_topic: dict[str, str] | None = None, conv: str | None = None, text: str | None = None, **more) -> list[str]:
    """说一件要提醒的，返回建的几条的编号。by_topic：本机模型说它是不是哪一类。"""
    lh.local.remind = True
    lh.local.answers[ASKED] = lambda p: {"reminders": [{"what": what, "when": day, "deadline": False, "repeat": None, "until": None, **more, "topics": fits(p, by_topic or {})}]}
    lh.cloud.answers.append(["好的。"])
    follow(c.send(conv or uid(), uid(), text or f"{more.get('repeat') or ''}{day or ''}提醒我{what}"))
    lh.local.remind, lh.local.answers[ASKED] = False, {"reminders": []}
    return lh.scalar("SELECT json_agg(reminder_id ORDER BY due_ms) FROM chat_reminders WHERE text = %s", what)


def at(env, rid: str) -> str:
    return f"{datetime.fromtimestamp(head(env, rid)['due_ms'] / 1000).astimezone():%H:%M}"


def timed(c, rid: str) -> dict:
    """时间怎么定的那条依据。"""
    (d,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "time"]
    return d


def cited(d: dict) -> list[str]:
    return [r["id"] for r in d["refs"] if r["kind"] == "chat.habit"]


def test_a_guitar_is_a_topic():
    """「吉他」「维他命」里的「他」不是在说谁：哪一类事照样认得出，不会成了记着、不照着办。"""
    assert rules.read("以后周末练吉他的提醒，没说几点就定在上午十一点") == {"kind": "time", "at": "11:00", "on": {"days": [5, 6], "about": "练吉他"}}
    for x in ("吃维他命", "自我提升", "看排他条款", "帮他取药"):
        assert rules.read(f"{x}的提醒，没说几点的定在早上 8 点")["on"] == {"about": x}
    for x in ("他", "他们", "我妈", "她的课"):
        assert rules.read(f"{x}的提醒，没说几点的定在早上 8 点") is None


@pytest.mark.parametrize("line, what, hit", [
    ("以后练吉他的提醒，没说几点就定在上午十一点", "练吉他", True), ("自我提升的提醒，没说几点的定在上午十一点", "听自我提升课", True),
    ("看排他条款的提醒，没说几点的定在上午十一点", "看排他条款", True), ("帮他取药的提醒，没说几点的定在上午十一点", "帮他取药", True),
    ("帮他取药的提醒，没说几点的定在上午十一点", "帮我爸取药", False), ("陪她复诊的提醒，没说几点的定在上午十一点", "陪老周复诊", False)])
def test_a_topic_that_may_name_a_person_holds_only_where_he_says_it_again(lh, env, line, what, hit):
    """哪一类事里有「他」「她」「我」的，分不清是不是在说谁：提醒里也有那几个字的才照办；没有的，模型说是，也不照着定，不把说这个人的用到另一个人头上。"""
    c = lh.client()
    keep(lh, c, line)
    (rid,) = remind(lh, c, what, on(2), {rules.topic(rules.read(line)["on"]): "是"})
    assert (at(env, rid) == "11:00") is hit


# ───────────── 平常的一条和例外 ─────────────

def test_a_default_and_its_exception_are_both_in_force(lh, env):
    """「没说几点的定在 8 点」和「周末……11 点」：周六的照周末的，周三的照平常的。依据说得出照了哪一条、哪一条没照、为什么，两条都指得到。"""
    c = lh.client()
    keep(lh, c, GEN, WEEKEND)
    assert {k: (e["rule"], e["status"]) for k, e in heads(env).items()} == {
        "h1": ({"kind": "time", "at": "08:00"}, "active"), "h2": ({"kind": "time", "at": "11:00", "on": {"days": [5, 6]}}, "active")}
    assert [h["rule"] for h in env.r.get("/v1/memory/habits")["habits"]] == ["以后没说几点的提醒定在 8:00", "以后周末没说几点的提醒定在 11:00"]
    (sat,), (wed,) = remind(lh, c, "洗车", on(5)), remind(lh, c, "交电费", on(2))
    assert (at(env, sat), at(env, wed)) == ("11:00", "08:00")
    t = timed(c, sat)
    assert t["basis"] == "habit" and cited(t) == ["h2", "h1"] and t["why"] == f"你说“{on(5)}”，没说几点，按你的习惯「{WEEKEND}」定了 11:00；照的这条比「{GEN}」说得更具体"
    assert t["detail"]["lost"] == [{"id": "h1", "why": "narrower"}]
    t = timed(c, wed)
    assert cited(t) == ["h1"] and t["why"] == f"你说“{on(2)}”，没说几点，按你的习惯「{GEN}」定了 08:00"             # 周末的那条写着周末，不用解释


def test_prompts_are_the_same_byte_for_byte_without_topic_lines(lh, env):
    """没有只管哪一类事的习惯（没有习惯、只有平常的、只有管哪几天的）：摘提醒、找跟进、口述备忘的提示词、schema、版本一字不差，一次也不多问。"""
    for forms, plain in ((asked.FORMS, (asked.PROMPT, asked.SCHEMA, asked.PROMPT_H, asked.SCHEMA_H)), (followups.FORMS, (followups.INFER, followups.INFER_SCHEMA, followups.INFER_H, followups.INFER_SCHEMA_H)),
                         (memos.FORMS, (memos.PROMPT, memos.SCHEMA, memos.PROMPT_H, memos.SCHEMA_H)), (memos.INFER_FORMS, (memos.MEMO_INFER, memos.MEMO_INFER_SCHEMA, memos.MEMO_INFER_H, memos.MEMO_INFER_SCHEMA_H))):
        assert (*forms[False, False], *forms[True, False]) == plain and all("topics" not in str(x) for x in plain)
        for h in (False, True):
            assert forms[h, True][0].count("{topics}") == 1 and "topics" in str(forms[h, True][1])
    c = lh.client()

    def sent() -> list[str]:
        """同一句话在一个新对话里说一遍，什么都没摘出来：摘提醒、找跟进各收到什么（几点几分不比）。"""
        n, lh.local.remind = len(lh.local.prompts), True
        before = lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'")
        lh.cloud.answers.append(["好的。"])
        follow(c.send(uid(), uid(), f"{on(5)}提醒我洗车，下周面试"))
        lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") > before)
        return [re.sub(r"\d\d:\d\d", "几点", next(p for p in lh.local.prompts[n:] if k in p)) for k in (ASKED, INFERRED)]
    none = sent()
    keep(lh, c, GEN, WEEKEND, "周三跟进的事晚上问我")
    assert sent() == none
    for kind, version in (("asked", asked.PROMPT_VERSION), ("inferred", followups.INFER_VERSION)):
        assert lh.scalar(f"SELECT json_agg(DISTINCT payload->>'prompt') FROM records WHERE kind = 'audit.{kind}'") == [version]


def test_a_line_about_one_kind_of_thing(lh, env):
    """「周末学习的……12 点」：是不是学习，摘提醒的那一次调用顺带答，不另问。周六的日语 12 点，周六的洗车 11 点，周三的日语 8 点；依据说得出没照的那条为什么没照。"""
    c = lh.client()
    keep(lh, c, GEN, WEEKEND, STUDY)
    (jp,) = remind(lh, c, "复习日语", on(5), {"学习": "是"})
    (p,) = lh.local.asked(ASKED)
    assert p.count("h3：学习\n") == 1 and STUDY not in p and WEEKEND not in p             # 只给编号和那几个字，几点不给它看
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.asked'") == f"{asked.PROMPT_VERSION}+{memory.TOPICS_VERSION}"
    (car,), (wed,) = remind(lh, c, "洗车", on(5), {"学习": "不是"}), remind(lh, c, "复习统计", on(2), {"学习": "是"})
    assert [at(env, x) for x in (jp, car, wed)] == ["12:00", "11:00", "08:00"] and len(lh.local.asked(ASKED)) == 3
    assert [head(env, x)["how"]["fits"] for x in (jp, car, wed)] == [{"h3": "yes"}, {"h3": "no"}, {"h3": "yes"}]
    t = timed(c, jp)
    assert f"按你的习惯「{STUDY}」定了 12:00" in t["why"] and cited(t) == ["h3", "h1", "h2"]
    t = timed(c, car)
    assert t["why"].endswith(f"按你的习惯「{WEEKEND}」定了 11:00；不是「学习」，没照「{STUDY}」；照的这条比「{GEN}」说得更具体") and t["detail"]["fits"] == {"h3": "no"}
    assert cited(timed(c, wed)) == ["h1"]


def test_cannot_tell_means_the_default_and_he_is_told(lh, env):
    """看不出是不是那一类：当它不是，照平常的，回答里说半句；没答到的、答了两样的、编的编号，也是看不出。"""
    c = lh.client()
    keep(lh, c, GEN, STUDY)
    (rid,) = remind(lh, c, "看那本书", on(5))
    assert at(env, rid) == "08:00" and head(env, rid)["how"]["fits"] == {"h2": "unsure"}
    assert found(cloud_user(lh), f"看不出这件算不算「学习」，没照「{STUDY}」")
    t = timed(c, rid)
    assert t["why"].endswith(f"按你的习惯「{GEN}」定了 08:00；看不出算不算「学习」，没照「{STUDY}」") and cited(t) == ["h1", "h2"]
    lines = rules.topical([{"id": f"h{n}", "line": x, "rule": rules.read(x)} for n, x in enumerate((GEN, STUDY, "学习的提醒，没说几点的定在早上 9 点"), 1)], rules.ASKED)
    assert memory.topics_block(lines).count("学习") == 1                   # 两条说的是同一类：只问一次
    for raw, want in ((None, "unsure"), ([], "unsure"), ([{"id": "h9", "fits": "是"}], "unsure"), ([{"id": "h2", "fits": "是"}, {"id": "h2", "fits": "不是"}], "unsure"),
                      ([{"id": "h2", "fits": "也许"}], "unsure"), ([{"id": "h2", "fits": "是"}], "yes")):
        assert memory.fitted(raw, lines, "交作业") == {"h2": want, "h3": want}
    (other,) = remind(lh, c, "交作业", on(5), {"学习": "是"})                # 看准了的不说
    assert at(env, other) == "12:00" and "看不出" not in cloud_user(lh)


def test_of_two_equally_narrow_lines_the_one_said_later_counts(lh, env):
    """「周末的 11 点」和「学习的 10 点」，周六复习：两条都管得到，谁也不比谁具体，照后写的，依据里说。"""
    c = lh.client()
    study = "学习的提醒，没说几点的定在上午 10 点"
    keep(lh, c, WEEKEND, study)
    (rid,) = remind(lh, c, "复习日语", on(5), {"学习": "是"})
    assert at(env, rid) == "10:00" and timed(c, rid)["why"].endswith(f"按你的习惯「{study}」定了 10:00；「{WEEKEND}」一样具体，照后说的")
    c.rewrite("h1", WEEKEND.replace("11", "9"))                              # 改了字：算新写的
    (rid,) = remind(lh, c, "复习统计", on(5), {"学习": "是"})
    assert at(env, rid) == "09:00"


def test_the_reason_a_line_lost_is_about_the_line_that_counted(lh, env):
    """三条都管得到：说输给谁，说的是真照的那一条。"""
    c = lh.client()
    keep(lh, c, WEEKEND, "周六没说几点的提醒定在中午 12 点", "学习的提醒，没说几点的定在上午 10 点")
    (rid,) = remind(lh, c, "背单词", on(5), {"学习": "是"})
    t = timed(c, rid)
    assert at(env, rid) == "10:00" and cited(t)[0] == "h3"
    assert {x["id"]: x["why"] for x in t["detail"]["lost"]} == {"h2": "later", "h1": "under"}, t


def test_it_is_only_said_when_the_answer_would_change_the_time(lh, env):
    """看不出算不算「出差的时候」：定的钟点一样的，不说；会改的说一次，一个星期里不再为它说。"""
    c = lh.client()
    keep(lh, c, GEN, "出差的时候，没说几点的提醒定在早上 8 点")
    remind(lh, c, "交电费", on(2))
    assert not found(cloud_user(lh), "看不出")
    c.rewrite("h2", "出差的时候，没说几点的提醒定在早上 7 点")
    keep(lh, c)
    remind(lh, c, "交水费", on(2))
    assert found(cloud_user(lh), "看不出这件算不算「出差的时候」") and found(cloud_user(lh), "时间要改，他说一声改到几点就行")
    remind(lh, c, "交话费", on(2))
    assert not found(cloud_user(lh), "看不出")


def test_a_line_kept_from_the_cloud_is_still_asked_about_here(lh, env):
    """「看病的提醒……」健康的事没开：照样问本机模型这件算不算，算就照它定，定出来的带着它的出处；没问成的算吃不准，不当没有这一条。"""
    c = lh.client()
    keep(lh, c, GEN, "看病的提醒，没说几点的定在早上 7 点")
    (rid,) = remind(lh, c, "看牙", on(2), {"看病": "是"})
    assert at(env, rid) == "07:00" and cited(timed(c, rid))[0] == "h2"
    with env.pool.connection() as conn:
        assert [x["kind"] for x in ledger.head(conn, "chat.reminder", rid)["payload"]["seen"]["used"]] == ["chat.habit"]
    (rid,) = remind(lh, c, "看眼睛", on(2))
    assert at(env, rid) == "08:00" and "看不出算不算「看病」" in timed(c, rid)["why"]


def test_one_spoken_repeat_stays_one_thing(lh, env):
    """「每周三和周六提醒我练琴」拆成两条：不用了，两条都不用；改几点，两条都改；改到同一天的，留一条。说了是哪一天的，只改那一天的。"""
    c, conv = lh.client(), uid()
    keep(lh, c, WEEKEND)

    def two(what: str) -> list[str]:
        ids = remind(lh, c, what, None, repeat="每周三和周六", conv=conv)
        assert len(ids) == 2
        return ids

    def change(what: str, text: str, **more) -> None:
        lh.local.correct = True
        lh.local.answers[CORRECT] = lambda p: {"changes": [{"what": None, "when": None, "once": False, "reason": None, "target": re.search(rf"^(r\d+)：[^\n]*{what}", p, re.M)[1], **more}]}
        lh.cloud.answers.append(["好的。"])
        assert follow(c.send(conv, uid(), text))["end"]["type"] == "done"
        lh.local.correct, lh.local.answers[CORRECT] = False, {"changes": []}
    ids = two("练琴")
    change("练琴", "练琴不用提醒了", action="cancel")
    assert [head(env, i)["status"] for i in ids] == ["cancelled"] * 2, cloud_user(lh)
    ids = two("吃药")
    change("吃药", "吃药改到早上8点半", action="retime", when="早上8点半")
    # 今天就是那一天、8 点半又过了的，今天那一次还在原来的钟点响，下一次起是新的
    assert [head(env, i)["repeat"]["text"][4:] for i in ids] == ["08:30"] * 2 and [head(env, i)["status"] for i in ids] == ["active"] * 2, cloud_user(lh)
    change("吃药", "吃药不用提醒了", action="cancel")
    ids = two("浇花")
    change("浇花", "浇花改到周日", action="retime", when="周日")
    left = [head(env, i) for i in ids if head(env, i)["status"] == "active"]
    assert [x["repeat"]["text"][:3] for x in left] == ["每周日"], cloud_user(lh)


def test_the_line_that_held_a_message_is_the_one_cited(lh, env):
    """「只在 10 点到 22 点找我」「九点以后别找我」：周日 9 点的跟进是被前一条推到 10 点的，依据里说的就是它。"""
    c = lh.client()
    keep(lh, c, "只在早上 10 点到晚上 10 点找我", "晚上九点以后别找我")
    nine = datetime.now().astimezone().replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    rid = inferred(env, "地板铺好了没有", nine, uid())
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "地板铺好了吗？", "alert": "地板"}
    lh.beat(nine)
    assert proactive(env, "followup") == []
    lh.beat(nine + timedelta(hours=1))
    (held,) = [d for d in c.decisions(reminder_id=rid)["decisions"] if d["point"] == "held"]
    assert "按你的习惯「只在早上 10 点到晚上 10 点找我」；「晚上九点以后别找我」也一起管着" in held["why"] and cited(held) == ["h1", "h2"], held


def test_a_deadline_nearer_than_his_lead(lh, env):
    """「交费的截止提前三天提醒我」，只剩两天的：定在前一天，说清楚为什么，不说「前一天已经过了」。"""
    c = lh.client()
    keep(lh, c, "交费的截止提前三天提醒我")
    day = datetime.now().astimezone() + timedelta(days=2)
    (rid,) = remind(lh, c, "交电费", f"{day.month}月{day.day}号", {"交费": "是"}, text=f"{day.month}月{day.day}号前交电费，提醒我", deadline=True)
    due = datetime.fromtimestamp(head(env, rid)["due_ms"] / 1000).astimezone()
    assert due.date() == (day - timedelta(days=1)).date() and "按「交费的截止提前三天提醒我」提前的那天已经过了，定在前一天" in timed(c, rid)["why"] and cited(timed(c, rid)) == ["h1"], timed(c, rid)


def test_a_line_with_an_exclusion(lh, env):
    c = lh.client()
    out = f"{GEN}，出差的时候除外"
    keep(lh, c, out)
    got = {}
    for what, said in (("订酒店", "是"), ("交房租", "不是"), ("寄包裹", "看不出")):
        (rid,) = remind(lh, c, what, on(2), {"出差的时候": said})
        got[what] = (at(env, rid), timed(c, rid)["why"].split("，没说几点，", 1)[1])
    assert got == {"订酒店": ("09:00", f"我定了上午 9:00；是「出差的时候」，「{out}」说了除外"), "交房租": ("08:00", f"按你的习惯「{out}」定了 08:00"),
                   "寄包裹": ("08:00", f"按你的习惯「{out}」定了 08:00；看不出算不算「出差的时候」，当它不算")}
    assert found(cloud_user(lh), f"看不出这件算不算「出差的时候」，按不算办「{out}」")


# ───────────── 新写的一条：换掉哪一条，留着哪一条 ─────────────

def test_the_same_scope_replaces_and_another_scope_stays(lh, env):
    """对话里说的：同一样、同一个范围的，新的换掉旧的；换平常的，例外留着，当场说一声。本机模型说换掉范围不一样的那条，不算数。"""
    c, conv = lh.client(), uid()

    def said(line: str, replaces: str | None = None) -> str:
        say(lh, c, f"以后{line}", [{**habit(line), "rule": answered(line), "replaces": replaces}], conv)
        return cloud_user(lh)
    said(GEN)
    body = said(STUDY, "h1")
    assert found(body, f"记下了（你的习惯）：{STUDY}（以后周末学习的事，没说几点的提醒定在 12:00）。别的还照早上 8 点。")
    assert {k: e["status"] for k, e in heads(env).items()} == {"h1": "active", "h2": "active"}
    seven, two = GEN.replace("8", "7"), STUDY.replace("中午 12", "下午 2")
    body = said(seven)
    h = heads(env)
    assert found(body, f"记下了（你的习惯）：{seven}（以后没说几点的提醒定在 7:00）。换掉以前记的「{GEN}」。周末学习的还照中午 12 点。") and (h["h1"]["status"], h["h1"]["replaced_by"], h["h2"]["status"]) == ("replaced", "h3", "active")
    said(two)
    h = heads(env)
    assert (h["h2"]["status"], h["h2"]["replaced_by"], h["h3"]["status"], h["h4"]["status"]) == ("replaced", "h4", "active", "active")
    (rid,), (car,) = remind(lh, c, "复习日语", on(6), {"学习": "是"}), remind(lh, c, "洗车", on(6), {"学习": "不是"})
    assert (at(env, rid), at(env, car)) == ("14:00", "07:00")


def day(n: int) -> tuple[str, str, str]:
    """n 天后：几月几号，前一天是几月几号，习惯末尾的写法。"""
    d = period.today() + timedelta(days=n)
    return f"{d.month}月{d.day}号", f"{(d - timedelta(days=1)).month}月{(d - timedelta(days=1)).day}号", period.day_text(d)


@pytest.mark.parametrize("dropped", [False, True])
def test_an_exception_until_a_date_ends_by_itself(lh, env, days, dropped):  # noqa: F811
    """「到……为止，没说几点的提醒定在 10 点」：那天以前的照它，那天以后的、重复的还照平常的 8 点；到了那天它自己成了以前的，平常的一直在。模型说换掉了、把日子摘丢了，都一样。"""
    c, conv = lh.client(), uid()
    keep(lh, c, GEN)
    end, last, text = day(20)
    line = f"没说几点的提醒定在上午 10 点（{text}起不是了）"
    say(lh, c, f"到{last}为止，没说几点的提醒定在上午 10 点", [{**habit(f"{'' if dropped else f'到{last}为止，'}没说几点的提醒定在上午 10 点"), "rule": answered(line), "replaces": "h1"}], conv)
    assert found(cloud_user(lh), f"记下了（你的习惯）：{line}（以后没说几点的提醒定在 10:00）。过了那天还照早上 8 点。")
    assert {k: (e["status"], e["line"]) for k, e in heads(env).items()} == {"h1": ("active", GEN), "h2": ("active", line)}
    (a,), (b,), (each,) = remind(lh, c, "洗车", last), remind(lh, c, "交电费", end), remind(lh, c, "倒垃圾", None, repeat="每周二")
    assert (at(env, a), at(env, b), at(env, each)) == ("10:00", "08:00", "08:00")
    assert timed(c, a)["why"].endswith(f"按你的习惯「{line}」定了 10:00；照的这条是这段日子的，「{GEN}」是平常的") and cited(timed(c, a)) == ["h2", "h1"]
    assert f"重复的没照「{line}」，它到那天就不是了" in timed(c, each)["why"]
    days(20)
    (later,) = remind(lh, c, "理发", day(3)[0])
    assert at(env, later) == "08:00" and cited(timed(c, later)) == ["h1"] and [m["id"] for m in c.memory() if m["status"] == "active"] == ["h1"]


def test_a_default_that_starts_later_counts_for_what_is_due_after_it(lh, env):
    """「从……起没说几点的提醒定在 7 点」：今天说的事，在那天以前的照旧，那天以后的已经照新的。"""
    c, conv = lh.client(), uid()
    keep(lh, c, GEN)
    start, before, text = day(20)
    seven = "没说几点的提醒定在早上 7 点"
    say(lh, c, f"从{start}起{seven}", [{**habit(seven), "rule": answered(seven), "replaces": "h1"}], conv)
    assert [e["line"] for e in heads(env).values()] == [f"{GEN}（{text}起不是了）", f"{seven}（{text}起）"]
    (a,), (b,) = remind(lh, c, "洗车", before), remind(lh, c, "交电费", start)
    assert (at(env, a), at(env, b)) == ("08:00", "07:00") and (cited(timed(c, a)), cited(timed(c, b))) == (["h1"], ["h2"])


def test_a_line_changed_since_was_not_looked_at(lh, env):
    """建的时候看过它算「学习」；那条习惯后来改成了只管「工作」：再改日子，不拿原来的回答当是「工作」。"""
    c, conv = lh.client(), uid()
    keep(lh, c, GEN, STUDY)
    (rid,) = remind(lh, c, "复习日语", on(2), {"学习": "是"}, conv)
    lh.local.answers[FILL] = lambda p: {"lines": [{"id": "h2", "values": [], "rule": answered(STUDY)}]}
    c.rewrite("h2", STUDY.replace("学习", "工作"), STUDY)
    lh.app.fill_memory()
    talk(lh, c, conv, f"复习日语改到{on(5)}", [{"target": "r1", "action": "retime", "when": on(5)}])
    assert at(env, rid) == "08:00"


def test_a_condition_the_model_dropped_is_not_taken(lh, env):
    """他说的是周末学习的，本机模型摘成了「没说几点的……」：不照那句宽的办，照他说的记、照他说的办。"""
    c = lh.client()
    wide = "没说几点的提醒定在中午 12 点"
    say(lh, c, f"以后{STUDY}", [{**habit(wide), "rule": answered(wide)}])
    (e,) = heads(env).values()
    assert STUDY in e["line"] and e["rule"] == {"kind": "time", "at": "12:00", "on": {"days": [5, 6], "about": "学习"}}
    (rid,) = remind(lh, c, "交电费", on(2))
    assert at(env, rid) == "09:00"


def test_narrowing_the_line_on_the_card(lh, env):
    """问“以后都这样吗”的卡片上问的是「周末……」，他改窄成「周六……」再记：记下的就是窄的，周日、周三的照旧。"""
    c = lh.client()
    moved(lh, env, c, "擦窗", 2, on(5))
    moved(lh, env, c, "洗车", 2, on(6))
    lh.local.answers[LEARN] = sees("打扫", "擦窗|洗车")
    lh.beat(ten())
    (x,) = learns(env)
    assert x["line"] == "周末打扫的提醒，没说几点的都定在上午 11 点"
    got = c.learn(x["learn_id"], answer="edit", line=x["line"].replace("周末", "周六"))
    assert got["effect"] == "记下了，以后周六打扫的事，没说几点的提醒定在 11:00"
    ids = [remind(lh, c, what, on(d), {"打扫": "是"} if what != "交电费" else {})[0] for what, d in (("拖地", 5), ("擦灶台", 6), ("交电费", 2))]
    assert [at(env, i) for i in ids] == ["11:00", "09:00", "09:00"]


# ───────────── 重复的、以后再改的、截止、跟进 ─────────────

def test_a_repeating_reminder_with_different_hours_becomes_one_for_each(lh, env):
    """「每周三和周六提醒我浇花」没说几点：周三 8 点、周六 11 点，一样的几天一条，各有各的依据；都一样的不拆。说了几点的照他说的。"""
    c = lh.client()
    keep(lh, c, GEN, WEEKEND)
    rids = remind(lh, c, "浇花", None, repeat="每周三和周六")
    got = sorted((head(env, r)["repeat"]["text"], at(env, r), cited(timed(c, r))[0]) for r in rids)
    assert got == sorted([("每周三 08:00", "08:00", "h1"), ("每周六 11:00", "11:00", "h2")]), got
    (one,) = remind(lh, c, "倒垃圾", None, repeat="每周二、周四")
    assert at(env, one) == "08:00" and cited(timed(c, one)) == ["h1"]
    (one,) = remind(lh, c, "吃药", "晚上九点", repeat="每天")
    assert at(env, one) == "21:00" and head(env, one)["repeat"]["text"] == "每天 21:00"


def test_moving_it_to_another_day_uses_what_was_answered_before(lh, env):
    """周三的「复习日语」定在 8 点（学习，周末才 12 点）；他说改到周六，没说几点：12 点，不再问它是不是学习，回答里说一声。他说过几点的，钟点不动。"""
    c, conv = lh.client(), uid()
    keep(lh, c, GEN, STUDY)
    (rid,) = remind(lh, c, "复习日语", on(2), {"学习": "是"}, conv)
    n = len(lh.local.asked(ASKED))
    talk(lh, c, conv, f"复习日语改到{on(5)}", [{"target": "r1", "action": "retime", "when": on(5)}])
    assert at(env, rid) == "12:00" and head(env, rid)["how"]["fits"] == {"h2": "yes"} and len(lh.local.asked(ASKED)) == n
    assert found(cloud_user(lh), "他没说几点，照他那天的习惯定的，请告诉他")
    (car,) = remind(lh, c, "洗车", f"{on(2)}上午十点", {"学习": "不是"}, conv)
    talk(lh, c, conv, f"洗车改到{on(5)}", [{"target": "r1" if head(env, car)["due_ms"] < head(env, rid)["due_ms"] else "r2", "action": "retime", "when": on(5)}])
    assert at(env, car) == "10:00" and "照他那天的习惯定" not in lh.cloud.bodies[-1]["messages"][-1]["content"]


def test_the_lead_before_a_deadline_by_kind_of_thing(lh, env):
    """「交费的截止提前三天」：交费的截止照它，别的照一小时。"""
    c = lh.client()
    line = "交费的截止提前三天提醒我"
    keep(lh, c, line)
    assert heads(env)["h1"]["rule"] == {"kind": "lead", "n": 72, "on": {"about": "交费"}}
    day = datetime.now().astimezone() + timedelta(days=9)
    cut = f"{day.month}月{day.day}号下午五点前"
    (rent,), (paper,) = remind(lh, c, "交房租", cut, {"交费": "是"}, deadline=True), remind(lh, c, "交报告", cut, {"交费": "不是"}, deadline=True)
    due = [datetime.fromtimestamp(head(env, x)["due_ms"] / 1000).astimezone() for x in (rent, paper)]
    assert [(day.date() - d.date()).days for d in due] == [3, 0] and [d.hour for d in due] == [17, 16]
    assert timed(c, rent)["basis"] == "habit" and timed(c, paper)["why"].endswith(f"我定在提前 1 小时；不是「交费」，没照「{line}」")


def test_a_followup_by_kind_of_thing_and_by_day(lh, env):
    """跟进：「装修的跟进晚上问」只管装修的；找跟进的那一次调用顺带答是不是，不另问。"""
    c = lh.client()
    keep(lh, c, "装修的跟进都放在晚上问")
    assert heads(env)["h1"]["rule"] == {"kind": "followup", "part": "evening", "on": {"about": "装修"}}

    def asks(what: str, said: str) -> str:
        lh.local.answers[INFERRED] = lambda p: {"followups": [{"what": what, "when": "明天上午", "topics": fits(p, {"装修": said})}]}
        lh.cloud.answers.append(["好。"])
        follow(c.send(uid(), uid(), f"说起{what}"))
        return lh.wait(lambda: lh.scalar("SELECT reminder_id FROM chat_reminders WHERE text = %s", what))
    a, b, x = asks("地板铺好了没有", "是"), asks("面试怎么样了", "不是"), asks("钥匙拿到没有", "看不出")
    assert [at(env, r) for r in (a, b, x)] == ["20:00", "09:00", "09:00"] and len(lh.local.asked(INFERRED)) == 3
    assert timed(c, a)["basis"] == "habit" and [timed(c, r)["why"].split("；", 1)[1] for r in (b, x)] == [
        "不是「装修」，没照「装修的跟进都放在晚上问」", "看不出算不算「装修」，没照「装修的跟进都放在晚上问」"]
    assert lh.scalar("SELECT payload->>'prompt' FROM records WHERE kind = 'audit.inferred' ORDER BY seq DESC LIMIT 1") == f"{followups.INFER_VERSION}+{memory.TOPICS_VERSION}"


HOLDS_STUDY = "SELECT json_agg(json_build_array(kind, payload)) FROM records WHERE payload::text LIKE '%%学习%%'"      # 总账里还有这个词的


def test_the_day_of_a_followup_is_decided_before_the_hour():
    """先定哪一天，再定几点：只管周末的一条，平日的跟进照模型挑的时候；那天的钟点已经过了的，挪到第二天，照第二天的。"""
    now = datetime(2026, 12, 10, 14, 20, tzinfo=when.zone("Europe/London"))                  # 周四
    def ways(*lines: str) -> rules.Ways:
        return rules.clocks([{"id": f"h{n}", "line": x, "rule": rules.read(x)} for n, x in enumerate(lines, 1)])
    def due(name: str, *lines: str) -> str:
        return f"{when.bucket(name, now, ways(*lines)).due:%m-%d %H:%M}"
    evening, noon = "周末跟进的事晚上问我", "跟进的事中午十二点问我"
    assert due("明天上午", evening) == "12-11 09:00" and due("后天上午", evening) == "12-12 20:00"
    assert due("明天晚上", noon) == "12-12 12:00" and due("明天晚上", noon, evening) == "12-12 20:00"       # 周五晚上过了中午：到周六，照周末的
    w = when.bucket("明天晚上", now, ways(noon, evening))
    assert w.how["followup_habit"]["id"] == "h2" and {"id": "h1", "why": "narrower"} in w.how["lost"]


def test_a_voice_memo_uses_the_same_field(lh, env):
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    c = lh.client()
    keep(lh, c, STUDY, "装修的跟进都放在晚上问")
    t = datetime.now().astimezone() - timedelta(hours=1)
    lh.local.answers[MEMO] = lambda p: {"reminders": [{"type": 2, "what": w, "when": on(5), "deadline": False, "repeat": None, "until": None, "topics": fits(p, {"学习": k})} for w, k in (("复习日语", "是"), ("看那本书", "看不出"))]}
    lh.local.answers[INFERRED] = lambda p: {"followups": [{"what": "地板铺好了没有", "when": "一周后", "said": "下周铺地板", "topics": fits(p, {"装修": "是"})}]}
    ext, _ = upload(lh, c, [f"{on(5)}提醒我复习日语，再提醒我看那本书", "下周铺地板"], t)
    transcribe_all(lh)
    screened(lh, ext)
    got = {r["text"]: (r["reminder_id"], at(env, r["reminder_id"])) for r in lh.scalar("SELECT json_agg(r) FROM chat_reminders r")}
    assert {k: v for k, (_, v) in got.items()} == {"复习日语": "12:00", "看那本书": "09:00", "地板铺好了没有": "20:00"}
    assert lh.scalar("SELECT payload->'prompts' FROM records WHERE kind = 'audit.memo'") == [
        f"{memos.PROMPT_VERSION}+{memory.TOPICS_VERSION}", f"{memos.MEMO_INFER_VERSION}+{memory.TOPICS_VERSION}"]
    (msg,) = proactive(env, "memo")
    assert f"提醒你：看那本书（你没说“提醒我”，我听出来的）（看不出这件算不算「学习」，没照「{STUDY}」）。" in msg["text"], msg["text"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="h1"), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    (msg,) = proactive(env, "memo")                                         # 那条习惯彻底删了：消息还在，引着它的那半句没了
    assert "提醒你：看那本书（你没说“提醒我”，我听出来的）。" in msg["text"] and env.scalar(HOLDS_STUDY) is None


def test_a_line_erased_while_the_memo_is_half_done(lh, env):
    """提醒摘完了、跟进还没找完的时候，那条习惯彻底删了：最后那条消息里没有引着它的半句，提醒照建。"""
    from test_secretary_memos import screened, transcribe_all, upload
    from test_voice import FakeAsr
    lh.asr = FakeAsr()
    c = lh.client()
    keep(lh, c, STUDY)
    lh.local.answers[MEMO] = lambda p: {"reminders": [{"type": 2, "what": "看那本书", "when": on(5), "deadline": False, "repeat": None, "until": None, "topics": fits(p, {})}]}
    gone = []

    def followups(p: str) -> dict:
        if not gone:
            gone.append(erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="h1"), by="测试", screenpipe=None, memory_files=lh.app.memory_files()))
        return {"followups": []}
    lh.local.answers[INFERRED] = followups
    ext, _ = upload(lh, c, [f"{on(5)}提醒我看那本书"], datetime.now().astimezone() - timedelta(hours=1))
    transcribe_all(lh)
    screened(lh, ext)
    (msg,) = proactive(env, "memo")
    assert gone and "提醒你：看那本书（你没说“提醒我”，我听出来的）。" in msg["text"] and env.scalar(HOLDS_STUDY) is None
    assert env.scalar("SELECT count(*) FROM job_steps") == 0


# ───────────── 主动消息 ─────────────

def test_the_hours_of_one_day_of_the_week(lh, env):
    """「周末只在 10 点到 22 点找我」：周六 9 点半不说，21 点半说；周一照默认的 9–21 点。压住的那条依据说得出照的哪一条。"""
    c = lh.client()
    line = "周末只在早上 10 点到晚上 10 点找我"
    keep(lh, c, line, "周末每天最多找我 1 次")
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "那件事怎么样了？", "alert": "那件事"}
    d = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    while d.weekday() != 5:
        d += timedelta(days=1)
    a = inferred(env, "面试怎么样了", d.replace(hour=9, minute=5))
    lh.beat(d.replace(hour=9, minute=30))
    assert proactive(env, "followup") == []
    lh.beat(d.replace(hour=10, minute=10))
    held = {x["reminder_id"]: x for x in env.scalar("SELECT coalesce(json_agg(payload), '[]') FROM records WHERE kind = 'chat.decision'") if x["point"] == "held"}
    assert [m["reminder_id"] for m in proactive(env, "followup")] == [a] and held[a]["why"].endswith(f"09:05 就该说，按你的习惯「{line}」") and held[a]["detail"]["hours"] == [10, 22]
    b = inferred(env, "体检怎么样了", d.replace(hour=21, minute=20))
    lh.beat(d.replace(hour=21, minute=30))                                   # 在时段里，可周末一天只说一条
    held = {x["reminder_id"]: x for x in env.scalar("SELECT json_agg(payload) FROM records WHERE kind = 'chat.decision'") if x["point"] == "held"}
    assert held[b]["why"].endswith("今天已经说满 1 条，按你的习惯「周末每天最多找我 1 次」")
    mon = d + timedelta(days=2)
    lh.beat(mon.replace(hour=8, minute=30))
    assert len(proactive(env, "followup")) == 1
    lh.beat(mon.replace(hour=9, minute=10))
    assert [m["reminder_id"] for m in proactive(env, "followup")] == [a, b]


def test_the_days_he_wants_to_hear_nothing(lh, env):
    """「周末别主动找我」：周六到点的跟进压着，说得出是照哪一条；周一才问。"""
    c = lh.client()
    line = "周末别主动找我"
    keep(lh, c, "每天最多找我 5 次", line)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "那件事怎么样了？", "alert": "那件事"}
    d = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    while d.weekday() != 5:
        d += timedelta(days=1)
    a = inferred(env, "面试怎么样了", d.replace(hour=10, minute=5))
    lh.beat(d.replace(hour=10, minute=10))
    (held,) = [x for x in env.scalar("SELECT coalesce(json_agg(payload), '[]') FROM records WHERE kind = 'chat.decision'") if x["point"] == "held"]
    assert proactive(env, "followup") == [] and held["reminder_id"] == a
    assert held["chose"] == "留到能主动找你的那天再说" and held["why"] == f"这条 10:05 就该说，按你的习惯「{line}」一条都不主动说；你说了那天别主动找你，没照「每天最多找我 5 次」"
    lh.beat((d + timedelta(days=2)).replace(hour=9, minute=30))
    assert [m["reminder_id"] for m in proactive(env, "followup")] == [a]


# ───────────── 删除 ─────────────

def test_erasing_a_line_takes_the_reasons_that_quoted_it(lh, env):
    """彻底删没照的那一条：引着它的依据里也没有它了。"""
    c = lh.client()
    keep(lh, c, GEN, WEEKEND)
    (rid,) = remind(lh, c, "洗车", on(5))
    assert GEN in timed(c, rid)["why"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="h1"), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE %s", f"%{GEN}%") == 0
    assert at(env, rid) == "11:00" and c.memory()[0]["id"] == "h2"
    keep(lh, c, STUDY)
    (rid,) = remind(lh, c, "背单词", on(5), {"学习": "看不出"})
    assert "看不出算不算「学习」" in timed(c, rid)["why"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="h3"), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert env.scalar(HOLDS_STUDY) is None and at(env, rid) == "11:00"
