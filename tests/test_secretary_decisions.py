"""替你定的事（secretary/decisions.py，docs/秘书后台.md「它会替你定哪些事」）：每处一条决定记录（chat.decision），依据由程序定；
一轮回答的过程（GET 一轮的 explain）；GET /v1/decisions；口述备忘里明说的和听出来的分开；跟着对话、轮次、备忘、看清单删；
不进检索。真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端、APNs 是假服务。话全是编的。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import note
from test_secretary import ASKED, CHECK, FOLLOWUP, INFERRED, MEMO, Lh, uid
from test_secretary_memos import transcribe_all
from test_secretary_memos import upload as upload_memo
from test_secretary_proactive import inferred, proactive
from test_voice import FakeAsr

from local_helper import erase
from local_helper.secretary import decisions, memos
from local_helper.secretary.client import ApiError, follow
from local_helper.secretary.checklist import TEMPLATE


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


def rows(env, **where) -> list[dict]:
    """没删的决定记录（payload），按写的先后。"""
    sql = "".join(f" AND payload->>'{k}' = %s" for k in where)
    return env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.decision'"
                      f" AND erased_by IS NULL{sql}", *where.values())


def by_point(ds: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for d in ds:
        out.setdefault(d["point"], []).append(d)
    return out


def day_time(ms: int) -> str:
    return decisions.day_time(datetime.fromtimestamp(ms / 1000).astimezone(), datetime.now())


# ───────────── 聊天里明说的提醒（第 7、8 处） ─────────────

def test_asked_reminder_decisions_and_the_turn_explained(lh, env):
    """明说的提醒：为什么有（你说的，指到你那句话）、时间（你说的照你说的；只说了哪天，程序补 9 点是我自己定的）；
    没说清的不建，记一条“先问你”。提醒对象带 when、how；一轮的过程里说清筛没筛、建了什么。"""
    env.project()                                # 投影器都跑过了：没有查不全的地方
    c = lh.client()
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [
        {"what": "给张三打电话", "when": "明天上午 9 点", "repeat": None, "until": None},
        {"what": "交报告", "when": "下周三", "repeat": None, "until": None},
        {"what": "买菜", "when": None, "repeat": None, "until": None}]}
    lh.cloud.answers.append(["好的。"])
    conv, mid = uid(), uid()
    follow(c.send(conv, mid, "明天上午 9 点提醒我给张三打电话，下周三提醒我交报告，还有提醒我买菜"))
    got = c.decisions(conversation_id=conv, turn=1)
    assert got["freshness"] and got["more"] is False
    ds = by_point(got["decisions"])
    assert sorted(ds) == ["remind", "time", "unclear"] and len(ds["remind"]) == len(ds["time"]) == 2
    rem = {i["reminder"]["text"]: i["reminder"] for i in c.sync("0")["items"] if i["type"] == "reminder"}
    call, report = rem["给张三打电话"], rem["交报告"]
    assert call["when"] == "明天上午 9 点" and call["how"]["parsed_as"] == "明天上午9点" and call["how"]["rule"]
    # 第 7 处：你说的，指到你那句话；本地模型摘的，带提示词版本
    (r,) = [d for d in ds["remind"] if d["reminder_id"] == call["id"]]
    assert (r["basis"], r["by"], r["prompt"], r["refs"], r["turn"], r["chose"]) == (
        "said", "model", "asked-7", [{"kind": "chat.message", "id": mid}], 1, "建了提醒：给张三打电话")
    assert r["why"].startswith("你 ") and r["why"].endswith("说的那句话里要我提醒你")
    # 第 8 处：你说的时刻照你说的；只说了哪天：我定了上午 9:00
    (t1,) = [d for d in ds["time"] if d["reminder_id"] == call["id"]]
    assert (t1["basis"], t1["by"], t1["why"], t1["chose"]) == (
        "said", "code", "你说“明天上午 9 点”", f"定成 {day_time(call['due_ms'])}")
    (t2,) = [d for d in ds["time"] if d["reminder_id"] == report["id"]]
    assert t2["basis"] == "self" and t2["why"] == "你说“下周三”，没说几点，我定了上午 9:00"
    (u,) = ds["unclear"]
    assert (u["basis"], u["chose"], u["reminder_id"]) == ("said", "没建提醒「买菜」，先问你", None)
    # 按提醒取：这条的两条
    assert {d["point"] for d in c.decisions(reminder_id=call["id"])["decisions"]} == {"remind", "time"}
    # 一轮的过程
    detail = c.turn(conv, 1)
    assert detail["record"]["remind_check"] == {"ran": True, "because": "plan", "correct": None, "remember": None}
    explain = {s["title"]: s["lines"] for s in detail["explain"]}
    assert list(explain) == ["查资料", "整理", "换代号", "提醒", "记住", "发不发云端"]
    assert explain["发不发云端"] == ["这一轮的问题和资料里没认出你本人、家里人的健康、钱、身份和居留、官司和案底、宗教政治和性取向的事"]
    assert explain["记住"] == ["没有当成要记住的事：本地模型判断你这句话里没有以后一直用得上的事，话里也没有“记住”“以后都”这类字",
                             "发给云端的：关于你 0 条（只挑和这句话有关的）、你的习惯 0 条"]
    assert explain["查资料"][:3] == ["没定关键词，只按意思搜了你这句话", "没限定时间", "什么都没找到"]
    assert explain["提醒"][0] == "看了有没有要建的提醒：本地模型判断你要我到点提醒你"
    assert f"建了提醒：{day_time(call['due_ms'])}，给张三打电话" in explain["提醒"]
    assert "要提醒「买菜」，但没说清（没说时间），没建，先问你" in explain["提醒"]
    # 下一轮：上一轮有没说清的，照样筛；再下一轮不是提醒：“没有当成提醒”；再下一轮模型漏判、话里有“叫我”：照样筛
    lh.local.remind = False
    lh.local.answers[ASKED] = {"reminders": []}
    lh.cloud.answers += [["嗯。"], ["好。"], ["行。"]]

    def reminds(turn: int) -> tuple[dict, list[str]]:
        d = c.turn(conv, turn)
        return {k: d["record"]["remind_check"][k] for k in ("ran", "because")}, {s["title"]: s["lines"] for s in d["explain"]}["提醒"]
    follow(c.send(conv, uid(), "谢谢"))
    assert reminds(2) == ({"ran": True, "because": "pending"},
                          ["看了有没有要建的提醒：上一句要提醒的事没说清时间，这一句可能补上了", "看了一遍，没有要建的提醒"])
    follow(c.send(conv, uid(), "好的"))
    check, lines = reminds(3)
    assert check == {"ran": False, "because": None} and lines[0].startswith("没有当成提醒")
    follow(c.send(conv, uid(), "到时候叫我一声"))
    assert reminds(4)[1] == ["看了有没有要建的提醒：话里有“提醒我”这类字", "看了一遍，没有要建的提醒"]


def test_explain_materials_codes_secrets_and_refusal():
    """一轮的过程：找到几条、用了几条（每条的类别和时间）；新换了几个代号；删了哪类密钥几处（不写密钥本身）；没发出去的原因。"""
    rec = {"turn": 2, "plan": {"keywords": ["预算"], "from": "2026-12-08T00:00:00+00:00", "to": None, "remind": False},
           "found": [{"kind": "screen.segment", "seq": 1, "t": "2026-12-08T13:00:00+00:00"},
                     {"kind": "email", "seq": 2, "t": "2026-12-08T14:30:00+00:00"},
                     {"kind": "screen.segment", "seq": 3, "t": "2026-12-08T15:00:00+00:00"}],
           "found_total": 5, "rewritten": "预算表最后改到哪一版", "picked": ["12 月 8 日在邮件里说到预算表 v3"],
           "codes": [{"code": "<人物1>", "turn": 1}, {"code": "<公司1>", "turn": 2}],
           "removed": [{"type": "github-pat", "chars": 40}, {"type": "github-pat", "chars": 40}],
           "caught": [{"value": "编的名字", "code": "<人物2>", "found": "编的名字"}],
           "scan": {"listed": [{"text": "编的简称", "type": "公司"}], "dropped": [],
                    "replaced": [{"value": "编的公司", "code": "<公司1>", "found": "编的简称"}]},
           "error": "Refused: 外发全文 31000 字，超过上限 30000", "remind_check": {"ran": False, "because": None}}
    out = {s["title"]: s["lines"] for s in decisions.explain(rec, None, None)}
    hm = [f"{datetime.fromisoformat(f['t']).astimezone():%m-%d %H:%M}" for f in rec["found"]]
    assert out["查资料"][0] == "搜的词：预算" and out["查资料"][1].endswith(" 以后")
    assert out["查资料"][2] == "找到 5 条，用了 3 条（资料最多给本地模型 2 万字，装不下的没用上）"
    assert out["查资料"][3:] == [f"屏幕片段 2 条：{hm[0]}、{hm[2]}", f"邮件 1 条：{hm[1]}"]
    assert out["整理"] == ["问题改写成：预算表最后改到哪一版", "留下 1 条资料，用本地模型自己的话压缩过：",
                         "· 12 月 8 日在邮件里说到预算表 v3"]
    assert out["换代号"] == ["这一轮新换了 1 个代号，连同前几轮一共 2 个",
                          "删了 github-pat 2 处（发出去的是“[已删除的密钥]”）", "发出前最后一查又拦下 1 处，换成了代号",
                          "发出前本地模型再看了一遍，又换了 1 处", "没发出去：外发全文 31000 字，超过上限 30000"]
    assert "编的名字" not in str(out) and "编的简称" not in str(out)


def test_explain_says_what_was_not_searched():
    """没查全的地方、没说上午下午时中间没查的那一段，写在“查资料”里。"""
    rec = {"turn": 1, "plan": {"keywords": [], "from": "2026-12-08T03:00:00+00:00", "to": "2026-12-08T16:00:00+00:00", "said": "昨天三点",
                               "gap": ["2026-12-08T04:00:00+00:00", "2026-12-08T15:00:00+00:00"]}, "found": [], "missing": ["按意思搜这次没做成"]}
    lines = decisions.explain(rec, None, None)[0]["lines"]
    assert lines[1] == "时间：12 月 8 日 03:00 到 12 月 8 日 16:00（没说上午还是下午，中间 12 月 8 日 04:00 到 12 月 8 日 15:00 没查）（照你说的「昨天三点」算的）"
    assert lines[2:] == ["没查全：按意思搜这次没做成", "什么都没找到"]


# ───────────── 推断的跟进（第 9、10、11 处） ─────────────

def test_followup_decisions_closed_and_held(lh, env):
    """跟进：我自己要跟进的（起因指到你那句话），时间是模型挑的档；到点看了后来的消息认为办了：悄悄完成，指到看过的消息；
    该说的时候不在 9–21 点：等到时段开始，和消息一起写一条；今天说满了：第一次压住时写一条，不重复写。"""
    c = lh.client()
    lh.local.answers[INFERRED] = {"followups": [{"what": "报告交了没有", "when": "明天上午"}]}
    lh.cloud.answers.append(["加油。"])
    conv, mid = uid(), uid()
    follow(c.send(conv, mid, "下周三要交报告，还没开始写"))
    rid = lh.wait(lambda: env.scalar("SELECT reminder_id FROM chat_reminders WHERE origin = 'inferred'"))
    ds = by_point(lh.wait(lambda: len(rows(env, reminder_id=rid)) == 2 and rows(env, reminder_id=rid)))
    (f,) = ds["followup"]
    assert (f["basis"], f["by"], f["prompt"], f["refs"]) == ("self", "model", "inferred-6", [{"kind": "chat.message", "id": mid}])
    assert f["why"].startswith("你没让我提醒，是我自己要跟进的。起因：你 ") and f["why"].endswith("说的那句话")
    (t,) = ds["time"]
    assert (t["basis"], t["by"]) == ("self", "model") and t["why"].startswith("你没说什么时候问，我挑了“明天上午”")
    # 第 10 处：后来说了已经交了：悄悄完成，指到看过的消息
    lh.cloud.answers.append(["好的"])
    later = uid()
    follow(c.send(conv, later, "报告交了"))
    # 等这一轮找完跟进再到点：不然它晚到时，同一件事已经标完成，会再记一条
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'") == 2)
    lh.local.answers[FOLLOWUP] = {"done": True, "message": "", "alert": ""}
    due = datetime.fromtimestamp(env.scalar("SELECT due_ms FROM chat_reminders WHERE reminder_id = %s", rid) / 1000)
    lh.beat(due.astimezone().replace(hour=10))
    (closed,) = rows(env, point="closed")
    assert (closed["basis"], closed["reminder_id"], closed["by"]) == ("found", rid, "model")
    assert {"kind": "chat.message", "id": later} in closed["refs"] and "报告交了" not in closed["why"]
    # 第 11 处：22:10 到点，等到第二天 9:00 才说
    day = datetime.now().astimezone().replace(hour=22, minute=10, second=0, microsecond=0) + timedelta(days=2)
    late = inferred(env, "面试怎么样了", day, conv)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "面试怎么样？", "alert": "面试"}
    lh.beat((day + timedelta(days=1)).replace(hour=9, minute=0))
    (m,) = proactive(env, "followup")
    (h,) = rows(env, point="held")
    assert (h["reminder_id"], h["message_id"], h["basis"], h["detail"]["kind"]) == (late, m["message_id"], "self", "window")
    assert h["chose"] == "等到了 09:00 才说" and h["why"].endswith("22:10 就该说，按“只在 9–21 点说”的默认规矩")
    assert [d["point"] for d in c.decisions(message_id=m["message_id"])["decisions"]] == ["held"]
    # 今天说满了：第 4 条压住，写一条；同一天再心跳不再写；第二天说了，消息下面看得到压住的那条
    morning = (day + timedelta(days=3)).replace(hour=10, minute=0)
    rids = [inferred(env, f"第 {i} 件事", morning - timedelta(hours=1, minutes=i), conv) for i in range(4)]
    lh.beat(morning)
    lh.beat(morning + timedelta(minutes=30))
    quota = rows(env, point="held")[1:]
    assert [(q["reminder_id"], q["detail"]["kind"]) for q in quota] == [(rids[0], "quota")]
    assert quota[0]["why"].endswith("今天已经说满 3 条，按“每天最多说 3 条”的默认规矩")
    lh.beat(morning + timedelta(days=1))
    last = [x for x in proactive(env, "followup") if x["reminder_id"] == rids[0]][0]
    assert "held" in {d["point"] for d in c.decisions(message_id=last["message_id"])["decisions"]}
    assert len(rows(env, point="held")) == 2


# ───────────── 检查清单（第 12 处） ─────────────

def test_checklist_told_and_quiet(lh, env, tmp_path):
    """说了的：一条决定记录，和消息一起写，指到那次看清单的留底。没什么要说的：不写记录，读的时候按天、按项合成一条。"""
    c = lh.client()
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每 30 分钟：快递到了没有\n"))
    t = datetime.now().astimezone().replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    lh.local.answers[CHECK] = {"tell": True, "message": "快递到驿站了。", "alert": "快递到了"}
    lh.beat(t)
    (m,) = proactive(env, "heartbeat")
    (told,) = rows(env)
    audit = env.scalar("SELECT ext_id FROM records WHERE kind = 'audit.check'")
    assert (told["point"], told["basis"], told["message_id"], told["refs"]) == (
        "told", "found", m["message_id"], [{"kind": "audit.check", "id": audit}])
    assert told["why"] == "从你的资料里找到的：没查到资料" and told["check_id"] == m["check_id"]
    assert [d["point"] for d in c.decisions(message_id=m["message_id"])["decisions"]] == ["told"]
    # 三次没什么要说：决定记录不多一条；列表里这一天这一项合成一条，次数 3
    lh.local.answers[CHECK] = {"tell": False, "message": "", "alert": ""}
    for k in range(1, 4):
        lh.beat(t + timedelta(minutes=30 * k))
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.decision'") == 1
    lst = c.decisions()["decisions"]
    assert [d["point"] for d in lst] == ["quiet", "told"]
    q = lst[0]
    assert q["count"] == 3 and q["basis"] == "found" and q["chose"] == f"{t.month} 月 {t.day} 日看了「快递到了没有」3 次，没什么要说"
    # 第二天的另成一条；只看它自己定的也有它们（从资料里找到的）
    lh.beat(t + timedelta(days=1))
    assert [d["point"] for d in c.decisions()["decisions"]] == ["quiet", "quiet", "told"]
    assert [d["count"] for d in c.decisions(mine=True)["decisions"]] == [1, 3, 1]
    # 翻页：before 是上一页最后一条的 seq
    first = c.decisions(limit=1)
    assert first["more"] is True and len(first["decisions"]) == 1
    rest = c.decisions(before=first["decisions"][0]["seq"])["decisions"]
    assert [d["point"] for d in rest] == ["quiet", "told"]


# ───────────── 口述备忘（第 15、16 处） ─────────────

def test_memo_asked_and_heard_are_told_apart(lh, env):
    """备忘里说了“提醒我”的是明说的（asked，依据是你说的，指到那条备忘第几秒）；只说了几点要做什么的是听出来的
    （heard，我自己定的），到点一样发。录的时候说的时刻转出来时已经过了：怎么处理的另写一条。"""
    c = lh.client()

    def answer(prompt: str) -> dict:
        if "交报告" in prompt:
            return {"reminders": [{"type": 1, "what": "交报告", "when": "明天上午九点", "repeat": None, "until": None},
                                  {"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
        return {"reminders": [{"type": 2, "what": "交水电费", "when": "明天上午十点", "repeat": None, "until": None}]}
    lh.local.answers[MEMO] = answer
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload_memo(lh, c, ["提醒我明天上午九点交报告", "明天下午三点去看牙"], t)
    transcribe_all(lh)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders") == 2)
    rs = {r["text"]: r for r in env.scalar("SELECT json_agg(r) FROM chat_reminders r")}
    assert (rs["交报告"]["origin"], rs["去看牙"]["origin"]) == ("asked", "heard")
    seq = env.scalar("SELECT max(seq) FROM records WHERE kind = 'voice.memo' AND ext_id = %s", ext)
    ds = by_point(rows(env))
    (r,), (h,) = ds["remind"], ds["heard"]
    assert (r["basis"], r["refs"], r["memo"]["at_s"]) == ("said", [{"kind": "voice.memo", "id": ext, "seq": seq, "at_s": 1.0}], 1.0)
    assert (h["basis"], h["refs"][0]["at_s"], h["prompt"]) == ("self", 6.0, memos.PROMPT_VERSION)
    assert h["why"].startswith("你没说“提醒我”，是我从你 ") and h["why"].endswith("录的口述备忘里听出来的：你说了这个时候要做这件事")
    assert {d["basis"] for d in ds["time"]} == {"said"}
    (msg,) = lh.wait(lambda: proactive(env, "memo"))
    assert "去看牙（你没说“提醒我”，我听出来的）" in msg["text"] and "交报告。" in msg["text"]
    # “记下了什么”那条消息下面：从这条备忘定的几处
    assert {d["point"] for d in c.decisions(message_id=msg["message_id"])["decisions"]} == {"remind", "heard", "time"}
    # 听出来的到点照发
    c.reminder(rs["去看牙"]["reminder_id"], due_ms=int(time.time() * 1000) + 300)
    lh.wait(lambda: [p for p in proactive(env, "reminder") if p["reminder_id"] == rs["去看牙"]["reminder_id"]])
    # 说的时刻到现在已经过了：一次性的不建（unclear）；重复的从下一次开始，写一条 late
    old = datetime.now().astimezone() - timedelta(days=3)
    lh.local.answers[MEMO] = {"reminders": [
        {"type": 2, "what": "交水电费", "when": "明天上午十点", "repeat": None, "until": None},
        {"type": 2, "what": "浇花", "when": "上午十点", "repeat": "每天", "until": None}]}
    upload_memo(lh, c, ["明天上午十点交水电费，每天上午十点浇花"], old)
    transcribe_all(lh)
    (late,) = lh.wait(lambda: rows(env, point="late"))
    assert late["basis"] == "self" and "照你说的第一次" in late["chose"] and "已经过了，从下一次" in late["chose"]
    assert late["memo"]["seq"] != seq and late["why"].startswith("你 ") and "录的口述备忘" in late["why"]
    (u,) = rows(env, point="unclear")
    assert "交水电费" in u["chose"] and "已经过了，我不替你挪到别的时候" in u["why"]


def test_memo_origin_is_decided_by_code():
    """明说的还是听出来的：模型标成第 1 种（他要你提醒的），并且说这件事的那一段里有“提醒我”“记一下”这类字，两样都要；
    只有字（「医生提醒我下周复查」是别人的安排）、只有模型说是第 1 种、找不到那一段，都算听出来的。"""
    chunk = memos.chunks([{"start": 1.0, "end": 3, "text": "记一下，周五上午交房租"},
                          {"start": 6.0, "end": 8, "text": "周六下午去爬山"},
                          {"start": 9.0, "end": 11, "text": "医生提醒我下周三上午复查"}])[0]
    assert memos.origin_of(chunk, {"type": 1, "what": "交房租", "when": "周五上午", "repeat": None}) == "asked"
    assert memos.origin_of(chunk, {"type": 1, "what": "去爬山", "when": "周六下午", "repeat": None}) == "heard"
    assert memos.origin_of(chunk, {"type": 2, "what": "复查", "when": "下周三上午", "repeat": None}) == "heard"
    assert memos.origin_of(chunk, {"type": 1, "what": "别的", "when": None, "repeat": None}) == "heard"


# ───────────── 删除 ─────────────

def test_decisions_go_with_the_conversation_turns_memo_and_check(lh, env, tmp_path):
    """删整个对话：它的决定记录都删。带 --turns 删到某一轮：那一轮起的删，前面的留着。删一条备忘：从它定的删。
    看清单的那一次被删：它那条“告诉了你”也删。"""
    c = lh.client()
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": "给张三打电话", "when": "明天上午9点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers += [["好的。"], ["好的。"]]
    conv = uid()
    follow(c.send(conv, uid(), "明天上午9点提醒我给张三打电话，下午还有个面试"))
    lh.wait(lambda: len(rows(env, conversation_id=conv)) == 4)
    # 第 2 轮查到一条笔记，也建一条提醒
    env.w.upload([note("n1", "暗号甲乙丙", "2026-12-01T08:00:00")])
    env.project()
    lh.local.keywords = ["暗号甲乙丙"]
    lh.local.answers[ASKED] = {"reminders": [{"what": "对暗号甲乙丙", "when": "明天下午3点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": []}
    follow(c.send(conv, uid(), "明天下午3点提醒我对暗号甲乙丙"))
    lh.wait(lambda: len(rows(env, conversation_id=conv)) == 6)
    lh.local.keywords, lh.local.remind = [], False
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime(2026, 12, 1, 7, 59, tzinfo=timezone.utc),
                                                       datetime(2026, 12, 1, 8, 1, tzinfo=timezone.utc),
                                                       source="iphone:notes", turns=True), by="测试", screenpipe=None)
    left = rows(env, conversation_id=conv)
    assert len(left) == 4 and {d["turn"] for d in left} == {1}
    assert c.decisions(conversation_id=conv, turn=2)["decisions"] == []
    # 整个对话
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    assert rows(env, conversation_id=conv) == [] and c.decisions(conversation_id=conv)["decisions"] == []
    # 一条备忘
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload_memo(lh, c, ["明天下午三点去看牙"], t)
    transcribe_all(lh)
    lh.wait(lambda: len(rows(env)) == 2)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1),
                                                       source="iphone:voice"), by="测试", screenpipe=None)
    assert rows(env) == []
    # 看清单用到的那条被删（--turns）：那一次的留底、消息、“告诉了你”都删
    t = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)          # 头一次看，只看一个周期以内的
    env.w.upload([note("n2", "暗号丁戊己", t.strftime("%Y-%m-%dT%H:%M:%S"))])
    env.project()
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每周：暗号变了没有\n"))
    lh.local.keywords = ["暗号丁戊己"]
    lh.local.answers[CHECK] = {"tell": True, "message": "暗号变了。", "alert": "暗号"}
    lh.beat(datetime.now().astimezone().replace(hour=12) + timedelta(days=1))
    assert [d["point"] for d in rows(env)] == ["told"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1),
                                                       source="iphone:notes", turns=True), by="测试", screenpipe=None)
    assert rows(env) == []


# ───────────── 不进检索、接口 ─────────────

def test_decisions_stay_out_of_search(lh, env):
    c = lh.client()
    lh.local.remind = True
    lh.local.answers[ASKED] = {"reminders": [{"what": "给张三打电话", "when": "明天上午 9 点", "repeat": None, "until": None},
                                             {"what": "买菜", "when": None, "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    lh.cloud.answers.append(["好的。"])
    follow(c.send(uid(), uid(), "明天上午 9 点提醒我给张三打电话，还要提醒我买菜，下午面试"))
    lh.wait(lambda: len(rows(env)) == 5)
    env.project()
    for sql in ("SELECT count(*) FROM search_docs WHERE kind = 'chat.decision'",
                "SELECT count(*) FROM chunks WHERE kind = 'chat.decision'",
                "SELECT count(*) FROM ts_points t JOIN records r ON r.seq = t.record_seq WHERE r.kind = 'chat.decision'"):
        assert env.scalar(sql) == 0, sql
    assert all(r["kind"] != "chat.decision" for r in env.r.get("/v1/search", q="提醒", mode="keyword")["results"])
    # 也不进同步（App 用 GET /v1/decisions 取）
    assert all(i["type"] != "decision" for i in c.sync("0")["items"])


def test_bad_queries(lh):
    c = lh.client()
    for body in ({"turn": 1}, {"reminder_id": "a", "message_id": "b"}, {"limit": 0}, {"limit": decisions.MAX + 1},
                 {"mine": "yes"}, {"before": "3"}, {"what": 1}, {"conversation_id": "c", "turn": 0}):
        with pytest.raises(ApiError) as e:
            c.call("GET", "/v1/decisions", body)
        assert e.value.status == 400, body


def test_hold_slot():
    t = datetime(2026, 12, 9, 22, 10).astimezone()
    assert decisions.hold_slot(t) == t.replace(minute=30)
    assert decisions.hold_slot(t.replace(minute=30)) == t.replace(minute=30)
    assert decisions.hold_slot(t.replace(minute=30, second=5)) == t.replace(hour=23, minute=0)
