"""秘书记住的事（secretary/memory.py，docs/秘书后台.md「它记住什么」）：从你说的话里记、撤销、冲突和重复、
两个文件读回、App 里那一页、发云端换代号、习惯带进本地的提示词、删除、本机的只读工具。真的 uvicorn + 真的数据库 + 参考客户端；
本地模型、云端是假服务。话、名字、号码全是编的。"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest
from conftest import note
from test_mcp_server import call_tools
from test_secretary import ASKED, DECIDE, FILL, INFERRED, REMEMBER, Lh, uid

from local_helper import erase, gateway, sensitive
from local_helper.pseudonym import normalize
from local_helper.inference import profile
from local_helper.secretary import HABIT, decisions, followups, heartbeat, memory, memos, rules, standing, why
from local_helper.secretary.client import ApiError, follow


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def default_stamp(lh, task):
    version = profile("default").version
    assert lh.app.assistant.policy.version == version
    return f"{task}-{version}"


def vals(*values: tuple[str, ...]) -> list[dict]:
    """一句里要换代号的值：（值，类别，是他的谁）。是谁只有人名的写，没写的是 None。"""
    return [{"value": v, "type": t, **({"who": who[0] if who else None} if t == "人物" else {})} for v, t, *who in values]


def fact(line: str, section: str, *values: tuple[str, ...], same=None, replaces=None) -> dict:
    return {"type": "fact", "line": line, "section": section, "values": vals(*values),
            "same": same, "replaces": replaces}


def habit(line: str, *values: tuple[str, str]) -> dict:
    return {"type": "habit", "line": line, "section": None, "values": vals(*values),
            "same": None, "replaces": None}


def say(lh, c, text: str, items: list[dict], conv: str | None = None, answer: str = "好的。") -> tuple[str, dict]:
    """说一句要记的话（定查什么判断要记，摘出 items），答完。返回（对话，follow 的结果）。"""
    def decide(prompt):
        context = json.loads("{" + prompt.split("\n{")[-1])["input"]
        visible = context.get("page", {}).get("items", context["memory"])
        versions = {x["id"]: x["version"] for x in visible}
        need = [x["replaces"] for x in items if x.get("replaces")]
        if "page" not in context and set(need) - versions.keys():
            return {"actions": [], "question": None, "read": {"resource":"memory", "ids":need}}
        return {"actions": [dict(tool="remember", line=x["line"], kind=x.get("kind", x["type"]), replaces=x.get("replaces"),
                                 rule={k:v for k,v in x.get("rule", {}).items() if v is not None} or None,
                                 version=versions.get(x.get("replaces")), starts=x.get("starts"), ends=x.get("ends"),
                                 enforcement=x.get("enforcement"), deny=x.get("deny"),
                                 section=x.get("section"), values=x.get("values")) for x in items], "question": None, "supplement": True}
    lh.local.plan = decide
    lh.cloud.answers.append(reply := [answer])
    conv = conv or uid()
    got = follow(c.send(conv, uid(), text))
    unasked(lh, reply)
    lh.local.plan = {"actions": [], "question": None}
    assert got["end"]["type"] == "done", got["end"]
    return conv, got


def unasked(lh, reply: list[str]) -> None:
    """备好的回答云端没被问到（程序的话就是整个回答）：不留给下一轮。"""
    lh.cloud.answers[:] = [x for x in lh.cloud.answers if x is not reply]


def ask(lh, c, text: str, conv: str | None = None, answer: str = "好的。") -> tuple[str, dict]:
    lh.cloud.answers.append(reply := [answer])
    conv = conv or uid()
    got = follow(c.send(conv, uid(), text))
    unasked(lh, reply)
    assert got["end"]["type"] == "done", got["end"]
    return conv, got


def picks_all_facts(text: str) -> dict:
    """挑资料：给了关于你的事就全挑上。"""
    m = re.search(r"他让你记着的关于他的事（编号：一句）：\n<<<\n(.*?)\n>>>", text, re.S)
    q = text.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
    return {"materials": [], "question": q, "entities": [],
            **({"facts": [x.split("：", 1)[0] for x in m.group(1).splitlines()]} if m else {})}


def fill_from(known: dict[str, str]):
    """填 values：每一行里出现的 known 的值（值 → 类别）。"""
    def answer(prompt: str) -> dict:
        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        out = []
        for x in body.splitlines():
            mid, line = x.split("：", 1)
            extra = {"rule": rules.NONE, "terms": standing.NONE} if "- terms" in prompt else {}
            out.append({"id": mid, "values": vals(*((v, t) for v, t in known.items() if v in line)), **extra})
        return {"lines": out}
    return answer


def heads(env) -> dict[str, dict]:
    """每一条记住的事的当前版本（没删的）。"""
    with env.pool.connection() as conn:
        return {e["id"]: e for e in memory.heads(conn)}


def versions(env, mid: str) -> int:
    return env.scalar("SELECT count(*) FROM records WHERE ext_id = %s AND kind IN ('chat.fact', 'chat.habit')"
                      " AND erased_by IS NULL", mid)


def mem_items(c, after: str = "0") -> list[dict]:
    return [i["memory"] for i in c.sync(after)["items"] if i["type"] == "memory"]


def found(text: str, literal: str, tail: str = ""):
    """发给云端的都规范化过（全角标点换成半角）：literal 照样规范化，后面接正则 tail。"""
    return re.search(re.escape(normalize(literal)) + tail, text)


def explain(c, conv: str, turn: int) -> dict[str, list[str]]:
    return {s["title"]: s["lines"] for s in c.turn(conv, turn)["explain"]}


# ───────────── 从你说的话里记、撤销 ─────────────

def test_said_fact_is_recorded_shown_and_undone(lh, env):
    """说了一件关于自己的事：记进总账（你说的，指到那一轮）、写进 关于我.md、那一轮下面有“记下了”（同步里的 memory），
    一轮的过程里写着；云端从备注里知道记下了（换了代号）；记一条决定（依据是你说的）。撤销：标成不用了，文件里没了。"""
    c = lh.client()
    about, habits = Path(lh.settings.about_me), Path(lh.settings.habits)
    conv, got = say(lh, c, "记住，我妈叫王芳", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))])
    assert got["text"].split("\n\n")[-1] == "> 好的。" and "已记下 f1" in got["end"]["message"]["text"]
    (e,) = heads(env).values()
    assert (e["id"], e["line"], e["section"], e["status"], e["origin"]["by"], e["values"]) == (
        "f1", "妈妈叫王芳", "家人和朋友", "active", "said", [{"value": "王芳", "type": "人物", "who": None}])
    assert e["said_in"]["conversation_id"] == conv and e["said_in"]["turn"] == 1
    text = about.read_text()
    assert text.startswith("> 秘书记着的关于你的事") and "## 家人和朋友\n\n- 妈妈叫王芳 ^f1\n" in text
    assert memory.parse(habits.read_text()) == []
    (m,) = mem_items(c)
    assert {k: m[k] for k in ("id", "kind", "line", "status", "origin", "conversation_id", "turn")} == {
        "id": "f1", "kind": "fact", "line": "妈妈叫王芳", "status": "active", "origin": "said", "conversation_id": conv,
        "turn": 1}
    ex = explain(c, conv, 1)["记住"]
    assert ex[:2] == ["看了有没有要记住的事：" + decisions.BECAUSE_REMEMBER["agent"], "记下了（关于你）：妈妈叫王芳"]
    assert ex[-1] == "发给云端的：关于你 0 条（只挑和这句话有关的）、你的习惯 0 条"
    body = json.dumps(lh.cloud.bodies[-1], ensure_ascii=False)
    assert "王芳" not in body and "已记下记忆" in body and "f1" not in body and re.search(r"<人物\d+>", body)
    (d,) = [d for d in c.decisions(conversation_id=conv, turn=1)["decisions"] if d["point"] == "remember"]
    assert (d["basis"], d["memory_id"], d["chose"]) == ("said", "f1", "记下了（关于你）：妈妈叫王芳")
    assert {"kind": "chat.fact", "id": "f1"} in [{k: r[k] for k in ("kind", "id")} for r in d["refs"]]
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.remember'")
    assert (audit["because"], audit["made"], audit["prompt"]) == ("agent", [{"id": "f1", "replaced": None}], default_stamp(lh, "decide"))
    assert "王芳" not in json.dumps(audit, ensure_ascii=False)          # 留底只记编号

    cursor = c.sync("0")["cursor"]
    out = c.undo("f1")
    assert (out["status"], out["removed_by"]) == ("removed", "undo")
    assert "妈妈叫王芳" not in about.read_text()
    assert heads(env)["f1"]["status"] == "removed" and versions(env, "f1") == 2
    assert [(m["id"], m["status"]) for m in mem_items(c, cursor)] == [("f1", "removed")]
    assert c.undo("f1")["status"] == "removed"   # 再点一次：原样
    assert versions(env, "f1") == 2
    with pytest.raises(ApiError) as e:
        c.call("PATCH", "/v1/memory/f1", {"status": "active"})
    assert e.value.status == 400
    with pytest.raises(ApiError) as e:
        c.undo("f9", "没有这一条")
    assert e.value.status == 404


def test_conflict_replaces_and_repeat_adds_a_version(lh, env):
    """冲突的（住在伦敦 → 搬到曼城）：旧的标成被换掉（留着），建新的；意思一样的：不新建，加一版（保留原始来源，更新最近一次发言），
    备注说以前就记着。
    撤销新的那条：旧的回到在用。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    conv, _ = say(lh, c, "我住在伦敦", [fact("住在伦敦", "住处和联系方式", ("伦敦", "地点"))])
    _, replaced = say(lh, c, "我搬到曼城了", [fact("住在曼城", "住处和联系方式", ("曼城", "地点"), replaces="f1")], conv)
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["replaced_by"], h["f2"]["status"]) == ("replaced", "f2", "active")
    assert "住在伦敦" not in about.read_text() and "- 住在曼城 ^f2" in about.read_text()
    assert explain(c, conv, 2)["记住"][1] == "记下了（关于你）：住在曼城，换掉了以前记的「住在伦敦」"
    assert "替换了 f1" in replaced["text"] and "替换了原记录" in sent(lh) and "f1" not in sent(lh) and "伦敦" not in sent(lh) and "曼城" not in sent(lh)
    (d,) = [d for d in c.decisions(conversation_id=conv, turn=2)["decisions"] if d["point"] == "remember"]
    assert d["chose"] == "记下了（关于你）：住在曼城，换掉了以前记的「住在伦敦」"
    # 一样的话再说两遍（一字不差；只差空白和标点）：都不新建，各加一版，原始来源独立于最新发言
    say(lh, c, "我住在曼城", [fact("住在曼城", "住处和联系方式", ("曼城", "地点"))], conv)
    _, repeated = say(lh, c, "我住在 曼城。", [fact("住在曼城", "住处和联系方式", ("曼城", "地点"))], conv)
    assert set(heads(env)) == {"f1", "f2"} and versions(env, "f2") == 3
    assert (heads(env)["f2"]["origin"]["turn"], heads(env)["f2"]["said_in"]["turn"]) == (2, 4)
    assert explain(c, conv, 4)["记住"][1] == "以前就记着（关于你）：住在曼城"
    assert "已有相同记忆 f2" in repeated["text"] and "已有相同记忆" in sent(lh) and "f2" not in sent(lh) and "曼城" not in sent(lh)
    # 撤销曼城：伦敦回来
    c.undo("f2")
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["replaced_by"], h["f2"]["status"]) == ("active", None, "removed")
    assert "- 住在伦敦 ^f1" in about.read_text() and "住在曼城" not in about.read_text()
    # 模型把 same 和 replaces 都写成同一条（真模型上见过）：当成换掉，新说法不丢
    say(lh, c, "我搬到利兹了", [fact("住在利兹", "住处和联系方式", ("利兹", "地点"), same="f1", replaces="f1")], conv)
    h = heads(env)
    assert (h["f1"]["status"], h["f1"]["replaced_by"], h["f3"]["line"]) == ("replaced", "f3", "住在利兹")


@pytest.mark.parametrize("a, b, same", [
    ("对花生过敏", "对花生过敏。", True), ("妈妈叫王芳,生日 3 月 5 日", "妈妈叫王芳，生日3月5日", True), ("每天 8:30 起床", "每天 8：30 起床！", True),
    ("对花生过敏", "对花生不过敏", False), ("每天喝 1.5 升水", "每天喝 15 升水", False), ("每天 8:30 起床", "每天 830 起床", False),
    ("用 C 写", "用 C++ 写", False), ("近视 -3 度", "近视 3 度", False), ("住在曼城", "现居曼城", False)])
def test_two_lines_are_the_same_only_without_spaces_and_marks(a, b, same):
    assert memory.alike(a, b) is memory.alike(b, a) is same


def test_not_quite_the_same_replaces_what_was_there(lh, env):
    """模型说和以前那条一样，可两句不是一样的字（「对花生过敏」「对花生不过敏」）：新说的记下来，旧的标成被换掉，备注、决定都说换掉了哪一条。
    模型说的那一条已经不在用了：照新的记。"""
    c, about = lh.client(), Path(lh.settings.about_me)
    conv, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    _, replaced = say(lh, c, "我现在对花生不过敏了", [fact("对花生不过敏", "健康", replaces="f1")], conv)
    h = heads(env)
    assert {k: (e["line"], e["status"], e["replaced_by"]) for k, e in h.items()} == {
        "f1": ("对花生过敏", "replaced", "f2"), "f2": ("对花生不过敏", "active", None)}
    assert "- 对花生不过敏 ^f2" in about.read_text() and "对花生过敏" not in about.read_text()
    note = lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert "已记下 f2" in replaced["text"] and "替换了 f1" in replaced["text"]
    assert "已记下记忆" in note and "替换了原记录" in note and not any(s in note for s in ("f1", "f2", "以前就记着"))
    assert explain(c, conv, 2)["记住"][1] == "记下了（关于你）：对花生不过敏，换掉了以前记的「对花生过敏」"
    say(lh, c, "又过敏了，一点都不能吃", [fact("对花生又过敏了", "健康", replaces="f2"), fact("花生一点都不能吃", "健康")], conv)       # 两件都指着同一条
    h = heads(env)
    assert [(h[k]["status"], h[k]["replaced_by"]) for k in ("f2", "f3", "f4")] == [("replaced", "f3"), ("active", None), ("active", None)]


# ───────────── 两个文件 ─────────────

def test_file_edits_become_versions_and_nothing_he_wrote_is_lost(lh, env):
    """在 关于我.md、我的习惯.md 里改字 → 一版“你亲手改的”；删行 → 不用了（你删的）；没编号的新行 → 新的一条（你亲手写的），
    在哪一节就记在哪一节（自己加的标题也行）。读回以后重写文件、补上编号；他写的每一句都还在。亲手写的等本地模型填好
    要换代号的值。"""
    c = lh.client()
    about, habits = Path(lh.settings.about_me), Path(lh.settings.habits)
    say(lh, c, "记住：我妈叫王芳，我对花生过敏",
        [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物")), fact("对花生过敏", "健康")])
    text = about.read_text()
    assert "- 妈妈叫王芳 ^f1" in text and "- 对花生过敏 ^f2" in text
    text = (text.replace("- 妈妈叫王芳 ^f1", "- 妈妈叫王芳，生日是 3 月 5 日 ^f1")
            .replace("- 对花生过敏 ^f2\n", "")
            .replace("## 身份\n", "## 身份\n\n- 护照号 E12345678\n")
            .replace("> 秘书记着", "随手写的一句，没有列表记号\n> 秘书记着", 1)
            + "\n## 宠物\n\n* 猫叫咪咪\n1. 车牌 AB12 CDE ^f99\n")
    about.write_text(text)
    habits.write_text(habits.read_text() + "- 邮件都用英文回\n- 给王芳的消息都用中文\n")
    lh.local.answers[FILL] = fill_from({"王芳": "人物", "3 月 5 日": "日期", "E12345678": "证件"})
    lh.beat()                                    # 心跳先读回
    h = heads(env)
    assert (h["f1"]["line"], h["f1"]["origin"]["by"], h["f1"]["cause"]["by"]) == ("妈妈叫王芳，生日是 3 月 5 日", "edited", "fill")
    assert h["f1"]["values"] == [{"value": "王芳", "type": "人物", "who": None}, {"value": "3 月 5 日", "type": "日期"}]
    assert (h["f2"]["status"], h["f2"]["removed_by"]) == ("removed", "file")
    new = {e["line"]: e for e in h.values() if e["origin"]["by"] == "written"}
    assert {k: (e["kind"], e["section"]) for k, e in new.items()} == {
        "随手写的一句，没有列表记号": ("chat.fact", None),      # 第一行不是 > 开头：当成一条，说明那一行照旧跳过
        "护照号 E12345678": ("chat.fact", "身份"), "猫叫咪咪": ("chat.fact", "宠物"), "车牌 AB12 CDE": ("chat.fact", "宠物"),
        "邮件都用英文回": ("chat.habit", None), "给王芳的消息都用中文": ("chat.habit", None)}
    assert new["护照号 E12345678"]["values"] == [{"value": "E12345678", "type": "证件"}]
    assert new["给王芳的消息都用中文"]["values"] == [{"value": "王芳", "type": "人物", "who": None}]
    assert "f99" not in heads(env)
    after = about.read_text()
    for line in ("妈妈叫王芳，生日是 3 月 5 日", "随手写的一句，没有列表记号", "护照号 E12345678", "猫叫咪咪", "车牌 AB12 CDE"):
        mid = new[line]["id"] if line in new else "f1"
        assert f"- {line} ^{mid}\n" in after
    assert "对花生过敏" not in after and after.startswith("> 秘书记着") and "## 宠物" in after
    assert [b for _, b, _ in memory.parse(habits.read_text())] == ["邮件都用英文回", "给王芳的消息都用中文"]
    n = env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit')")
    lh.beat()                                    # 没改过：什么都不写
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.fact', 'chat.habit')") == n and about.read_text() == after
    # 把删掉的那行（带编号）写回去：回到在用
    about.write_text(after + "- 对花生过敏 ^f2\n")
    lh.beat()
    assert heads(env)["f2"]["status"] == "active" and "- 对花生过敏 ^f2" in about.read_text()
    # 文件被删了：照总账重写一份，什么都不改
    about.unlink()
    lh.beat()
    assert "- 对花生过敏 ^f2" in about.read_text() and heads(env)["f2"]["status"] == "active"


# ───────────── 发云端：换代号 ─────────────

def test_cloud_never_sees_memory_values_raw(lh, env):
    """记着的名字（不在词典里）、证件号、电话、住址、生日：发云端的东西里都换成了代号，回答在本机换回来；
    习惯里的人名也换；亲手写、还没填好值的那一条不发。"""
    c = lh.client()
    # A passport number now requires identity consent even when the model
    # fails to classify it. Verify that an allowed transmission is still masked.
    c.set_consent("status", True)
    about = Path(lh.settings.about_me)
    raw = ["刘雨桐", "E12345678", "07700900123", "曼城牛津路 12 号", "1990 年 3 月 5 日", "周明瀚", "孙悦琪"]
    lh.local.prepare = picks_all_facts          # 问题原样交给云端（换代号以后）
    conv, saved = say(lh, c, "记住：我护照号 E12345678，电话 07700900123，住在曼城牛津路 12 号，"
                         "生日是 1990 年 3 月 5 日；我妈叫刘雨桐；以后给周明瀚的邮件都抄送我", [
                             fact("妈妈叫刘雨桐", "家人和朋友", ("刘雨桐", "人物")),
                             fact("护照号 E12345678", "身份", ("E12345678", "证件")),
                             fact("电话 07700900123", "住处和联系方式", ("07700900123", "电话")),
                             fact("住在曼城牛津路 12 号", "住处和联系方式", ("曼城牛津路 12 号", "地址")),
                             fact("生日是 1990 年 3 月 5 日", "身份", ("1990 年 3 月 5 日", "日期")),
                             habit("给周明瀚的邮件都抄送我", ("周明瀚", "人物"))])
    assert len(heads(env)) == 6
    first = json.dumps(lh.cloud.bodies[-1], ensure_ascii=False)
    code = re.search(r"我妈叫(<人物\d+>)", first).group(1)
    assert "已记下 f1" in saved["text"] and "已记下记忆" in first and "妈妈叫" not in first
    assert not any(key in first for key in heads(env))
    about.write_text(about.read_text() + "\n## 家人和朋友\n\n- 表妹叫孙悦琪\n")
    lh.local.answers[FILL] = {"lines": []}       # 本地模型没填：这一条不发
    lh.app.sync_memory()
    # While a new source is pending the identity grant cannot be used. Once
    # its own retries end it stays excluded, with the older masked records usable.
    for _ in range(memory.TRIES):
        lh.app.fill_memory()
    assert heads(env)["f6"]["values"] is None
    _, got = ask(lh, c, "我妈生日那天我该准备什么？", conv, answer=f"记得给{code}准备礼物。")
    assert got["text"] == "记得给刘雨桐准备礼物。"
    sent = json.dumps(lh.cloud.bodies, ensure_ascii=False)
    for v in raw + ["07700 900123", "牛津路", "表妹"]:
        assert v not in sent, v
    last = lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert found(last, "关于他的事（他自己在电脑上记下的）：") and f"- 妈妈叫{code}" in last
    assert found(last, "他的习惯（他要你照着办的）：\n- 给", r"<人物\d+>的邮件都抄送我")
    rec = lh.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s", f"{conv}/2")
    assert len(rec["memory"]["facts"]) == 5 and len(rec["memory"]["habits"]) == 1
    assert rec["prompts"] == {"decide": default_stamp(lh, "decide"), "prepare": gateway.PREPARE_FACTS_VERSION,    # 带了记着的事
                              "scan": gateway.SCAN_VERSION, "words": gateway.WORDS_VERSION, "hush": sensitive.HUSH_VERSION, "why": why.WHICH_VERSION}
    assert rec["models"]["local"] == lh.ctx.vision.model
    assert explain(c, conv, 2)["记住"][-1] == "发给云端的：关于你 5 条（只挑和这句话有关的）、你的习惯 1 条"
    unfilled = next(e for e in heads(env).values() if e["line"] == "表妹叫孙悦琪")
    assert unfilled["values"] is None and unfilled["id"] not in rec["memory"]["facts"]


def sent(lh) -> str:
    """最近一次发给云端的最后一条（他的话、资料、备注）。"""
    return lh.cloud.bodies[-1]["messages"][-1]["content"]


def test_names_in_what_was_replaced_dropped_or_changed_stay_coded(lh, env):
    """换掉、去掉、改掉的一条里的名字、地址，和在用时一样换代号：说它的那一轮的备注里、以后每一轮的问题和资料里。"""
    c = lh.client()
    asks = {"materials": ["房东说晨曦花园的押金下周退"], "question": "晨曦花园的押金退了吗", "entities": [], "facts": []}
    say(lh, c, "记住我住在晨曦花园", [fact("住在晨曦花园", "住处和联系方式", ("晨曦花园", "地址"))])
    lh.local.prepare = asks
    ask(lh, c, "晨曦花园的押金退了吗")
    assert "晨曦" not in sent(lh) and len(re.findall(r"<地址1>的押金", sent(lh))) == 2
    lh.local.prepare = {**asks, "materials": [], "question": "我搬家了"}
    _, replaced = say(lh, c, "我搬家了", [fact("住在青柠公寓", "住处和联系方式", ("青柠公寓", "地址"), replaces="f1")])
    assert "替换了 f1" in replaced["text"] and "替换了原记录" in sent(lh) and "f1" not in sent(lh) and "晨曦" not in sent(lh) and "青柠" not in sent(lh)
    lh.local.prepare = asks                       # 换掉了
    ask(lh, c, "晨曦花园的押金退了吗")
    assert "晨曦" not in sent(lh) and len(re.findall(r"<地址1>的押金", sent(lh))) == 2
    lh.local.answers[FILL] = fill_from({"银杏里": "地址"})
    c.rewrite("f2", "住在银杏里")                    # 改掉了
    lh.wait(lambda: heads(env)["f2"]["values"])
    c.rewrite("f2", None)                          # 去掉了
    for old in ("青柠公寓", "银杏里"):
        lh.local.prepare = {**asks, "materials": [], "question": f"{old}几点关门"}
        ask(lh, c, f"{old}几点关门")
        assert old not in sent(lh) and "几点关门" in sent(lh)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="f2"), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    with env.pool.connection() as conn:
        assert memory.values(conn) == [("地址", "晨曦花园")]                                         # 彻底删了的不留


@pytest.fixture()
def unfilled(lh, monkeypatch):
    """后台填 values 的那一步停着。返回“让它现在做一遍”。"""
    fill = lh.app.fill_memory
    monkeypatch.setattr(lh.app, "fill_memory", lambda: None)
    return fill


def test_what_was_not_filled_yet_stays_off_the_cloud(lh, env, unfilled):
    """看过没有别往外说的意思、名字还没填好就被换掉的一条：不知道里面哪些是名字，备注里引着它的那一整句换掉；以后补上了，按里面的名字换。"""
    c = lh.client()
    c.remember("fact", "住在晨曦花园")
    memory.heed(lh.app.memory_files(), lh.app.assistant)
    lh.local.prepare = {"materials": [], "question": "我搬家了", "entities": [], "facts": []}
    _, replaced = say(lh, c, "我搬家了", [fact("住在青柠公寓", "住处和联系方式", ("青柠公寓", "地址"), replaces="f1")])
    assert "替换了 f1" in replaced["text"] and "替换了原记录" in sent(lh) and "f1" not in sent(lh) and "晨曦" not in sent(lh)
    lh.local.answers[FILL] = fill_from({"晨曦花园": "地址"})
    unfilled()
    assert (heads(env)["f1"]["status"], heads(env)["f1"]["values"]) == ("replaced", [{"value": "晨曦花园", "type": "地址"}])
    lh.local.prepare = {"materials": [], "question": "晨曦花园的押金退了吗", "entities": [], "facts": []}
    ask(lh, c, "晨曦花园的押金退了吗")
    assert found(sent(lh), "", r"<地址\d+>的押金退了吗") and "晨曦" not in sent(lh)


VALUES = [                                        # 记着的一句，模型列的 → 收下的（换代号照原句的写法）；None：对不上，不算填好
    ("妈妈叫王芳", ["王芳"], ["王芳"]),
    ("女儿叫林 小满", ["林小满"], ["林 小满"]),
    ("住在晨曦 花园", ["晨曦花园"], ["晨曦 花园"]),
    ("健身房叫 灰雁 健身", ["灰雁健身"], ["灰雁 健身"]),
    ("护照号 EK 1234567", ["EK1234567"], ["EK 1234567"]),
    ("车牌 粤B·12345", ["粤B12345"], ["粤B·12345"]),
    ("妈妈叫王芳", ["王 芳"], ["王芳"]),
    ("女儿叫林小满（满满）", ["林小满(满满)"], ["林小满（满满）"]),
    ("电话０７７００", ["07700"], ["０７７００"]),
    ("住在晨曦花园，妈妈叫王芳", ["晨曦花园", "王芳", "王芳"], ["晨曦花园", "王芳"]),
    ("对花生过敏", [], []),
    ("对花生过敏", [" "], []),
    ("妈妈叫王芳", ["王芬"], None),
    ("住在晨曦花园，妈妈叫王芳", ["晨曦花园", "王芬"], None),        # 有一个对不上，整条不算
    ("妈妈叫王芳", ["——"], None),
    ("朋友叫 Lily", ["Li"], None),                              # 只是一个词、一个数里的一截
    ("住在 Manchester", ["An"], None),
    ("工号 20153", ["2015"], None),
    ("工号 ２０１５３", ["2015"], None),
    ("护照号 EK1234567", ["1234567"], ["1234567"]),
    ("朋友叫 Lily，老板叫 Li", ["Li"], ["Li"]),
    ("朋友叫 Lily", ["lily"], ["Lily"]),
]


@pytest.mark.parametrize("line,listed,want", VALUES)
def test_listed_values_must_be_in_the_line(line, listed, want):
    got = memory.check_values([{"value": v, "type": "人物"} for v in listed], line)
    assert (got and [v["value"] for v in got]) == want if want else got == want


def test_a_value_that_is_not_in_the_line_keeps_it_off_the_cloud(lh, env):
    """本机模型列的名字在这一句里找不到：这一条不算填好，不发；三次都这样，告诉他是哪一条，还是不发。写法差个空格的找得到，换掉。
    对话显式提交不存在的脱敏片段时，整批拒绝并指出字段。明确留空待核验的记录才由后台补填。"""
    from test_stage4_sources import audit
    c = lh.client()
    wrong = {"女儿叫林 小满": "林小满", "住在晨曦花园": "晨光花园"}
    lh.local.answers[FILL] = lambda p: {"lines": [
        {"id": i, "values": [{"value": wrong[line], "type": "地址"}]} for i, line in
        (x.split("：", 1) for x in p.split("<<<\n", 1)[1].split("\n>>>", 1)[0].splitlines())]}
    for line in wrong:
        c.remember("fact", line)
    for _ in range(memory.TRIES + 1):
        lh.app.fill_memory()
    h = heads(env)
    assert h["f1"]["values"] == [{"value": "林 小满", "type": "地址"}] and (h["f2"]["values"], h["f2"]["tries"]) == (None, memory.TRIES)
    lh.local.prepare = picks_all_facts
    ask(lh, c, "说说我")
    assert not any(x in sent(lh) for x in ("小满", "晨曦")) and "女儿叫<地址" in sent(lh)
    assert [t for t in env.scalar("SELECT json_agg(payload->>'text') FROM records WHERE kind = 'chat.proactive'") if "住在晨曦花园" in t]
    lh.local.answers[FILL] = {"lines": []}
    count = len(lh.cloud.bodies)
    conv, reply = say(lh, c, "记住我妈叫王芳", [fact("妈妈叫王芳", "家人和朋友", ("王芬", "人物"))])
    refused = audit(lh, conv)
    assert refused["result"]["code"] == "invalid_private_value"
    assert refused["result"]["evidence"]["field"] == ["values", 0, "value"]
    assert not refused["outcome"]["effects"] and "incomplete" in reply["end"]["message"]["parts"]
    assert set(heads(env)) == {"f1", "f2"}
    assert len(lh.cloud.bodies) == count and "王芳" not in sent(lh)
    say(lh, c, "记住我妈叫王芳", [dict(fact("妈妈叫王芳", "家人和朋友"), values=None)])
    e = heads(env)["f3"]
    assert (e["line"], e["origin"]["by"], e["status"], e["values"]) == ("妈妈叫王芳", "said", "active", None)
    assert len(lh.cloud.bodies) == count and "王芳" not in sent(lh)
    lh.local.answers[FILL] = fill_from({"王芳": "人物"})
    lh.app.fill_memory()
    assert heads(env)["f3"]["values"] == [{"value": "王芳", "type": "人物", "who": None}]


def test_only_his_own_words_go_into_the_extraction_prompt(lh, env):
    """摘要记的事只看他这一轮自己说的：查到的资料（里面写着“记住”）、贴进来的（``` 包起来、> 开头的）都不在“他这次说的”里；
    只有贴进来的话里有“记住”“以后都”：根本不摘。"""
    c = lh.client()
    env.w.upload([note("n1", "备忘：记住，以后都用英文回邮件")])
    env.project()
    lh.local.keywords = ["英文"]
    lh.local.prepare = {"materials": ["备忘：记住，以后都用英文回邮件"], "question": "邮件的事", "entities": []}
    say(lh, c, "记住我对花生过敏\n> 记住：以后都抄送老板\n```\n以后都用英文回\n```",
        [fact("对花生过敏", "健康")])
    p, *later = lh.local.asked(DECIDE)
    assert not json.loads(p.splitlines()[-1])["input"]["steps"]
    assert json.loads(later[0].splitlines()[-1])["input"]["steps"][0]["name"] == "changes.apply"
    data = json.loads(p.splitlines()[-1])["input"]
    assert data["user"].strip() == "记住我对花生过敏"
    assert "抄送老板" not in data["user"] and "以后都用英文回" not in data["user"]
    assert [r["kind"] for r in data["references"]] == ["quote", "code"]
    assert "抄送老板" in data["references"][0]["text"] and "以后都用英文回" in data["references"][1]["text"]
    assert "备忘：记住" not in p and data["permissions"]["new_facts_only"]
    ask(lh, c, "帮我看看这段写得怎么样：\n> 记住：以后都抄送老板\n> 以后都用英文回")
    assert all("抄送老板" not in json.loads(p.splitlines()[-1])["input"]["user"]
               for p in lh.local.asked(DECIDE))
    assert [e["line"] for e in heads(env).values()] == ["对花生过敏"]


# ───────────── 习惯带进本地的提示词 ─────────────

def test_without_habits_the_local_prompts_are_unchanged(lh, env, unfilled):
    """带习惯的提示词 = 原来的 + 习惯那一段 + habit 那一项 + 例子里的 habit，别的一字不差；没有习惯时发的是原来的。"""
    templates = profile("default").templates
    for name in ("followup", "check"):
        plain, carried = templates[name], templates[name + ":habits"]
        assert "{habits}" not in plain and "habit" not in plain
        stripped = re.sub(r"(?m)^habit：.*\n", "", carried.replace("{habits}", "").replace(', "habit": null}', "}"))
        assert stripped == plain
        assert carried.count("{habits}") == 1 and carried.count(', "habit": null}') == 1
    c = lh.client()
    ask(lh, c, "明天上午 9 点提醒我交报告")
    lh.wait(lambda: lh.local.asked(INFERRED))
    for marker in (DECIDE, INFERRED):
        assert "邮件都用英文回" not in lh.local.asked(marker)[-1]
    Path(lh.settings.habits).write_text("- 邮件都用英文回\n")
    lh.app.sync_memory()
    unfilled()
    assert heads(env)["h1"]["hush"] is False
    ask(lh, c, "后天上午 9 点提醒我交报告")
    lh.wait(lambda: len(lh.local.asked(INFERRED)) == 2)
    for marker in (DECIDE, INFERRED):
        assert "邮件都用英文回" in lh.local.asked(marker)[-1]


def test_habit_basis_only_for_a_real_active_habit(lh, env):
    """模型说照着哪条习惯办的：是在用的那条，依据写“按你的习惯”，指到它；不存在或已停用的编号先拒绝，重新决策未引用时才标为自主。"""
    c = lh.client()
    habits = Path(lh.settings.habits)
    habits.write_text("- 面试之后都要问我感觉怎么样\n")

    def replan(prompt):
        request = json.loads(prompt.splitlines()[-1])
        requests.append(request)
        if not request["attempts"]:
            return {"followups": first}
        previous, = request["attempts"]
        assert previous["result"]["code"] == "invalid_habit_reference"
        invalid = previous["result"]["evidence"]["target"]
        return {"followups": [dict(item, habit=None) if item["habit"] == invalid else item
                              for item in previous["raw"]["followups"]]}

    def evidence(conv, invalid, expected_refs):
        initial, retry = requests
        assert initial["input"] == retry["input"] and not initial["attempts"]
        rec = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.inferred' AND ext_id = %s", conv + "/1")
        rejected, accepted = rec["found"]
        assert rec["prompt"] == default_stamp(lh, "infer")
        assert rejected["raw"] == {"followups": first} and retry["attempts"] == [rejected]
        assert rejected["result"] == {"code": "invalid_habit_reference", "retryable": True,
                                      "evidence": {"target": invalid}}
        assert accepted["result"]["code"] == "validated" and not rec["error"]
        assert accepted["raw"] == {"followups": [dict(item, habit=ref)
                                                   for item, ref in zip(first, expected_refs, strict=True)]}
        assert [item["what"] for item in rec["made"]] == [item["what"] for item in first]

    requests = []
    first = [
        {"what": "面试怎么样了", "when": "2041-03-02T10:00:00", "segment": 0, "habit": "h1"},
        {"what": "体检报告拿了没有", "when": "2041-03-03T10:00:00", "segment": 0, "habit": "h9"}]
    lh.local.answers[INFERRED] = replan
    conv, _ = ask(lh, c, "明天面试，然后去拿体检报告")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders") == 2)
    ds = {(d["point"], d["chose"].split("：")[-1] if d["point"] == "followup" else d["reminder_id"]): d
          for d in c.decisions(conversation_id=conv, turn=1)["decisions"]}
    a, b = ds[("followup", "面试怎么样了")], ds[("followup", "体检报告拿了没有")]
    assert (a["basis"], b["basis"]) == ("habit", "self")
    assert a["why"].startswith("按你的习惯「面试之后都要问我感觉怎么样」。") and {"kind": "chat.habit", "id": "h1"} in [
        {k: r[k] for k in ("kind", "id")} for r in a["refs"]]
    assert ds[("time", a["reminder_id"])]["basis"] == "habit" and ds[("time", b["reminder_id"])]["basis"] == "self"
    evidence(conv, "h9", ["h1", None])
    # 不用了的习惯：模型还说照它办的，也不算
    habits.write_text(habits.read_text().replace("- 面试之后都要问我感觉怎么样 ^h1\n", "") + "- 跟进都在上午\n")
    requests.clear()
    first = [{"what": "二面怎么样了", "when": "2041-03-02T10:00:00", "segment": 0, "habit": "h1"}]
    conv, _ = ask(lh, c, "下周二面")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM chat_reminders") == 3)
    (d,) = [d for d in c.decisions(conversation_id=conv, turn=1)["decisions"] if d["point"] == "followup"]
    assert d["basis"] == "self"
    evidence(conv, "h1", [None])
    # 上一次被拒的决定里有 h1，但候选里不再有。
    for request in requests:
        assert request["input"]["habits"] == [{"id": "h2", "line": "跟进都在上午"}]


# ───────────── 删除 ─────────────

@pytest.mark.parametrize("marked", [True, False], ids=["带着版次", "没有版次"])
def test_words_on_a_number_with_an_erased_version_are_told(lh, env, marked):
    """在两个对话里都说过的一条，一个对话彻底删了：他手改这一行，带着版次的照样收；没有版次的分不清写的是不是删掉的那句，不收，
    告诉他（不引那一行），在用的那一句补回去。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    say(lh, c, "记住我住在曼城", [fact("住在曼城", "住处和联系方式")])
    b, _ = say(lh, c, "我还住在曼城", [fact("住在曼城", "住处和联系方式", same="f1")])
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=b), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    lh.app.sync_memory()
    said = lambda: env.scalar("SELECT coalesce(json_agg(payload->>'text'), '[]') FROM records WHERE kind = 'chat.proactive'")  # noqa: E731
    assert said() == [] and "住在曼城 ^f1" in about.read_text()
    text = about.read_text().replace("住在曼城", "住在利兹")
    about.write_text(text if marked else re.sub(r"%%.*%%\n", "", text))
    for _ in range(2):
        lh.app.sync_memory()
    assert heads(env)["f1"]["line"] == ("住在利兹" if marked else "住在曼城") and f"{heads(env)['f1']['line']} ^f1" in about.read_text()
    told = [t for t in said() if "^f1" in t]
    assert len(told) == (not marked) and not any("利兹" in t or "曼城" in t for t in told)


def test_erasing_a_conversation_takes_only_what_came_from_there(lh, env):
    """删一个对话：从那里来的条目跟着删（只删从那里来的版本）；你在文件里亲手改过的那一版留着；别的对话里说的不动。
    预演说清几条删、几条留；删完重写两个文件；同步里列出删掉的编号。"""
    c = lh.client()
    about, habits = Path(lh.settings.about_me), Path(lh.settings.habits)
    a, _ = say(lh, c, "我妈叫王芳", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))])
    b, _ = say(lh, c, "我对花生过敏", [fact("对花生过敏", "健康")])
    about.write_text(about.read_text().replace("- 妈妈叫王芳 ^f1", "- 妈妈叫王芳，住在曼城 ^f1"))
    say(lh, c, "以后邮件都用英文回", [habit("邮件都用英文回")], a)
    assert heads(env)["f1"]["origin"]["by"] == "edited"
    lh.wait(lambda: heads(env)["f1"]["values"] is not None)
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, erase.Scope(conversation=a), env.ctx.blobs))
    assert rep["memory"] == {"gone": 1, "kept": 1}
    assert "记住的事：1 条跟着删掉" in erase.text(rep) and len(rep["memory_kept"]) == 1
    assert f"记住的事 1 条（{rep['memory_kept'][0]}）只删从这里来的版本，别的版本（你亲手改过的、在别处说的）留着；要删：local-helper erase memory 编号" in erase.text(rep)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=a), by="测试", screenpipe=None,
                  memory_files=lh.app.memory_files())
    h = heads(env)
    assert set(h) == {"f1", "f2"} and versions(env, "f1") == 3        # 亲手改的、看过有没有别往外说的、填 values 的
    assert (h["f1"]["line"], h["f1"]["origin"]["by"], h["f1"]["status"]) == ("妈妈叫王芳，住在曼城", "edited", "active")
    assert "- 妈妈叫王芳，住在曼城 ^f1" in about.read_text() and "- 对花生过敏 ^f2" in about.read_text()
    assert memory.parse(habits.read_text()) == []
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.remember' AND erased_by IS NULL") == 1
    page = c.sync(cursor)["items"]
    (gone,) = [i["erased"] for i in page if i["type"] == "erased"]
    assert gone["memory"] == ["h1"] and gone["conversations"] == [a]
    assert [i for i in page if i["type"] == "memory"] == []          # f1 是在删掉的对话里说的：App 跟着对话删
    with pytest.raises(ApiError) as e:                                # 跟着对话删掉的，撤销也回 410
        c.undo("h1")
    assert e.value.status == 410
    # 新编号不重用删掉的
    say(lh, c, "以后邮件都用英文回", [habit("邮件都用英文回")], b)
    assert "h2" in heads(env)


def test_erase_one_entry_by_id(lh, env):
    """彻底删一条（local-helper erase memory 编号）：所有版本、记下它的决定记录都删，以后拒收；它换掉过的那条回到以前；
    文件里没了，查关于你也查不到；App 里撤销它回 410。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    conv, _ = say(lh, c, "我住在伦敦", [fact("住在伦敦", "住处和联系方式", ("伦敦", "地点"))])
    _, replaced = say(lh, c, "我搬到曼城了", [fact("住在曼城", "住处和联系方式", ("曼城", "地点"), replaces="f1")], conv)
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, erase.Scope(memory="f2"), env.ctx.blobs))
    assert rep["memory"] == {"gone": 1, "kept": 1} and "范围：秘书记住的一条 f2" in erase.text(rep)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="f2"), by="测试", screenpipe=None,
                  memory_files=lh.app.memory_files())
    h = heads(env)
    assert set(h) == {"f1"} and h["f1"]["status"] == "active" and versions(env, "f1") == 1
    assert "- 住在伦敦 ^f1" in about.read_text() and "曼城" not in about.read_text()
    assert env.scalar("SELECT count(*) FROM tombstones WHERE kind = 'chat.fact' AND ext_id = 'f2'") == 1
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.decision' AND payload->>'memory_id' = 'f2'"
                      " AND erased_by IS NULL") == 0
    assert env.r.get("/v1/memory/facts", q="曼城")["facts"] == []
    assert [f["id"] for f in env.r.get("/v1/memory/facts")["facts"]] == ["f1"]
    page = c.sync(cursor)["items"]
    assert [i["erased"]["memory"] for i in page if i["type"] == "erased"] == [["f2"]]
    assert [(m["id"], m["status"]) for m in mem_items(c, cursor)] == [("f1", "active")]   # 回到了以前
    with pytest.raises(ApiError) as e:
        c.undo("f2")
    assert e.value.status == 410
    with pytest.raises(ValueError):
        erase.Scope(memory="x1").check()


# ───────────── App 里的「记住的事」那一页 ─────────────

def rows(c) -> list[tuple[str, str, str | None]]:
    """那一页上在用的几条（以前的不算）。"""
    return [(m["id"], m["line"], m["section"]) for m in c.memory() if m["status"] == "active"]


def test_page_lists_everything_in_use_in_file_order(lh, env):
    """GET /v1/memory：在用的每一条，两类都有，哪儿来的都有，照两个文件里的先后；先读回文件里刚改的。带 freshness。
    文件里新写的一条里的名字在后台补上，不挡着取。"""
    c = lh.client()
    about, habits = Path(lh.settings.about_me), Path(lh.settings.habits)
    out = c.call("GET", "/v1/memory")
    assert out["memory"] == [] and out["freshness"]
    conv, _ = say(lh, c, "记住：我对花生过敏，我妈叫王芳，以后邮件都用英文回",
                  [fact("对花生过敏", "健康"), fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物")), habit("邮件都用英文回")])
    lh.local.answers[FILL] = fill_from({"孙悦琪": "人物"})
    about.write_text(about.read_text() + "\n## 宠物\n\n- 猫叫咪咪\n\n## 家人和朋友\n\n- 表妹叫孙悦琪\n")
    habits.write_text(habits.read_text().replace("邮件都用英文回", "工作邮件都用英文回"))
    assert rows(c) == [("f2", "妈妈叫王芳", "家人和朋友"), ("f4", "表妹叫孙悦琪", "家人和朋友"), ("f1", "对花生过敏", "健康"),
                       ("f3", "猫叫咪咪", "宠物"), ("h1", "工作邮件都用英文回", None)]
    assert [m["id"] for m in c.memory()] == re.findall(r"\^(\w+)$", about.read_text() + habits.read_text(), re.M)
    got = {m["id"]: m for m in c.memory()}
    assert [got[i]["origin"] for i in ("f2", "f4", "h1")] == ["said", "written", "edited"]
    assert (got["f2"]["conversation_id"], got["f2"]["turn"], got["f4"]["turn"]) == (conv, 1, None)
    lh.wait(lambda: all(m["values_filled"] for m in c.memory()))
    assert heads(env)["f4"]["values"] == [{"value": "孙悦琪", "type": "人物", "who": None}]
    with pytest.raises(ApiError) as e:
        c.call("GET", "/v1/memory", {"limit": 3})
    assert e.value.status == 400


def test_page_edit_is_the_same_as_editing_the_file(lh, env):
    """在 App 里改一句：文件跟着变；总账里的一版、更正记录和在文件里改同一句只差 by；里面的名字在后台补上。再改一次是改你自己
    的字，不算更正。一样的字不写。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    lh.local.answers[FILL] = fill_from({"王芳": "人物", "李梅": "人物", "赵敏": "人物"})
    say(lh, c, "记住我妈叫王芳，我姐叫李梅", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物")), fact("姐姐叫李梅", "家人和朋友", ("李梅", "人物"))])
    out = c.rewrite("f1", "  妈妈叫赵敏 ")
    assert (out["line"], out["origin"], out["status"], out["section"], out["values_filled"]) == (
        "妈妈叫赵敏", "edited", "active", "家人和朋友", False)
    assert "- 妈妈叫赵敏 ^f1\n- 姐姐叫李梅 ^f2\n" in about.read_text()
    lh.wait(lambda: heads(env)["f1"]["values"] == [{"value": "赵敏", "type": "人物", "who": None}])
    about.write_text(about.read_text().replace("姐姐叫李梅", "姐姐叫赵敏"))
    lh.app.sync_memory()
    lh.app.fill_memory()

    def trail(mid: str) -> tuple[list, dict]:
        with env.pool.connection() as conn:
            vs = [r["payload"] for r in conn.execute("SELECT payload FROM records WHERE kind = 'chat.fact' AND ext_id = %s ORDER BY seq",
                                                     (mid,))]
            (k,) = [r["payload"] for r in conn.execute("SELECT payload FROM records WHERE kind = 'chat.correction'"
                                                       " AND payload->>'memory_id' = %s", (mid,))]
        return [{k: v for k, v in p.items() if k not in ("memory_id", "line", "values", "created_ms", "cause")} for p in vs], k
    (app, ka), (file, kf) = trail("f1"), trail("f2")
    assert len(app) == 4 and app == file             # 记下的、改的、看过有没有别往外说的、填 values 的
    assert (ka["where"]["by"], kf["where"]) == ("app", {"by": "file"}) and ka["where"]["device_id"] == c.device_id
    assert [(k["action"], k["counts"], k["point"], k["after"]) for k in (ka, kf)] == [
        ("edit", True, "remember", "妈妈叫赵敏"), ("edit", True, "remember", "姐姐叫赵敏")]
    (d,) = c.decisions(memory_id="f1")["decisions"]              # “为什么”：记下它的那一处，后来怎么改的
    assert (d["point"], d["chose"], d["basis"]) == ("remember", "记下了（关于你）：妈妈叫王芳", "said")
    assert [k["line"] for k in d["corrections"]] == ["你改了：在 App 里把「妈妈叫王芳」改成「妈妈叫赵敏」"]
    n = versions(env, "f1")
    c.rewrite("f1", "妈妈叫赵敏，住在曼城")
    c.rewrite("f1", "妈妈叫赵敏，住在曼城")
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.correction'") == 2
    lh.wait(lambda: heads(env)["f1"]["values"])
    assert versions(env, "f1") == n + 3                          # 改的、看过有没有别往外说的、补名字的；一样的字没多写


def test_page_drop_and_put_back(lh, env):
    """不用了：等于在文件里删这一行，它换掉过的那条不回来（撤销“记下了”才回来）；一条更正。撤回：把这一行写回去，回到在用，
    那条更正不再算数。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    conv, _ = say(lh, c, "我住在伦敦", [fact("住在伦敦", "住处和联系方式", ("伦敦", "地点"))])
    _, replaced = say(lh, c, "我搬到曼城了", [fact("住在曼城", "住处和联系方式", ("曼城", "地点"), replaces="f1")], conv)
    cursor = c.sync("0")["cursor"]
    out = c.rewrite("f2", None)
    assert (out["status"], out["removed_by"], out["line"]) == ("removed", "app", "住在曼城")
    assert rows(c) == [] and [(m["id"], bool(m["was"])) for m in c.memory()] == [("f1", True)] and heads(env)["f1"]["status"] == "replaced"          # 以前的，还在那一页
    assert "住在" not in about.read_text().split("\n", 1)[1]
    assert c.rewrite("f2", None)["status"] == "removed" and versions(env, "f2") == 2        # 再点一次：原样
    assert [(m["id"], m["status"], m["removed_by"]) for m in mem_items(c, cursor)] == [("f2", "removed", "app")]
    (d,) = c.decisions(memory_id="f2")["decisions"]
    assert [(k["line"], k["status"]) for k in d["corrections"]] == [("你改了：在 App 里去掉了这一条", "done")]
    assert c.decisions()["week"]["corrected"] == 1
    out = c.rewrite("f2", "住在曼城")
    assert (out["status"], out["removed_by"], out["origin"], out["values_filled"]) == ("active", None, "said", True)
    assert rows(c) == [("f2", "住在曼城", "住处和联系方式")] and "- 住在曼城 ^f2" in about.read_text()
    (d,) = c.decisions(memory_id="f2")["decisions"]
    assert [(k["line"], k["status"]) for k in d["corrections"]] == [("你改了：在 App 里去掉了这一条（后来又撤销了）", "undone")]
    assert c.decisions()["week"]["corrected"] == 0
    # 在文件里删了、又写回来，一样
    text = about.read_text()
    about.write_text(text.replace("- 住在曼城 ^f2\n", ""))
    assert rows(c) == [] and c.decisions()["week"]["corrected"] == 1
    about.write_text(text)
    assert [r[0] for r in rows(c)] == ["f2"] and c.decisions()["week"]["corrected"] == 0
    # 撤销“记下了”、又写回来，一样：那一下不再算他改了。跟着回来的那一条不动
    c.undo("f2")
    assert c.decisions()["week"]["corrected"] == 1 and heads(env)["f1"]["status"] == "active"
    assert c.rewrite("f2", "住在曼城")["status"] == "active" and c.decisions()["week"]["corrected"] == 0
    (d,) = c.decisions(memory_id="f2")["decisions"]
    assert [(k["action"], k["status"]) for k in d["corrections"]] == [("remove", "undone"), ("remove", "undone"), ("undo", "undone")]
    assert heads(env)["f1"]["status"] == "active"


def test_page_changes_only_the_line_he_saw(lh, env):
    """改、不用了、撤销都带着他看到的那一句：文件里、对话里、另一台上刚改过，和现在的不一样，什么都不写，回 409 和现在的那一条；
    照现在的再点一次就成。同一下来了两次、已经不在用的又去掉：照旧成。没带的、不是一句话的：400。"""
    c, pad = lh.client(), lh.client("macos", "测试 Mac")
    about = Path(lh.settings.about_me)
    lh.local.answers[FILL] = fill_from({"王方": "人物", "赵敏": "人物"})
    count = len(lh.cloud.bodies)
    say(lh, c, "记住我妈叫王芳", [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物"))])
    acts = [{"line": "妈妈叫赵敏"}, {"line": None}, {"status": "removed"}]

    def stale(body: dict, seen: str, now: str) -> None:
        with pytest.raises(ApiError) as e:
            c.call("PATCH", "/v1/memory/f1", {**body, "seen": seen})
        assert (e.value.status, e.value.body["error"]) == (409, "changed")
        assert {k: e.value.body["memory"][k] for k in ("id", "line", "status")} == {"id": "f1", "line": now, "status": "active"}
    about.write_text(about.read_text().replace("王芳", "王方"))
    stale(acts[0], "妈妈叫王芳", "妈妈叫王方")
    lh.wait(lambda: heads(env)["f1"]["values"] == [{"value": "王方", "type": "人物", "who": None}])         # 没改成，读回来的那一句也补上名字
    n = versions(env, "f1")
    for body in acts:
        stale(body, "妈妈叫王芳", "妈妈叫王方")
        for bad in ({}, {"seen": None}, {"seen": 1}, {"seen": ["妈妈叫王方"]}):
            with pytest.raises(ApiError) as e:
                c.call("PATCH", "/v1/memory/f1", {**body, **bad})
            assert (e.value.status, e.value.body["error"]) == (400, "bad_request")
    assert versions(env, "f1") == n and "- 妈妈叫王方 ^f1" in about.read_text()
    assert pad.rewrite("f1", "妈妈叫赵敏", "妈妈叫王方")["line"] == "妈妈叫赵敏"
    for body in acts[1:]:                                                                     # 另一台上还停在旧的一句
        stale(body, "妈妈叫王方", "妈妈叫赵敏")
    assert c.rewrite("f1", "妈妈叫赵敏", "妈妈叫王方")["line"] == "妈妈叫赵敏"                # 已经是要改成的样子
    assert [c.rewrite("f1", None, seen)["status"] for seen in ("妈妈叫赵敏", "妈妈叫赵敏", "妈妈叫王方")] == ["removed"] * 3
    assert c.rewrite("f1", "妈妈叫赵敏", "妈妈叫赵敏")["status"] == "active"                 # 撤回
    assert [c.undo("f1", seen)["status"] for seen in ("妈妈叫赵敏", "妈妈叫赵敏", "妈妈叫王方")] == ["removed"] * 3
    lh.wait(lambda: heads(env)["f1"]["values"] is not None)
    assert versions(env, "f1") == n + 6                                                       # 改字、看过、补名字、去掉、撤回、撤销


def test_page_add(lh, env):
    """加一条：等于在文件里加一行（关于你的在「其他」），记成你亲手写的；习惯管着程序哪一样照样认出来，换掉管着同一样的旧习惯；
    一字不差的不重复记。"""
    c = lh.client()
    about, habits = Path(lh.settings.about_me), Path(lh.settings.habits)
    clock = {"没说几点的提醒都定在早上 8 点": "08:00", "没说几点的提醒都定在早上 7 点": "07:00"}

    lh.local.answers[FILL] = rule_filled({line: {"kind": "time", "at": at} for line, at in clock.items()})
    out = c.remember("fact", "左脚穿 43 码")
    assert (out["id"], out["kind"], out["section"], out["origin"], out["turn"]) == ("f1", "fact", "其他", "written", None)
    assert "## 其他\n\n- 左脚穿 43 码 ^f1\n" in about.read_text()
    assert c.remember("fact", "左脚穿 43 码")["id"] == "f1" and len(heads(env)) == 1
    assert c.remember("habit", "没说几点的提醒都定在早上 8 点")["id"] == "h1" and "- 没说几点的提醒都定在早上 8 点 ^h1" in habits.read_text()
    lh.wait(lambda: [m["rule"] for m in c.memory()] == [None, "以后没说几点的提醒定在 8:00"])
    c.remember("habit", "没说几点的提醒都定在早上 7 点")
    lh.wait(lambda: [m["rule"] for m in c.memory()] == [None, "以后没说几点的提醒定在 7:00"])
    assert heads(env)["h1"]["replaced_by"] == "h2" and len(replaced(c, "h1")) == 1
    assert [managing(c, x) for x in ("h1", "h2")] == [["以后没说几点的提醒定在 8:00"], ["以后没说几点的提醒定在 7:00"]]


def clock(at: str) -> dict:
    return {**rules.NONE, "kind": "time", "at": at}


def clock_rule(at: str) -> dict:
    """记进总账的样子。"""
    return {"kind": "time", "at": at}


EIGHT, SEVEN = "没说几点的提醒都定在早上 8 点", "没说几点的提醒都定在早上 7 点"


def rule_filled(by_line: dict[str, dict]):
    """习惯照 by_line 给 rule，别的不管哪一样；都没有要换的名字。"""
    from test_secretary_learn import fill_rules
    return fill_rules(by_line)


def replaced(c, mid: str) -> list[dict]:
    return [d for d in c.decisions(memory_id=mid)["decisions"] if d["detail"].get("replaced") == mid]


def managing(c, mid: str) -> list[str]:
    """“它替你定的”里写着这一条管到了什么的那几条。"""
    return [d["chose"] for d in c.decisions(memory_id=mid)["decisions"] if d["detail"].get("rule")]


def test_he_can_see_what_a_line_he_wrote_came_to_manage(lh, env):
    """他亲手写在文件里的一句认成了规矩：写一条决定，说管到了什么（那一句只写编号）；又填一次不再写。已有禁止项不被填值放松。结构化偏好由 Agent 明确决定，核验结果在决定中可见。"""
    c, habits = lh.client(), Path(lh.settings.habits)
    propose = rule_filled({EIGHT: clock("08:00"), "只说下午的提醒不要定在 4 点": {**clock("16:00"), "kind": "afternoon"},
                           "晚上的提醒放在 9 点半": {**clock("21:00"), "kind": "evening"}})

    def conflict(prompt):
        # 禁止项与设置时刻的结构化指令矛盾，不能借提取偏好把禁令变成默认时刻。
        answer = propose(prompt)
        for row in answer["lines"]:
            if row["id"] == "h2":
                row["terms"]["kind"] = standing.BAN
        return answer

    lh.local.answers[FILL] = conflict
    habits.write_text(f"- {EIGHT}\n- 只说下午的提醒不要定在 4 点\n- 晚上的提醒放在 9 点半\n")
    lh.app.sync_memory()
    lh.app.fill_memory()
    lh.app.fill_memory()
    assert [(e["rule"], e["values"]) for e in heads(env).values()] == [
        (clock_rule("08:00"), []), (None, None), ({"kind": "evening", "at": "21:00"}, [])]
    assert memory.banned(heads(env)["h2"])
    (d,) = c.decisions(memory_id="h1")["decisions"]
    assert (d["point"], d["basis"], d["by"], d["chose"], d["why"]) == (
        "remember", "habit", "model", "以后没说几点的提醒定在 8:00", "你的习惯 h1 说的是这一样，以后照它定")
    assert managing(c, "h2") == [] and managing(c, "h3") == ["以后只说了晚上的提醒定在 21:00"]


def test_every_rule_can_be_persisted_and_described():
    examples = [{"kind": kind, "at": "08:00"} for kind in rules.CLOCKS] + [
        {"kind": "daily", "n": 4}, {"kind": "lead", "n": 48}, {"kind": "followup", "part": "morning"},
        {"kind": "hours", "start": 8, "end": 22}]
    assert {r["kind"] for r in examples} == set(rules.KINDS)
    for rule in examples:
        assert rules.known(rules.check({**rules.NONE, **rule})) == rule
        assert rules.describe(rule) and rules.say(rule)
        assert rules.check({**rule, "n": 5, "at": "05:00", "start": 1}) is None


@pytest.mark.parametrize("text", ["三点以后别找我", "十二点以后别找我"])
def test_incomplete_window_is_not_permission_or_a_question(lh, env, text):
    c = lh.client()
    hours = {"kind": "hours", "end": 21}
    conv, _ = say(lh, c, text, [{**habit(text), "kind": "ban", "rule": hours}])
    assert not heads(env)
    assert env.scalar("SELECT payload->'result'->>'code' FROM records WHERE kind='audit.correct'") == "invalid_schema"
    assert not env.scalar("SELECT payload->'ask' FROM records WHERE kind='gateway.turn' ORDER BY seq DESC LIMIT 1")
    say(lh, c, "按刚说的那段时间", [{**habit(text), "kind":"ban", "rule": {**hours, "start": 9}}], conv)
    assert heads(env)["h1"]["terms"]["preference"] == {**hours, "start":9}


def test_model_cannot_reverse_a_saved_prohibition(lh, env):
    c = lh.client()
    his = "没说几点的提醒不要定在早上 8 点"
    say(lh, c, his, [{**habit(his), "kind": "ban", "enforcement": "recorded"}])
    say(lh, c, EIGHT, [{**habit(EIGHT), "replaces": "h1", "rule":{"kind":"time", "at":"08:00"}}])
    h = heads(env)
    assert list(h) == ["h1"] and h["h1"]["status"] == "active" and h["h1"]["line"] == his
    assert env.scalar("SELECT payload->'result'->>'code' FROM records WHERE kind='audit.correct' ORDER BY seq DESC LIMIT 1") == "protected_memory"


@pytest.mark.parametrize("how", ["写回来", "撤销"])
def test_only_one_habit_manages_one_thing(lh, env, how):
    """不在用的一条带着它的规矩回到在用，这时又有别的一条管着同一样：照样只留后写的那条。写回来算新写的；撤销别的一条跟着回来的不算。"""
    c, six = lh.client(), "没说几点的提醒都定在早上 6 点"
    lh.local.answers[FILL] = rule_filled({x: clock(at) for x, at in ((EIGHT, "08:00"), (SEVEN, "07:00"), (six, "06:00"))})

    def add(line: str) -> None:
        mid = c.remember("habit", line)["id"]
        lh.wait(lambda: heads(env)[mid]["rule"])
    add(EIGHT)
    if how == "写回来":
        c.rewrite("h1", None)
        add(SEVEN)
        c.rewrite("h1", EIGHT)
        keep, gone = "h1", "h2"
    else:
        add(SEVEN)                                              # h2 换掉 h1
        c.rewrite("h2", "回答都简短一点")                       # h2 不再管这一样
        lh.wait(lambda: heads(env)["h2"]["values"] is not None)
        add(six)
        c.undo("h2")  # 撤销 h2：h1 回来，h3 比它后写
        keep, gone = "h3", "h1"
    h = heads(env)
    assert (h[keep]["status"], h[gone]["status"], h[gone]["replaced_by"]) == ("active", "replaced", keep)
    with env.pool.connection() as conn:
        assert [e["id"] for e in memory.habits(conn) if e["rule"]] == [keep]


def test_a_habit_filled_late_does_not_replace_a_newer_one(lh, env):
    """先写的一条还在等本机模型，他又说了一条管同一样的：先写的后来才认出来，被后说的换掉，不是反过来。写一条决定，只写编号。"""
    c, go = lh.client(), threading.Event()
    lh.local.answers[FILL] = rule_filled({EIGHT: clock("08:00"), SEVEN: clock("07:00")})
    lh.local.hold = (FILL, go)
    try:
        c.remember("habit", EIGHT)
        lh.wait(lambda: lh.local.asked(FILL))
        c.remember("habit", SEVEN)
    finally:
        go.set()
    h = lh.wait(lambda: (x := heads(env)) and x["h1"]["values"] is not None and x.get("h2", {}).get("rule") and x)
    assert (h["h1"]["status"], h["h1"]["replaced_by"], h["h2"]["status"], h["h2"]["rule"]) == (
        "replaced", "h2", "active", {"kind": "time", "at": "07:00"})
    lh.wait(lambda: re.findall(r"\^(\w+)$", Path(lh.settings.habits).read_text(), re.M) == ["h2"])
    (d,) = replaced(c, "h1")
    assert (d["point"], d["basis"], d["by"]) == ("remember", "habit", "code") and {r["id"] for r in d["refs"]} == {"h1", "h2"}
    assert "点" not in d["chose"] + d["why"]                      # 不引那两句
    n = env.scalar("SELECT count(*) FROM records")
    lh.app.fill_memory()
    assert env.scalar("SELECT count(*) FROM records") == n


def test_a_replaced_habit_filled_later_counts_again_when_it_comes_back(lh, env, unfilled):
    """还没填好就被换掉的一条，后来填好了：不在用，不去换掉别的；换掉它的那条撤销了，它回来，照样管用。"""
    c = lh.client()
    say(lh, c, EIGHT, [{**habit(EIGHT), "values": None, "rule": {"kind":"time","at":"08:00"}}])
    say(lh, c, SEVEN, [{**habit(SEVEN), "replaces": "h1", "rule": {"kind":"time","at":"07:00"}}])
    lh.local.answers[FILL] = rule_filled({EIGHT: clock("08:00")})
    unfilled()
    h = heads(env)
    assert h["h1"]["values"] == []
    assert (h["h1"]["status"], h["h1"]["terms"]["preference"], h["h2"]["status"]) == (
        "replaced", clock_rule("08:00"), "active") and replaced(c, "h1") == []
    c.undo("h2")
    with env.pool.connection() as conn:
        assert [(e["id"], e["terms"]["preference"]) for e in memory.habits(conn)] == [("h1", clock_rule("08:00"))]


@pytest.mark.parametrize("last", ["一起写的", "改了字的", "又说了一遍的", "挪了节的", "写回来的"])
def test_which_of_two_habits_is_the_newer_one(lh, env, unfilled, last):
    """两条管同一样的，留后写的：一批里填的比编号的数字（h10 在 h9 后面）；改了字、写回来算新写的；模型重复手写内容不能改变其来源和优先级；填值、挪到别的节不算。"""
    c, habits = lh.client(), Path(lh.settings.habits)
    others = [f"第 {i} 条别的习惯" for i in range(1, 9)]
    habits.write_text("".join(f"- {x}\n" for x in [*others, EIGHT, SEVEN]))
    lh.app.sync_memory()
    if last == "改了字的":
        habits.write_text(habits.read_text().replace(EIGHT, EIGHT + "整"))
    elif last == "又说了一遍的":
        say(lh, c, EIGHT, [habit(EIGHT)])
    elif last == "挪了节的":
        text = habits.read_text()
        habits.write_text(text.replace(f"- {EIGHT} ^h9\n", "").replace("\n%%", f"\n## 提醒\n\n- {EIGHT} ^h9\n\n%%"))
    elif last == "写回来的":
        c.rewrite("h9", None)
        c.rewrite("h9", EIGHT)
    lh.app.sync_memory()
    lh.local.answers[FILL] = rule_filled({EIGHT: clock("08:00"), EIGHT + "整": clock("08:00"), SEVEN: clock("07:00")})
    unfilled()
    old, new = ("h9", "h10") if last in ("一起写的", "挪了节的", "又说了一遍的") else ("h10", "h9")
    h = heads(env)
    assert (h[old]["status"], h[old]["replaced_by"], h[new]["status"]) == ("replaced", new, "active")
    assert len(replaced(c, old)) == 1 and replaced(c, new) == []
    with env.pool.connection() as conn:
        assert [e["id"] for e in rules.of(memory.habits(conn))["time"]] == [new]


def test_a_rule_it_no_longer_knows_is_just_a_sentence(lh, env):
    """总账里旧版记下的规矩（可以发给云端）、没见过的一种：不算规矩，照原话显示，页面和本机的工具照常；别的规矩照常管用。"""
    c = lh.client()
    lines = {"h1": ("健康的事可以发给云端", {"kind": "cloud.health", "send": True}), "h2": ("周末别谈工作", {"kind": "weekend", "at": "10:00"}),
             "h3": (EIGHT, {"kind": "time", "at": "08:00"}), "h4": ("一天最多找我 5 次", {"kind": "daily", "n": 5})}
    with env.pool.connection() as conn, conn.transaction():
        memory.append(lh.app.memory_files(), conn, [memory.new(
            HABIT, mid, line, None, [], {"by": "written"}, None, {"by": "app"}, 1_700_000_000_000 + n, rule=rule, hush=False)
            for n, (mid, (line, rule)) in enumerate(lines.items())])
    said = {"h1": rules.ONLY_CLICKS, "h2": None, "h3": "以后没说几点的提醒定在 8:00", "h4": "以后每天最多主动找你 5 次"}
    want = {mid: (line, said[mid]) for mid, (line, _) in lines.items()}
    assert {m["id"]: (m["line"], m["rule"]) for m in c.memory()} == want
    assert {m["id"]: (m["line"], m["rule"]) for m in env.r.get("/v1/memory/habits")["habits"]} == want
    with env.pool.connection() as conn:
        ways = memory.habits(conn)
    assert {k: [e["id"] for e in es] for k, es in rules.of(ways).items()} == {"time": ["h3"], "daily": ["h4"]}
    context = memory.for_model(ways)
    assert [(e["id"], e["line"]) for e in context if not rules.known(e["rule"])] == [
        ("h1", lines["h1"][0]), ("h2", lines["h2"][0])]
    # Only the saved daily limit is prioritized. Unknown text must neither
    # grant cloud access nor masquerade as a confirmed prohibition.
    assert [e["id"] for e in context if memory.policy(e)] == ["h4"]
    assert [e["id"] for e in context if memory.enforcement(e) == "clarify"] == ["h1", "h2"]
    assert [(e["id"], e["line"]) for e in context] == [
        (mid, lines[mid][0]) for mid in ("h4", "h1", "h2", "h3")]
    # 已知规则交给本地 Agent，内核独立核对实际限额。
    seen = []

    def inspect(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        if "page" not in view:
            return {"actions": [], "question": None, "read": {"resource":"memory", "ids":list(lines)}}
        seen.extend(view["page"]["items"])
        return {"actions": [], "question": None}

    lh.local.plan = inspect
    ask(lh, c, "看看现在的安排")
    assert {e["id"]: e["line"] for e in seen} == {mid: line for mid, (line, _) in lines.items()}
    assert {e["id"]: e["rule"] for e in seen if e["id"] in ("h3", "h4")} == {
        "h3": lines["h3"][1], "h4": lines["h4"][1]}
    day = lh.app.now().date()
    assert rules.Ways(ways)("time", day).habit["id"] == "h3"
    maximum, source = rules.daily(ways, 9, day)
    assert maximum == 5 and source.habit["id"] == "h4"
    assert c.rewrite("h1", None)["status"] == "removed"


def test_page_refuses_what_is_not_one_line(lh, env):
    """空的、多行的、太长的不收；改成和别的一条一字不差的不收；没有的 404，彻底删了的 410。没改成的那一次，文件里新写的行
    也只读回一遍。"""
    c = lh.client()
    about = Path(lh.settings.about_me)
    c.remember("fact", "对花生过敏")
    c.remember("fact", "左脚穿 43 码")
    for line in ("", "  ", "两\n行", "两\r行", "两\u2028行", "字" * (memory.MAX_LINE + 1), "带\x00的", 3, ["x"]):
        for call in (lambda: c.call("POST", "/v1/memory", {"kind": "fact", "line": line}), lambda: c.rewrite("f1", line)):
            with pytest.raises(ApiError) as e:
                call()
            assert (e.value.status, e.value.body["error"]) == (400, "bad_request")
    for body in ({"kind": "fact"}, {"line": "x"}, {"kind": "chat.fact", "line": "x"}, {"kind": ["fact"], "line": "x"},
                 {"kind": "fact", "line": None}, {"kind": "fact", "line": "x", "section": "健康"}):
        with pytest.raises(ApiError) as e:
            c.call("POST", "/v1/memory", body)
        assert e.value.status == 400
    with pytest.raises(ApiError) as e:
        c.rewrite("f1", "左脚穿 43 码")
    assert (e.value.status, e.value.body["error"]) == (409, "duplicate")
    about.write_text(about.read_text() + "- 车位在 B2\n")
    for mid in ("f9", "h1"):
        with pytest.raises(ApiError) as e:
            c.rewrite(mid, "x")
        assert e.value.status == 404
    assert [r[1] for r in rows(c)] == ["对花生过敏", "左脚穿 43 码", "车位在 B2"]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory="f2"), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    for line in ("左脚穿 43 码", None):
        with pytest.raises(ApiError) as e:
            c.rewrite("f2", line)
        assert (e.value.status, e.value.body["error"]) == (410, "erased")
    assert c.remember("fact", "字" * memory.MAX_LINE)["line"] == "字" * memory.MAX_LINE


def test_page_is_not_held_up_by_the_local_model(lh, env):
    """本地模型正在认名字的时候，那一页照样能取、能改；它认完时这一条已经又改过了：旧的结果不写，再认一次。"""
    c, go = lh.client(), threading.Event()
    lh.local.answers[FILL] = fill_from({"王芳": "人物", "赵敏": "人物"})
    lh.local.hold = (FILL, go)
    try:
        c.remember("fact", "妈妈叫王芳")
        lh.wait(lambda: lh.local.asked(FILL))
        t0 = time.monotonic()
        assert not c.memory()[0]["values_filled"]
        c.rewrite("f1", "妈妈叫赵敏")
        assert time.monotonic() - t0 < 3
    finally:
        go.set()
    lh.wait(lambda: heads(env)["f1"]["values"])
    assert heads(env)["f1"]["values"] == [{"value": "赵敏", "type": "人物", "who": None}] and len(lh.local.asked(FILL)) == 2


# ───────────── 本机的只读工具 ─────────────

def test_memory_tools(lh, env):
    """about_me（可以带词）、my_habits：本机用，真名；只给在用的。"""
    c = lh.client()
    say(lh, c, "记住：我妈叫王芳，我对花生过敏，以后邮件都用英文回",
        [fact("妈妈叫王芳", "家人和朋友", ("王芳", "人物")), fact("对花生过敏", "健康"), habit("邮件都用英文回")])
    c.undo("f2")
    _, (facts, some, habits) = call_tools(env, [("about_me", {}), ("about_me", {"q": "王芳 猫"}), ("my_habits", {})])
    facts, some, habits = (json.loads(r.content[0].text) for r in (facts, some, habits))
    assert [(f["id"], f["line"], f["section"], f["origin"], f["values_filled"]) for f in facts["facts"]] == [
        ("f1", "妈妈叫王芳", "家人和朋友", "你说的", True)]
    assert [f["id"] for f in some["facts"]] == ["f1"] and facts["freshness"]
    assert [(h["id"], h["line"], h["origin"]) for h in habits["habits"]] == [("h1", "邮件都用英文回", "你说的")]
    assert "section" not in habits["habits"][0]
    # 名字和类型只给要了的（./do 的关卡），工具给模型的那份没有
    [f1] = env.r.get("/v1/memory/facts", values=True)["facts"]
    assert f1["values"] == [{"value": "王芳", "type": "人物", "who": None}] and f1 | facts["facts"][0] == f1 and "values" not in facts["facts"][0]


# ───────────── 换代号（不走入口）─────────────

def test_pseudonymizer_takes_memory_values():
    """记着的值交给 Pseudonymizer：换的时候认它们（名字不在词典里也换），发出前最后一查也认（写法不一样的也认得出）。"""
    from local_helper.pseudonym import Codebook, Dictionary, Pseudonymizer
    p = Pseudonymizer(Codebook(), Dictionary(), 1, memory=[("人物", "刘雨桐"), ("证件", "E12345678"),
                                                            ("地址", "曼城牛津路 12 号"), ("日期", "1990 年 3 月 5 日")])
    out = p.apply("刘雨桐住在曼城牛津路 12 号，生日 1990 年 3 月 5 日，护照 E12345678")
    for v in ("刘雨桐", "牛津路", "1990", "E12345678"):
        assert v not in out
    assert "Liu Yutong" not in p.final_check("Liu Yutong 和 刘雨桐")
    p = Pseudonymizer(Codebook(), Dictionary(), 1, memory=[("其他", "住在晨曦花园 3 号，电话 07700 900123")])      # 还没填好的：整句
    assert p.apply("换掉了以前记的「住在晨曦花园 3 号，电话 07700 900123」。") == "换掉了以前记的「<其他1>」。"
    templates = profile("default").templates
    assert templates["prepare:facts"] != templates["prepare"]

def test_lookup_keeps_all_declared_people_and_original_terms(lh, env):
    c = lh.client()
    for line, person, who in [
        ("妹妹叫佟芷兮", "佟芷兮", "妹妹"), ("妹妹叫佟芷若", "佟芷若", "妹妹"),
        ("佟芷兮爱喝乌龙茶", "佟芷兮", None), ("佟芷若爱喝红茶", "佟芷若", None),
        ("我妹爱好速写", "", None), ("展览在周四", "", None),
    ]:
        values = [(person, "人物", who)] if person else []
        say(lh, c, line, [fact(line, "家人和朋友", *values)])
    future = fact("老板是李明", "家人和朋友", ("李明", "人物", "老板"))
    say(lh, c, "未来的两条", [dict(future, starts="2099-09-01"), fact("李明爱喝咖啡", "家人和朋友", ("李明", "人物"))])

    def matches(q):
        return {e["line"] for e in env.r.get("/v1/memory/facts", q=q)["facts"]}
    assert matches("老板") == {"老板是李明（2099 年 9 月 1 日起）"}
    assert matches("我妹") == {"我妹爱好速写"}
    assert matches("妹妹 展览") == {"妹妹叫佟芷兮", "妹妹叫佟芷若", "佟芷兮爱喝乌龙茶", "佟芷若爱喝红茶", "展览在周四"}


@pytest.mark.parametrize("source,enabled", [("private", True), ("local", True), ("open", True), ("open", False)])
def test_query_aliases_obey_the_original_source_and_profile(lh, env, monkeypatch, source, enabled):
    from test_agent_kernel import plan
    from test_authority import remember
    from test_stage4_retrieval import policy
    from test_stage4_sources import send
    from local_helper import query
    c = lh.client()
    policy(lh, aliases=enabled)
    monkeypatch.setattr(lh.app, "private_memory", lambda *args: source == "private")
    line, person = "房东叫刘建国", "刘建国"
    values = vals((person, "人物", "房东"))
    origin = uid()
    lh.local.plan = plan(remember(line, values=values)).model_dump()
    send(c, origin, uid(), line, scope=dict(tools=["remember"], local_only=source == "local"))
    lh.local.plan = plan().model_dump()
    entry, = heads(env).values()
    assert entry["hush"] is (source == "private") and entry["values"] == values
    assert entry["origin"]["conversation_id"] == origin
    searched = []
    search = query.search

    def lookup(conn, embedder, keyword, **kwargs):
        searched.append(keyword)
        return search(conn, embedder, keyword, **kwargs)

    monkeypatch.setattr(query, "search", lookup)
    lh.local.keywords = ["房东", "展览"]
    n = lh.cloud.calls
    conv, _ = ask(lh, c, "查一下展览")
    with env.pool.connection() as conn:
        turn = gateway.turns(conn, conv)[-1]
    allowed = enabled and source == "open"
    assert turn["plan"]["keywords"] == ["房东", "展览"]
    assert turn["plan"]["also"] == (["刘建国", "liu jianguo"] if allowed else [])
    assert {"房东", "展览"} <= set(searched)
    assert (person in searched) == (query.forms("liu jianguo") in searched) == allowed
    assert lh.cloud.calls == n + 1
    sent = json.dumps(lh.cloud.bodies[-1], ensure_ascii=False)
    assert person not in sent and "liu jianguo" not in sent.lower()
